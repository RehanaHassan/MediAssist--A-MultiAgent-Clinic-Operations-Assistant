"""MA-13: Leave and clinic holidays, with the cancellation impact.

The clock is Thursday 17 Dec 2026, 08:00 in Karachi. The factory Doctor works
Mondays 09:00-13:00; Monday 21 and 28 Dec are in the booking window."""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    EmailOutboxEntry,
    Leave,
    NotificationEmailType,
    Role,
)
from mediassist.notifications import render
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
MON_21 = datetime(2026, 12, 21, 9, 0)
MON_28 = datetime(2026, 12, 28, 9, 0)


@pytest.fixture(autouse=True)
def clock(app) -> FixedClock:
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    return app.state.clock


@pytest.fixture
def clinic(db_session):
    """Two Doctors who both work Mondays. Booked: Sara on the 21st (09:00, 09:15) and the
    28th; Bilal on the 21st. Plus a Completed and a Patient-cancelled one on the 21st."""
    admin = make_user(db_session, Role.ADMIN)
    receptionist = make_user(db_session, Role.RECEPTIONIST)
    sara = make_doctor(db_session)
    bilal = make_doctor(db_session, name="Dr. Bilal Ahmed", specialty="Paediatrician")
    ali = make_patient(db_session)
    ali.email = "ali@example.com"
    ayesha = make_patient(db_session, name="Ayesha Malik")
    ayesha.email = "ayesha@example.com"
    walk_in = make_patient(db_session, name="Walk In", with_user=False)
    booked = {
        "sara_21_a": make_appointment(db_session, ali, sara, MON_21),
        "sara_21_b": make_appointment(db_session, walk_in, sara, MON_21 + timedelta(minutes=15)),
        "sara_28": make_appointment(db_session, ayesha, sara, MON_28),
        "bilal_21": make_appointment(db_session, ayesha, bilal, MON_21),
    }
    cancelled = make_appointment(db_session, ali, sara, MON_21 + timedelta(minutes=30))
    cancelled.status, cancelled.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.PATIENT
    db_session.commit()
    return {"admin": admin, "receptionist": receptionist, "sara": sara, "bilal": bilal, "ali": ali, "booked": booked}


def headers(token_verifier, who):
    return token_verifier.headers(getattr(who, "user", who).firebase_uid)


def leave_body(doctor=None, start="2026-12-21", end="2026-12-21", reason="Conference"):
    return {"doctor_id": doctor.id if doctor else None, "start_date": start, "end_date": end, "reason": reason}


def slot_times(client, token_verifier, who, doctor, day="2026-12-21"):
    response = client.get(f"/slots?doctor_id={doctor.id}&from={day}&to={day}", headers=headers(token_verifier, who))
    return [s["start"] for s in response.json()["slots"]]


# --- Preview ------------------------------------------------------------------------------


def test_preview_lists_exactly_the_booked_appointments_in_range(client, token_verifier, clinic, db_session):
    response = client.post(
        "/leave/preview", json=leave_body(clinic["sara"]), headers=headers(token_verifier, clinic["admin"])
    )
    assert response.status_code == 200
    assert response.json() == {
        "count": 2,
        "appointments": [
            {"doctor_name": "Dr. Sara Khan", "slot_start": "2026-12-21T09:00:00"},
            {"doctor_name": "Dr. Sara Khan", "slot_start": "2026-12-21T09:15:00"},
        ],
    }
    # Nothing changed.
    assert db_session.scalars(select(Leave)).all() == []
    assert all(a.status == AppointmentStatus.BOOKED for a in clinic["booked"].values())


def test_preview_covers_every_day_of_the_range(client, token_verifier, clinic):
    response = client.post(
        "/leave/preview",
        json=leave_body(clinic["sara"], start="2026-12-21", end="2026-12-28"),
        headers=headers(token_verifier, clinic["admin"]),
    )
    assert [a["slot_start"] for a in response.json()["appointments"]] == [
        "2026-12-21T09:00:00", "2026-12-21T09:15:00", "2026-12-28T09:00:00",
    ]


