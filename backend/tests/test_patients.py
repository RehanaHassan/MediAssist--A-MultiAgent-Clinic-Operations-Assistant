"""MA-11: Patient search, Walk-in registration, contact edits, and the Receptionist
blocked from Visit Notes. The clock is Thursday 17 Dec 2026, 08:00 in Karachi; the
factory Doctor works Mondays 09:00-13:00 (Monday = 21 Dec)."""

from datetime import datetime, time, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    Gender,
    Patient,
    Role,
    VisitNote,
)
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)
MON_9 = datetime(2026, 12, 21, 9, 0)
WALK_IN = {"name": "Rashida Bibi", "phone": "0333 7654321", "age": 61, "gender": "Female"}


@pytest.fixture(autouse=True)
def clock(app) -> FixedClock:
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    return app.state.clock


@pytest.fixture
def people(db_session):
    doctor = make_doctor(db_session)
    patient = make_patient(db_session, name="Ali Raza")
    other = make_patient(db_session, name="Ayesha Malik")
    other.phone, other.cnic = "03451112233", "42101-1234567-1"
    walk_in = make_patient(db_session, name="Ghulam Nabi", with_user=False)
    walk_in.phone = "03219998877"
    receptionist = make_user(db_session, Role.RECEPTIONIST)
    admin = make_user(db_session, Role.ADMIN)
    db_session.commit()
    return {
        "doctor": doctor,
        "patient": patient,
        "other": other,
        "walk_in": walk_in,
        "receptionist": receptionist,
        "admin": admin,
    }


def as_(token_verifier, who):
    user = getattr(who, "user", who)
    return token_verifier.headers(user.firebase_uid)


# --- Search ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("ali", ["Ali Raza"]),
        ("AYESHA", ["Ayesha Malik"]),
        ("raza ", ["Ali Raza"]),
        ("0345", ["Ayesha Malik"]),
        ("0345-111", ["Ayesha Malik"]),
        ("+92 345 1112233", ["Ayesha Malik"]),
        ("1234567", ["Ali Raza", "Ayesha Malik"]),  # Ali's phone 03001234567, Ayesha's CNIC
        ("42101-1234567-1", ["Ayesha Malik"]),
        ("4210112345671", ["Ayesha Malik"]),
        ("nabi", ["Ghulam Nabi"]),
        ("zzz", []),
        ("50%", []),  # LIKE wildcards are matched literally
    ],
)
def test_search_by_name_phone_or_cnic(client, token_verifier, people, query, expected):
    response = client.get("/patients", params={"search": query}, headers=as_(token_verifier, people["receptionist"]))
    assert response.status_code == 200
    assert [p["name"] for p in response.json()] == expected


def test_search_needs_two_characters(client, token_verifier, people):
    response = client.get("/patients", params={"search": "a"}, headers=as_(token_verifier, people["receptionist"]))
    assert response.status_code == 422


def test_search_results_carry_no_clinical_fields(client, token_verifier, people):
    patient = client.get(
        "/patients", params={"search": "ali"}, headers=as_(token_verifier, people["receptionist"])
    ).json()[0]
    assert set(patient) == {
        "id", "name", "phone", "age", "gender", "cnic", "email", "is_walk_in", "has_sign_in", "profile_complete",
    }


@pytest.mark.parametrize(("who", "status"), [("receptionist", 200), ("doctor", 200), ("patient", 403), ("admin", 403)])
def test_who_may_search(client, token_verifier, people, who, status):
    response = client.get("/patients", params={"search": "ali"}, headers=as_(token_verifier, people[who]))
    assert response.status_code == status


# --- Read one --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "target", "status"),
    [
        ("receptionist", "other", 200),
        ("doctor", "other", 200),
        ("patient", "patient", 200),
        ("patient", "other", 404),  # another Patient's record does not "exist" for them
        ("admin", "patient", 403),
    ],
)
def test_who_may_read_a_patient(client, token_verifier, people, who, target, status):
    response = client.get(f"/patients/{people[target].id}", headers=as_(token_verifier, people[who]))
    assert response.status_code == status


