"""MA-07: Appointment service (booking rules, status lifecycle, access table) and REST.

The clock is fixed at Thursday 17 Dec 2026, 08:00 in Karachi, so the booking window
is 17 Dec to 31 Dec. The factory Doctor works Mondays 09:00-13:00 (Monday = 21 Dec).
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from itertools import product

import pytest
from sqlalchemy import select

from mediassist.appointments import (
    ALLOWED_TRANSITIONS,
    AppointmentChange,
    AppointmentError,
    AppointmentService,
    Caller,
    RefusedChange,
    can_transition,
)
from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    Leave,
    Role,
)
from mediassist.repositories import AppointmentRepository
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

MON_9 = datetime(2026, 12, 21, 9, 0)
MON_930 = datetime(2026, 12, 21, 9, 30)
MON_10 = datetime(2026, 12, 21, 10, 0)
NEXT_MON_9 = datetime(2026, 12, 28, 9, 0)
NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi


def at_clinic(wall: datetime) -> datetime:
    """The UTC moment when the clinic clock shows `wall` (Karachi is UTC+5)."""
    return FixedClock("Asia/Karachi", NOW_UTC).to_utc(wall)


@dataclass
class World:
    doctor: object
    other_doctor: object
    patient: object
    other_patient: object
    receptionist: object
    admin: object

    def caller(self, who) -> Caller:
        user = getattr(who, "user", who)
        return Caller.from_user(user)


@pytest.fixture
def clock(app) -> FixedClock:
    fixed = FixedClock("Asia/Karachi", NOW_UTC)
    app.state.clock = fixed
    return fixed


@pytest.fixture
def world(db_session) -> World:
    w = World(
        doctor=make_doctor(db_session),
        other_doctor=make_doctor(db_session, name="Dr. Bilal Ahmed", specialty="Paediatrician"),
        patient=make_patient(db_session),
        other_patient=make_patient(db_session, name="Ayesha Malik"),
        receptionist=make_user(db_session, Role.RECEPTIONIST),
        admin=make_user(db_session, Role.ADMIN),
    )
    db_session.commit()
    return w


@pytest.fixture
def service(db_session, clock) -> AppointmentService:
    return AppointmentService(db_session, clock)


def snapshot(session) -> list[tuple]:
    """Every Appointment's state, read fresh from the database."""
    session.expire_all()
    return [
        (a.id, a.patient_id, a.doctor_id, a.slot_start, a.status, a.cancelled_by)
        for a in session.scalars(select(Appointment).order_by(Appointment.id))
    ]


def booked(session, patient, doctor, slot_start=MON_9) -> Appointment:
    appointment = make_appointment(session, patient, doctor, slot_start)
    session.commit()
    return appointment


def refused(session, code: str, operation) -> None:
    """`operation` raises the error `code` and leaves every Appointment unchanged."""
    before = snapshot(session)
    with pytest.raises(AppointmentError) as raised:
        operation()
    assert raised.value.code == code
    assert raised.value.message
    assert snapshot(session) == before


# --- Booking rules: one test each -------------------------------------------


def test_book_a_free_slot(db_session, world, service):
    appointment = service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9)

    assert appointment.status == AppointmentStatus.BOOKED
    assert appointment.patient_id == world.patient.id
    assert snapshot(db_session)[0][3] == MON_9


def test_rule_slot_taken(db_session, world, service):
    booked(db_session, world.other_patient, world.doctor, MON_9)

    refused(db_session, "slot_taken", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9))


def test_rule_slot_in_past(db_session, world, service):
    last_monday = datetime(2026, 12, 14, 9, 0)

    refused(db_session, "slot_in_past", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=last_monday))


def test_rule_slot_already_started_today_is_in_the_past(db_session, world, service, clock):
    clock.set(at_clinic(datetime(2026, 12, 21, 9, 5)))

    refused(db_session, "slot_in_past", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9))


def test_rule_more_than_14_days_ahead(db_session, world, service):
    monday_18_days_ahead = datetime(2027, 1, 4, 9, 0)

    refused(db_session, "slot_too_far_ahead", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=monday_18_days_ahead))


