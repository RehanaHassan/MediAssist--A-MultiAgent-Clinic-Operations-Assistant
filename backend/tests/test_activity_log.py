"""MA-08: Activity Log recording and the Admin browser (GET /activity-log)."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from mediassist.activity_log import ActivityLog, summarize_args
from mediassist.models import ActivityLogEntry, Appointment, AppointmentStatus, CancelledBy, Role
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
MON_9 = "2026-12-21T09:00:00"


@pytest.fixture
def clock(app) -> FixedClock:
    fixed = FixedClock("Asia/Karachi", NOW_UTC)
    app.state.clock = fixed
    return fixed


@pytest.fixture
def people(db_session):
    people = {
        "doctor": make_doctor(db_session),
        "patient": make_patient(db_session),
        "other_patient": make_patient(db_session, name="Ayesha Malik"),
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
        "admin": make_user(db_session, Role.ADMIN),
    }
    db_session.commit()
    return people


def auth(token_verifier, who):
    return token_verifier.headers(getattr(who, "user", who).firebase_uid)


def entries(session) -> list[ActivityLogEntry]:
    session.expire_all()
    return list(session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)))


# --- Recording Appointment changes ------------------------------------------


def test_each_appointment_change_writes_one_entry(client, db_session, people, token_verifier, clock):
    patient, receptionist = people["patient"], people["receptionist"]

    booked = client.post("/appointments", json={"doctor_id": people["doctor"].id, "slot_start": MON_9}, headers=auth(token_verifier, patient))
    appointment_id = booked.json()["id"]
    client.post(f"/appointments/{appointment_id}/reschedule", json={"new_slot_start": "2026-12-21T09:30:00"}, headers=auth(token_verifier, patient))
    client.post(f"/appointments/{appointment_id}/cancel", headers=auth(token_verifier, receptionist))
    second = make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 10, 0))
    db_session.commit()
    clock.set(datetime(2026, 12, 21, 5, 30, tzinfo=timezone.utc))  # Mon 10:30 Karachi: Slot has passed
    client.post(f"/appointments/{second.id}/no-show", headers=auth(token_verifier, receptionist))

    log = entries(db_session)
    assert [(e.action, e.role, e.user_id, e.result) for e in log] == [
        ("book", Role.PATIENT, patient.user.id, "success"),
        ("reschedule", Role.PATIENT, patient.user.id, "success"),
        ("cancel", Role.RECEPTIONIST, receptionist.id, "success"),
        ("no_show", Role.RECEPTIONIST, receptionist.id, "success"),
    ]
    assert log[0].args_summary == (
        f"appointment_id={appointment_id}, patient_id={patient.id}, doctor_id={people['doctor'].id}, "
        "slot_start=2026-12-21T09:00:00"
    )
    assert "previous_slot_start=2026-12-21T09:00:00" in log[1].args_summary
    assert "cancelled_by=Clinic" in log[2].args_summary
    assert all(e.timestamp.tzinfo is not None for e in log)


def test_refused_change_writes_one_entry_and_changes_nothing_else(client, db_session, people, token_verifier, clock):
    make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    response = client.post(
        "/appointments", json={"doctor_id": people["doctor"].id, "slot_start": MON_9}, headers=auth(token_verifier, people["patient"])
    )

    assert response.status_code == 409
    (entry,) = entries(db_session)
    assert (entry.action, entry.role, entry.result) == ("book", Role.PATIENT, "refused: slot_taken")
    assert entry.args_summary == f"doctor_id={people['doctor'].id}, slot_start=2026-12-21T09:00:00, patient_id=None"
    assert len(db_session.scalars(select(Appointment)).all()) == 1


@pytest.mark.parametrize(
    "operation,code",
    [("cancel", "refused: appointment_not_found"), ("reschedule", "refused: appointment_not_found")],
)
def test_patient_touching_another_patients_appointment_is_logged(client, db_session, people, token_verifier, clock, operation, code):
    theirs = make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    body = {"json": {"new_slot_start": "2026-12-21T09:30:00"}} if operation == "reschedule" else {}

    client.post(f"/appointments/{theirs.id}/{operation}", headers=auth(token_verifier, people["patient"]), **body)

    (entry,) = entries(db_session)
    assert (entry.action, entry.user_id, entry.result) == (operation, people["patient"].user.id, code)


def test_no_show_refused_is_logged(client, db_session, people, token_verifier, clock):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    client.post(f"/appointments/{appointment.id}/no-show", headers=auth(token_verifier, people["receptionist"]))

    (entry,) = entries(db_session)
    assert (entry.action, entry.result) == ("no_show", "refused: slot_not_passed")
    db_session.expire_all()
    assert db_session.get(Appointment, appointment.id).status == AppointmentStatus.BOOKED


def test_sign_up_is_logged(client, db_session, token_verifier):
    client.post("/auth/register", headers=token_verifier.headers("new-uid", name="Ayesha"))

    (entry,) = entries(db_session)
    assert (entry.action, entry.role, entry.result) == ("register", Role.PATIENT, "Patient account created")


# --- No clinical text -------------------------------------------------------


def test_summaries_keep_only_ids_times_and_short_labels():
    summary = summarize_args(
        {
            "appointment_id": 7,
            "slot_start": datetime(2026, 12, 21, 9, 0),
            "cancelled_by": CancelledBy.PATIENT,
            "walk_in": True,
            "plan": "Metformin 500 mg twice daily",
            "Subjective": "chest pain for two days",
            "message": "mujhe bukhar hai",
            "reason": "x" * 200,
            "multi": "line one\nline two",
            "ids": [1, 2],
        }
    )

    assert summary == "appointment_id=7, slot_start=2026-12-21T09:00:00, cancelled_by=Patient, walk_in=True"


def test_record_summarizes_a_mapping(db_session):
    entry = ActivityLog(db_session).record(None, None, "send_reminders", {"count": 3, "notes": "secret"}, "3 queued")

    assert (entry.user_id, entry.role, entry.args_summary, entry.result) == (None, None, "count=3", "3 queued")


# --- GET /activity-log: access ----------------------------------------------


@pytest.mark.parametrize("who", ["patient", "doctor", "receptionist"])
def test_non_admins_get_403(client, people, token_verifier, who):
    for url in ("/activity-log", "/activity-log/actions"):
        response = client.get(url, headers=auth(token_verifier, people[who]))
        assert response.status_code == 403
        assert response.json()["detail"] == "forbidden_role"


def test_signed_out_gets_401(client):
    assert client.get("/activity-log").status_code == 401


def test_entries_cannot_be_edited_or_deleted_through_the_api(client, db_session, people, token_verifier):
    entry = ActivityLog(db_session).record(people["admin"].id, Role.ADMIN, "add_doctor", {"doctor_id": 1})
    db_session.commit()
    h = auth(token_verifier, people["admin"])

    for method in ("put", "patch", "delete"):
        for url in ("/activity-log", f"/activity-log/{entry.id}"):
            response = getattr(client, method)(url, headers=h)
            assert response.status_code in (404, 405), (method, url)
    assert client.post("/activity-log", headers=h, json={"action": "fake"}).status_code == 405

    (still_there,) = entries(db_session)
    assert (still_there.id, still_there.action) == (entry.id, "add_doctor")


# --- GET /activity-log: browsing --------------------------------------------


def _entry(session, *, user=None, role=None, action="book", result="success", at=None):
    entry = ActivityLog(session).record(user.id if user else None, role, action, {}, result)
    if at is not None:
        entry.timestamp = at
    session.flush()
    return entry


def test_staff_entries_show_the_staff_members_name(client, db_session, people, token_verifier):
    people["receptionist"].name = "Nadia Hussain"
    _entry(db_session, user=people["receptionist"], role=Role.RECEPTIONIST, action="cancel_appointment")
    db_session.commit()

    body = client.get("/activity-log", headers=auth(token_verifier, people["admin"])).json()

    assert [i["user_name"] for i in body["items"]] == ["Nadia Hussain"]


def test_newest_first_with_user_names(client, db_session, people, token_verifier):
    older = _entry(db_session, user=people["patient"].user, role=Role.PATIENT, at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    newer = _entry(db_session, user=people["doctor"].user, role=Role.DOCTOR, action="complete", at=datetime(2026, 12, 2, tzinfo=timezone.utc))
    system = _entry(db_session, action="send_reminders", at=datetime(2026, 12, 3, tzinfo=timezone.utc))
    db_session.commit()

    body = client.get("/activity-log", headers=auth(token_verifier, people["admin"])).json()

    assert [i["id"] for i in body["items"]] == [system.id, newer.id, older.id]
    assert [i["user_name"] for i in body["items"]] == [None, "Dr. Sara Khan", "Ali Raza"]
    assert body["items"][1]["role"] == "Doctor"
    assert body["items"][0]["timestamp"] == "2026-12-03T00:00:00Z"
    assert (body["total"], body["page"], body["page_size"], body["timezone"]) == (3, 1, 50, "Asia/Karachi")


def test_pagination(client, db_session, people, token_verifier):
    for day in range(1, 6):
        _entry(db_session, action=f"a{day}", at=datetime(2026, 12, day, tzinfo=timezone.utc))
    db_session.commit()
    h = auth(token_verifier, people["admin"])

    first = client.get("/activity-log", params={"page_size": 2}, headers=h).json()
    last = client.get("/activity-log", params={"page_size": 2, "page": 3}, headers=h).json()
    beyond = client.get("/activity-log", params={"page_size": 2, "page": 4}, headers=h).json()

    assert [i["action"] for i in first["items"]] == ["a5", "a4"]
    assert [i["action"] for i in last["items"]] == ["a1"]
    assert beyond["items"] == [] and beyond["total"] == 5
    assert client.get("/activity-log", params={"page_size": 500}, headers=h).status_code == 422
    assert client.get("/activity-log", params={"page": 0}, headers=h).status_code == 422


def test_filters(client, db_session, people, token_verifier):
    patient_user = people["patient"].user
    _entry(db_session, user=patient_user, role=Role.PATIENT, action="book", result="success")
    _entry(db_session, user=patient_user, role=Role.PATIENT, action="book", result="refused: slot_taken")
    _entry(db_session, user=people["receptionist"], role=Role.RECEPTIONIST, action="cancel", result="success")
    _entry(db_session, user=people["receptionist"], role=Role.RECEPTIONIST, action="no_show", result="refused: slot_not_passed")
    db_session.commit()
    h = auth(token_verifier, people["admin"])

    def actions(**params):
        return sorted((i["action"], i["result"]) for i in client.get("/activity-log", params=params, headers=h).json()["items"])

    assert actions(user_id=patient_user.id) == [("book", "refused: slot_taken"), ("book", "success")]
    assert actions(role="Receptionist") == [("cancel", "success"), ("no_show", "refused: slot_not_passed")]
    assert actions(action="book", result="success") == [("book", "success")]
    assert actions(result="refused") == [("book", "refused: slot_taken"), ("no_show", "refused: slot_not_passed")]
    assert actions(role="Receptionist", result="refused") == [("no_show", "refused: slot_not_passed")]


def test_date_range_uses_clinic_dates(client, db_session, people, token_verifier, clock):
    # 19:30 UTC on Sun 20 Dec is 00:30 on Mon 21 Dec in Karachi.
    sunday_night_utc = _entry(db_session, action="late", at=datetime(2026, 12, 20, 19, 30, tzinfo=timezone.utc))
    _entry(db_session, action="sunday", at=datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc))  # 23:00 Sun Karachi
    _entry(db_session, action="tuesday", at=datetime(2026, 12, 21, 19, 30, tzinfo=timezone.utc))  # 00:30 Tue Karachi
    db_session.commit()
    h = auth(token_verifier, people["admin"])

    monday = client.get("/activity-log", params={"date_from": "2026-12-21", "date_to": "2026-12-21"}, headers=h).json()
    from_monday = client.get("/activity-log", params={"date_from": "2026-12-21"}, headers=h).json()
    to_sunday = client.get("/activity-log", params={"date_to": "2026-12-20"}, headers=h).json()

    assert [i["id"] for i in monday["items"]] == [sunday_night_utc.id]
    assert [i["action"] for i in from_monday["items"]] == ["tuesday", "late"]
    assert [i["action"] for i in to_sunday["items"]] == ["sunday"]


def test_date_from_after_date_to_is_422(client, people, token_verifier):
    response = client.get(
        "/activity-log", params={"date_from": "2026-12-22", "date_to": "2026-12-21"}, headers=auth(token_verifier, people["admin"])
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_date_range"


def test_actions_lists_each_action_once(client, db_session, people, token_verifier):
    for action in ("cancel", "book", "book", "no_show"):
        _entry(db_session, action=action)
    db_session.commit()

    assert client.get("/activity-log/actions", headers=auth(token_verifier, people["admin"])).json() == ["book", "cancel", "no_show"]
