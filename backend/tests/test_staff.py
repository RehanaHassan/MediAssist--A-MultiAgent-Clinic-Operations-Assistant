"""MA-12: the Admin sets up Doctors, Weekly Schedules and Staff accounts.

The clock is Thursday 17 Dec 2026, 08:00 in Karachi. The factory Doctor works
Mondays 09:00-13:00 (Monday = 21 Dec)."""

from datetime import datetime, time, timedelta, timezone

import pytest
from sqlalchemy import create_engine, inspect, select, text

from mediassist.accounts import FirebaseAccounts
from mediassist.activity_log import ActivityLog
from mediassist.db import init_db
from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    Doctor,
    EmailOutboxEntry,
    NotificationEmailType,
    Role,
    User,
)
from mediassist.staff import InvalidSchedule, ScheduleBlock, validate_schedule
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock
from tests.routes import api_routes, is_visit_note_route

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
MON_9 = datetime(2026, 12, 21, 9, 0)
PASSWORD = "first-pass-123"


@pytest.fixture(autouse=True)
def clock(app) -> FixedClock:
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    return app.state.clock


@pytest.fixture
def people(db_session):
    admin = make_user(db_session, Role.ADMIN)
    receptionist = make_user(db_session, Role.RECEPTIONIST)
    doctor = make_doctor(db_session)
    patient = make_patient(db_session)
    db_session.commit()
    return {"admin": admin, "receptionist": receptionist, "doctor": doctor, "patient": patient}


def as_(token_verifier, who):
    return token_verifier.headers(getattr(who, "user", who).firebase_uid)


def entries(session, action):
    session.expire_all()
    return session.scalars(select(ActivityLogEntry).where(ActivityLogEntry.action == action)).all()


# --- Weekly Schedule validation ------------------------------------------------------


def block(weekday, start, end):
    return ScheduleBlock(weekday, time(*start), time(*end))


def test_valid_schedule_is_sorted():
    blocks = [block(2, (16, 0), (19, 0)), block(0, (9, 0), (13, 0)), block(0, (14, 0), (16, 30))]
    assert validate_schedule(blocks) == [blocks[1], blocks[2], blocks[0]]


def test_back_to_back_blocks_are_fine():
    validate_schedule([block(0, (9, 0), (12, 0)), block(0, (12, 0), (13, 0))])


@pytest.mark.parametrize(
    ("blocks", "message"),
    [
        ([block(0, (13, 0), (9, 0))], "Monday: each block must start before it ends."),
        ([block(1, (9, 0), (9, 0))], "Tuesday: each block must start before it ends."),
        ([block(2, (9, 10), (12, 0))], "Wednesday: 09:10 is not on the 15-minute grid"),
        ([block(3, (9, 0), (12, 50))], "Thursday: 12:50 is not on the 15-minute grid"),
        ([block(4, (9, 0), (12, 0)), block(4, (11, 30), (14, 0))], "Friday: 09:00–12:00 and 11:30–14:00 overlap."),
        ([block(7, (9, 0), (12, 0))], "weekday from Monday to Sunday"),
    ],
)
def test_invalid_schedules_are_refused(blocks, message):
    with pytest.raises(InvalidSchedule, match=message):
        validate_schedule(blocks)