def test_unknown_patient_is_404(client, token_verifier, people):
    response = client.get("/patients/9999", headers=as_(token_verifier, people["receptionist"]))
    assert response.status_code == 404 and response.json()["detail"] == "patient_not_found"


# --- Walk-in registration ----------------------------------------------------------


def test_receptionist_registers_a_walk_in_without_email(client, token_verifier, people, db_session):
    response = client.post("/patients/walk-in", json=WALK_IN, headers=as_(token_verifier, people["receptionist"]))
    assert response.status_code == 201
    body = response.json()
    assert body["phone"] == "03337654321"  # normalized
    assert body["is_walk_in"] and not body["has_sign_in"] and body["email"] is None
    assert body["profile_complete"]

    patient = db_session.get(Patient, body["id"])
    assert patient.user_id is None and patient.gender == Gender.FEMALE
    entry = db_session.scalar(select(ActivityLogEntry).where(ActivityLogEntry.action == "register_walk_in"))
    assert entry.role == Role.RECEPTIONIST and entry.args_summary == f"patient_id={patient.id}"


def test_walk_in_registered_and_booked_in_one_flow(client, token_verifier, people, db_session):
    """Acceptance: a Walk-in Patient is registered and booked without an email."""
    headers = as_(token_verifier, people["receptionist"])
    patient = client.post("/patients/walk-in", json=WALK_IN, headers=headers).json()
    booked = client.post(
        "/appointments",
        json={"doctor_id": people["doctor"].id, "slot_start": MON_9.isoformat(), "patient_id": patient["id"]},
        headers=headers,
    )
    assert booked.status_code == 201
    assert booked.json()["patient_name"] == "Rashida Bibi" and booked.json()["status"] == "Booked"


def test_walk_in_with_cnic(client, token_verifier, people):
    body = {**WALK_IN, "cnic": "35202 1234567 3"}
    response = client.post("/patients/walk-in", json=body, headers=as_(token_verifier, people["receptionist"]))
    assert response.json()["cnic"] == "35202-1234567-3"


