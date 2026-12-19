"""Leave and clinic holidays, set by the Admin (stories 21, 55, 56, 57).

Leave is a date range (clinic dates, inclusive) for one Doctor, or for every Doctor
when no Doctor is given (a clinic-wide holiday). Slots on those days disappear and
booking them is refused (mediassist.slots, MA-07).

Saving Leave is one transaction: the Leave, then every Booked Appointment inside it
Cancelled by the Clinic through AppointmentService.cancel_for_clinic (each gets a
Cancelled email and an Activity Log entry from the hooks), then an `add_leave` entry.
They then show on the Receptionist's "Cancelled by the Clinic" list. Nothing is
rebooked automatically, and deleting Leave does not restore cancelled Appointments.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLog
from mediassist.appointments import AppointmentHook, AppointmentService, Caller
from mediassist.clock import ClinicClock
from mediassist.models import Appointment, Doctor, Leave, Role
from mediassist.repositories import DoctorRepository, LeaveRepository

MAX_LEAVE_DAYS = 366
MAX_REASON_LENGTH = 200


class LeaveError(Exception):
    code = "leave_error"
    status = 400
    message = "The request could not be completed."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class LeaveForbidden(LeaveError):
    code, status, message = "forbidden", 403, "Only the Admin sets Leave."


class LeaveNotFound(LeaveError):
    code, status, message = "leave_not_found", 404, "No such Leave."


class LeaveDoctorNotFound(LeaveError):
    code, status, message = "doctor_not_found", 404, "No such Doctor."


class InvalidLeave(LeaveError):
    code, status = "invalid_leave", 422


class LeaveOverlaps(LeaveError):
    """Two Leave entries for the same Doctor (or two clinic holidays) on one day: the
    list would show both, and removing one would quietly leave the other in force."""

    code, status = "leave_overlaps", 409


@dataclass(frozen=True)
class LeaveRequest:
    doctor_id: int | None  # None = every Doctor (clinic-wide holiday)
    start_date: date
    end_date: date
    reason: str = ""


@dataclass
class AddedLeave:
    leave: Leave
    cancelled: list[Appointment]


class LeaveService:
    def __init__(self, session: Session, clock: ClinicClock, hooks: Sequence[AppointmentHook] = ()):
        self.session = session
        self.clock = clock
        self.leave = LeaveRepository(session)
        self.doctors = DoctorRepository(session)
        self.appointments = AppointmentService(session, clock, hooks)

    def list_leave(self, caller: Caller, *, include_past: bool = False) -> Sequence[Leave]:
        """Leave in date order; by default only Leave that has not ended."""
        _require_admin(caller)
        query = select(Leave).order_by(Leave.start_date, Leave.id)
        if not include_past:
            query = query.where(Leave.end_date >= self.clock.today())
        return self.session.scalars(query).all()

    def preview(self, caller: Caller, request: LeaveRequest) -> list[Appointment]:
        """The Booked Appointments saving this Leave would cancel: exactly those inside
        the range, for that Doctor or every Doctor, whose Slot has not started."""
        _require_admin(caller)
        self._check(request)
        return list(
            self.appointments.clinic_cancellation_impact(
                doctor_id=request.doctor_id, date_from=request.start_date, date_to=request.end_date
            )
        )

    def add_leave(self, caller: Caller, request: LeaveRequest) -> AddedLeave:
        _require_admin(caller)
        self._check(request)
        try:
            leave = self.leave.add(
                Leave(
                    doctor_id=request.doctor_id,
                    start_date=request.start_date,
                    end_date=request.end_date,
                    reason=request.reason,
                )
            )
            impact = self.appointments.clinic_cancellation_impact(
                doctor_id=request.doctor_id, date_from=request.start_date, date_to=request.end_date
            )
            cancelled = self.appointments.cancel_for_clinic(caller, impact)
            ActivityLog(self.session).record(
                caller.user_id,
                caller.role,
                "add_leave",
                {
                    "leave_id": leave.id,
                    "doctor_id": request.doctor_id if request.doctor_id is not None else "all",
                    "start_date": request.start_date,
                    "end_date": request.end_date,
                    "appointments_cancelled": len(cancelled),
                },
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return AddedLeave(leave, cancelled)

    def delete_leave(self, caller: Caller, leave_id: int) -> None:
        """Remove Leave: its days are bookable again. Appointments it cancelled stay cancelled."""
        _require_admin(caller)
        leave = self.leave.get(leave_id)
        if leave is None:
            raise LeaveNotFound()
        summary = {
            "leave_id": leave.id,
            "doctor_id": leave.doctor_id if leave.doctor_id is not None else "all",
            "start_date": leave.start_date,
            "end_date": leave.end_date,
        }
        self.leave.delete(leave)
        ActivityLog(self.session).record(caller.user_id, caller.role, "delete_leave", summary)
        self.session.commit()

    def _check(self, request: LeaveRequest) -> None:
        if request.start_date > request.end_date:
            raise InvalidLeave("The first day of Leave must not be after the last day.")
        if request.end_date < self.clock.today():
            raise InvalidLeave("That Leave is entirely in the past.")
        if request.end_date - request.start_date >= timedelta(days=MAX_LEAVE_DAYS):
            raise InvalidLeave(f"Leave can be at most {MAX_LEAVE_DAYS} days long.")
        if len(request.reason) > MAX_REASON_LENGTH:
            raise InvalidLeave(f"Keep the reason under {MAX_REASON_LENGTH} characters.")
        if request.doctor_id is not None:
            doctor: Doctor | None = self.doctors.get(request.doctor_id)
            if doctor is None or not doctor.active:
                raise LeaveDoctorNotFound()
        self._check_overlap(request)

    def _check_overlap(self, request: LeaveRequest) -> None:
        who = Leave.doctor_id.is_(None) if request.doctor_id is None else Leave.doctor_id == request.doctor_id
        existing = self.session.scalars(
            select(Leave)
            .where(who, Leave.start_date <= request.end_date, Leave.end_date >= request.start_date)
            .order_by(Leave.start_date)
        ).first()
        if existing is None:
            return
        days = _days(max(existing.start_date, request.start_date), min(existing.end_date, request.end_date))
        if existing.doctor is None:
            raise LeaveOverlaps(f"There is already a clinic holiday {days}. Change or remove it first.")
        raise LeaveOverlaps(f"{existing.doctor.name} already has Leave {days}. Change or remove that Leave first.")


def _day(day: date) -> str:
    return f"{day:%A}, {day.day} {day:%B %Y}"


def _days(first: date, last: date) -> str:
    return f"on {_day(first)}" if first == last else f"from {_day(first)} to {_day(last)}"


def _require_admin(caller: Caller) -> None:
    if caller.role != Role.ADMIN:
        raise LeaveForbidden()