def test_schedule_endpoint_refuses_overlaps(client, token_verifier, people):
    response = client.put(
        f"/doctors/{people['doctor'].id}/schedule",
        json=[{"weekday": 0, "start": "09:00", "end": "12:00"}, {"weekday": 0, "start": "11:00", "end": "13:00"}],
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid_schedule", "message": "Monday: 09:00–12:00 and 11:00–13:00 overlap."}


# --- Acceptance: a new Doctor with a Weekly Schedule is bookable at once -------------


def test_new_doctor_with_schedule_has_bookable_slots(client, token_verifier, people, accounts):
    created = client.post(
        "/doctors",
        json={
            "name": "Dr. Amina Saeed",
            "specialty": "Dermatologist",
            "email": "Amina.Saeed@Example.com",
            "initial_password": PASSWORD,
            "schedule": [{"weekday": 0, "start": "16:00", "end": "17:00"}],
        },
        headers=as_(token_verifier, people["admin"]),
    )
    assert created.status_code == 201
    doctor = created.json()
    assert doctor["active"] and doctor["email"] == "amina.saeed@example.com"
    assert accounts.passwords[next(uid for uid, e in accounts.emails.items() if e == doctor["email"])] == PASSWORD

    patient = as_(token_verifier, people["patient"])
    assert "Dr. Amina Saeed" in [d["name"] for d in client.get("/doctors", headers=patient).json()]
    slots = client.get(f"/slots?doctor_id={doctor['id']}&from=2026-12-21&to=2026-12-21", headers=patient).json()
    assert [s["start"] for s in slots["slots"]] == [
        "2026-12-21T16:00:00", "2026-12-21T16:15:00", "2026-12-21T16:30:00", "2026-12-21T16:45:00",
    ]
    booked = client.post("/appointments", json={"doctor_id": doctor["id"], "slot_start": "2026-12-21T16:15:00"}, headers=patient)
    assert booked.status_code == 201


def test_new_doctor_signs_in_as_a_doctor(client, token_verifier, people, accounts):
    doctor = client.post(
        "/doctors",
        json={"name": "Dr. Amina Saeed", "specialty": "Dermatologist", "email": "amina@example.com", "initial_password": PASSWORD},
        headers=as_(token_verifier, people["admin"]),
    ).json()
    uid = next(uid for uid, e in accounts.emails.items() if e == "amina@example.com")
    me = client.get("/me", headers=token_verifier.headers(uid)).json()
    assert me["role"] == "Doctor" and me["doctor_id"] == doctor["id"] and me["name"] == "Dr. Amina Saeed"


def test_schedule_change_shows_in_slots_at_once(client, token_verifier, people):
    doctor = people["doctor"]
    response = client.put(
        f"/doctors/{doctor.id}/schedule",
        json=[{"weekday": 0, "start": "10:00", "end": "10:30"}, {"weekday": 5, "start": "09:00", "end": "09:15"}],
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 200
    assert response.json() == [
        {"weekday": 0, "start": "10:00:00", "end": "10:30:00"},
        {"weekday": 5, "start": "09:00:00", "end": "09:15:00"},
    ]
    slots = client.get(
        f"/slots?doctor_id={doctor.id}&from=2026-12-19&to=2026-12-21", headers=as_(token_verifier, people["patient"])
    ).json()["slots"]
    assert [s["start"] for s in slots] == ["2026-12-19T09:00:00", "2026-12-21T10:00:00", "2026-12-21T10:15:00"]
    assert client.get(f"/doctors/{doctor.id}/schedule", headers=as_(token_verifier, people["admin"])).json() == response.json()


def test_set_schedule_is_logged(client, token_verifier, people, db_session):
    client.put(
        f"/doctors/{people['doctor'].id}/schedule",
        json=[{"weekday": 0, "start": "10:00", "end": "11:00"}, {"weekday": 2, "start": "10:00", "end": "11:00"}],
        headers=as_(token_verifier, people["admin"]),
    )
    [entry] = entries(db_session, "set_schedule")
    assert entry.role == Role.ADMIN
    assert entry.args_summary == f"doctor_id={people['doctor'].id}, blocks=2, weekdays=2"


def test_edit_doctor(client, token_verifier, people, db_session):
    doctor = people["doctor"]
    response = client.put(
        f"/doctors/{doctor.id}",
        json={"name": "Dr. Sara Khan Malik", "specialty": "General Physician"},
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 200 and response.json()["name"] == "Dr. Sara Khan Malik"
    [entry] = entries(db_session, "update_doctor")
    assert entry.args_summary == f"doctor_id={doctor.id}|fields=name"


def test_unknown_doctor_is_404(client, token_verifier, people):
    response = client.get("/doctors/999/schedule", headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 404 and response.json()["detail"] == "doctor_not_found"


# --- Staff accounts --------------------------------------------------------------------


def test_admin_creates_a_receptionist(client, token_verifier, people, accounts, db_session):
    response = client.post(
        "/staff",
        json={"role": "Receptionist", "name": "Nadia  Hussain", "email": "nadia@example.com", "initial_password": PASSWORD},
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 201
    staff = response.json()
    assert staff == {
        "id": staff["id"], "role": "Receptionist", "name": "Nadia Hussain", "email": "nadia@example.com",
        "active": True, "doctor_id": None, "specialty": None,
    }
    uid = db_session.get(User, staff["id"]).firebase_uid
    assert accounts.passwords[uid] == PASSWORD
    assert client.get("/me", headers=token_verifier.headers(uid)).json()["role"] == "Receptionist"

    [entry] = entries(db_session, "create_staff")
    assert entry.args_summary == f"user_id={staff['id']}, role=Receptionist, doctor_id=None"
    assert PASSWORD not in entry.args_summary + entry.result


def test_staff_list(client, token_verifier, people):
    staff = client.get("/staff", headers=as_(token_verifier, people["admin"])).json()
    assert [s["role"] for s in staff] == ["Admin", "Receptionist", "Doctor"]
    assert staff[2]["name"] == "Dr. Sara Khan" and staff[2]["doctor_id"] == people["doctor"].id


def test_doctor_via_staff_needs_a_specialty(client, token_verifier, people):
    response = client.post(
        "/staff",
        json={"role": "Doctor", "name": "Dr. New", "email": "new@example.com", "initial_password": PASSWORD},
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 422


@pytest.mark.parametrize("role", ["Admin", "Patient"])
def test_only_receptionists_and_doctors_are_created(client, token_verifier, people, role, accounts):
    response = client.post(
        "/staff",
        json={"role": role, "name": "Someone", "email": "someone@example.com", "initial_password": PASSWORD},
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 409 and response.json()["detail"] == "not_staff"
    assert not accounts.passwords


@pytest.mark.parametrize(
    ("field", "value"), [("email", "not-an-email"), ("initial_password", "short"), ("name", "A")]
)
def test_new_staff_fields_are_validated(client, token_verifier, people, field, value):
    body = {"role": "Receptionist", "name": "Nadia Hussain", "email": "nadia@example.com", "initial_password": PASSWORD}
    response = client.post("/staff", json={**body, field: value}, headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 422 and response.json()["detail"][0]["loc"][-1] == field


def test_email_already_used(client, token_verifier, people, accounts):
    headers = as_(token_verifier, people["admin"])
    body = {"role": "Receptionist", "name": "Nadia Hussain", "email": "nadia@example.com", "initial_password": PASSWORD}
    assert client.post("/staff", json=body, headers=headers).status_code == 201
    again = client.post("/staff", json={**body, "email": "NADIA@example.com"}, headers=headers)
    assert again.status_code == 409 and again.json()["detail"] == "email_taken"

    accounts.emails["someone-else"] = "patient@example.com"  # a Firebase account we have no Staff record for
    taken = client.post("/staff", json={**body, "email": "patient@example.com"}, headers=headers)
    assert taken.status_code == 409 and taken.json()["detail"] == "email_taken"


def test_firebase_not_configured_is_503(app, client, token_verifier, people, db_session):
    app.state.accounts = FirebaseAccounts(None)
    response = client.post(
        "/staff",
        json={"role": "Receptionist", "name": "Nadia Hussain", "email": "nadia@example.com", "initial_password": PASSWORD},
        headers=as_(token_verifier, people["admin"]),
    )
    assert response.status_code == 503 and response.json()["detail"] == "accounts_unavailable"
    assert db_session.scalar(select(User).where(User.email == "nadia@example.com")) is None


def test_sign_in_is_removed_when_saving_fails(client, token_verifier, people, accounts, monkeypatch, db_session):
    def broken(*_args, **_kwargs):
        raise RuntimeError("database is gone")

    monkeypatch.setattr(ActivityLog, "record", broken)
    with pytest.raises(RuntimeError):
        client.post(
            "/staff",
            json={"role": "Receptionist", "name": "Nadia Hussain", "email": "nadia@example.com", "initial_password": PASSWORD},
            headers=as_(token_verifier, people["admin"]),
        )
    [uid] = [uid for uid, e in accounts.emails.items() if e == "nadia@example.com"]
    assert uid in accounts.deleted
    assert db_session.scalar(select(User).where(User.email == "nadia@example.com")) is None


# --- Deactivation ------------------------------------------------------------------------


def test_deactivated_receptionist_cannot_use_the_api(client, token_verifier, people, accounts, db_session):
    """Acceptance: a deactivated Staff member gets 403 everywhere."""
    receptionist = people["receptionist"]
    headers = as_(token_verifier, receptionist)
    assert client.get("/appointments", headers=headers).status_code == 200

    response = client.post(f"/staff/{receptionist.id}/deactivate", headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 200 and response.json()["staff"]["active"] is False

    for path in ("/me", "/appointments", "/doctors", f"/patients/{people['patient'].id}"):
        result = client.get(path, headers=headers)
        assert result.status_code == 403 and result.json()["detail"] == "inactive", path
    assert receptionist.firebase_uid in accounts.disabled
    [entry] = entries(db_session, "deactivate_staff")
    assert entry.args_summary == f"user_id={receptionist.id}, role=Receptionist, doctor_id=None, appointments_cancelled=0"


def test_deactivating_twice_changes_nothing(client, token_verifier, people, db_session):
    headers = as_(token_verifier, people["admin"])
    client.post(f"/staff/{people['receptionist'].id}/deactivate", headers=headers)
    again = client.post(f"/staff/{people['receptionist'].id}/deactivate", headers=headers)
    assert again.status_code == 200 and again.json()["cancelled"]["count"] == 0
    assert len(entries(db_session, "deactivate_staff")) == 1


def test_admin_account_is_not_deactivated_here(client, token_verifier, people):
    response = client.post(f"/staff/{people['admin'].id}/deactivate", headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 409


def test_patients_are_not_staff(client, token_verifier, people):
    response = client.post(f"/staff/{people['patient'].user.id}/deactivate", headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 404


@pytest.fixture
def doctor_with_bookings(db_session, people):
    """Sara has two upcoming Booked Appointments, one past one and one already cancelled;
    another Doctor has an upcoming one."""
    sara, patient = people["doctor"], people["patient"]
    other_patient = make_patient(db_session, name="Ayesha Malik")
    other_patient.email = "ayesha@example.com"
    bilal = make_doctor(db_session, name="Dr. Bilal Ahmed", specialty="Paediatrician")
    upcoming = [
        make_appointment(db_session, patient, sara, MON_9),
        make_appointment(db_session, other_patient, sara, MON_9 + timedelta(days=7)),
    ]
    past = make_appointment(db_session, patient, sara, datetime(2026, 12, 14, 9, 0))
    cancelled = make_appointment(db_session, other_patient, sara, MON_9 + timedelta(minutes=30))
    cancelled.status, cancelled.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.PATIENT
    elsewhere = make_appointment(db_session, patient, bilal, MON_9)
    db_session.commit()
    return {"sara": sara, "upcoming": upcoming, "past": past, "elsewhere": elsewhere}


def test_deactivation_impact_lists_upcoming_bookings_without_patients(client, token_verifier, people, doctor_with_bookings):
    sara = doctor_with_bookings["sara"]
    response = client.get(f"/doctors/{sara.id}/deactivation-impact", headers=as_(token_verifier, people["admin"]))
    assert response.json() == {
        "count": 2,
        "appointments": [
            {"doctor_name": "Dr. Sara Khan", "slot_start": "2026-12-21T09:00:00"},
            {"doctor_name": "Dr. Sara Khan", "slot_start": "2026-12-28T09:00:00"},
        ],
    }
    staff_view = client.get(f"/staff/{sara.user_id}/deactivation-impact", headers=as_(token_verifier, people["admin"]))
    assert staff_view.json() == response.json()


def test_deactivating_a_doctor_cancels_their_upcoming_bookings(
    client, token_verifier, people, doctor_with_bookings, db_session, accounts
):
    sara = doctor_with_bookings["sara"]
    response = client.post(f"/doctors/{sara.id}/deactivate", headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 200
    assert response.json()["cancelled"]["count"] == 2
    assert "Ali" not in response.text and "Ayesha" not in response.text

    db_session.expire_all()
    for appointment in doctor_with_bookings["upcoming"]:
        appointment = db_session.get(Appointment, appointment.id)
        assert (appointment.status, appointment.cancelled_by) == (AppointmentStatus.CANCELLED, CancelledBy.CLINIC)
    assert db_session.get(Appointment, doctor_with_bookings["past"].id).status == AppointmentStatus.BOOKED
    assert db_session.get(Appointment, doctor_with_bookings["elsewhere"].id).status == AppointmentStatus.BOOKED
    assert db_session.get(Doctor, sara.id).active is False
    assert sara.user.firebase_uid in accounts.disabled

    # The Patient with an email is told (the other gave none); each cancellation is logged as the Admin's.
    emails = db_session.scalars(select(EmailOutboxEntry)).all()
    with_email = [a for a in doctor_with_bookings["upcoming"] if a.patient.email]
    assert len(with_email) == 1
    assert {(e.appointment_id, e.type) for e in emails} == {(with_email[0].id, NotificationEmailType.CANCELLED)}
    cancels = entries(db_session, "cancel")
    assert len(cancels) == 2 and {e.role for e in cancels} == {Role.ADMIN}
    assert all("cancelled_by=Clinic" in e.args_summary for e in cancels)

    # They show on the Receptionist's list; the Doctor is gone for Patients.
    receptionist = as_(token_verifier, people["receptionist"])
    listed = client.get("/appointments?cancelled_by=Clinic", headers=receptionist).json()
    assert {a["id"] for a in listed} == {a.id for a in doctor_with_bookings["upcoming"]}
    patient = as_(token_verifier, people["patient"])
    assert "Dr. Sara Khan" not in [d["name"] for d in client.get("/doctors", headers=patient).json()]
    assert client.get(f"/slots?doctor_id={sara.id}", headers=patient).json()["slots"] == []
    assert client.get("/me", headers=as_(token_verifier, sara)).status_code == 403


def test_admin_still_sees_deactivated_doctors(client, token_verifier, people):
    client.post(f"/doctors/{people['doctor'].id}/deactivate", headers=as_(token_verifier, people["admin"]))
    doctors = client.get("/doctors", headers=as_(token_verifier, people["admin"])).json()
    assert [(d["name"], d["active"]) for d in doctors] == [("Dr. Sara Khan", False)]


# --- Access: set-up is the Admin's, and the Admin sees no clinical data ----------------


SETUP_CALLS = [
    ("GET", "/staff"),
    ("POST", "/staff"),
    ("GET", "/staff/{user}/deactivation-impact"),
    ("POST", "/staff/{user}/deactivate"),
    ("POST", "/doctors"),
    ("PUT", "/doctors/{doctor}"),
    ("GET", "/doctors/{doctor}/schedule"),
    ("PUT", "/doctors/{doctor}/schedule"),
    ("GET", "/doctors/{doctor}/deactivation-impact"),
    ("POST", "/doctors/{doctor}/deactivate"),
]


@pytest.mark.parametrize("who", ["receptionist", "doctor", "patient"])
@pytest.mark.parametrize(("method", "path"), SETUP_CALLS)
def test_only_the_admin_sets_up_the_clinic(client, token_verifier, people, db_session, who, method, path):
    url = path.format(user=people["receptionist"].id, doctor=people["doctor"].id)
    response = client.request(method, url, headers=as_(token_verifier, people[who]), json={})
    assert response.status_code == 403
    db_session.expire_all()
    assert db_session.get(User, people["receptionist"].id).active
    assert db_session.get(Doctor, people["doctor"].id).active


def _clinical_routes(app):
    return [
        (method, path)
        for method, path in api_routes(app)
        if path.startswith(("/patients", "/appointments")) or is_visit_note_route(path)
    ]


def test_admin_gets_403_on_patients_appointments_and_visit_notes(app, client, token_verifier, people, db_session):
    """Acceptance (story 61): every Patients, Appointments and Visit Notes endpoint refuses the Admin."""
    appointment = make_appointment(db_session, people["patient"], people["doctor"], MON_9)
    db_session.commit()
    routes = _clinical_routes(app)
    assert len(routes) >= 10  # the Patients and Appointments endpoints exist
    headers = as_(token_verifier, people["admin"])
    for method, path in routes:
        url = (
            path.replace("{appointment_id}", str(appointment.id)).replace("{patient_id}", str(people["patient"].id))
        )
        response = client.request(method, url, headers=headers, params={"search": "ali"}, json={})
        assert response.status_code == 403, (method, path, response.text)
    db_session.expire_all()
    assert db_session.get(Appointment, appointment.id).status == AppointmentStatus.BOOKED


# --- Existing databases ----------------------------------------------------------------


def test_init_db_adds_the_new_staff_columns_to_an_old_database(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE users (id INTEGER PRIMARY KEY, firebase_uid VARCHAR(128), role VARCHAR(20), active BOOLEAN)")
        )
        connection.execute(text("INSERT INTO users VALUES (1, 'uid-1', 'Admin', 1)"))
    init_db(engine)
    columns = {c["name"] for c in inspect(engine).get_columns("users")}
    assert {"name", "email"} <= columns
    with engine.connect() as connection:
        assert connection.execute(text("SELECT firebase_uid, name, email FROM users")).one() == ("uid-1", None, None)
    init_db(engine)  # and running it again is harmless
