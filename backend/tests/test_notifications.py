"""MA-09: Notification Emails (outbox, mailer, reminders) with the fake mailer.

The clock is fixed at Thursday 17 Dec 2026, 08:00 in Karachi. The factory Doctor
works Mondays 09:00-13:00 (Monday = 21 Dec).
"""

import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from mediassist.main import create_app
from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    EmailStatus,
    NotificationEmailType,
    Role,
    VisitNote,
)
from mediassist.notifications import (
    ClinicContact,
    GmailMailer,
    UnconfiguredMailer,
    build_mailer,
    emails_for,
    render,
)
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FakeMailer, FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
FRIDAY_9 = datetime(2026, 12, 18, 9, 0)  # tomorrow
MON_9 = "2026-12-21T09:00:00"


@pytest.fixture
def clock(app) -> FixedClock:
    fixed = FixedClock("Asia/Karachi", NOW_UTC)
    app.state.clock = fixed
    return fixed


@pytest.fixture
def worker(app):
    return app.state.email_worker


@pytest.fixture
def people(db_session):
    patient = make_patient(db_session)
    patient.email = "ali@example.com"
    people = {
        "doctor": make_doctor(db_session),
        "patient": patient,
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
    }
    db_session.commit()
    return people


def auth(token_verifier, who):
    return token_verifier.headers(getattr(who, "user", who).firebase_uid)


def book(client, token_verifier, people, slot=MON_9):
    response = client.post(
        "/appointments", json={"doctor_id": people["doctor"].id, "slot_start": slot}, headers=auth(token_verifier, people["patient"])
    )
    assert response.status_code == 201, response.json()
    return response.json()["id"]


# --- One email per change ---------------------------------------------------


def test_book_reschedule_cancel_each_send_exactly_one_email(client, people, token_verifier, clock, worker, mailer):
    appointment_id = book(client, token_verifier, people)
    worker.run_once()
    client.post(
        f"/appointments/{appointment_id}/reschedule",
        json={"new_slot_start": "2026-12-21T10:00:00"},
        headers=auth(token_verifier, people["patient"]),
    )
    worker.run_once()
    client.post(f"/appointments/{appointment_id}/cancel", headers=auth(token_verifier, people["patient"]))
    worker.run_once()
    worker.run_once()  # nothing left to send

    assert [(m.to, m.subject.split(":")[0]) for m in mailer.sent] == [
        ("ali@example.com", "Appointment booked"),
        ("ali@example.com", "Appointment rescheduled"),
        ("ali@example.com", "Appointment cancelled"),
    ]
    assert "Monday 21 December 2026 at 9:00 AM" in mailer.sent[0].body
    assert "moved to Monday 21 December 2026 at 10:00 AM" in mailer.sent[1].body
    assert "was cancelled by you" in mailer.sent[2].body


def test_cancel_by_the_clinic_says_so(client, db_session, people, token_verifier, clock, worker, mailer):
    appointment_id = book(client, token_verifier, people)
    client.post(f"/appointments/{appointment_id}/cancel", headers=auth(token_verifier, people["receptionist"]))
    worker.run_once()

    cancelled = mailer.sent[-1]
    assert "was cancelled by the Clinic" in cancelled.body
    assert "Please book another time" in cancelled.body


def test_no_show_and_refused_changes_send_nothing(client, db_session, people, token_verifier, clock, worker, mailer):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    # Refused: the Slot is taken.
    client.post("/appointments", json={"doctor_id": people["doctor"].id, "slot_start": MON_9}, headers=auth(token_verifier, people["patient"]))
    clock.set(datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc))  # Mon 10:00, Slot has passed
    client.post(f"/appointments/{appointment.id}/no-show", headers=auth(token_verifier, people["receptionist"]))

    worker.run_once()

    assert mailer.sent == []
    assert emails_for(db_session, appointment.id) == []


def test_entry_is_queued_with_the_change(client, db_session, people, token_verifier, clock):
    appointment_id = book(client, token_verifier, people)

    (entry,) = emails_for(db_session, appointment_id)
    assert (entry.type, entry.status, entry.attempts) == (NotificationEmailType.BOOKED, EmailStatus.PENDING, 0)


# --- Walk-in Patients and Patients without email ----------------------------


def test_walk_in_without_email_is_skipped(client, db_session, people, token_verifier, clock, worker, mailer):
    walk_in = make_patient(db_session, name="Walk-in Bano", with_user=False)
    db_session.commit()

    response = client.post(
        "/appointments",
        json={"doctor_id": people["doctor"].id, "slot_start": MON_9, "patient_id": walk_in.id},
        headers=auth(token_verifier, people["receptionist"]),
    )
    worker.run_once()

    assert response.status_code == 201
    assert emails_for(db_session, response.json()["id"]) == []
    assert mailer.sent == []


