"""The Appointment service: the one place where Appointments change.

REST endpoints (mediassist.api.appointments) and, later, the MCP Appointments
server (MA-16) both call it, so the booking rules, the Appointment Status lifecycle
and the access table live here and nowhere else.

Every operation takes the caller's verified identity and Role (a `Caller`), which
the backend builds from the signed-in User, never from anything the client or the
model says. Each operation is one transaction: it commits on success and leaves
the database unchanged when it raises.

Access table (spec § Access table), Appointments column:

| Role         | read        | book / reschedule / cancel | No-show | Completed      |
|--------------|-------------|----------------------------|---------|----------------|
| Patient      | own only    | own only                   | no      | no             |
| Receptionist | all         | any Patient                | yes     | no             |
| Doctor       | all         | no                         | no      | own only       |
| Admin        | none        | no                         | no      | no             |

A Patient asking for another Patient's Appointment gets "not found", so the
response does not reveal that it exists.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mediassist.clock import ClinicClock
from mediassist.models import Appointment, AppointmentStatus, CancelledBy, Doctor, Patient, Role, User
from mediassist.repositories import (
    AppointmentRepository,
    DoctorRepository,
    LeaveRepository,
    PatientRepository,
    WeeklyScheduleRepository,
)
from mediassist.slots import SLOT_LENGTH, booking_window, is_on_leave, scheduled_slot_starts

# --- Caller -----------------------------------------------------------------


@dataclass(frozen=True)
class Caller:
    """Who is asking: injected by the backend from the verified sign-in."""

    user_id: int
    role: Role
    patient_id: int | None = None  # set for Patients
    doctor_id: int | None = None  # set for Doctors

    @classmethod
    def from_user(cls, user: User) -> "Caller":
        return cls(
            user_id=user.id,
            role=user.role,
            patient_id=user.patient.id if user.role == Role.PATIENT and user.patient else None,
            doctor_id=user.doctor.id if user.role == Role.DOCTOR and user.doctor else None,
        )


# --- Errors -----------------------------------------------------------------


class AppointmentError(Exception):
    """A refused operation. `code` is stable (the chat and screens switch on it);
    `message` is plain English the chat can translate; `status` is the HTTP status."""

    code: str = "appointment_error"
    status: int = 400
    message: str = "The Appointment could not be changed."

    def __init__(self, message: str | None = None):
        if message is not None:
            self.message = message
        super().__init__(self.message)


class Forbidden(AppointmentError):
    code, status, message = "forbidden", 403, "You are not allowed to do this."


class AppointmentNotFound(AppointmentError):
    code, status, message = "appointment_not_found", 404, "That Appointment does not exist."


class DoctorNotFound(AppointmentError):
    code, status, message = "doctor_not_found", 404, "That Doctor does not exist."


class PatientNotFound(AppointmentError):
    code, status, message = "patient_not_found", 404, "That Patient does not exist."


class ProfileIncomplete(AppointmentError):
    code, status, message = (
        "profile_incomplete",
        403,
        "Please complete your profile (name, phone, age and gender) before booking.",
    )


class PatientRequired(AppointmentError):
    code, status, message = "patient_required", 422, "Say which Patient the Appointment is for."


# Booking rules (stories 14-16), one error each.


class SlotTaken(AppointmentError):
    code, status, message = "slot_taken", 409, "That Slot is already booked. Please choose another time."


class SlotInPast(AppointmentError):
    code, status, message = "slot_in_past", 422, "That Slot is in the past. Please choose a later time."


class SlotTooFarAhead(AppointmentError):
    code, status, message = "slot_too_far_ahead", 422, "Appointments can be booked at most 14 days ahead."


class OutsideSchedule(AppointmentError):
    code, status, message = (
        "outside_schedule",
        422,
        "The Doctor does not see Patients at that time. Please choose one of the free Slots.",
    )


class DoctorOnLeave(AppointmentError):
    code, status, message = "doctor_on_leave", 422, "The Doctor is on Leave that day. Please choose another day."


class DoctorInactive(AppointmentError):
    code, status, message = "doctor_inactive", 422, "That Doctor is no longer taking Appointments."


class SameDoctorSameDay(AppointmentError):
    code, status, message = (
        "same_doctor_same_day",
        409,
        "The Patient already has a Booked Appointment with this Doctor that day.",
    )


class SameSlot(AppointmentError):
    code, status, message = "same_slot", 422, "The Appointment is already at that time."


class SlotStarted(AppointmentError):
    code, status, message = (
        "slot_started",
        422,
        "The Appointment's Slot has already started, so it can no longer be changed.",
    )


class NotBooked(AppointmentError):
    code, status, message = "not_booked", 409, "Only Booked Appointments can be changed."


class SlotNotPassed(AppointmentError):
    code, status, message = "slot_not_passed", 422, "No-show can only be marked after the Slot has passed."


# --- Status lifecycle -------------------------------------------------------

# Booked -> Cancelled | Completed | No-show. Nothing else, and nothing leaves a final status.
ALLOWED_TRANSITIONS: dict[AppointmentStatus, frozenset[AppointmentStatus]] = {
    AppointmentStatus.BOOKED: frozenset(
        {AppointmentStatus.CANCELLED, AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW}
    ),
    AppointmentStatus.CANCELLED: frozenset(),
    AppointmentStatus.COMPLETED: frozenset(),
    AppointmentStatus.NO_SHOW: frozenset(),
}


def can_transition(current: AppointmentStatus, new: AppointmentStatus) -> bool:
    return new in ALLOWED_TRANSITIONS[current]


def _transition(appointment: Appointment, new: AppointmentStatus) -> None:
    if not can_transition(appointment.status, new):
        raise NotBooked()
    appointment.status = new


# --- Hooks ------------------------------------------------------------------


@dataclass(frozen=True)
class AppointmentChange:
    """One successful change, passed to every hook inside the change's transaction."""

    action: str  # "book" | "reschedule" | "cancel" | "no_show" | "complete"
    caller: Caller
    appointment: Appointment
    previous_slot_start: datetime | None = None  # set for "reschedule"


