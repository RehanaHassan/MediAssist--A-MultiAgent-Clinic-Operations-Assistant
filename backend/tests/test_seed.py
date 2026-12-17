"""MA-04: the setup and seed script."""

from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediassist.appointments import AppointmentService
from mediassist.config import Settings
from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    Doctor,
    Gender,
    Patient,
    Role,
    User,
    VisitNote,
    WeeklyScheduleEntry,
)
from mediassist.seed import DemoPasswords, SetupError
from mediassist.setup import main, run
from mediassist.slots import scheduled_slot_starts
from tests.fakes import FakeAccounts, FixedClock

# Wednesday 16 Dec 2026, 10:20 in Karachi: mid-way through the General Physician's morning.
NOW_UTC = datetime(2026, 12, 16, 5, 20, tzinfo=timezone.utc)
PASSWORDS = {
    "demo_patient_password": "patient-pass-1",
    "demo_doctor_password": "doctor-pass-22",
    "demo_receptionist_password": "front-desk-333",
    "demo_admin_password": "admin-only-4444",
}


@pytest.fixture
def seed_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={k: SecretStr(v) for k, v in PASSWORDS.items()})


@pytest.fixture
def clock(seed_settings: Settings) -> FixedClock:
    return FixedClock(seed_settings.clinic_timezone, NOW_UTC)


@pytest.fixture
def accounts() -> FakeAccounts:
    return FakeAccounts()


@pytest.fixture
def seeded(app, seed_settings, accounts, clock, capsys):
    """Seed the same database file the app fixture serves."""
    result = run([], settings=seed_settings, accounts=accounts, clock=clock)
    capsys.readouterr()
    app.state.clock = clock
    return result


def counts(session: Session) -> dict[str, int]:
    session.expire_all()
    return {
        model.__name__: session.scalar(select(func.count()).select_from(model))
        for model in (User, Patient, Doctor, WeeklyScheduleEntry, Appointment, VisitNote)
    }


# --- What gets seeded ----------------------------------------------------------


def test_seeds_the_clinic_the_spec_describes(seeded, db_session):
    doctors = db_session.scalars(select(Doctor)).all()
    assert sorted(d.specialty for d in doctors) == [
        "Diabetologist", "General Physician", "Gynaecologist", "Paediatrician",
    ]
    assert all(d.weekly_schedule for d in doctors)

    roles = Counter(db_session.scalars(select(User.role)).all())
    assert roles[Role.RECEPTIONIST] == 1 and roles[Role.ADMIN] == 1 and roles[Role.DOCTOR] == 4

    patients = db_session.scalars(select(Patient)).all()
    assert 35 <= len(patients) <= 45
    walk_ins = [p for p in patients if p.is_walk_in]
    assert 3 <= len(walk_ins) <= 8
    assert all(p.email is None and p.user_id is None for p in walk_ins)
    assert len({p.name for p in patients}) == len(patients)
    assert all(p.phone and len(p.phone) == 11 and p.phone.startswith("03") for p in patients)
    assert {p.gender for p in patients} == {Gender.FEMALE, Gender.MALE}


def test_seeds_two_weeks_of_history_and_upcoming_bookings(seeded, db_session, clock):
    now = clock.now()
    appointments = db_session.scalars(select(Appointment)).all()
    past = [a for a in appointments if a.slot_start <= now]
    upcoming = [a for a in appointments if a.slot_start > now]

    assert min(a.slot_start for a in past).date() == now.date() - timedelta(days=14)
    statuses = Counter(a.status for a in past)
    assert statuses[AppointmentStatus.COMPLETED] > statuses[AppointmentStatus.NO_SHOW] > 0
    assert statuses[AppointmentStatus.CANCELLED] > 0
    assert all(a.visit_note is not None for a in past if a.status == AppointmentStatus.COMPLETED)
    assert all(a.visit_note is None for a in appointments if a.status != AppointmentStatus.COMPLETED)
    assert sum(a.status == AppointmentStatus.BOOKED for a in upcoming) >= 20
    assert all(a.created_at < NOW_UTC and a.updated_at <= NOW_UTC for a in appointments if a.slot_start > now)


# --- Acceptance: every account signs in and lands on its Role's screen ------------


def test_every_seeded_account_signs_in_with_its_role(seeded, client, token_verifier):
    assert len(seeded.accounts) == 4 + 2 + 35
    for account in seeded.accounts:
        response = client.get("/me", headers=token_verifier.headers(account.uid, email=account.email))
        assert response.status_code == 200, account
        me = response.json()
        assert me["role"] == account.role.value
        if account.role == Role.PATIENT:
            # A complete profile: lands on My appointments, not "Complete your profile".
            assert me["profile_complete"] is True and me["patient_id"] is not None
            assert me["email"] == account.email
        if account.role == Role.DOCTOR:
            assert me["doctor_id"] is not None and me["name"] == account.name


def test_passwords_follow_the_demo_password_rules(seeded, accounts):
    by_role: dict[Role, set[str]] = {}
    for uid, account in accounts.accounts.items():
        by_role.setdefault(account.role, set()).add(accounts.passwords[uid])
    assert by_role == {
        Role.PATIENT: {PASSWORDS["demo_patient_password"]},
        Role.DOCTOR: {PASSWORDS["demo_doctor_password"]},
        Role.RECEPTIONIST: {PASSWORDS["demo_receptionist_password"]},
        Role.ADMIN: {PASSWORDS["demo_admin_password"]},
    }