@pytest.mark.parametrize(
    "slot_start",
    [
        datetime(2026, 12, 21, 13, 0),  # after the block ends
        datetime(2026, 12, 21, 8, 45),  # before it starts
        datetime(2026, 12, 22, 9, 0),  # Tuesday: no schedule
        datetime(2026, 12, 21, 9, 5),  # not on a Slot boundary
    ],
)
def test_rule_outside_weekly_schedule(db_session, world, service, slot_start):
    refused(db_session, "outside_schedule", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=slot_start))


def test_rule_doctor_on_leave(db_session, world, service):
    db_session.add(Leave(doctor=world.doctor, start_date=date(2026, 12, 21), end_date=date(2026, 12, 21)))
    db_session.commit()

    refused(db_session, "doctor_on_leave", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9))


def test_rule_clinic_wide_leave(db_session, world, service):
    db_session.add(Leave(doctor=None, start_date=date(2026, 12, 20), end_date=date(2026, 12, 22), reason="Holiday"))
    db_session.commit()

    refused(db_session, "doctor_on_leave", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9))


def test_rule_inactive_doctor(db_session, world, service):
    world.doctor.active = False
    db_session.commit()

    refused(db_session, "doctor_inactive", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9))


def test_rule_second_booked_appointment_same_doctor_same_day(db_session, world, service):
    booked(db_session, world.patient, world.doctor, MON_9)

    refused(db_session, "same_doctor_same_day", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_10))


def test_same_day_rule_ignores_cancelled_appointments_and_other_doctors(db_session, world, service):
    first = booked(db_session, world.patient, world.doctor, MON_9)
    service.cancel(world.caller(world.patient), first.id)
    world.other_doctor.weekly_schedule[0].weekday = 0
    db_session.commit()

    service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_10)
    service.book(world.caller(world.patient), doctor_id=world.other_doctor.id, slot_start=MON_930)

    assert [s[4] for s in snapshot(db_session)].count(AppointmentStatus.BOOKED) == 2


def test_rule_cancel_only_before_the_slot_starts(db_session, world, service, clock):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    clock.set(at_clinic(MON_9))

    refused(db_session, "slot_started", lambda: service.cancel(world.caller(world.patient), appointment.id))


def test_rule_reschedule_only_before_the_slot_starts(db_session, world, service, clock):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    clock.set(at_clinic(datetime(2026, 12, 21, 9, 10)))

    refused(db_session, "slot_started", lambda: service.reschedule(world.caller(world.patient), appointment.id, new_slot_start=NEXT_MON_9))


@pytest.mark.parametrize("status", [AppointmentStatus.CANCELLED, AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW])
def test_rule_only_booked_appointments_change(db_session, world, service, status):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    appointment.status = status
    appointment.cancelled_by = CancelledBy.PATIENT if status == AppointmentStatus.CANCELLED else None
    db_session.commit()
    me = world.caller(world.patient)

    refused(db_session, "not_booked", lambda: service.cancel(me, appointment.id))
    refused(db_session, "not_booked", lambda: service.reschedule(me, appointment.id, new_slot_start=NEXT_MON_9))


def test_reschedule_keeps_the_same_appointment_booked(db_session, world, service):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)

    moved = service.reschedule(world.caller(world.patient), appointment.id, new_slot_start=NEXT_MON_9)

    assert moved.id == appointment.id
    assert snapshot(db_session) == [
        (appointment.id, world.patient.id, world.doctor.id, NEXT_MON_9, AppointmentStatus.BOOKED, None)
    ]


def test_reschedule_later_the_same_day_does_not_clash_with_itself(db_session, world, service):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)

    assert service.reschedule(world.caller(world.patient), appointment.id, new_slot_start=MON_10).slot_start == MON_10


def test_reschedule_frees_the_old_slot(db_session, world, service):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    service.reschedule(world.caller(world.patient), appointment.id, new_slot_start=NEXT_MON_9)

    service.book(world.caller(world.other_patient), doctor_id=world.doctor.id, slot_start=MON_9)


def test_reschedule_checks_the_new_slot_against_every_rule(db_session, world, service):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    booked(db_session, world.other_patient, world.doctor, MON_10)
    me = world.caller(world.patient)

    refused(db_session, "slot_taken", lambda: service.reschedule(me, appointment.id, new_slot_start=MON_10))
    refused(db_session, "slot_in_past", lambda: service.reschedule(me, appointment.id, new_slot_start=datetime(2026, 12, 14, 9)))
    refused(db_session, "slot_too_far_ahead", lambda: service.reschedule(me, appointment.id, new_slot_start=datetime(2027, 1, 4, 9)))
    refused(db_session, "outside_schedule", lambda: service.reschedule(me, appointment.id, new_slot_start=datetime(2026, 12, 22, 9)))
    refused(db_session, "same_slot", lambda: service.reschedule(me, appointment.id, new_slot_start=MON_9))


