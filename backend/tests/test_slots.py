"""MA-06: slot computation and the /doctors and /slots endpoints.

The clock is fixed at Thursday 17 Dec 2026, 08:00 in Karachi (UTC+5), so the booking
window is 17 Dec to 31 Dec. The factory Doctor works Mondays 09:00-13:00; the
Mondays in the window are 21 and 28 Dec.
"""

from datetime import date, datetime, time, timezone

import pytest

from mediassist.models import AppointmentStatus, CancelledBy, Leave, Role, WeeklyScheduleEntry
from mediassist.slots import DateRange, compute_slots
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

MONDAY = date(2026, 12, 21)
NEXT_MONDAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 17, 8, 0)  # clinic wall-clock time
NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)


@pytest.fixture
def clock(app) -> FixedClock:
    fixed = FixedClock("Asia/Karachi", NOW_UTC)
    app.state.clock = fixed
    return fixed


def slots_on(session, doctor, day: date, now: datetime = NOW) -> list[datetime]:
    return [slot.start for slot in compute_slots(session, doctor, DateRange(day, day), now=now)]


def work_every_day(doctor, start: time = time(9), end: time = time(10)) -> None:
    doctor.weekly_schedule.clear()
    for weekday in range(7):
        doctor.weekly_schedule.append(WeeklyScheduleEntry(weekday=weekday, start_time=start, end_time=end))


# --- Weekly Schedule splitting ------------------------------------------------


def test_doctor_working_9_to_13_on_monday_has_16_slots(db_session):
    doctor = make_doctor(db_session)

    slots = compute_slots(db_session, doctor, DateRange(MONDAY, MONDAY), now=NOW)

    assert len(slots) == 16
    assert slots[0].start == datetime(2026, 12, 21, 9, 0)
    assert slots[0].end == datetime(2026, 12, 21, 9, 15)
    assert slots[-1].start == datetime(2026, 12, 21, 12, 45)
    assert slots[-1].end == datetime(2026, 12, 21, 13, 0)


def test_no_slots_on_days_outside_the_weekly_schedule(db_session):
    doctor = make_doctor(db_session)  # Mondays only

    assert slots_on(db_session, doctor, date(2026, 12, 22)) == []


def test_only_whole_slots_fit_in_a_block(db_session):
    doctor = make_doctor(db_session)
    doctor.weekly_schedule[0].end_time = time(10, 10)
    db_session.flush()

    assert slots_on(db_session, doctor, MONDAY)[-1] == datetime(2026, 12, 21, 9, 45)
    assert len(slots_on(db_session, doctor, MONDAY)) == 4


def test_several_blocks_on_one_day(db_session):
    doctor = make_doctor(db_session)
    doctor.weekly_schedule.append(WeeklyScheduleEntry(weekday=0, start_time=time(17), end_time=time(18)))
    db_session.flush()

    slots = slots_on(db_session, doctor, MONDAY)

    assert len(slots) == 16 + 4
    assert datetime(2026, 12, 21, 13, 0) not in slots
    assert datetime(2026, 12, 21, 17, 0) in slots


def test_overlapping_blocks_give_each_slot_once(db_session):
    doctor = make_doctor(db_session)
    doctor.weekly_schedule.append(WeeklyScheduleEntry(weekday=0, start_time=time(12), end_time=time(14)))
    db_session.flush()

    slots = slots_on(db_session, doctor, MONDAY)

    assert len(slots) == len(set(slots)) == 20  # 09:00-14:00
    assert slots == sorted(slots)


def test_range_covers_every_matching_weekday(db_session):
    doctor = make_doctor(db_session)

    slots = compute_slots(db_session, doctor, DateRange(MONDAY, NEXT_MONDAY), now=NOW)

    assert {slot.start.date() for slot in slots} == {MONDAY, NEXT_MONDAY}
    assert len(slots) == 32


def test_inactive_doctor_has_no_slots(db_session):
    doctor = make_doctor(db_session)
    doctor.active = False
    db_session.flush()

    assert slots_on(db_session, doctor, MONDAY) == []


def test_date_range_rejects_start_after_end():
    with pytest.raises(ValueError):
        DateRange(NEXT_MONDAY, MONDAY)


