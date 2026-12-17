"""MA-14: Visit Notes, Patient history and My Visit Plans.

The clock is Thursday 17 Dec 2026, 08:00 in Karachi; the factory Doctor works
Mondays 09:00-13:00. Past visits are on Monday 14 Dec, today's are irrelevant here:
saving a Visit Note only needs a Booked Appointment of the Doctor's own.
"""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from mediassist.models import ActivityLogEntry, Appointment, AppointmentStatus, CancelledBy, Role, VisitNote
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)
LAST_MON_9 = datetime(2026, 12, 14, 9, 0)
LAST_MON_10 = datetime(2026, 12, 14, 10, 0)
EARLIER_MON_9 = datetime(2026, 12, 7, 9, 0)
NOTE = {"subjective": "SECRET-S", "objective": "SECRET-O", "assessment": "SECRET-A", "plan": "Drink water, rest."}


@pytest.fixture(autouse=True)
def clock(app) -> FixedClock:
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    return app.state.clock


@pytest.fixture
def people(db_session):
    p = {
        "doctor": make_doctor(db_session),
        "other_doctor": make_doctor(db_session, name="Dr. Bilal Ahmed", specialty="Paediatrician"),
        "patient": make_patient(db_session, name="Ali Raza"),
        "other_patient": make_patient(db_session, name="Ayesha Malik"),
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
        "admin": make_user(db_session, Role.ADMIN),
    }
    db_session.commit()
    return p


def as_(token_verifier, who):
    user = getattr(who, "user", who)
    return token_verifier.headers(user.firebase_uid)


def booked(db_session, patient, doctor, slot_start=LAST_MON_9) -> Appointment:
    appointment = make_appointment(db_session, patient, doctor, slot_start)
    db_session.commit()
    return appointment


def completed(db_session, patient, doctor, slot_start, **text) -> Appointment:
    appointment = make_appointment(db_session, patient, doctor, slot_start)
    appointment.status = AppointmentStatus.COMPLETED
    db_session.add(VisitNote(appointment=appointment, approved_by=doctor, **{**NOTE, **text}))
    db_session.commit()
    return appointment


def state(db_session, appointment_id: int):
    db_session.expire_all()
    appointment = db_session.get(Appointment, appointment_id)
    return appointment.status, appointment.visit_note


# --- Access table, every Role ----------------------------------------------------------

ROLES = ["patient", "receptionist", "doctor", "admin"]
EXPECTED = {
    # (endpoint, role) -> status
    ("history", "patient"): 403,
    ("history", "receptionist"): 403,
    ("history", "doctor"): 200,
    ("history", "admin"): 403,
    ("save", "patient"): 403,
    ("save", "receptionist"): 403,
    ("save", "doctor"): 201,
    ("save", "admin"): 403,
    ("plans", "patient"): 200,
    ("plans", "receptionist"): 403,
    ("plans", "doctor"): 403,
    ("plans", "admin"): 403,
}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("endpoint", ["history", "save", "plans"])
def test_visit_note_access_table(client, token_verifier, people, db_session, endpoint, role):
    appointment = booked(db_session, people["patient"], people["doctor"])
    requests = {
        "history": ("GET", f"/patients/{people['patient'].id}/history"),
        "save": ("POST", f"/appointments/{appointment.id}/visit-note"),
        "plans": ("GET", "/visit-notes/plans"),
    }
    method, url = requests[endpoint]
    response = client.request(method, url, headers=as_(token_verifier, people[role]), json=NOTE)
    assert response.status_code == EXPECTED[(endpoint, role)], response.text
    if endpoint == "save" and role != "doctor":
        assert state(db_session, appointment.id) == (AppointmentStatus.BOOKED, None)


# --- Saving a Visit Note -----------------------------------------------------------------


