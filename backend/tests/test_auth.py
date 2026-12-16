"""MA-03: token verification, Role lookup, sign-up as Patient."""

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from mediassist.auth import FirebaseTokenVerifier, require_role
from mediassist.main import create_app
from mediassist.models import ActivityLogEntry, Gender, Role, User
from mediassist.repositories import PatientRepository, UserRepository
from tests.factories import make_doctor, make_patient, make_user

# --- 401 / 403 ----------------------------------------------------------------


def test_me_without_token_is_401(client):
    response = client.get("/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_me_with_unknown_token_is_401(client):
    response = client.get("/me", headers={"Authorization": "Bearer not-a-real-token"})

    assert response.status_code == 401


def test_me_with_non_bearer_scheme_is_401(client, token_verifier):
    token = token_verifier.issue("uid-x")

    response = client.get("/me", headers={"Authorization": f"Basic {token}"})

    assert response.status_code == 401


def test_register_without_token_is_401(client):
    assert client.post("/auth/register").status_code == 401


def test_inactive_user_is_403(client, db_session, token_verifier):
    user = make_user(db_session, Role.RECEPTIONIST)
    user.active = False
    db_session.commit()

    response = client.get("/me", headers=token_verifier.headers(user.firebase_uid))

    assert response.status_code == 403
    assert response.json()["detail"] == "inactive"


def test_signed_in_but_unregistered_is_403_not_registered(client, token_verifier):
    response = client.get("/me", headers=token_verifier.headers("brand-new-uid"))

    assert response.status_code == 403
    assert response.json()["detail"] == "not_registered"


def test_firebase_verifier_without_service_account_is_503(settings):
    app = create_app(settings, token_verifier=FirebaseTokenVerifier(None))

    with TestClient(app) as client:
        response = client.get("/me", headers={"Authorization": "Bearer some-token"})

    assert response.status_code == 503
    assert response.json()["detail"] == "auth_unavailable"


# --- POST /auth/register ------------------------------------------------------


def test_register_creates_patient_with_empty_profile(client, db_session, token_verifier):
    headers = token_verifier.headers("new-uid", email="ayesha@example.com", name="Ayesha")

    response = client.post("/auth/register", headers=headers)

    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "Patient"
    assert body["email"] == "ayesha@example.com"
    assert body["profile_complete"] is False
    user = UserRepository(db_session).get_by_firebase_uid("new-uid")
    assert user.role == Role.PATIENT and user.active
    patient = PatientRepository(db_session).get_by_user_id(user.id)
    assert body["patient_id"] == patient.id
    assert patient.name == "Ayesha"
    assert patient.email == "ayesha@example.com"
    assert (patient.phone, patient.age, patient.gender) == (None, None, None)
    assert not patient.is_walk_in


@pytest.mark.parametrize("requested", ["Admin", "Doctor", "Receptionist"])
def test_register_ignores_requested_role(client, db_session, token_verifier, requested):
    response = client.post(
        "/auth/register",
        headers=token_verifier.headers(f"sneaky-{requested}"),
        json={"role": requested, "active": True, "firebase_uid": "someone-else"},
    )

    assert response.status_code == 201
    assert response.json()["role"] == "Patient"
    user = UserRepository(db_session).get_by_firebase_uid(f"sneaky-{requested}")
    assert user.role == Role.PATIENT
    assert UserRepository(db_session).get_by_firebase_uid("someone-else") is None


def test_register_is_idempotent(client, db_session, token_verifier):
    headers = token_verifier.headers("twice-uid")

    first = client.post("/auth/register", headers=headers)
    second = client.post("/auth/register", headers=headers)

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["user_id"] == second.json()["user_id"]
    assert len([u for u in UserRepository(db_session).list() if u.firebase_uid == "twice-uid"]) == 1


def test_register_never_changes_an_existing_staff_role(client, db_session, token_verifier):
    admin = make_user(db_session, Role.ADMIN)
    db_session.commit()

    response = client.post("/auth/register", headers=token_verifier.headers(admin.firebase_uid))

    assert response.status_code == 200
    assert response.json()["role"] == "Admin"
    assert PatientRepository(db_session).get_by_user_id(admin.id) is None


def test_register_is_logged(client, db_session, token_verifier):
    client.post("/auth/register", headers=token_verifier.headers("logged-uid"))

    user = UserRepository(db_session).get_by_firebase_uid("logged-uid")
    entries = db_session.query(ActivityLogEntry).filter_by(user_id=user.id).all()
    assert [(e.action, e.role) for e in entries] == [("register", Role.PATIENT)]


def test_register_then_me(client, token_verifier):
    headers = token_verifier.headers("flow-uid")
    client.post("/auth/register", headers=headers)

    response = client.get("/me", headers=headers)

    assert response.status_code == 200
    assert response.json()["role"] == "Patient"


# --- GET /me per Role ---------------------------------------------------------


def test_me_for_patient_with_complete_profile(client, db_session, token_verifier):
    patient = make_patient(db_session, name="Ali Raza")
    db_session.commit()

    response = client.get("/me", headers=token_verifier.headers(patient.user.firebase_uid))

    assert response.status_code == 200
    assert response.json() == {
        "user_id": patient.user.id,
        "role": "Patient",
        "name": "Ali Raza",
        "email": None,
        "patient_id": patient.id,
        "doctor_id": None,
        "profile_complete": True,
    }


def test_me_for_doctor(client, db_session, token_verifier):
    doctor = make_doctor(db_session, name="Dr. Sara Khan")
    db_session.commit()

    response = client.get(
        "/me", headers=token_verifier.headers(doctor.user.firebase_uid, email="sara@clinic.example")
    )

    body = response.json()
    assert response.status_code == 200
    assert (body["role"], body["name"], body["doctor_id"]) == ("Doctor", "Dr. Sara Khan", doctor.id)
    assert body["email"] == "sara@clinic.example"
    assert body["patient_id"] is None
    assert body["profile_complete"] is None


@pytest.mark.parametrize("role", [Role.RECEPTIONIST, Role.ADMIN])
def test_me_for_staff_without_records(client, db_session, token_verifier, role):
    user = make_user(db_session, role)
    db_session.commit()

    response = client.get("/me", headers=token_verifier.headers(user.firebase_uid, name="Staff Member"))

    body = response.json()
    assert response.status_code == 200
    assert (body["role"], body["name"]) == (role.value, "Staff Member")
    assert (body["patient_id"], body["doctor_id"], body["profile_complete"]) == (None, None, None)


# --- require_role -------------------------------------------------------------


@pytest.fixture
def guarded_client(app):
    @app.get("/test/doctors-and-admins")
    def guarded(user: User = Depends(require_role(Role.DOCTOR, Role.ADMIN))) -> dict:
        return {"role": user.role.value}

    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(
    ("role", "expected"),
    [(Role.DOCTOR, 200), (Role.ADMIN, 200), (Role.PATIENT, 403), (Role.RECEPTIONIST, 403)],
)
def test_require_role(guarded_client, db_session, token_verifier, role, expected):
    user = make_user(db_session, role)
    db_session.commit()

    response = guarded_client.get("/test/doctors-and-admins", headers=token_verifier.headers(user.firebase_uid))

    assert response.status_code == expected
    if expected == 403:
        assert response.json()["detail"] == "forbidden_role"


def test_require_role_needs_a_role():
    with pytest.raises(ValueError):
        require_role()


# --- Patient.profile_complete ---------------------------------------------------


def test_profile_incomplete_until_every_field_is_set(db_session):
    patient = make_patient(db_session)
    assert patient.profile_complete

    for field, empty in [("phone", None), ("phone", "  "), ("age", None), ("gender", None), ("name", " ")]:
        original = getattr(patient, field)
        setattr(patient, field, empty)
        assert not patient.profile_complete, field
        setattr(patient, field, original)

    patient.gender = Gender.FEMALE
    assert patient.profile_complete