def test_reschedule_into_another_booked_same_day_appointment_is_refused(db_session, world, service):
    world.other_doctor.weekly_schedule[0].weekday = 0
    db_session.commit()
    booked(db_session, world.patient, world.doctor, MON_9)
    other = booked(db_session, world.patient, world.other_doctor, NEXT_MON_9)

    # Moving the Dr. Bilal Appointment is fine, but moving a Dr. Sara one onto Monday 21 is not.
    sara_next_week = booked(db_session, world.patient, world.doctor, NEXT_MON_9)
    refused(db_session, "same_doctor_same_day", lambda: service.reschedule(world.caller(world.patient), sara_next_week.id, new_slot_start=MON_10))
    assert service.reschedule(world.caller(world.patient), other.id, new_slot_start=MON_930).slot_start == MON_930


def test_double_booking_race_is_stopped_by_the_database(db_session, world, service, monkeypatch):
    """Two requests check the Slot at once; both see it free. The unique index stops the second."""
    booked(db_session, world.other_patient, world.doctor, MON_9)
    monkeypatch.setattr(AppointmentRepository, "booked_at", lambda self, doctor_id, slot_start: None)

    refused(db_session, "slot_taken", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9))


def test_cancelled_slot_can_be_booked_again(db_session, world, service):
    first = booked(db_session, world.other_patient, world.doctor, MON_9)
    service.cancel(world.caller(world.other_patient), first.id)

    service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=MON_9)


def test_unknown_doctor_patient_and_appointment(db_session, world, service):
    refused(db_session, "doctor_not_found", lambda: service.book(world.caller(world.patient), doctor_id=999, slot_start=MON_9))
    refused(db_session, "patient_not_found", lambda: service.book(world.caller(world.receptionist), doctor_id=world.doctor.id, slot_start=MON_9, patient_id=999))
    refused(db_session, "appointment_not_found", lambda: service.cancel(world.caller(world.patient), 999))


# --- No-show ----------------------------------------------------------------


def test_receptionist_marks_no_show_after_the_slot_has_passed(db_session, world, service, clock):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    clock.set(at_clinic(datetime(2026, 12, 21, 9, 15)))

    assert service.mark_no_show(world.caller(world.receptionist), appointment.id).status == AppointmentStatus.NO_SHOW


@pytest.mark.parametrize("now", [datetime(2026, 12, 21, 8, 59), MON_9, datetime(2026, 12, 21, 9, 14)])
def test_no_show_refused_before_the_slot_has_passed(db_session, world, service, clock, now):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    clock.set(at_clinic(now))

    refused(db_session, "slot_not_passed", lambda: service.mark_no_show(world.caller(world.receptionist), appointment.id))


@pytest.mark.parametrize("who", ["patient", "doctor", "admin"])
def test_no_show_refused_for_non_receptionists(db_session, world, service, clock, who):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    clock.set(at_clinic(NEXT_MON_9))

    refused(db_session, "forbidden", lambda: service.mark_no_show(world.caller(getattr(world, who)), appointment.id))


# --- Status lifecycle: every transition -------------------------------------

ALLOWED = {
    (AppointmentStatus.BOOKED, AppointmentStatus.CANCELLED),
    (AppointmentStatus.BOOKED, AppointmentStatus.COMPLETED),
    (AppointmentStatus.BOOKED, AppointmentStatus.NO_SHOW),
}


@pytest.mark.parametrize("current,new", list(product(AppointmentStatus, AppointmentStatus)))
def test_status_transition_table(current, new):
    assert can_transition(current, new) == ((current, new) in ALLOWED)


def test_transition_table_covers_every_status():
    assert set(ALLOWED_TRANSITIONS) == set(AppointmentStatus)


def _set_status(session, appointment, status):
    appointment.status = status
    appointment.cancelled_by = CancelledBy.CLINIC if status == AppointmentStatus.CANCELLED else None
    session.commit()


