"""MA-05: the Patient's own profile (GET/PUT /profile) and phone/name/age validation."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from mediassist.models import ActivityLogEntry, Patient, Role
from mediassist.validation import normalize_phone
from tests.factories import make_doctor, make_patient, make_user
from tests.fakes import FixedClock

VALID = {"name": "Ayesha Malik", "phone": "0300 1234567", "age": 29, "gender": "Female"}


@pytest.fixture
def new_patient(client, token_verifier):
    """A just-signed-up Patient with an empty profile; returns their auth headers."""
    headers = token_verifier.headers("new-uid", email="ayesha@example.com", name="Ayesha")
    assert client.post("/auth/register", headers=headers).status_code == 201
    return headers


# --- Phone validation -------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["03001234567", "0300-1234567", "0300 1234567", "+92 300 1234567", "+923001234567", "923001234567", "0092 300 1234567", "(0300) 123-4567"],
)
def test_pakistani_mobile_numbers_are_normalized(raw):
    assert normalize_phone(raw) == "03001234567"


@pytest.mark.parametrize(
    "raw",
    ["", "12345", "0300123456", "030012345678", "04235761234", "+44 7700 900123", "0300-ABC-4567", "+92 42 35761234"],
)
def test_other_numbers_are_rejected(raw):
    with pytest.raises(ValueError):
        normalize_phone(raw)


# --- GET /profile -----------------------------------------------------------


def test_new_patient_has_an_incomplete_profile(client, new_patient):
    response = client.get("/profile", headers=new_patient)

    assert response.status_code == 200
    assert response.json() == {
        "name": "Ayesha",
        "phone": None,
        "age": None,
        "gender": None,
        "email": "ayesha@example.com",
        "profile_complete": False,
    }
    assert client.get("/me", headers=new_patient).json()["profile_complete"] is False


# --- PUT /profile -----------------------------------------------------------


def test_completing_the_profile(client, db_session, new_patient):
    response = client.put("/profile", json=VALID, headers=new_patient)

    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["phone"], body["age"], body["gender"]) == ("Ayesha Malik", "03001234567", 29, "Female")
    assert body["profile_complete"] is True
    assert client.get("/me", headers=new_patient).json()["profile_complete"] is True
    entry = db_session.scalars(select(ActivityLogEntry).where(ActivityLogEntry.action == "update_profile")).one()
    assert entry.role == Role.PATIENT
    assert entry.args_summary == "fields=name,phone,age,gender"  # field names, never values


def test_editing_later_changes_only_the_callers_record(client, db_session, new_patient):
    other = make_patient(db_session, name="Ali Raza")
    db_session.commit()
    client.put("/profile", json=VALID, headers=new_patient)

    response = client.put("/profile", json={**VALID, "phone": "+92 321 7654321", "age": 30}, headers=new_patient)

    assert response.json()["phone"] == "03217654321"
    db_session.expire_all()
    assert db_session.get(Patient, other.id).phone == "03001234567"  # untouched
    entries = db_session.scalars(select(ActivityLogEntry).where(ActivityLogEntry.action == "update_profile")).all()
    assert entries[-1].args_summary == "fields=phone,age"


def test_name_is_trimmed(client, new_patient):
    response = client.put("/profile", json={**VALID, "name": "  Ayesha   Malik "}, headers=new_patient)

    assert response.json()["name"] == "Ayesha Malik"


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("phone", "12345", "Pakistani mobile number"),
        ("age", -1, "age from 0 to 120"),
        ("age", 121, "age from 0 to 120"),
        ("name", " A ", "name of 2 to 120 characters"),
        ("gender", "Unknown", None),
        ("age", "thirty", None),
    ],
)
def test_validation_errors(client, db_session, new_patient, field, value, message):
    response = client.put("/profile", json={**VALID, field: value}, headers=new_patient)

    assert response.status_code == 422
    errors = response.json()["detail"]
    assert errors[0]["loc"][-1] == field
    if message:
        assert message in errors[0]["msg"]
    assert client.get("/profile", headers=new_patient).json()["profile_complete"] is False


def test_missing_fields_are_rejected(client, new_patient):
    response = client.put("/profile", json={"name": "Ayesha Malik"}, headers=new_patient)

    assert response.status_code == 422
    assert {e["loc"][-1] for e in response.json()["detail"]} == {"phone", "age", "gender"}


def test_email_and_other_fields_cannot_be_changed_here(client, new_patient):
    response = client.put(
        "/profile", json={**VALID, "email": "hacker@example.com", "is_walk_in": True, "role": "Admin"}, headers=new_patient
    )

    assert response.json()["email"] == "ayesha@example.com"
    assert client.get("/me", headers=new_patient).json()["role"] == "Patient"


# --- Access -----------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.RECEPTIONIST, Role.DOCTOR, Role.ADMIN])
def test_staff_get_403(client, db_session, token_verifier, role):
    user = make_doctor(db_session).user if role == Role.DOCTOR else make_user(db_session, role)
    db_session.commit()
    headers = token_verifier.headers(user.firebase_uid)

    assert client.get("/profile", headers=headers).status_code == 403
    response = client.put("/profile", json=VALID, headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"] == "forbidden_role"


def test_signed_out_gets_401(client):
    assert client.get("/profile").status_code == 401
    assert client.put("/profile", json=VALID).status_code == 401


# --- Booking needs a complete profile ---------------------------------------


def test_patient_with_incomplete_profile_cannot_book(app, client, db_session, new_patient):
    app.state.clock = FixedClock("Asia/Karachi", datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc))
    doctor = make_doctor(db_session)
    db_session.commit()
    booking = {"doctor_id": doctor.id, "slot_start": "2026-12-21T09:00:00"}

    refused = client.post("/appointments", json=booking, headers=new_patient)
    client.put("/profile", json=VALID, headers=new_patient)
    booked = client.post("/appointments", json=booking, headers=new_patient)

    assert refused.status_code == 403
    assert refused.json()["detail"] == "profile_incomplete"
    assert booked.status_code == 201


def test_receptionist_can_still_book_for_a_patient_with_missing_details(app, client, db_session, token_verifier):
    """Walk-in Patients may have only a name and phone; the profile rule is for Patients booking themselves."""
    app.state.clock = FixedClock("Asia/Karachi", datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc))
    doctor = make_doctor(db_session)
    walk_in = make_patient(db_session, name="Bano", with_user=False)
    walk_in.age = None
    receptionist = make_user(db_session, Role.RECEPTIONIST)
    db_session.commit()

    response = client.post(
        "/appointments",
        json={"doctor_id": doctor.id, "slot_start": "2026-12-21T09:00:00", "patient_id": walk_in.id},
        headers=token_verifier.headers(receptionist.firebase_uid),
    )

    assert response.status_code == 201