def test_clinic_wide_preview_covers_every_doctor(client, token_verifier, clinic):
    response = client.post("/leave/preview", json=leave_body(), headers=headers(token_verifier, clinic["admin"]))
    assert [(a["doctor_name"], a["slot_start"]) for a in response.json()["appointments"]] == [
        ("Dr. Sara Khan", "2026-12-21T09:00:00"),
        ("Dr. Bilal Ahmed", "2026-12-21T09:00:00"),
        ("Dr. Sara Khan", "2026-12-21T09:15:00"),
    ]


def test_leave_starting_today_skips_slots_that_already_started(app, client, token_verifier, clinic, db_session):
    app.state.clock = FixedClock("Asia/Karachi", datetime(2026, 12, 21, 4, 5, tzinfo=timezone.utc))  # Mon 09:05
    response = client.post("/leave/preview", json=leave_body(clinic["sara"]), headers=headers(token_verifier, clinic["admin"]))
    assert [a["slot_start"] for a in response.json()["appointments"]] == ["2026-12-21T09:15:00"]


def test_preview_shows_no_patient_details(client, token_verifier, clinic):
    response = client.post("/leave/preview", json=leave_body(), headers=headers(token_verifier, clinic["admin"]))
    for private in ("Ali", "Ayesha", "Walk In", "example.com", "phone"):
        assert private not in response.text


# --- Saving ---------------------------------------------------------------------------------


def test_saving_leave_cancels_emails_and_removes_slots(client, token_verifier, clinic, db_session):
    """Acceptance: Cancelled by the Clinic, Patients emailed, Slots gone, nothing rebooked."""
    admin = headers(token_verifier, clinic["admin"])
    assert slot_times(client, token_verifier, clinic["ali"], clinic["sara"])  # free Slots before

    response = client.post("/leave", json=leave_body(clinic["sara"]), headers=admin)
    assert response.status_code == 201
    body = response.json()
    assert body["leave"] == {
        "id": body["leave"]["id"], "doctor_id": clinic["sara"].id, "doctor_name": "Dr. Sara Khan", "clinic_wide": False,
        "start_date": "2026-12-21", "end_date": "2026-12-21", "reason": "Conference",
    }
    assert body["cancelled"]["count"] == 2

    db_session.expire_all()
    booked = clinic["booked"]
    for key in ("sara_21_a", "sara_21_b"):
        appointment = db_session.get(Appointment, booked[key].id)
        assert (appointment.status, appointment.cancelled_by) == (AppointmentStatus.CANCELLED, CancelledBy.CLINIC)
    for key in ("sara_28", "bilal_21"):
        assert db_session.get(Appointment, booked[key].id).status == AppointmentStatus.BOOKED

    # One Cancelled email, for the Patient with an email (the Walk-in has none), saying the Clinic cancelled.
    [email] = db_session.scalars(select(EmailOutboxEntry)).all()
    assert (email.appointment_id, email.type) == (booked["sara_21_a"].id, NotificationEmailType.CANCELLED)
    subject, text = render(NotificationEmailType.CANCELLED, db_session.get(Appointment, email.appointment_id), _contact())
    assert "the Clinic" in subject + text

    assert slot_times(client, token_verifier, clinic["ali"], clinic["sara"]) == []
    assert slot_times(client, token_verifier, clinic["ali"], clinic["bilal"])  # other Doctor untouched

    # Listed for the Receptionist to rebook; no new Appointment was made.
    listed = client.get("/appointments?cancelled_by=Clinic", headers=headers(token_verifier, clinic["receptionist"])).json()
    assert {a["id"] for a in listed} == {booked["sara_21_a"].id, booked["sara_21_b"].id}
    assert db_session.scalar(select(Appointment).where(Appointment.status == AppointmentStatus.BOOKED, Appointment.doctor_id == clinic["sara"].id, Appointment.slot_start < MON_28)) is None


def test_booking_during_leave_is_refused(client, token_verifier, clinic):
    client.post("/leave", json=leave_body(clinic["sara"]), headers=headers(token_verifier, clinic["admin"]))
    response = client.post(
        "/appointments",
        json={"doctor_id": clinic["sara"].id, "slot_start": "2026-12-21T10:00:00"},
        headers=headers(token_verifier, clinic["ali"]),
    )
    assert response.status_code == 422 and response.json()["detail"] == "doctor_on_leave"