@pytest.mark.parametrize("current", list(AppointmentStatus))
@pytest.mark.parametrize("operation", ["cancel", "no_show", "complete"])
def test_every_operation_follows_the_lifecycle(db_session, world, service, clock, current, operation):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    _set_status(db_session, appointment, current)
    if operation == "no_show":
        clock.set(at_clinic(MON_10))  # Slot has passed
    run = {
        "cancel": lambda: service.cancel(world.caller(world.receptionist), appointment.id),
        "no_show": lambda: service.mark_no_show(world.caller(world.receptionist), appointment.id),
        "complete": lambda: service.complete(world.caller(world.doctor), appointment.id),
    }[operation]
    target = {
        "cancel": AppointmentStatus.CANCELLED,
        "no_show": AppointmentStatus.NO_SHOW,
        "complete": AppointmentStatus.COMPLETED,
    }[operation]

    if can_transition(current, target):
        assert run().status == target
    else:
        refused(db_session, "not_booked", run)


def test_cancel_records_who_cancelled(db_session, world, service):
    mine = booked(db_session, world.patient, world.doctor, MON_9)
    theirs = booked(db_session, world.other_patient, world.doctor, MON_10)

    assert service.cancel(world.caller(world.patient), mine.id).cancelled_by == CancelledBy.PATIENT
    assert service.cancel(world.caller(world.receptionist), theirs.id).cancelled_by == CancelledBy.CLINIC


def test_only_the_appointments_doctor_completes_it(db_session, world, service):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)

    refused(db_session, "forbidden", lambda: service.complete(world.caller(world.other_doctor), appointment.id))
    refused(db_session, "forbidden", lambda: service.complete(world.caller(world.receptionist), appointment.id))
    assert service.complete(world.caller(world.doctor), appointment.id).status == AppointmentStatus.COMPLETED


# --- Access table over REST: every Role x every operation -------------------


def headers(token_verifier, who):
    user = getattr(who, "user", who)
    return token_verifier.headers(user.firebase_uid)


def test_admin_gets_403_on_every_appointment_endpoint(client, db_session, world, token_verifier, clock):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    h = headers(token_verifier, world.admin)
    calls = [
        ("get", "/appointments", None),
        ("get", f"/appointments/{appointment.id}", None),
        ("post", "/appointments", {"doctor_id": world.doctor.id, "slot_start": "2026-12-21T10:00:00", "patient_id": world.patient.id}),
        ("post", f"/appointments/{appointment.id}/reschedule", {"new_slot_start": "2026-12-28T09:00:00"}),
        ("post", f"/appointments/{appointment.id}/cancel", None),
        ("post", f"/appointments/{appointment.id}/no-show", None),
    ]
    before = snapshot(db_session)

    for method, url, body in calls:
        response = getattr(client, method)(url, headers=h, **({"json": body} if body else {}))
        assert response.status_code == 403, url
        assert response.json()["detail"] == "forbidden_role"
    assert snapshot(db_session) == before


def test_endpoints_need_a_sign_in(client):
    assert client.get("/appointments").status_code == 401
    assert client.post("/appointments", json={}).status_code == 401


def test_list_patient_sees_only_own(client, db_session, world, token_verifier, clock):
    mine = booked(db_session, world.patient, world.doctor, MON_9)
    booked(db_session, world.other_patient, world.doctor, MON_10)

    response = client.get("/appointments", headers=headers(token_verifier, world.patient))

    assert [a["id"] for a in response.json()] == [mine.id]