def test_now_must_be_wall_clock_time(db_session):
    doctor = make_doctor(db_session)

    with pytest.raises(ValueError):
        compute_slots(db_session, doctor, DateRange(MONDAY, MONDAY), now=NOW_UTC)


# --- Leave --------------------------------------------------------------------


def test_doctor_leave_removes_their_slots(db_session):
    doctor = make_doctor(db_session)
    db_session.add(Leave(doctor=doctor, start_date=MONDAY, end_date=MONDAY, reason="Conference"))
    db_session.flush()

    slots = compute_slots(db_session, doctor, DateRange(MONDAY, NEXT_MONDAY), now=NOW)

    assert {slot.start.date() for slot in slots} == {NEXT_MONDAY}


def test_leave_spanning_several_days_removes_each_day(db_session):
    doctor = make_doctor(db_session)
    db_session.add(Leave(doctor=doctor, start_date=date(2026, 12, 19), end_date=date(2026, 12, 29)))
    db_session.flush()

    assert compute_slots(db_session, doctor, DateRange(MONDAY, NEXT_MONDAY), now=NOW) == []


def test_another_doctors_leave_does_not_affect_this_doctor(db_session):
    doctor = make_doctor(db_session)
    other = make_doctor(db_session, name="Dr. Bilal Ahmed")
    db_session.add(Leave(doctor=other, start_date=MONDAY, end_date=MONDAY))
    db_session.flush()

    assert len(slots_on(db_session, doctor, MONDAY)) == 16
    assert slots_on(db_session, other, MONDAY) == []


def test_clinic_wide_leave_removes_every_doctors_slots(db_session):
    doctor = make_doctor(db_session)
    other = make_doctor(db_session, name="Dr. Bilal Ahmed")
    db_session.add(Leave(doctor=None, start_date=MONDAY, end_date=MONDAY, reason="Public holiday"))
    db_session.flush()

    assert slots_on(db_session, doctor, MONDAY) == []
    assert slots_on(db_session, other, MONDAY) == []
    assert len(slots_on(db_session, doctor, NEXT_MONDAY)) == 16


# --- Booked Appointments ------------------------------------------------------


def test_booked_slot_is_not_returned(db_session):
    doctor = make_doctor(db_session)
    make_appointment(db_session, make_patient(db_session), doctor, datetime(2026, 12, 21, 9, 30))

    slots = slots_on(db_session, doctor, MONDAY)

    assert len(slots) == 15
    assert datetime(2026, 12, 21, 9, 30) not in slots


def test_cancelled_appointment_frees_its_slot(db_session):
    doctor = make_doctor(db_session)
    appointment = make_appointment(db_session, make_patient(db_session), doctor, datetime(2026, 12, 21, 9, 30))
    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancelled_by = CancelledBy.PATIENT
    db_session.flush()

    assert datetime(2026, 12, 21, 9, 30) in slots_on(db_session, doctor, MONDAY)


def test_another_doctors_booking_does_not_take_this_doctors_slot(db_session):
    doctor = make_doctor(db_session)
    other = make_doctor(db_session, name="Dr. Bilal Ahmed")
    make_appointment(db_session, make_patient(db_session), other, datetime(2026, 12, 21, 9, 30))

    assert datetime(2026, 12, 21, 9, 30) in slots_on(db_session, doctor, MONDAY)


# --- Past Slots and the 14-day window -----------------------------------------


def test_past_slots_today_are_not_returned(db_session):
    doctor = make_doctor(db_session)
    now = datetime(2026, 12, 21, 10, 0)  # Monday, mid-morning

    slots = slots_on(db_session, doctor, MONDAY, now=now)

    # The 10:00 Slot has started, so the first free one is 10:15.
    assert slots[0] == datetime(2026, 12, 21, 10, 15)
    assert len(slots) == 11


def test_past_dates_are_not_returned(db_session):
    doctor = make_doctor(db_session)

    assert slots_on(db_session, doctor, date(2026, 12, 14)) == []  # last Monday


def test_window_ends_14_days_after_today(db_session):
    doctor = make_doctor(db_session)
    work_every_day(doctor)
    db_session.flush()

    slots = compute_slots(db_session, doctor, DateRange(date(2026, 12, 1), date(2027, 1, 31)), now=NOW)

    days = sorted({slot.start.date() for slot in slots})
    assert days[0] == date(2026, 12, 17)  # today
    assert days[-1] == date(2026, 12, 31)  # today + 14
    assert len(days) == 15