def test_walk_in_with_email_gets_emails(client, db_session, people, token_verifier, clock, worker, mailer):
    walk_in = make_patient(db_session, name="Walk-in Bano", with_user=False)
    walk_in.email = "bano@example.com"
    db_session.commit()

    client.post(
        "/appointments",
        json={"doctor_id": people["doctor"].id, "slot_start": MON_9, "patient_id": walk_in.id},
        headers=auth(token_verifier, people["receptionist"]),
    )
    worker.run_once()

    assert [m.to for m in mailer.sent] == ["bano@example.com"]


# --- Failures: retry once, then failed and logged ---------------------------


def test_one_failure_is_retried_and_sent(client, db_session, people, token_verifier, clock, worker, mailer):
    appointment_id = book(client, token_verifier, people)
    mailer.fail_next = 1

    result = worker.run_once()

    (entry,) = emails_for(db_session, appointment_id)
    assert (entry.status, entry.attempts, entry.last_error) == (EmailStatus.SENT, 2, None)
    assert (result.sent, result.failed) == (1, 0)
    assert len(mailer.sent) == 1


def test_two_failures_mark_failed_log_it_and_keep_the_appointment(
    client, db_session, people, token_verifier, clock, worker, mailer, caplog
):
    mailer.fail_next = 2
    appointment_id = book(client, token_verifier, people)

    result = worker.run_once()
    worker.run_once()  # a failed entry is not retried again

    db_session.expire_all()
    (entry,) = emails_for(db_session, appointment_id)
    assert (entry.status, entry.attempts) == (EmailStatus.FAILED, 2)
    assert entry.last_error == "ConnectionError: fake mailer failure"
    assert result.failed == 1 and mailer.sent == []
    assert db_session.get(Appointment, appointment_id).status == AppointmentStatus.BOOKED
    logged = db_session.scalars(select(ActivityLogEntry).where(ActivityLogEntry.action == "email_failed")).one()
    assert logged.result == "failed: ConnectionError"
    assert f"appointment_id={appointment_id}" in logged.args_summary and "type=Booked" in logged.args_summary
    assert any(r.getMessage() == "email_failed" for r in caplog.records)


def test_mailer_failure_never_blocks_the_change(settings, token_verifier, db_session):
    """Even a mailer that raises on every call leaves booking working."""

    class BrokenMailer:
        def send(self, to, subject, body):
            raise RuntimeError("SMTP down")

    app = create_app(settings, token_verifier=token_verifier, mailer=BrokenMailer())
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    session = app.state.session_factory()
    doctor = make_doctor(session)
    patient = make_patient(session)
    patient.email = "ali@example.com"
    session.commit()

    with TestClient(app) as client:
        response = client.post(
            "/appointments", json={"doctor_id": doctor.id, "slot_start": MON_9}, headers=auth(token_verifier, patient)
        )
        app.state.email_worker.run_once()
    status = session.get(Appointment, response.json()["id"]).status
    session.close()

    assert response.status_code == 201
    assert status == AppointmentStatus.BOOKED


def test_unconfigured_gmail_marks_entries_failed(client, db_session, people, token_verifier, clock, worker):
    worker.mailer = UnconfiguredMailer()
    appointment_id = book(client, token_verifier, people)

    worker.run_once()

    (entry,) = emails_for(db_session, appointment_id)
    assert entry.status == EmailStatus.FAILED
    assert entry.last_error.startswith("MailerNotConfigured")


# --- No clinical content ----------------------------------------------------


def test_no_email_contains_visit_note_text(client, db_session, people, token_verifier, clock, worker, mailer):
    appointment_id = book(client, token_verifier, people)
    secret = {
        "subjective": "burning chest pain for two days",
        "objective": "BP 150/95",
        "assessment": "suspected gastritis",
        "plan": "Omeprazole 20 mg before breakfast",
    }
    db_session.add(VisitNote(appointment_id=appointment_id, approved_by_id=people["doctor"].id, **secret))
    db_session.commit()
    client.post(
        f"/appointments/{appointment_id}/reschedule",
        json={"new_slot_start": "2026-12-21T10:00:00"},
        headers=auth(token_verifier, people["patient"]),
    )
    client.post(f"/appointments/{appointment_id}/cancel", headers=auth(token_verifier, people["patient"]))
    tomorrow = make_appointment(db_session, people["patient"], people["doctor"], FRIDAY_9)
    db_session.add(VisitNote(appointment_id=tomorrow.id, approved_by_id=people["doctor"].id, **secret))
    db_session.commit()

    worker.run_once()

    assert len(mailer.sent) == 4  # booked, rescheduled, cancelled, reminder
    for message in mailer.sent:
        for text in secret.values():
            assert text not in message.body and text not in message.subject


def test_template_contents(db_session, people):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 14, 45))

    subject, body = render(NotificationEmailType.BOOKED, appointment, ClinicContact("MediAssist Clinic", "+92 300 0000000"))

    assert subject == "Appointment booked: Dr. Sara Khan, Monday 21 December 2026 at 2:45 PM"
    assert body.startswith("Dear Ali Raza,\n")
    assert "Dr. Sara Khan (General Physician)" in body
    assert body.rstrip().endswith("MediAssist Clinic, +92 300 0000000")