def test_clinic_wide_holiday_cancels_across_all_doctors(client, token_verifier, clinic, db_session):
    response = client.post("/leave", json=leave_body(reason="Quaid Day"), headers=headers(token_verifier, clinic["admin"]))
    assert response.status_code == 201
    assert response.json()["leave"]["clinic_wide"] is True and response.json()["leave"]["doctor_name"] is None
    assert response.json()["cancelled"]["count"] == 3

    db_session.expire_all()
    booked = clinic["booked"]
    assert {db_session.get(Appointment, booked[k].id).status for k in ("sara_21_a", "sara_21_b", "bilal_21")} == {
        AppointmentStatus.CANCELLED
    }
    assert db_session.get(Appointment, booked["sara_28"].id).status == AppointmentStatus.BOOKED
    assert len(db_session.scalars(select(EmailOutboxEntry)).all()) == 2  # Ali and Ayesha
    for doctor in (clinic["sara"], clinic["bilal"]):
        assert slot_times(client, token_verifier, clinic["ali"], doctor) == []


def test_saving_leave_is_logged(client, token_verifier, clinic, db_session):
    leave_id = client.post(
        "/leave", json=leave_body(clinic["sara"]), headers=headers(token_verifier, clinic["admin"])
    ).json()["leave"]["id"]
    db_session.expire_all()
    entries = db_session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)).all()
    assert [e.action for e in entries] == ["cancel", "cancel", "add_leave"]
    assert all(e.role == Role.ADMIN and e.user_id == clinic["admin"].id for e in entries)
    assert all("cancelled_by=Clinic" in e.args_summary for e in entries[:2])
    assert entries[2].args_summary == (
        f"leave_id={leave_id}, doctor_id={clinic['sara'].id}, start_date=2026-12-21, end_date=2026-12-21, appointments_cancelled=2"
    )
    assert "Conference" not in entries[2].args_summary  # free text stays out of the log


def test_leave_with_nothing_booked_cancels_nothing(client, token_verifier, clinic, db_session):
    response = client.post(
        "/leave", json=leave_body(clinic["bilal"], start="2026-12-22", end="2026-12-27"), headers=headers(token_verifier, clinic["admin"])
    )
    assert response.status_code == 201 and response.json()["cancelled"] == {"count": 0, "appointments": []}
    assert db_session.scalars(select(EmailOutboxEntry)).all() == []


# --- Listing and deleting ----------------------------------------------------------------------


def test_list_shows_current_and_upcoming_leave(client, token_verifier, clinic, db_session):
    db_session.add_all(
        [
            Leave(doctor_id=clinic["sara"].id, start_date=date(2026, 12, 1), end_date=date(2026, 12, 5), reason="Past"),
            Leave(doctor_id=None, start_date=date(2026, 12, 25), end_date=date(2026, 12, 25), reason="Quaid Day"),
            Leave(doctor_id=clinic["bilal"].id, start_date=date(2026, 12, 16), end_date=date(2026, 12, 18), reason="Ill"),
        ]
    )
    db_session.commit()
    admin = headers(token_verifier, clinic["admin"])
    assert [l["reason"] for l in client.get("/leave", headers=admin).json()] == ["Ill", "Quaid Day"]
    assert [l["reason"] for l in client.get("/leave?include_past=true", headers=admin).json()] == ["Past", "Ill", "Quaid Day"]


def test_deleting_leave_reopens_slots_but_keeps_cancellations(client, token_verifier, clinic, db_session):
    admin = headers(token_verifier, clinic["admin"])
    leave_id = client.post("/leave", json=leave_body(clinic["sara"]), headers=admin).json()["leave"]["id"]

    assert client.delete(f"/leave/{leave_id}", headers=admin).status_code == 204
    assert client.get("/leave", headers=admin).json() == []
    assert "2026-12-21T10:00:00" in slot_times(client, token_verifier, clinic["ali"], clinic["sara"])
    db_session.expire_all()
    assert db_session.get(Appointment, clinic["booked"]["sara_21_a"].id).status == AppointmentStatus.CANCELLED
    [entry] = db_session.scalars(select(ActivityLogEntry).where(ActivityLogEntry.action == "delete_leave")).all()
    assert entry.args_summary.startswith(f"leave_id={leave_id}, doctor_id={clinic['sara'].id}")

    assert client.delete(f"/leave/{leave_id}", headers=admin).json()["detail"] == "leave_not_found"