def test_list_patient_asking_for_another_patient_is_403(client, db_session, world, token_verifier, clock):
    response = client.get(
        "/appointments", params={"patient_id": world.other_patient.id}, headers=headers(token_verifier, world.patient)
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "forbidden"


@pytest.mark.parametrize("who", ["receptionist", "doctor"])
def test_list_staff_see_all(client, db_session, world, token_verifier, clock, who):
    booked(db_session, world.patient, world.doctor, MON_9)
    booked(db_session, world.other_patient, world.doctor, MON_10)

    response = client.get("/appointments", headers=headers(token_verifier, getattr(world, who)))

    assert len(response.json()) == 2


def test_list_filters(client, db_session, world, token_verifier, clock):
    first = booked(db_session, world.patient, world.doctor, MON_9)
    second = booked(db_session, world.other_patient, world.doctor, NEXT_MON_9)
    h = headers(token_verifier, world.receptionist)

    by_date = client.get("/appointments", params={"date_from": "2026-12-21", "date_to": "2026-12-21"}, headers=h).json()
    by_patient = client.get("/appointments", params={"patient_id": world.other_patient.id}, headers=h).json()
    by_status = client.get("/appointments", params={"status": "Cancelled"}, headers=h).json()

    assert [a["id"] for a in by_date] == [first.id]
    assert [a["id"] for a in by_patient] == [second.id]
    assert by_status == []


def test_get_one(client, db_session, world, token_verifier, clock):
    mine = booked(db_session, world.patient, world.doctor, MON_9)
    theirs = booked(db_session, world.other_patient, world.doctor, MON_10)

    assert client.get(f"/appointments/{mine.id}", headers=headers(token_verifier, world.patient)).status_code == 200
    hidden = client.get(f"/appointments/{theirs.id}", headers=headers(token_verifier, world.patient))
    assert hidden.status_code == 404
    assert hidden.json()["detail"] == "appointment_not_found"
    for who in ("receptionist", "doctor"):
        assert client.get(f"/appointments/{theirs.id}", headers=headers(token_verifier, getattr(world, who))).status_code == 200


def test_book_as_patient_for_self(client, db_session, world, token_verifier, clock):
    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2026-12-21T09:00:00"},
        headers=headers(token_verifier, world.patient),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["patient_id"] == world.patient.id
    assert body["status"] == "Booked"
    assert (body["slot_start"], body["slot_end"]) == ("2026-12-21T09:00:00", "2026-12-21T09:15:00")
    assert body["doctor_name"] == "Dr. Sara Khan"


def test_book_with_utc_offset_is_converted_to_clinic_time(client, db_session, world, token_verifier, clock):
    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2026-12-21T04:00:00Z"},  # 09:00 in Karachi
        headers=headers(token_verifier, world.patient),
    )

    assert response.json()["slot_start"] == "2026-12-21T09:00:00"


def test_patient_cannot_book_for_another_patient(client, db_session, world, token_verifier, clock):
    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2026-12-21T09:00:00", "patient_id": world.other_patient.id},
        headers=headers(token_verifier, world.patient),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "forbidden"
    assert snapshot(db_session) == []


def test_receptionist_books_for_any_patient(client, db_session, world, token_verifier, clock):
    walk_in = make_patient(db_session, name="Walk-in", with_user=False)
    db_session.commit()

    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2026-12-21T09:00:00", "patient_id": walk_in.id},
        headers=headers(token_verifier, world.receptionist),
    )

    assert response.status_code == 201
    assert response.json()["patient_id"] == walk_in.id


def test_receptionist_must_say_which_patient(client, db_session, world, token_verifier, clock):
    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2026-12-21T09:00:00"},
        headers=headers(token_verifier, world.receptionist),
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "patient_required"


def test_doctor_cannot_book(client, db_session, world, token_verifier, clock):
    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2026-12-21T09:00:00", "patient_id": world.patient.id},
        headers=headers(token_verifier, world.doctor),
    )

    assert response.status_code == 403
    assert snapshot(db_session) == []


def test_booking_rule_error_shape(client, db_session, world, token_verifier, clock):
    response = client.post(
        "/appointments",
        json={"doctor_id": world.doctor.id, "slot_start": "2027-01-04T09:00:00"},
        headers=headers(token_verifier, world.patient),
    )

    assert response.status_code == 422
    assert response.json() == {
        "detail": "slot_too_far_ahead",
        "message": "Appointments can be booked at most 14 days ahead.",
    }


@pytest.mark.parametrize(
    "who,own,expected",
    [
        ("patient", True, 200),
        ("patient", False, 404),
        ("receptionist", False, 200),
        ("doctor", False, 403),
    ],
)
def test_reschedule_access(client, db_session, world, token_verifier, clock, who, own, expected):
    owner = world.patient if own else world.other_patient
    appointment = booked(db_session, owner, world.doctor, MON_9)

    response = client.post(
        f"/appointments/{appointment.id}/reschedule",
        json={"new_slot_start": "2026-12-28T09:00:00"},
        headers=headers(token_verifier, getattr(world, who)),
    )

    assert response.status_code == expected
    if expected != 200:
        assert snapshot(db_session)[0][3] == MON_9


