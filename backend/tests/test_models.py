"""MA-02: every entity round-trips through the repositories; the schema enforces the invariants."""

from datetime import date, datetime, time, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, StatementError

from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    Conversation,
    EmailOutboxEntry,
    EmailStatus,
    Leave,
    NotificationEmailType,
    ReferenceDocument,
    Role,
    User,
    VisitNote,
    WeeklyScheduleEntry,
)
from mediassist.repositories import (
    ActivityLogRepository,
    AppointmentRepository,
    ConversationRepository,
    DoctorRepository,
    EmailOutboxRepository,
    LeaveRepository,
    PatientRepository,
    ReferenceDocumentRepository,
    UserRepository,
    VisitNoteRepository,
    WeeklyScheduleRepository,
)
from tests.factories import make_appointment, make_doctor, make_patient, make_user

ALL_TABLES = {
    "users",
    "patients",
    "doctors",
    "weekly_schedule_entries",
    "leave",
    "appointments",
    "visit_notes",
    "conversations",
    "activity_log",
    "reference_documents",
    "email_outbox",
}


@pytest.fixture
def fresh_session(app):
    """A second session, so round-trips really read back from the database."""
    session = app.state.session_factory()
    yield session
    session.close()


# --- Schema -------------------------------------------------------------------


def test_fresh_database_has_every_table(app):
    assert ALL_TABLES <= set(inspect(app.state.engine).get_table_names())


def test_required_indexes_exist(app):
    inspector = inspect(app.state.engine)
    appointment_indexes = {ix["name"] for ix in inspector.get_indexes("appointments")}
    user_indexes = {ix["name"]: ix for ix in inspector.get_indexes("users")}

    assert {"ix_appointment_doctor_slot", "ix_appointment_patient_doctor_date"} <= appointment_indexes
    assert any(ix["column_names"] == ["firebase_uid"] and ix["unique"] for ix in user_indexes.values())


# --- Round-trips --------------------------------------------------------------


def test_user_round_trip(db_session, fresh_session):
    user = make_user(db_session, Role.RECEPTIONIST)
    db_session.commit()

    loaded = UserRepository(fresh_session).get_by_firebase_uid(user.firebase_uid)
    assert loaded.role is Role.RECEPTIONIST
    assert loaded.active is True


def test_patient_round_trip(db_session, fresh_session):
    patient = make_patient(db_session)
    walk_in = make_patient(db_session, name="Bibi Fatima", with_user=False)
    db_session.commit()

    repo = PatientRepository(fresh_session)
    assert repo.get_by_user_id(patient.user_id).name == "Ali Raza"
    loaded_walk_in = repo.get(walk_in.id)
    assert loaded_walk_in.is_walk_in and loaded_walk_in.user_id is None


def test_doctor_and_weekly_schedule_round_trip(db_session, fresh_session):
    doctor = make_doctor(db_session)
    WeeklyScheduleRepository(db_session).add(
        WeeklyScheduleEntry(doctor=doctor, weekday=2, start_time=time(14), end_time=time(17))
    )
    db_session.commit()

    loaded = DoctorRepository(fresh_session).get(doctor.id)
    assert loaded.user.role is Role.DOCTOR
    assert [(e.weekday, e.start_time, e.end_time) for e in loaded.weekly_schedule] == [
        (0, time(9), time(13)),
        (2, time(14), time(17)),
    ]
    assert [d.id for d in DoctorRepository(fresh_session).list_active()] == [doctor.id]


def test_leave_round_trip_includes_clinic_wide(db_session, fresh_session):
    doctor = make_doctor(db_session)
    other = make_doctor(db_session, name="Dr. Usman")
    repo = LeaveRepository(db_session)
    own = repo.add(Leave(doctor=doctor, start_date=date(2026, 12, 22), end_date=date(2026, 12, 23), reason="Conference"))
    holiday = repo.add(Leave(doctor_id=None, start_date=date(2026, 12, 25), end_date=date(2026, 12, 25), reason="Quaid Day"))
    repo.add(Leave(doctor=other, start_date=date(2026, 12, 22), end_date=date(2026, 12, 22)))
    db_session.commit()

    found = LeaveRepository(fresh_session).overlapping(doctor.id, date(2026, 12, 21), date(2026, 12, 31))
    assert [leave.id for leave in found] == [own.id, holiday.id]
    assert found[1].is_clinic_wide