# --- Refusals ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"start_date": "2026-12-22", "end_date": "2026-12-21"}, "must not be after the last day"),
        ({"start_date": "2026-12-01", "end_date": "2026-12-16"}, "entirely in the past"),
        ({"start_date": "2026-12-21", "end_date": "2027-12-22"}, "at most 366 days"),  # 367 days
        ({"reason": "x" * 201}, "under 200 characters"),
    ],
)
@pytest.mark.parametrize("path", ["/leave", "/leave/preview"])
def test_invalid_leave_is_refused(client, token_verifier, clinic, db_session, change, message, path):
    response = client.post(path, json={**leave_body(clinic["sara"]), **change}, headers=headers(token_verifier, clinic["admin"]))
    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_leave" and message in response.json()["message"]
    assert db_session.scalars(select(Leave)).all() == []


@pytest.mark.parametrize("path", ["/leave", "/leave/preview"])
def test_leave_overlapping_the_same_doctors_leave_is_refused(client, token_verifier, clinic, db_session, path):
    admin = headers(token_verifier, clinic["admin"])
    assert client.post("/leave", json=leave_body(clinic["sara"], start="2026-12-23", end="2026-12-23"), headers=admin).status_code == 201

    response = client.post(path, json=leave_body(clinic["sara"], start="2026-12-22", end="2026-12-24"), headers=admin)
    assert response.status_code == 409
    assert response.json()["detail"] == "leave_overlaps"
    assert "Dr. Sara Khan already has Leave on Wednesday, 23 December 2026" in response.json()["message"]
    assert len(db_session.scalars(select(Leave)).all()) == 1


def test_a_second_clinic_holiday_on_the_same_day_is_refused(client, token_verifier, clinic):
    admin = headers(token_verifier, clinic["admin"])
    client.post("/leave", json=leave_body(None, start="2026-12-25", end="2026-12-25"), headers=admin)
    response = client.post("/leave", json=leave_body(None, start="2026-12-24", end="2026-12-26"), headers=admin)
    assert response.json()["detail"] == "leave_overlaps"
    assert "already a clinic holiday on Friday, 25 December 2026" in response.json()["message"]


def test_leave_beside_or_for_someone_else_is_fine(client, token_verifier, clinic):
    """Back-to-back Leave, another Doctor's, and a Doctor's own Leave in a clinic holiday."""
    admin = headers(token_verifier, clinic["admin"])
    client.post("/leave", json=leave_body(clinic["sara"], start="2026-12-23", end="2026-12-23"), headers=admin)
    client.post("/leave", json=leave_body(None, start="2026-12-25", end="2026-12-25"), headers=admin)
    for body in (
        leave_body(clinic["sara"], start="2026-12-24", end="2026-12-24"),
        leave_body(clinic["bilal"], start="2026-12-23", end="2026-12-23"),
        leave_body(clinic["bilal"], start="2026-12-25", end="2026-12-26"),
    ):
        assert client.post("/leave", json=body, headers=admin).status_code == 201, body


def test_unknown_or_inactive_doctor(client, token_verifier, clinic, db_session):
    admin = headers(token_verifier, clinic["admin"])
    assert client.post("/leave", json={**leave_body(), "doctor_id": 999}, headers=admin).status_code == 404
    clinic["bilal"].active = False
    db_session.commit()
    assert client.post("/leave/preview", json=leave_body(clinic["bilal"]), headers=admin).json()["detail"] == "doctor_not_found"


@pytest.mark.parametrize("who", ["receptionist", "sara", "ali"])
@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/leave"), ("POST", "/leave"), ("POST", "/leave/preview"), ("DELETE", "/leave/1")]
)
def test_only_the_admin_manages_leave(client, token_verifier, clinic, db_session, who, method, path):
    response = client.request(method, path, json=leave_body(), headers=headers(token_verifier, clinic[who]))
    assert response.status_code == 403
    assert db_session.scalars(select(Leave)).all() == []


def _contact():
    from mediassist.notifications import ClinicContact

    return ClinicContact(name="MediAssist Clinic", phone="+92 300 0000000")