# --- Reminders --------------------------------------------------------------


def test_reminder_for_tomorrows_booked_appointments_only(db_session, people, clock, worker, mailer):
    no_email = make_patient(db_session, name="No Email")
    tomorrow = make_appointment(db_session, people["patient"], people["doctor"], FRIDAY_9)
    make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))  # Monday
    make_appointment(db_session, no_email, people["doctor"], datetime(2026, 12, 18, 9, 15))  # tomorrow, no email
    cancelled = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 18, 9, 30))
    cancelled.status, cancelled.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.PATIENT
    db_session.commit()

    worker.run_once()

    assert [(m.to, m.subject) for m in mailer.sent] == [
        ("ali@example.com", "Reminder: appointment tomorrow with Dr. Sara Khan")
    ]
    assert "tomorrow, Friday 18 December 2026 at 9:00 AM" in mailer.sent[0].body
    assert [e.type for e in emails_for(db_session, tomorrow.id)] == [NotificationEmailType.REMINDER]


def test_reminder_is_never_sent_twice(db_session, people, clock, worker, mailer):
    make_appointment(db_session, people["patient"], people["doctor"], FRIDAY_9)
    db_session.commit()

    worker.run_once()
    worker.run_once()
    clock.set(datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc))  # later the same evening
    worker.run_once()

    assert len(mailer.sent) == 1


def test_failed_reminder_is_not_queued_again(db_session, people, clock, worker, mailer):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], FRIDAY_9)
    db_session.commit()
    mailer.fail_next = 2

    worker.run_once()
    worker.run_once()

    assert [e.status for e in emails_for(db_session, appointment.id)] == [EmailStatus.FAILED]
    assert mailer.sent == []


def test_reminder_uses_the_clinic_date_after_midnight(db_session, people, clock, worker, mailer):
    # 19:30 UTC on Thu 17 Dec is 00:30 on Fri 18 Dec in Karachi: "tomorrow" is Saturday.
    clock.set(datetime(2026, 12, 17, 19, 30, tzinfo=timezone.utc))
    friday = make_appointment(db_session, people["patient"], people["doctor"], FRIDAY_9)
    saturday = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 19, 9, 0))
    db_session.commit()

    worker.run_once()

    assert emails_for(db_session, friday.id) == []
    assert [e.status for e in emails_for(db_session, saturday.id)] == [EmailStatus.SENT]


def test_reminder_for_an_appointment_cancelled_before_sending_is_skipped(db_session, people, clock, worker, mailer):
    from mediassist.notifications import queue_reminders

    appointment = make_appointment(db_session, people["patient"], people["doctor"], FRIDAY_9)
    db_session.commit()
    queue_reminders(db_session, clock.today())
    appointment.status, appointment.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.CLINIC
    db_session.commit()

    result = worker.run_once()

    (entry,) = emails_for(db_session, appointment.id)
    assert (entry.status, entry.last_error) == (EmailStatus.FAILED, "skipped: Appointment no longer Booked")
    assert result.skipped == 1 and mailer.sent == []


# --- Background worker and Gmail --------------------------------------------


def test_background_worker_sends_right_after_the_change(settings, token_verifier):
    settings.email_worker_enabled = True
    settings.email_poll_seconds = 3600  # only the wake-up after commit can send in time
    mailer = FakeMailer()
    app = create_app(settings, token_verifier=token_verifier, mailer=mailer)
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    session = app.state.session_factory()
    doctor = make_doctor(session)
    patient = make_patient(session)
    patient.email = "ali@example.com"
    session.commit()
    session.close()

    with TestClient(app) as client:
        response = client.post(
            "/appointments", json={"doctor_id": doctor.id, "slot_start": MON_9}, headers=auth(token_verifier, patient)
        )
        deadline = time.monotonic() + 5
        while not mailer.sent and time.monotonic() < deadline:
            time.sleep(0.05)

    assert response.status_code == 201
    assert [m.subject.split(":")[0] for m in mailer.sent] == ["Appointment booked"]


def test_build_mailer_needs_address_and_password():
    assert isinstance(build_mailer("", "secret", "Clinic"), UnconfiguredMailer)
    assert isinstance(build_mailer("clinic@gmail.com", None, "Clinic"), UnconfiguredMailer)
    assert isinstance(build_mailer("clinic@gmail.com", "app-pass", "Clinic"), GmailMailer)


def test_gmail_mailer_logs_in_and_sends(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, message):
            calls.append(("send", message["From"], message["To"], message["Subject"], message.get_content()))

    monkeypatch.setattr("mediassist.notifications.smtplib.SMTP_SSL", FakeSMTP)

    GmailMailer("clinic@gmail.com", "app-pass", "MediAssist Clinic").send("ali@example.com", "Hello", "Body\n")

    assert calls == [
        ("connect", "smtp.gmail.com", 465),
        ("login", "clinic@gmail.com", "app-pass"),
        ("send", "MediAssist Clinic <clinic@gmail.com>", "ali@example.com", "Hello", "Body\n"),
    ]