def test_range_entirely_beyond_the_window_is_empty(db_session):
    doctor = make_doctor(db_session)

    assert slots_on(db_session, doctor, date(2027, 1, 4)) == []  # a Monday 18 days ahead


# --- Timezone boundaries around midnight (Asia/Karachi, UTC+5) ----------------


def test_just_after_clinic_midnight_today_is_the_new_clinic_date(db_session):
    doctor = make_doctor(db_session)
    clock = FixedClock("Asia/Karachi", datetime(2026, 12, 20, 19, 30, tzinfo=timezone.utc))
    now = clock.now()  # Monday 21 Dec, 00:30 in Karachi, though still Sunday in UTC

    assert now == datetime(2026, 12, 21, 0, 30)
    # All of Monday's Slots are still ahead, and the window now reaches Monday 4 Jan.
    assert len(slots_on(db_session, doctor, MONDAY, now=now)) == 16
    assert len(slots_on(db_session, doctor, date(2027, 1, 4), now=now)) == 16


def test_just_before_clinic_midnight_the_window_has_not_moved(db_session):
    doctor = make_doctor(db_session)
    clock = FixedClock("Asia/Karachi", datetime(2026, 12, 20, 18, 59, tzinfo=timezone.utc))
    now = clock.now()  # Sunday 20 Dec, 23:59 in Karachi

    assert now == datetime(2026, 12, 20, 23, 59)
    assert slots_on(db_session, doctor, date(2027, 1, 4), now=now) == []  # 15 days ahead
    assert len(slots_on(db_session, doctor, MONDAY, now=now)) == 16


def test_late_evening_schedule_ending_at_midnight(db_session):
    doctor = make_doctor(db_session)
    doctor.weekly_schedule.append(WeeklyScheduleEntry(weekday=0, start_time=time(23), end_time=time(23, 59)))
    db_session.flush()

    slots = slots_on(db_session, doctor, MONDAY)

    # 23:00-23:59 holds three whole Slots; none spills into Tuesday.
    assert slots[-3:] == [datetime(2026, 12, 21, 23, m) for m in (0, 15, 30)]
    assert all(slot.date() == MONDAY for slot in slots)


# --- GET /doctors -------------------------------------------------------------


def test_doctors_lists_active_doctors_with_specialty(client, db_session, token_verifier):
    sara = make_doctor(db_session)
    bilal = make_doctor(db_session, name="Dr. Bilal Ahmed", specialty="Paediatrician")
    bilal.active = False
    patient = make_patient(db_session)
    db_session.commit()

    response = client.get("/doctors", headers=token_verifier.headers(patient.user.firebase_uid))

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": sara.id,
            "name": "Dr. Sara Khan",
            "specialty": "General Physician",
            "active": True,
            "schedule": [{"weekday": 0, "start": "09:00:00", "end": "13:00:00"}],
        }
    ]


@pytest.mark.parametrize("role", list(Role))
def test_doctors_is_open_to_every_role(client, db_session, token_verifier, role):
    make_doctor(db_session)
    user = make_user(db_session, role)
    db_session.commit()

    assert client.get("/doctors", headers=token_verifier.headers(user.firebase_uid)).status_code == 200


def test_doctors_without_token_is_401(client):
    assert client.get("/doctors").status_code == 401


# --- GET /slots ---------------------------------------------------------------


