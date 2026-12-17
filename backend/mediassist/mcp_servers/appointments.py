"""The MCP Appointments server (MA-16): the only way an agent touches Appointments.

Tools: list_doctors, check_slots, book_appointment, reschedule_appointment,
cancel_appointment, mark_no_show, list_appointments, get_appointment.

The server is built for one verified `Caller`, so a tool's schema has no identity or
Role argument for the model to fill in. Every tool goes through the Slot and
Appointment services (mediassist.slots, mediassist.appointments), so the booking
rules and the access table are the same as on the screens. A Patient who passes
another Patient's id is refused, or told the Appointment does not exist.

Each call writes exactly one Activity Log entry, with the tool's name as the action
(see mediassist.mcp_servers.base). A refusal comes back as an error result whose text
is {"error": "<rule code>", "message": "<plain English>"}, with the same codes as the
REST API.

All times are clinic wall-clock time, without an offset. A time with an offset is
converted to clinic time.
"""

from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Any

from fastapi import FastAPI
from mcp.types import ToolAnnotations
from sqlalchemy.orm import Session, sessionmaker

from mediassist.appointments import (
    AppointmentHook,
    AppointmentService,
    Caller,
    DoctorNotFound,
    Forbidden,
)
from mediassist.clock import ClinicClock
from mediassist.mcp_servers.base import CallerMCP, ToolCall, ToolRefusal, tool_hooks
from mediassist.models import Appointment, AppointmentStatus, Role
from mediassist.repositories import DoctorRepository
from mediassist.slots import SLOT_LENGTH, DateRange, booking_window, compute_slots

SERVER_NAME = "mediassist-appointments"

INSTRUCTIONS = (
    "Appointments at the clinic, for the signed-in user only. Times are clinic local time "
    "(YYYY-MM-DDTHH:MM). Slots are 15 minutes and can be booked up to 14 days ahead. "
    "A refused call returns {error, message}: tell the user the message."
)

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
_FINAL = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)


def appointment_dict(appointment: Appointment) -> dict[str, Any]:
    """What the model sees of an Appointment: no phone numbers or clinical text."""
    return {
        "id": appointment.id,
        "patient_id": appointment.patient_id,
        "patient_name": appointment.patient.name,
        "doctor_id": appointment.doctor_id,
        "doctor_name": appointment.doctor.name,
        "specialty": appointment.doctor.specialty,
        "slot_start": appointment.slot_start.isoformat(timespec="minutes"),
        "slot_end": (appointment.slot_start + SLOT_LENGTH).isoformat(timespec="minutes"),
        "status": appointment.status.value,
        "cancelled_by": appointment.cancelled_by.value if appointment.cancelled_by else None,
    }