@pytest.mark.parametrize(
    "who,own,expected,cancelled_by",
    [
        ("patient", True, 200, "Patient"),
        ("patient", False, 404, None),
        ("receptionist", False, 200, "Clinic"),
        ("doctor", False, 403, None),
    ],
)
def test_cancel_access(client, db_session, world, token_verifier, clock, who, own, expected, cancelled_by):
    owner = world.patient if own else world.other_patient
    appointment = booked(db_session, owner, world.doctor, MON_9)

    response = client.post(f"/appointments/{appointment.id}/cancel", headers=headers(token_verifier, getattr(world, who)))

    assert response.status_code == expected
    if expected == 200:
        assert response.json()["status"] == "Cancelled"
        assert response.json()["cancelled_by"] == cancelled_by
    else:
        assert snapshot(db_session)[0][4] == AppointmentStatus.BOOKED


@pytest.mark.parametrize("who,expected", [("receptionist", 200), ("patient", 403), ("doctor", 403)])
def test_no_show_access(client, db_session, world, token_verifier, clock, who, expected):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)
    clock.set(at_clinic(MON_10))

    response = client.post(f"/appointments/{appointment.id}/no-show", headers=headers(token_verifier, getattr(world, who)))

    assert response.status_code == expected
    if expected == 200:
        assert response.json()["status"] == "No-show"


def test_no_show_before_slot_passed_over_rest(client, db_session, world, token_verifier, clock):
    appointment = booked(db_session, world.patient, world.doctor, MON_9)

    response = client.post(f"/appointments/{appointment.id}/no-show", headers=headers(token_verifier, world.receptionist))

    assert response.status_code == 422
    assert response.json()["detail"] == "slot_not_passed"


# --- Hooks (Activity Log MA-08, Notification Emails MA-09) ------------------


@dataclass
class RecordingHook:
    changes: list[AppointmentChange] = field(default_factory=list)
    refusals: list[RefusedChange] = field(default_factory=list)

    def changed(self, session, change):
        self.changes.append(change)
        session.add(ActivityLogEntry(user_id=change.caller.user_id, role=change.caller.role, action=change.action, result="ok"))

    def refused(self, session, refusal):
        self.refusals.append(refusal)
        session.add(
            ActivityLogEntry(user_id=refusal.caller.user_id, role=refusal.caller.role, action=refusal.action, result=refusal.error.code)
        )


def test_hooks_see_every_change_inside_its_transaction(db_session, world, clock):
    hook = RecordingHook()
    service = AppointmentService(db_session, clock, hooks=[hook])
    me = world.caller(world.patient)

    appointment = service.book(me, doctor_id=world.doctor.id, slot_start=MON_9)
    service.reschedule(me, appointment.id, new_slot_start=NEXT_MON_9)
    service.cancel(me, appointment.id)

    assert [c.action for c in hook.changes] == ["book", "reschedule", "cancel"]
    assert hook.changes[1].previous_slot_start == MON_9
    assert [e.action for e in db_session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id))] == [
        "book",
        "reschedule",
        "cancel",
    ]


def test_hooks_hear_about_refusals_and_appointments_stay_unchanged(db_session, world, clock):
    hook = RecordingHook()
    service = AppointmentService(db_session, clock, hooks=[hook])

    refused(db_session, "slot_too_far_ahead", lambda: service.book(world.caller(world.patient), doctor_id=world.doctor.id, slot_start=datetime(2027, 1, 4, 9)))

    assert hook.changes == []
    assert [(r.action, r.error.code) for r in hook.refusals] == [("book", "slot_too_far_ahead")]
    assert db_session.scalars(select(ActivityLogEntry)).one().result == "slot_too_far_ahead"


def test_app_passes_hooks_to_the_service(settings, token_verifier, db_session):
    from fastapi.testclient import TestClient

    from mediassist.main import create_app

    hook = RecordingHook()
    app = create_app(settings, token_verifier=token_verifier, appointment_hooks=[hook])
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    session = app.state.session_factory()
    doctor = make_doctor(session)
    patient = make_patient(session)
    session.commit()

    with TestClient(app) as client:
        response = client.post(
            "/appointments",
            json={"doctor_id": doctor.id, "slot_start": "2026-12-21T09:00:00"},
            headers=token_verifier.headers(patient.user.firebase_uid),
        )
    session.close()

    assert response.status_code == 201
    assert [c.action for c in hook.changes] == ["book"]
