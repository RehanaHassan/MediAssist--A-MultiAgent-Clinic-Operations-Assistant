"""Clinic set-up by the Admin (stories 53, 54, 58): Staff accounts, Doctors and their
Weekly Schedules, and deactivation. Admin only; the Admin never sees clinical
information or Patient contact details here (story 61).

Every change is one transaction and is recorded in the Activity Log (ids, Roles and
field names only, never passwords). Creating Staff creates the Firebase sign-in
first; if saving then fails, that sign-in is deleted again.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediassist.accounts import AccountService
from mediassist.activity_log import ActivityLog
from mediassist.appointments import AppointmentHook, AppointmentService, Caller
from mediassist.clock import ClinicClock
from mediassist.models import Appointment, Doctor, Role, User, WeeklyScheduleEntry
from mediassist.repositories import DoctorRepository, UserRepository
from mediassist.slots import SLOT_LENGTH

STAFF_ROLES = (Role.RECEPTIONIST, Role.DOCTOR)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SLOT_MINUTES = int(SLOT_LENGTH.total_seconds() // 60)


class StaffError(Exception):
    code = "staff_error"
    status = 400
    message = "The request could not be completed."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class AdminOnly(StaffError):
    code, status, message = "forbidden", 403, "Only the Admin sets up the Clinic."


class StaffNotFound(StaffError):
    code, status, message = "staff_not_found", 404, "No such Staff member."


class DoctorNotFound(StaffError):
    code, status, message = "doctor_not_found", 404, "No such Doctor."


class InvalidSchedule(StaffError):
    code, status = "invalid_schedule", 422


class NotStaff(StaffError):
    code, status, message = "not_staff", 409, "Only Receptionist and Doctor accounts are managed here."


class StaffEmailTaken(StaffError):
    code, status, message = "email_taken", 409, "A Staff member already uses that email."


# --- Weekly Schedule -------------------------------------------------------------


@dataclass(frozen=True)
class ScheduleBlock:
    weekday: int  # 0 = Monday ... 6 = Sunday
    start: time
    end: time


def validate_schedule(blocks: Sequence[ScheduleBlock]) -> list[ScheduleBlock]:
    """The blocks in order, or InvalidSchedule naming the first problem: a weekday
    outside 0-6, a start not before its end, a time off the 15-minute grid, or two
    blocks on one day that overlap (back-to-back is fine)."""
    for block in blocks:
        if not 0 <= block.weekday <= 6:
            raise InvalidSchedule("Each block needs a weekday from Monday to Sunday.")
        day = WEEKDAYS[block.weekday]
        for moment in (block.start, block.end):
            if moment.second or moment.microsecond or moment.minute % SLOT_MINUTES:
                raise InvalidSchedule(
                    f"{day}: {moment.strftime('%H:%M')} is not on the {SLOT_MINUTES}-minute grid "
                    "(use :00, :15, :30 or :45)."
                )
        if block.start >= block.end:
            raise InvalidSchedule(f"{day}: each block must start before it ends.")
    ordered = sorted(blocks, key=lambda b: (b.weekday, b.start))
    for earlier, later in zip(ordered, ordered[1:]):
        if earlier.weekday == later.weekday and later.start < earlier.end:
            raise InvalidSchedule(
                f"{WEEKDAYS[later.weekday]}: {earlier.start.strftime('%H:%M')}–{earlier.end.strftime('%H:%M')} and "
                f"{later.start.strftime('%H:%M')}–{later.end.strftime('%H:%M')} overlap."
            )
    return ordered


# --- Service ---------------------------------------------------------------------


@dataclass
class Deactivation:
    user: User
    cancelled: list[Appointment]


class StaffService:
    def __init__(
        self,
        session: Session,
        accounts: AccountService,
        clock: ClinicClock,
        hooks: Sequence[AppointmentHook] = (),
    ):
        self.session = session
        self.accounts = accounts
        self.users = UserRepository(session)
        self.doctors = DoctorRepository(session)
        self.appointments = AppointmentService(session, clock, hooks)

    # Staff ----------------------------------------------------------------------

    def list_staff(self, caller: Caller) -> Sequence[User]:
        """Every Receptionist, Doctor and Admin account, active first, then by Role and name."""
        _require_admin(caller)
        users = self.session.scalars(
            select(User).where(User.role.in_([Role.ADMIN, *STAFF_ROLES]))
        ).all()
        order = {Role.ADMIN: 0, Role.RECEPTIONIST: 1, Role.DOCTOR: 2}
        return sorted(users, key=lambda u: (not u.active, order[u.role], staff_name(u).lower()))

    def create_staff(
        self,
        caller: Caller,
        *,
        role: Role,
        name: str,
        email: str,
        password: str,
        specialty: str | None = None,
        schedule: Sequence[ScheduleBlock] = (),
    ) -> User:
        """A Receptionist or Doctor with a sign-in and the initial password the Admin chose.
        A Doctor also gets a Doctor record (and, optionally, a Weekly Schedule)."""
        _require_admin(caller)
        if role not in STAFF_ROLES:
            raise NotStaff()
        if role == Role.DOCTOR and not specialty:
            raise InvalidSchedule("A Doctor needs a specialty.")
        blocks = validate_schedule(schedule) if role == Role.DOCTOR else []
        email = email.strip().lower()
        if self.session.scalar(select(User.id).where(func.lower(User.email) == email)) is not None:
            raise StaffEmailTaken()

        uid = self.accounts.create(email, password, name)  # EmailTaken / AccountRejected pass through
        try:
            user = User(firebase_uid=uid, role=role, name=name, email=email)
            if role == Role.DOCTOR:
                user.doctor = Doctor(name=name, specialty=specialty)
                _replace_schedule(user.doctor, blocks)
            self.users.add(user)
            ActivityLog(self.session).record(
                caller.user_id,
                caller.role,
                "create_staff",
                {"user_id": user.id, "role": role, "doctor_id": user.doctor.id if user.doctor else None},
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            self.accounts.delete(uid)
            raise
        return user

    def deactivation_impact(self, caller: Caller, user_id: int) -> list[Appointment]:
        """What deactivating would cancel: a Doctor's Booked Appointments that have not started."""
        _require_admin(caller)
        user = self._staff(user_id)
        if user.doctor is None or not user.active:
            return []
        return list(self.appointments.clinic_cancellation_impact(doctor_id=user.doctor.id))

    def deactivate(self, caller: Caller, user_id: int) -> Deactivation:
        """The account stops working at once (every API call answers 403) and its sign-in
        is disabled. For a Doctor: no new Slots, and their upcoming Booked Appointments
        are Cancelled by the Clinic, emailed and listed for the Receptionist. Repeating
        it changes nothing."""
        _require_admin(caller)
        user = self._staff(user_id)
        if not user.active:
            return Deactivation(user, [])
        cancelled: list[Appointment] = []
        try:
            user.active = False
            if user.doctor is not None:
                user.doctor.active = False
                impact = self.appointments.clinic_cancellation_impact(doctor_id=user.doctor.id)
                cancelled = self.appointments.cancel_for_clinic(caller, impact)
            ActivityLog(self.session).record(
                caller.user_id,
                caller.role,
                "deactivate_staff",
                {
                    "user_id": user.id,
                    "role": user.role,
                    "doctor_id": user.doctor.id if user.doctor else None,
                    "appointments_cancelled": len(cancelled),
                },
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.accounts.disable(user.firebase_uid)
        return Deactivation(user, cancelled)

    # Doctors --------------------------------------------------------------------

    def doctor(self, caller: Caller, doctor_id: int) -> Doctor:
        _require_admin(caller)
        doctor = self.doctors.get(doctor_id)
        if doctor is None:
            raise DoctorNotFound()
        return doctor

    def update_doctor(self, caller: Caller, doctor_id: int, *, name: str, specialty: str) -> Doctor:
        doctor = self.doctor(caller, doctor_id)
        changed = [field for field, value in (("name", name), ("specialty", specialty)) if getattr(doctor, field) != value]
        doctor.name, doctor.specialty = name, specialty
        doctor.user.name = name
        ActivityLog(self.session).record(
            caller.user_id, caller.role, "update_doctor", f"doctor_id={doctor.id}|fields={','.join(changed) or 'none'}"
        )
        self.session.commit()
        return doctor

    def set_schedule(self, caller: Caller, doctor_id: int, blocks: Sequence[ScheduleBlock]) -> Doctor:
        """Replace the Doctor's whole Weekly Schedule. Free Slots follow at once.
        Appointments already Booked outside the new hours are kept."""
        doctor = self.doctor(caller, doctor_id)
        ordered = validate_schedule(blocks)
        _replace_schedule(doctor, ordered)
        ActivityLog(self.session).record(
            caller.user_id,
            caller.role,
            "set_schedule",
            {"doctor_id": doctor.id, "blocks": len(ordered), "weekdays": len({b.weekday for b in ordered})},
        )
        self.session.commit()
        return doctor

    def doctor_deactivation_impact(self, caller: Caller, doctor_id: int) -> list[Appointment]:
        return self.deactivation_impact(caller, self.doctor(caller, doctor_id).user_id)

    def deactivate_doctor(self, caller: Caller, doctor_id: int) -> Deactivation:
        return self.deactivate(caller, self.doctor(caller, doctor_id).user_id)

    # Helpers --------------------------------------------------------------------

    def _staff(self, user_id: int) -> User:
        user = self.users.get(user_id)
        if user is None or user.role == Role.PATIENT:
            raise StaffNotFound()
        if user.role not in STAFF_ROLES:
            raise NotStaff("The Admin account cannot be deactivated here.")
        return user


def staff_name(user: User) -> str:
    if user.doctor is not None:
        return user.doctor.name
    return user.name or ""


def _require_admin(caller: Caller) -> None:
    if caller.role != Role.ADMIN:
        raise AdminOnly()


def _replace_schedule(doctor: Doctor, blocks: Sequence[ScheduleBlock]) -> None:
    doctor.weekly_schedule.clear()
    for block in blocks:
        doctor.weekly_schedule.append(
            WeeklyScheduleEntry(weekday=block.weekday, start_time=block.start, end_time=block.end)
        )