def test_slots_endpoint_returns_free_slots(client, db_session, token_verifier, clock):
    doctor = make_doctor(db_session)
    patient = make_patient(db_session)
    make_appointment(db_session, patient, doctor, datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    response = client.get(
        "/slots",
        params={"doctor_id": doctor.id, "from": "2026-12-21", "to": "2026-12-21"},
        headers=token_verifier.headers(patient.user.firebase_uid),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["doctor_id"] == doctor.id
    assert body["timezone"] == "Asia/Karachi"
    assert body["from_date"] == "2026-12-21"
    assert body["to_date"] == "2026-12-21"
    assert len(body["slots"]) == 15
    assert body["slots"][0] == {"start": "2026-12-21T09:15:00", "end": "2026-12-21T09:30:00"}


def test_slots_endpoint_defaults_to_the_booking_window(client, db_session, token_verifier, clock):
    doctor = make_doctor(db_session)
    user = make_user(db_session, Role.RECEPTIONIST)
    db_session.commit()

    response = client.get("/slots", params={"doctor_id": doctor.id}, headers=token_verifier.headers(user.firebase_uid))

    body = response.json()
    assert (body["from_date"], body["to_date"]) == ("2026-12-17", "2026-12-31")
    assert len(body["slots"]) == 32  # Mondays 21 and 28 Dec


@pytest.mark.parametrize("role", [Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR])
def test_slots_endpoint_is_open_to_patients_and_staff(client, db_session, token_verifier, clock, role):
    doctor = make_doctor(db_session)
    user = make_user(db_session, role)
    db_session.commit()

    response = client.get("/slots", params={"doctor_id": doctor.id}, headers=token_verifier.headers(user.firebase_uid))

    assert response.status_code == 200


def test_slots_endpoint_is_forbidden_to_admin(client, db_session, token_verifier, clock):
    doctor = make_doctor(db_session)
    admin = make_user(db_session, Role.ADMIN)
    db_session.commit()

    response = client.get("/slots", params={"doctor_id": doctor.id}, headers=token_verifier.headers(admin.firebase_uid))

    assert response.status_code == 403
    assert response.json()["detail"] == "forbidden_role"


def test_slots_endpoint_without_token_is_401(client):
    assert client.get("/slots", params={"doctor_id": 1}).status_code == 401


def test_slots_endpoint_unknown_doctor_is_404(client, db_session, token_verifier, clock):
    patient = make_patient(db_session)
    db_session.commit()

    response = client.get("/slots", params={"doctor_id": 999}, headers=token_verifier.headers(patient.user.firebase_uid))

    assert response.status_code == 404
    assert response.json()["detail"] == "doctor_not_found"


def test_slots_endpoint_inactive_doctor_has_no_slots(client, db_session, token_verifier, clock):
    doctor = make_doctor(db_session)
    doctor.active = False
    patient = make_patient(db_session)
    db_session.commit()

    response = client.get("/slots", params={"doctor_id": doctor.id}, headers=token_verifier.headers(patient.user.firebase_uid))

    assert response.status_code == 200
    assert response.json()["slots"] == []


def test_slots_endpoint_rejects_from_after_to(client, db_session, token_verifier, clock):
    doctor = make_doctor(db_session)
    patient = make_patient(db_session)
    db_session.commit()

    response = client.get(
        "/slots",
        params={"doctor_id": doctor.id, "from": "2026-12-28", "to": "2026-12-21"},
        headers=token_verifier.headers(patient.user.firebase_uid),
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_date_range"


def test_slots_endpoint_never_returns_past_or_far_future_slots(client, db_session, token_verifier, clock):
    doctor = make_doctor(db_session)
    patient = make_patient(db_session)
    db_session.commit()

    response = client.get(
        "/slots",
        params={"doctor_id": doctor.id, "from": "2026-12-01", "to": "2027-01-31"},
        headers=token_verifier.headers(patient.user.firebase_uid),
    )

    days = {slot["start"][:10] for slot in response.json()["slots"]}
    assert days == {"2026-12-21", "2026-12-28"}


# --- GET /clinic --------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
def test_clinic_gives_contact_and_clinic_time_to_every_role(client, db_session, token_verifier, clock, role):
    user = make_user(db_session, role)
    db_session.commit()

    response = client.get("/clinic", headers=token_verifier.headers(user.firebase_uid))

    assert response.status_code == 200
    assert response.json() == {
        "name": "MediAssist Clinic",
        "phone": "+92 300 0000000",
        "timezone": "Asia/Karachi",
        "now": "2026-12-17T08:00:00",
        "today": "2026-12-17",
        "booking_window_days": 14,
    }


def test_clinic_today_is_the_clinic_date_after_midnight(client, db_session, token_verifier, clock):
    user = make_user(db_session, Role.PATIENT)
    db_session.commit()
    clock.set(datetime(2026, 12, 20, 19, 30, tzinfo=timezone.utc))  # 00:30 Mon in Karachi

    body = client.get("/clinic", headers=token_verifier.headers(user.firebase_uid)).json()

    assert (body["today"], body["now"]) == ("2026-12-21", "2026-12-21T00:30:00")


def test_clinic_needs_a_sign_in(client):
    assert client.get("/clinic").status_code == 401