def test_appointment_round_trip(db_session, fresh_session):
    patient, doctor = make_patient(db_session), make_doctor(db_session)
    appointment = make_appointment(db_session, patient, doctor, datetime(2026, 12, 21, 9, 15))
    db_session.commit()

    loaded = AppointmentRepository(fresh_session).get(appointment.id)
    assert loaded.status is AppointmentStatus.BOOKED
    assert loaded.cancelled_by is None
    assert loaded.slot_start == datetime(2026, 12, 21, 9, 15)
    assert loaded.created_at.tzinfo == timezone.utc

    repo = AppointmentRepository(fresh_session)
    day = repo.for_doctor_between(doctor.id, datetime(2026, 12, 21), datetime(2026, 12, 22))
    assert [a.id for a in day] == [appointment.id]
    assert [a.id for a in repo.for_patient_doctor_on(patient.id, doctor.id, date(2026, 12, 21))] == [appointment.id]
    assert repo.for_patient_doctor_on(patient.id, doctor.id, date(2026, 12, 22)) == []


def test_visit_note_round_trip(db_session, fresh_session):
    doctor = make_doctor(db_session)
    appointment = make_appointment(db_session, make_patient(db_session), doctor)
    VisitNoteRepository(db_session).add(
        VisitNote(
            appointment=appointment,
            subjective="Fever for 3 days",
            objective="Temp 101F",
            assessment="Viral fever",
            plan="Rest, fluids, review in 3 days",
            approved_by=doctor,
        )
    )
    db_session.commit()

    loaded = VisitNoteRepository(fresh_session).get_by_appointment(appointment.id)
    assert loaded.plan == "Rest, fluids, review in 3 days"
    assert loaded.approved_by.id == doctor.id
    assert loaded.approved_at.tzinfo == timezone.utc


def test_conversation_round_trip(db_session, fresh_session):
    owner = make_user(db_session)
    ConversationRepository(db_session).add(Conversation(owner=owner, title="Booking with Dr. Sara"))
    db_session.commit()

    assert [c.title for c in ConversationRepository(fresh_session).for_owner(owner.id)] == ["Booking with Dr. Sara"]


def test_activity_log_round_trip(db_session, fresh_session):
    user = make_user(db_session, Role.RECEPTIONIST)
    repo = ActivityLogRepository(db_session)
    repo.add(ActivityLogEntry(user=user, role=Role.RECEPTIONIST, action="book_appointment", args_summary="doctor=1", result="ok"))
    repo.add(ActivityLogEntry(action="send_reminders", result="3 queued"))  # system action
    db_session.commit()

    entries = ActivityLogRepository(fresh_session).recent()
    assert [e.action for e in entries] == ["send_reminders", "book_appointment"]
    assert entries[1].role is Role.RECEPTIONIST


def test_reference_document_round_trip(db_session, fresh_session):
    doc = ReferenceDocumentRepository(db_session).add(
        ReferenceDocument(
            title="Clinic FAQ",
            source_url="https://example.org/faq",
            source_date=date(2026, 11, 1),
            file_path="docs/reference/clinic-faq.md",
        )
    )
    db_session.commit()

    loaded = ReferenceDocumentRepository(fresh_session).get(doc.id)
    assert (loaded.title, loaded.source_date) == ("Clinic FAQ", date(2026, 11, 1))