def test_saving_a_visit_note_completes_the_appointment(client, token_verifier, people, db_session):
    appointment = booked(db_session, people["patient"], people["doctor"])

    response = client.post(
        f"/appointments/{appointment.id}/visit-note", headers=as_(token_verifier, people["doctor"]), json=NOTE
    )

    assert response.status_code == 201
    body = response.json()
    assert body["appointment"]["status"] == "Completed"
    assert body["visit_note"]["plan"] == "Drink water, rest."
    assert body["visit_note"]["approved_by_name"] == "Dr. Sara Khan"
    status, note = state(db_session, appointment.id)
    assert status == AppointmentStatus.COMPLETED
    assert (note.subjective, note.objective, note.assessment) == ("SECRET-S", "SECRET-O", "SECRET-A")
    assert note.approved_by_id == people["doctor"].id
    assert note.approved_at == NOW_UTC


def test_a_second_save_is_refused(client, token_verifier, people, db_session):
    appointment = booked(db_session, people["patient"], people["doctor"])
    headers = as_(token_verifier, people["doctor"])
    assert client.post(f"/appointments/{appointment.id}/visit-note", headers=headers, json=NOTE).status_code == 201

    again = client.post(f"/appointments/{appointment.id}/visit-note", headers=headers, json={**NOTE, "plan": "Changed"})

    assert again.status_code == 409
    assert again.json()["detail"] == "not_booked"
    _, note = state(db_session, appointment.id)
    assert note.plan == "Drink water, rest."


def test_a_doctor_cannot_write_another_doctors_visit_note(client, token_verifier, people, db_session):
    appointment = booked(db_session, people["patient"], people["other_doctor"])

    response = client.post(
        f"/appointments/{appointment.id}/visit-note", headers=as_(token_verifier, people["doctor"]), json=NOTE
    )

    assert response.status_code == 403
    assert state(db_session, appointment.id) == (AppointmentStatus.BOOKED, None)


@pytest.mark.parametrize(
    ("final_status", "cancelled_by"),
    [(AppointmentStatus.CANCELLED, CancelledBy.PATIENT), (AppointmentStatus.NO_SHOW, None)],
)
def test_only_booked_appointments_take_a_visit_note(client, token_verifier, people, db_session, final_status, cancelled_by):
    appointment = booked(db_session, people["patient"], people["doctor"])
    appointment.status, appointment.cancelled_by = final_status, cancelled_by
    db_session.commit()

    response = client.post(
        f"/appointments/{appointment.id}/visit-note", headers=as_(token_verifier, people["doctor"]), json=NOTE
    )

    assert response.status_code == 409
    assert state(db_session, appointment.id) == (final_status, None)


@pytest.mark.parametrize("plan", ["", "   \n "])
def test_the_plan_is_required(client, token_verifier, people, db_session, plan):
    appointment = booked(db_session, people["patient"], people["doctor"])

    response = client.post(
        f"/appointments/{appointment.id}/visit-note",
        headers=as_(token_verifier, people["doctor"]),
        json={**NOTE, "plan": plan},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "empty_plan"
    assert state(db_session, appointment.id) == (AppointmentStatus.BOOKED, None)


def test_unknown_appointment_is_not_found(client, token_verifier, people):
    response = client.post("/appointments/9999/visit-note", headers=as_(token_verifier, people["doctor"]), json=NOTE)
    assert response.status_code == 404


def test_saving_logs_ids_but_never_the_note_text(client, token_verifier, people, db_session):
    appointment = booked(db_session, people["patient"], people["doctor"])
    client.post(f"/appointments/{appointment.id}/visit-note", headers=as_(token_verifier, people["doctor"]), json=NOTE)
    refused = booked(db_session, people["patient"], people["other_doctor"], LAST_MON_10)
    client.post(f"/appointments/{refused.id}/visit-note", headers=as_(token_verifier, people["doctor"]), json=NOTE)

    entries = db_session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)).all()
    assert [(e.action, e.result) for e in entries] == [
        ("save_visit_note", "success"),
        ("complete", "success"),
        ("complete", "refused: forbidden"),
    ]
    assert f"appointment_id={appointment.id}" in entries[0].args_summary
    assert not any("SECRET" in e.args_summary or "Drink" in e.args_summary for e in entries)