@pytest.mark.parametrize(
    ("field", "value"),
    [("name", "A"), ("phone", "12345"), ("age", 150), ("gender", "Unknown"), ("cnic", "123")],
)
def test_walk_in_fields_are_validated(client, token_verifier, people, field, value):
    response = client.post(
        "/patients/walk-in", json={**WALK_IN, field: value}, headers=as_(token_verifier, people["receptionist"])
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == field


def test_walk_in_takes_no_email(client, token_verifier, people, db_session):
    body = {**WALK_IN, "email": "someone@example.com"}
    response = client.post("/patients/walk-in", json=body, headers=as_(token_verifier, people["receptionist"]))
    assert response.status_code == 201 and response.json()["email"] is None


def test_same_walk_in_twice_is_refused(client, token_verifier, people):
    headers = as_(token_verifier, people["receptionist"])
    client.post("/patients/walk-in", json=WALK_IN, headers=headers)
    again = client.post("/patients/walk-in", json={**WALK_IN, "name": "rashida  bibi"}, headers=headers)
    assert again.status_code == 409 and again.json()["detail"] == "patient_exists"


@pytest.mark.parametrize("who", ["doctor", "patient", "admin"])
def test_only_a_receptionist_registers_walk_ins(client, token_verifier, people, who, db_session):
    before = db_session.scalar(select(Patient.id).order_by(Patient.id.desc()))
    response = client.post("/patients/walk-in", json=WALK_IN, headers=as_(token_verifier, people[who]))
    assert response.status_code == 403
    assert db_session.scalar(select(Patient.id).order_by(Patient.id.desc())) == before


# --- Contact edits ---------------------------------------------------------------


def test_receptionist_edits_any_patients_contact_details(client, token_verifier, people, db_session):
    target = people["patient"]
    response = client.put(
        f"/patients/{target.id}",
        json={"name": "Ali Raza Khan", "phone": "+92 300 7654321", "age": 35, "gender": "Male"},
        headers=as_(token_verifier, people["receptionist"]),
    )
    assert response.status_code == 200
    db_session.expire_all()
    patient = db_session.get(Patient, target.id)
    assert (patient.name, patient.phone, patient.age) == ("Ali Raza Khan", "03007654321", 35)
    assert patient.user_id is not None and patient.email == target.email  # sign-in untouched

    entry = db_session.scalar(select(ActivityLogEntry).where(ActivityLogEntry.action == "update_patient"))
    assert entry.args_summary == f"patient_id={target.id}|fields=name,phone,age"
    assert "7654321" not in entry.args_summary


@pytest.mark.parametrize("who", ["doctor", "patient", "admin"])
def test_only_a_receptionist_edits_contact_details(client, token_verifier, people, who, db_session):
    target = people["patient"]
    response = client.put(
        f"/patients/{target.id}",
        json={"name": "Changed Name", "phone": "03007654321", "age": 35, "gender": "Male"},
        headers=as_(token_verifier, people[who]),
    )
    assert response.status_code == 403
    db_session.expire_all()
    assert db_session.get(Patient, target.id).name == "Ali Raza"


def test_edit_validates_fields(client, token_verifier, people):
    response = client.put(
        f"/patients/{people['patient'].id}",
        json={"name": "Ali Raza", "phone": "0300", "age": 34, "gender": "Male"},
        headers=as_(token_verifier, people["receptionist"]),
    )
    assert response.status_code == 422 and response.json()["detail"][0]["loc"][-1] == "phone"


# --- Cancelled by the Clinic ---------------------------------------------------------


def test_lists_appointments_cancelled_by_the_clinic(client, token_verifier, people, db_session):
    doctor, patient, other = people["doctor"], people["patient"], people["other"]
    by_clinic = make_appointment(db_session, patient, doctor, MON_9)
    by_clinic.status, by_clinic.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.CLINIC
    by_patient = make_appointment(db_session, other, doctor, MON_9 + timedelta(minutes=15))
    by_patient.status, by_patient.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.PATIENT
    make_appointment(db_session, other, doctor, MON_9 + timedelta(days=7))
    db_session.commit()

    response = client.get(
        "/appointments", params={"cancelled_by": "Clinic"}, headers=as_(token_verifier, people["receptionist"])
    )
    assert [a["id"] for a in response.json()] == [by_clinic.id]
    assert response.json()[0]["patient_phone"] == patient.phone


# --- Story 44: the Receptionist never reaches Visit Notes ---------------------------------


def _visit_note_routes(app) -> list[APIRoute]:
    return [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and ("visit-note" in route.path or route.path.endswith("/history"))
    ]


def test_every_visit_note_endpoint_refuses_a_receptionist(app, client, token_verifier, people):
    """Holds for every Visit Note route the app has. MA-14 adds them; this test then covers them."""
    headers = as_(token_verifier, people["receptionist"])
    for route in _visit_note_routes(app):
        path = route.path.replace("{appointment_id}", "1").replace("{patient_id}", str(people["patient"].id))
        for method in route.methods - {"HEAD", "OPTIONS"}:
            response = client.request(method, path, headers=headers, json={})
            assert response.status_code == 403, (method, path)


def test_no_receptionist_response_carries_visit_note_text(client, token_verifier, people, db_session):
    doctor, patient = people["doctor"], people["patient"]
    appointment = make_appointment(db_session, patient, doctor, datetime.combine(MON_9.date() - timedelta(days=7), time(9)))
    appointment.status = AppointmentStatus.COMPLETED
    db_session.add(
        VisitNote(
            appointment=appointment,
            subjective="SECRET-S",
            objective="SECRET-O",
            assessment="SECRET-A",
            plan="SECRET-P",
            approved_by=doctor,
        )
    )
    db_session.commit()

    headers = as_(token_verifier, people["receptionist"])
    bodies = [
        client.get("/appointments", headers=headers).text,
        client.get(f"/appointments/{appointment.id}", headers=headers).text,
        client.get(f"/patients/{patient.id}", headers=headers).text,
        client.get("/patients", params={"search": "ali"}, headers=headers).text,
    ]
    assert not any("SECRET" in body for body in bodies)
    assert db_session.scalar(select(Appointment).where(Appointment.id == appointment.id)).visit_note is not None
