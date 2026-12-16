"""Slot computation (spec § Data: "Slots are computed ... never stored").

`compute_slots` is the one place that decides which Slots are free. The /slots
endpoint uses it now; the Appointment service (MA-07) and the MCP Appointments
server (MA-16) use it later, so every caller sees the same answer.

All times here are clinic wall-clock time, naive (see mediassist.clock).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from mediassist.models import AppointmentStatus, Doctor, Leave, WeeklyScheduleEntry
from mediassist.repositories import AppointmentRepository, LeaveRepository, WeeklyScheduleRepository

SLOT_LENGTH = timedelta(minutes=15)
BOOKING_WINDOW_DAYS = 14  # a Slot may be on any date from today to today + 14 days


@dataclass(frozen=True)
class DateRange:
    """Clinic dates, both ends inclusive."""

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise ValueError("start must not be after end")

    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]


@dataclass(frozen=True)
class Slot:
    start: datetime

    @property
    def end(self) -> datetime:
        return self.start + SLOT_LENGTH


def booking_window(today: date) -> DateRange:
    """The dates a Slot may fall on: today through today + 14 days."""
    return DateRange(today, today + timedelta(days=BOOKING_WINDOW_DAYS))


def scheduled_slot_starts(schedule: Sequence[WeeklyScheduleEntry], day: date) -> set[datetime]:
    """Every Slot start the Weekly Schedule gives on `day`, ignoring Leave and bookings.

    Only whole Slots count (a block ending at 12:50 has its last Slot at 12:30), and
    overlapping blocks give each Slot once.
    """
    starts: set[datetime] = set()
    for entry in schedule:
        if entry.weekday != day.weekday():
            continue
        slot_start = datetime.combine(day, entry.start_time)
        block_end = datetime.combine(day, entry.end_time)
        while slot_start + SLOT_LENGTH <= block_end:
            starts.add(slot_start)
            slot_start += SLOT_LENGTH
    return starts


def is_on_leave(leave: Sequence[Leave], day: date) -> bool:
    return any(entry.start_date <= day <= entry.end_date for entry in leave)


def compute_slots(session: Session, doctor: Doctor, date_range: DateRange, *, now: datetime) -> list[Slot]:
    """Free 15-minute Slots for `doctor` on the dates in `date_range`, in time order.

    A Slot is free when it lies in the Doctor's Weekly Schedule, is not on a date of
    Leave (the Doctor's own or clinic-wide), holds no Booked Appointment, starts after
    `now` and falls inside the booking window. Inactive Doctors have no Slots.

    `now` is clinic wall-clock time (ClinicClock.now()); "today" is derived from it.
    """
    if now.tzinfo is not None:
        raise ValueError("now must be clinic wall-clock time (naive)")
    if not doctor.active:
        return []

    window = booking_window(now.date())
    start = max(date_range.start, window.start)
    end = min(date_range.end, window.end)
    if start > end:
        return []
    dates = DateRange(start, end)

    schedule = WeeklyScheduleRepository(session).for_doctor(doctor.id)
    leave = LeaveRepository(session).overlapping(doctor.id, dates.start, dates.end)
    booked = {
        appointment.slot_start
        for appointment in AppointmentRepository(session).for_doctor_between(
            doctor.id,
            datetime.combine(dates.start, datetime.min.time()),
            datetime.combine(dates.end + timedelta(days=1), datetime.min.time()),
            statuses=[AppointmentStatus.BOOKED],
        )
    }

    starts: list[datetime] = []
    for day in dates.days():
        if is_on_leave(leave, day):
            continue
        starts.extend(s for s in scheduled_slot_starts(schedule, day) if s > now and s not in booked)

    return [Slot(start) for start in sorted(starts)]