def build_appointments_server(
    caller: Caller,
    *,
    session_factory: sessionmaker[Session],
    clock: Callable[[], ClinicClock],
    hooks: Sequence[AppointmentHook] = (),
) -> CallerMCP:
    """The Appointments server for one verified caller.

    `hooks` are the app's Appointment hooks (Notification Emails and so on). The
    Activity Log hook among them is dropped, because each tool call writes its own
    entry. `clock` is read on every call, so a replaced clock takes effect."""
    hooks = tool_hooks(hooks)
    server = CallerMCP(SERVER_NAME, caller, session_factory, instructions=INSTRUCTIONS)

    def wall_time(moment: datetime) -> datetime:
        return clock().to_clinic(moment) if moment.tzinfo is not None else moment

    def run(tool: str, args: dict, work: Callable[[Session, AppointmentService], dict]) -> dict[str, Any]:
        call = ToolCall(caller, tool, args)
        return call.run(
            session_factory,
            lambda session: work(session, AppointmentService(session, clock(), hooks=[call, *hooks])),
        )

    @server.tool(annotations=_READ)
    def list_doctors() -> dict[str, Any]:
        """The clinic's Doctors who take Appointments: id, name and specialty. Use the id
        in check_slots and book_appointment."""

        def work(session: Session, _service: AppointmentService) -> dict[str, Any]:
            if caller.role not in (Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR):
                raise Forbidden("Admins have no access to Appointments.")
            return {
                "doctors": [
                    {"id": d.id, "name": d.name, "specialty": d.specialty}
                    for d in DoctorRepository(session).list_active()
                ]
            }

        return run("list_doctors", {}, work)

    @server.tool(annotations=_READ)
    def check_slots(doctor_id: int, from_date: date | None = None, to_date: date | None = None) -> dict[str, Any]:
        """Free 15-minute Slots for one Doctor, in time order.

        from_date and to_date are clinic dates (YYYY-MM-DD), inclusive. Leave them out
        for the whole booking window (today to 14 days ahead)."""

        def work(session: Session, _service: AppointmentService) -> dict[str, Any]:
            if caller.role not in (Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR):
                raise Forbidden("Admins have no access to Appointments.")
            doctor = DoctorRepository(session).get(doctor_id)
            if doctor is None:
                raise DoctorNotFound()
            now = clock().now()
            window = booking_window(now.date())
            try:
                date_range = DateRange(from_date or window.start, to_date or window.end)
            except ValueError:
                raise ToolRefusal("invalid_date_range", "from_date must not be after to_date.") from None
            slots = compute_slots(session, doctor, date_range, now=now)
            return {
                "doctor_id": doctor.id,
                "doctor_name": doctor.name,
                "specialty": doctor.specialty,
                "from_date": date_range.start.isoformat(),
                "to_date": date_range.end.isoformat(),
                "slot_minutes": int(SLOT_LENGTH.total_seconds() // 60),
                "slots": [slot.start.isoformat(timespec="minutes") for slot in slots],
            }

        return run("check_slots", {"doctor_id": doctor_id, "from_date": from_date, "to_date": to_date}, work)

    @server.tool(annotations=_WRITE)
    def book_appointment(doctor_id: int, slot_start: datetime, patient_id: int | None = None) -> dict[str, Any]:
        """Book a free Slot with a Doctor.

        slot_start is the Slot's start in clinic time, from check_slots. A Patient
        always books for themselves and leaves patient_id out; a Receptionist must
        give the Patient's id."""
        args = {"doctor_id": doctor_id, "slot_start": slot_start, "patient_id": patient_id}
        return run(
            "book_appointment",
            args,
            lambda _session, service: appointment_dict(
                service.book(caller, doctor_id=doctor_id, slot_start=wall_time(slot_start), patient_id=patient_id)
            ),
        )

    @server.tool(annotations=_WRITE)
    def reschedule_appointment(appointment_id: int, new_slot_start: datetime) -> dict[str, Any]:
        """Move a Booked Appointment to another free Slot with the same Doctor, before
        its current Slot starts."""
        args = {"appointment_id": appointment_id, "new_slot_start": new_slot_start}
        return run(
            "reschedule_appointment",
            args,
            lambda _session, service: appointment_dict(
                service.reschedule(caller, appointment_id, new_slot_start=wall_time(new_slot_start))
            ),
        )

    @server.tool(annotations=_FINAL)
    def cancel_appointment(appointment_id: int) -> dict[str, Any]:
        """Cancel a Booked Appointment before its Slot starts. This cannot be undone."""
        return run(
            "cancel_appointment",
            {"appointment_id": appointment_id},
            lambda _session, service: appointment_dict(service.cancel(caller, appointment_id)),
        )

    @server.tool(annotations=_FINAL)
    def mark_no_show(appointment_id: int) -> dict[str, Any]:
        """Receptionists only: mark a Booked Appointment as No-show once its Slot has
        passed. This cannot be undone."""
        return run(
            "mark_no_show",
            {"appointment_id": appointment_id},
            lambda _session, service: appointment_dict(service.mark_no_show(caller, appointment_id)),
        )

    @server.tool(annotations=_READ)
    def list_appointments(
        patient_id: int | None = None,
        doctor_id: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        status: AppointmentStatus | None = None,
    ) -> dict[str, Any]:
        """Appointments the user may see, in time order. A Patient sees only their
        own. Dates are clinic dates (YYYY-MM-DD), inclusive."""
        args = {
            "patient_id": patient_id,
            "doctor_id": doctor_id,
            "date_from": date_from,
            "date_to": date_to,
            "status": status,
        }
        return run(
            "list_appointments",
            args,
            lambda _session, service: {
                "appointments": [
                    appointment_dict(a)
                    for a in service.list(
                        caller,
                        patient_id=patient_id,
                        doctor_id=doctor_id,
                        date_from=date_from,
                        date_to=date_to,
                        status=status,
                    )
                ]
            },
        )

    @server.tool(annotations=_READ)
    def get_appointment(appointment_id: int) -> dict[str, Any]:
        """One Appointment the user may see. A Patient is told another Patient's
        Appointment does not exist."""
        return run(
            "get_appointment",
            {"appointment_id": appointment_id},
            lambda _session, service: appointment_dict(service.get(caller, appointment_id)),
        )

    return server


def appointments_server_for(app: FastAPI, caller: Caller) -> CallerMCP:
    """The Appointments server for `caller`, wired to the app's database, clock and
    Appointment hooks. The chat (MA-18, MA-20) builds one per verified caller."""
    return build_appointments_server(
        caller,
        session_factory=app.state.session_factory,
        clock=lambda: app.state.clock,
        hooks=app.state.appointment_hooks,
    )