# --- A Patient's history (Doctor) -----------------------------------------------------------


def test_doctor_sees_a_patients_full_history(client, token_verifier, people, db_session):
    patient = people["patient"]
    older = completed(db_session, patient, people["other_doctor"], EARLIER_MON_9, plan="Older plan")
    newer = completed(db_session, patient, people["doctor"], LAST_MON_9)
    upcoming = booked(db_session, patient, people["doctor"], datetime(2026, 12, 21, 9, 0))
    completed(db_session, people["other_patient"], people["doctor"], LAST_MON_10, plan="Not Ali's")

    response = client.get(f"/patients/{patient.id}/history", headers=as_(token_verifier, people["doctor"]))

    assert response.status_code == 200
    body = response.json()
    assert body["patient"]["name"] == "Ali Raza"
    assert [e["appointment"]["id"] for e in body["entries"]] == [upcoming.id, newer.id, older.id]
    assert body["entries"][0]["visit_note"] is None
    assert body["entries"][1]["visit_note"]["assessment"] == "SECRET-A"
    # Any Doctor reads every Visit Note, including another Doctor's.
    assert body["entries"][2]["visit_note"]["plan"] == "Older plan"
    assert body["entries"][2]["visit_note"]["approved_by_name"] == "Dr. Bilal Ahmed"
    assert "Not Ali's" not in response.text


def test_history_of_unknown_patient_is_not_found(client, token_verifier, people):
    response = client.get("/patients/9999/history", headers=as_(token_verifier, people["doctor"]))
    assert response.status_code == 404


# --- My Visit Plans (Patient) -----------------------------------------------------------------


def test_patient_sees_only_the_plan_of_their_own_visits(client, token_verifier, people, db_session):
    patient = people["patient"]
    older = completed(db_session, patient, people["other_doctor"], EARLIER_MON_9, plan="Older plan")
    newer = completed(db_session, patient, people["doctor"], LAST_MON_9)
    booked(db_session, patient, people["doctor"], datetime(2026, 12, 21, 9, 0))
    completed(db_session, people["other_patient"], people["doctor"], LAST_MON_10, plan="Not Ali's")

    response = client.get("/visit-notes/plans", headers=as_(token_verifier, patient))

    assert response.status_code == 200
    assert response.json() == [
        {
            "appointment_id": newer.id,
            "slot_start": "2026-12-14T09:00:00",
            "doctor_name": "Dr. Sara Khan",
            "specialty": "General Physician",
            "plan": "Drink water, rest.",
        },
        {
            "appointment_id": older.id,
            "slot_start": "2026-12-07T09:00:00",
            "doctor_name": "Dr. Bilal Ahmed",
            "specialty": "Paediatrician",
            "plan": "Older plan",
        },
    ]


def test_no_patient_response_carries_subjective_objective_or_assessment(
    app, client, token_verifier, people, db_session
):
    """Acceptance: a Patient never receives S/O/A text from any endpoint they can reach."""
    patient = people["patient"]
    appointment = completed(db_session, patient, people["doctor"], LAST_MON_9)
    headers = as_(token_verifier, patient)

    for path, operations in app.openapi()["paths"].items():
        if "get" not in operations:
            continue
        url = path.replace("{appointment_id}", str(appointment.id)).replace("{patient_id}", str(patient.id))
        response = client.get(url, headers=headers, params={"search": "ali"})
        for secret in ("SECRET-S", "SECRET-O", "SECRET-A"):
            assert secret not in response.text, (path, response.status_code)


def test_a_patient_without_a_record_has_no_plans(client, token_verifier, db_session):
    user = make_user(db_session, Role.PATIENT)
    db_session.commit()
    response = client.get("/visit-notes/plans", headers=as_(token_verifier, user))
    assert response.status_code == 200
    assert response.json() == []