def test_email_outbox_round_trip(db_session, fresh_session):
    appointment = make_appointment(db_session, make_patient(db_session), make_doctor(db_session))
    repo = EmailOutboxRepository(db_session)
    repo.add(EmailOutboxEntry(appointment=appointment, type=NotificationEmailType.BOOKED))
    repo.add(EmailOutboxEntry(appointment=appointment, type=NotificationEmailType.REMINDER, status=EmailStatus.SENT, attempts=1))
    db_session.commit()

    pending = EmailOutboxRepository(fresh_session).pending()
    assert [(e.type, e.status, e.attempts) for e in pending] == [(NotificationEmailType.BOOKED, EmailStatus.PENDING, 0)]


# --- Invariants ---------------------------------------------------------------


def test_invalid_role_rejected_by_orm(db_session):
    with pytest.raises(StatementError):
        UserRepository(db_session).add(User(firebase_uid="x", role="Superuser"))


def test_invalid_status_rejected_by_database(db_session):
    appointment = make_appointment(db_session, make_patient(db_session), make_doctor(db_session))
    db_session.commit()

    with pytest.raises(IntegrityError):
        db_session.execute(text("UPDATE appointments SET status = 'Done' WHERE id = :id"), {"id": appointment.id})


def test_invalid_role_rejected_by_database(db_session):
    with pytest.raises(IntegrityError):
        db_session.execute(text("INSERT INTO users (firebase_uid, role, active) VALUES ('y', 'Manager', 1)"))


def test_one_visit_note_per_appointment(db_session):
    doctor = make_doctor(db_session)
    appointment = make_appointment(db_session, make_patient(db_session), doctor)
    repo = VisitNoteRepository(db_session)
    repo.add(VisitNote(appointment=appointment, approved_by=doctor))

    with pytest.raises(IntegrityError):
        repo.add(VisitNote(appointment_id=appointment.id, approved_by_id=doctor.id))


def test_firebase_uid_is_unique(db_session):
    UserRepository(db_session).add(User(firebase_uid="dup", role=Role.PATIENT))

    with pytest.raises(IntegrityError):
        UserRepository(db_session).add(User(firebase_uid="dup", role=Role.DOCTOR))


def test_slot_holds_at_most_one_booked_appointment(db_session):
    doctor = make_doctor(db_session)
    first = make_appointment(db_session, make_patient(db_session), doctor)
    first.status, first.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.PATIENT
    db_session.flush()

    make_appointment(db_session, make_patient(db_session, name="Ayesha"), doctor)  # freed Slot can be rebooked
    with pytest.raises(IntegrityError):
        make_appointment(db_session, make_patient(db_session, name="Hamza"), doctor)


def test_cancelled_by_only_set_on_cancelled(db_session):
    appointment = make_appointment(db_session, make_patient(db_session), make_doctor(db_session))
    appointment.cancelled_by = CancelledBy.CLINIC  # still Booked

    with pytest.raises(IntegrityError):
        db_session.flush()


def test_schedule_entry_rejects_bad_weekday_and_times(db_session):
    doctor = make_doctor(db_session)
    repo = WeeklyScheduleRepository(db_session)

    with pytest.raises(IntegrityError):
        repo.add(WeeklyScheduleEntry(doctor=doctor, weekday=7, start_time=time(9), end_time=time(10)))
    db_session.rollback()

    doctor = make_doctor(db_session)
    with pytest.raises(IntegrityError):
        repo.add(WeeklyScheduleEntry(doctor=doctor, weekday=1, start_time=time(12), end_time=time(9)))


def test_leave_end_not_before_start(db_session):
    with pytest.raises(IntegrityError):
        LeaveRepository(db_session).add(Leave(start_date=date(2026, 12, 25), end_date=date(2026, 12, 24)))


def test_walk_in_patient_cannot_have_sign_in(db_session):
    patient = make_patient(db_session)
    patient.is_walk_in = True

    with pytest.raises(IntegrityError):
        db_session.flush()


def test_slot_start_must_be_wall_clock_time():
    with pytest.raises(ValueError):
        Appointment(slot_start=datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc))