def test_accounts_use_sample_addresses_only(seeded):
    assert all(account.email.endswith("@example.com") for account in seeded.accounts)


# --- Acceptance: running twice does not duplicate ----------------------------------


def test_running_twice_does_not_duplicate(seeded, seed_settings, accounts, clock, db_session, capsys):
    before = counts(db_session)
    result = run([], settings=seed_settings, accounts=accounts, clock=clock)

    assert counts(db_session) == before
    assert result.people_added == 0 and result.history_skipped
    assert accounts.calls == 2 * len(seeded.accounts)  # passwords brought in line with .env again
    assert "History kept" in capsys.readouterr().out


def test_a_later_run_keeps_existing_history(seeded, seed_settings, accounts, clock, db_session, capsys):
    before = counts(db_session)
    clock.set(NOW_UTC + timedelta(days=3))
    run([], settings=seed_settings, accounts=accounts, clock=clock)
    assert counts(db_session) == before


def test_reset_wipes_and_recreates(seeded, seed_settings, accounts, clock, db_session, capsys):
    before = counts(db_session)
    db_session.add(Patient(name="Real Sign-up", phone="03001112222", age=30, gender=Gender.MALE))
    db_session.commit()

    run(["--reset"], settings=seed_settings, accounts=accounts, clock=clock)

    assert counts(db_session) == before
    assert db_session.scalar(select(Patient).where(Patient.name == "Real Sign-up")) is None
    assert "Wiped" in capsys.readouterr().out


# --- Acceptance: no seeded Appointment breaks a booking rule ---------------------


def test_no_seeded_appointment_breaks_a_booking_rule(seeded, db_session, clock):
    now = clock.now()
    appointments = db_session.scalars(select(Appointment)).all()
    assert appointments

    for a in appointments:
        assert a.slot_start in scheduled_slot_starts(a.doctor.weekly_schedule, a.slot_start.date()), a.id
        if a.status == AppointmentStatus.BOOKED:
            assert now < a.slot_start and a.slot_start.date() <= now.date() + timedelta(days=14)
    assert all(not a.patient.is_walk_in or a.patient.user_id is None for a in appointments)

    per_slot = Counter((a.doctor_id, a.slot_start) for a in appointments)
    assert max(per_slot.values()) == 1
    per_patient_doctor_day = Counter((a.patient_id, a.doctor_id, a.slot_start.date()) for a in appointments)
    assert max(per_patient_doctor_day.values()) == 1
    per_patient_slot = Counter((a.patient_id, a.slot_start) for a in appointments)
    assert max(per_patient_slot.values()) == 1

    # The service's own check passes for every Booked one, as if it were booked again now.
    service = AppointmentService(db_session, clock)
    for a in appointments:
        if a.status == AppointmentStatus.BOOKED:
            service._check_slot(a.doctor, a.patient, a.slot_start, moving=a)


def test_seed_is_recorded_in_the_activity_log(seeded, db_session):
    entry = db_session.scalar(select(ActivityLogEntry).where(ActivityLogEntry.action == "seed_demo_data"))
    assert entry is not None and entry.user_id is None


# --- Passwords: required, distinct, never printed -------------------------------


def test_lists_accounts_without_passwords(app, seed_settings, accounts, clock, capsys):
    result = run([], settings=seed_settings, accounts=accounts, clock=clock)
    out = capsys.readouterr().out
    assert all(account.email in out for account in result.accounts)
    assert not any(password in out for password in PASSWORDS.values())


@pytest.mark.parametrize("missing", list(PASSWORDS))
def test_missing_password_stops_before_any_change(settings, accounts, clock, missing, capsys):
    values = {k: SecretStr(v) for k, v in PASSWORDS.items() if k != missing}
    with pytest.raises(SetupError, match=missing.upper()):
        run([], settings=settings.model_copy(update=values), accounts=accounts, clock=clock)
    assert accounts.calls == 0 and not settings.database_path.exists()


def test_receptionist_and_admin_passwords_must_be_unique(settings):
    shared = {**PASSWORDS, "demo_admin_password": PASSWORDS["demo_receptionist_password"]}
    with pytest.raises(SetupError, match="must all differ"):
        DemoPasswords.from_settings(settings.model_copy(update={k: SecretStr(v) for k, v in shared.items()}))


def test_short_password_is_refused(settings):
    short = {**PASSWORDS, "demo_patient_password": "abc"}
    with pytest.raises(SetupError, match="DEMO_PATIENT_PASSWORD"):
        DemoPasswords.from_settings(settings.model_copy(update={k: SecretStr(v) for k, v in short.items()}))


def test_main_reports_setup_errors_plainly(monkeypatch, settings, capsys):
    monkeypatch.setattr("mediassist.setup.get_settings", lambda: settings)
    assert main([]) == 1
    assert "Setup stopped: Set these in .env first" in capsys.readouterr().err


def test_main_needs_firebase_configured(monkeypatch, seed_settings, capsys):
    monkeypatch.setattr("mediassist.setup.get_settings", lambda: seed_settings)
    assert main([]) == 1
    assert "FIREBASE_SERVICE_ACCOUNT_PATH" in capsys.readouterr().err