@dataclass(frozen=True)
class RefusedChange:
    """One refused change, passed to every hook after the change was rolled back."""

    action: str
    caller: Caller
    error: AppointmentError
    args: dict = field(default_factory=dict)  # ids and times only, never clinical text


class AppointmentHook(Protocol):
    """Called on every change. MA-08 records Activity Log entries through this, and
    MA-09 queues Notification Emails. `changed` runs inside the change's transaction,
    so whatever it adds commits (or rolls back) with the change."""

    def changed(self, session: Session, change: AppointmentChange) -> None: ...

    def refused(self, session: Session, refusal: RefusedChange) -> None: ...


# --- Service ----------------------------------------------------------------


class AppointmentService:
    def __init__(self, session: Session, clock: ClinicClock, hooks: Sequence[AppointmentHook] = ()):
        self.session = session
        self.clock = clock
        self.hooks = tuple(hooks)
        self.appointments = AppointmentRepository(session)

    # Reads ------------------------------------------------------------------

    def get(self, caller: Caller, appointment_id: int) -> Appointment:
        self._require_read(caller)
        return self._visible(caller, appointment_id)

    def list(
        self,
        caller: Caller,
        *,
        patient_id: int | None = None,
        doctor_id: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        status: AppointmentStatus | None = None,
        cancelled_by: CancelledBy | None = None,
    ) -> Sequence[Appointment]:
        """Appointments the caller may see, filtered; dates are clinic dates, inclusive."""
        self._require_read(caller)
        if caller.role == Role.PATIENT:
            if patient_id is not None and patient_id != caller.patient_id:
                raise Forbidden("Patients can only see their own Appointments.")
            if caller.patient_id is None:
                return []
            patient_id = caller.patient_id
        return self.appointments.search(
            patient_id=patient_id,
            doctor_id=doctor_id,
            start=datetime.combine(date_from, datetime.min.time()) if date_from else None,
            end=datetime.combine(date_to + timedelta(days=1), datetime.min.time()) if date_to else None,
            status=status,
            cancelled_by=cancelled_by,
        )

    # Changes ----------------------------------------------------------------

    def book(self, caller: Caller, *, doctor_id: int, slot_start: datetime, patient_id: int | None = None) -> Appointment:
        args = {"doctor_id": doctor_id, "slot_start": slot_start.isoformat(), "patient_id": patient_id}

        def run() -> AppointmentChange:
            patient = self._patient_to_book_for(caller, patient_id)
            doctor = self._doctor(doctor_id)
            self._check_slot(doctor, patient, slot_start)
            appointment = Appointment(patient=patient, doctor=doctor, slot_start=slot_start)
            self.session.add(appointment)
            self._flush_slot()
            return AppointmentChange("book", caller, appointment)

        return self._run("book", caller, args, run)

    def reschedule(self, caller: Caller, appointment_id: int, *, new_slot_start: datetime) -> Appointment:
        args = {"appointment_id": appointment_id, "new_slot_start": new_slot_start.isoformat()}

        def run() -> AppointmentChange:
            self._require_change(caller)
            appointment = self._visible(caller, appointment_id)
            self._require_changeable(appointment)
            if new_slot_start == appointment.slot_start:
                raise SameSlot()
            self._check_slot(appointment.doctor, appointment.patient, new_slot_start, moving=appointment)
            previous = appointment.slot_start
            appointment.slot_start = new_slot_start
            self._flush_slot()
            return AppointmentChange("reschedule", caller, appointment, previous_slot_start=previous)

        return self._run("reschedule", caller, args, run)

    def cancel(self, caller: Caller, appointment_id: int) -> Appointment:
        """Cancelled by the Patient when the Patient cancels; by the Clinic otherwise."""

        def run() -> AppointmentChange:
            self._require_change(caller)
            appointment = self._visible(caller, appointment_id)
            self._require_changeable(appointment)
            _transition(appointment, AppointmentStatus.CANCELLED)
            appointment.cancelled_by = CancelledBy.PATIENT if caller.role == Role.PATIENT else CancelledBy.CLINIC
            self.session.flush()
            return AppointmentChange("cancel", caller, appointment)

        return self._run("cancel", caller, {"appointment_id": appointment_id}, run)

    def mark_no_show(self, caller: Caller, appointment_id: int) -> Appointment:
        """Receptionist only, and only once the Slot has passed (story 38)."""

        def run() -> AppointmentChange:
            if caller.role != Role.RECEPTIONIST:
                raise Forbidden("Only a Receptionist can mark a No-show.")
            appointment = self._visible(caller, appointment_id)
            if appointment.status != AppointmentStatus.BOOKED:
                raise NotBooked()
            if appointment.slot_start + SLOT_LENGTH > self.clock.now():
                raise SlotNotPassed()
            _transition(appointment, AppointmentStatus.NO_SHOW)
            self.session.flush()
            return AppointmentChange("no_show", caller, appointment)

        return self._run("no_show", caller, {"appointment_id": appointment_id}, run)

    def complete(
        self,
        caller: Caller,
        appointment_id: int,
        *,
        with_completion: Callable[[Appointment], None] | None = None,
    ) -> Appointment:
        """Booked -> Completed. Called when the Doctor saves the Visit Note (MA-14 / MA-23).

        `with_completion` runs inside the same transaction once the checks pass, so
        whatever it adds (the Visit Note) commits or rolls back with the change. It
        may raise an AppointmentError to refuse."""

        def run() -> AppointmentChange:
            if caller.role != Role.DOCTOR:
                raise Forbidden("Only the Appointment's Doctor can complete it.")
            appointment = self._visible(caller, appointment_id)
            if appointment.doctor_id != caller.doctor_id:
                raise Forbidden("Only the Appointment's Doctor can complete it.")
            _transition(appointment, AppointmentStatus.COMPLETED)
            if with_completion is not None:
                with_completion(appointment)
            self.session.flush()
            return AppointmentChange("complete", caller, appointment)

        return self._run("complete", caller, {"appointment_id": appointment_id}, run)

    # Clinic cancellations (Doctor deactivated in MA-12, Leave in MA-13) ------

    def clinic_cancellation_impact(
        self, *, doctor_id: int | None = None, date_from: date | None = None, date_to: date | None = None
    ) -> Sequence[Appointment]:
        """The Booked Appointments a Clinic decision would cancel: those whose Slot has
        not started, for one Doctor (or every Doctor), optionally within clinic dates."""
        now = self.clock.now()
        start = max(now, datetime.combine(date_from, datetime.min.time())) if date_from else now
        end = datetime.combine(date_to + timedelta(days=1), datetime.min.time()) if date_to else None
        return [
            a
            for a in self.appointments.search(
                doctor_id=doctor_id, start=start, end=end, status=AppointmentStatus.BOOKED
            )
            if a.slot_start > now
        ]

    def cancel_for_clinic(self, caller: Caller, appointments: Sequence[Appointment]) -> "list[Appointment]":
        """Cancel Booked Appointments for a Clinic reason, as Cancelled by Clinic.

        Admin only: the one place the Admin changes Appointments, and only as part of a
        set-up action. Runs inside the caller's transaction and does not commit, so the
        set-up change and every cancellation commit (or roll back) together. Each one
        goes through the hooks like any cancel: an Activity Log entry and a Cancelled
        email to the Patient. They then show on the Receptionist's "Cancelled by the
        Clinic" list. Nothing is rebooked automatically."""
        if caller.role != Role.ADMIN:
            raise Forbidden("Only the Admin cancels Appointments for the Clinic.")
        cancelled = []
        for appointment in appointments:
            if appointment.status != AppointmentStatus.BOOKED:
                continue
            _transition(appointment, AppointmentStatus.CANCELLED)
            appointment.cancelled_by = CancelledBy.CLINIC
            self.session.flush()
            change = AppointmentChange("cancel", caller, appointment)
            for hook in self.hooks:
                hook.changed(self.session, change)
            cancelled.append(appointment)
        return cancelled

    # Transaction and hooks --------------------------------------------------

    def _run(self, action: str, caller: Caller, args: dict, run) -> Appointment:
        try:
            if caller.role == Role.ADMIN:
                raise Forbidden("Admins have no access to Appointments.")
            change = run()
            for hook in self.hooks:
                hook.changed(self.session, change)
            self.session.commit()
            return change.appointment
        except AppointmentError as error:
            self.session.rollback()
            if self.hooks:
                refusal = RefusedChange(action, caller, error, args)
                for hook in self.hooks:
                    hook.refused(self.session, refusal)
                self.session.commit()
            raise
        except Exception:
            self.session.rollback()
            raise

    def _flush_slot(self) -> None:
        """Flush, turning the database's one-Booked-per-Slot index into SlotTaken.

        The check in _check_slot catches the normal case; this catches two requests
        racing for the same Slot (the loser's insert or update hits the unique index).
        """
        try:
            self.session.flush()
        except IntegrityError as exc:
            # SQLite names the columns of uq_appointment_booked_slot, not the index.
            if "appointments.doctor_id, appointments.slot_start" in str(exc.orig):
                raise SlotTaken() from None
            raise

    # Access -----------------------------------------------------------------

    @staticmethod
    def _require_read(caller: Caller) -> None:
        if caller.role == Role.ADMIN:
            raise Forbidden("Admins have no access to Appointments.")

    @staticmethod
    def _require_change(caller: Caller) -> None:
        if caller.role not in (Role.PATIENT, Role.RECEPTIONIST):
            raise Forbidden("Only Patients and Receptionists can book, reschedule or cancel Appointments.")

    def _visible(self, caller: Caller, appointment_id: int) -> Appointment:
        """The Appointment, if the caller may see it. Another Patient's is "not found"."""
        appointment = self.appointments.get(appointment_id)
        if appointment is None:
            raise AppointmentNotFound()
        if caller.role == Role.PATIENT and appointment.patient_id != caller.patient_id:
            raise AppointmentNotFound()
        return appointment

    def _patient_to_book_for(self, caller: Caller, patient_id: int | None) -> Patient:
        self._require_change(caller)
        if caller.role == Role.PATIENT:
            if caller.patient_id is None:
                raise ProfileIncomplete()
            if patient_id is not None and patient_id != caller.patient_id:
                raise Forbidden("Patients can only book for themselves.")
            patient_id = caller.patient_id
        if patient_id is None:
            raise PatientRequired()
        patient = PatientRepository(self.session).get(patient_id)
        if patient is None:
            raise PatientNotFound()
        if caller.role == Role.PATIENT and not patient.profile_complete:
            raise ProfileIncomplete()  # story 5: contact details first
        return patient

    def _doctor(self, doctor_id: int) -> Doctor:
        doctor = DoctorRepository(self.session).get(doctor_id)
        if doctor is None:
            raise DoctorNotFound()
        return doctor

    # Booking rules ----------------------------------------------------------

    def _require_changeable(self, appointment: Appointment) -> None:
        """Only Booked Appointments change, and only before their Slot starts."""
        if appointment.status != AppointmentStatus.BOOKED:
            raise NotBooked()
        if appointment.slot_start <= self.clock.now():
            raise SlotStarted()

    def _check_slot(
        self, doctor: Doctor, patient: Patient, slot_start: datetime, *, moving: Appointment | None = None
    ) -> None:
        """Raise the first booking rule `slot_start` breaks. `moving` is the Appointment
        being rescheduled, which must not count against itself."""
        if slot_start.tzinfo is not None:
            raise ValueError("slot_start must be clinic wall-clock time (naive)")
        now = self.clock.now()
        day = slot_start.date()

        if not doctor.active:
            raise DoctorInactive()
        if slot_start <= now:
            raise SlotInPast()
        if day > booking_window(now.date()).end:
            raise SlotTooFarAhead()
        if is_on_leave(LeaveRepository(self.session).overlapping(doctor.id, day, day), day):
            raise DoctorOnLeave()
        if slot_start not in scheduled_slot_starts(WeeklyScheduleRepository(self.session).for_doctor(doctor.id), day):
            raise OutsideSchedule()

        holder = self.appointments.booked_at(doctor.id, slot_start)
        if holder is not None and holder is not moving:
            raise SlotTaken()

        same_day = [
            a
            for a in self.appointments.for_patient_doctor_on(patient.id, doctor.id, day)
            if a.status == AppointmentStatus.BOOKED and a is not moving
        ]
        if same_day:
            raise SameDoctorSameDay()
