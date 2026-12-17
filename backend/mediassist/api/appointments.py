"""Appointments over REST. Every rule lives in mediassist.appointments; this only
translates HTTP to service calls.

Refusals come back as {"detail": "<code>", "message": "<plain English>"} with the
error's status (see mediassist.appointments for the codes).
"""

from datetime import date, datetime

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mediassist.appointments import AppointmentError, AppointmentService, Caller
from mediassist.auth import require_role
from mediassist.clock import ClinicClock, get_clock
from mediassist.db import get_session
from mediassist.models import Appointment, AppointmentStatus, CancelledBy, Role, User
from mediassist.slots import SLOT_LENGTH

router = APIRouter(prefix="/appointments", tags=["appointments"])

# The access table gives the Admin no access to Appointments, so every endpoint
# refuses the Admin before the service is even asked.
_appointment_roles = require_role(Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR)


def get_caller(user: User = Depends(_appointment_roles)) -> Caller:
    return Caller.from_user(user)


def get_service(
    request: Request,
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> AppointmentService:
    return AppointmentService(session, clock, hooks=request.app.state.appointment_hooks)


def register_error_handler(app: FastAPI) -> None:
    @app.exception_handler(AppointmentError)
    async def _appointment_error(_request: Request, error: AppointmentError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


# --- Schemas ----------------------------------------------------------------


class AppointmentOut(BaseModel):
    id: int
    patient_id: int
    patient_name: str
    patient_phone: str | None
    doctor_id: int
    doctor_name: str
    specialty: str
    # Clinic wall-clock time, no offset (like GET /slots).
    slot_start: datetime
    slot_end: datetime
    status: AppointmentStatus
    cancelled_by: CancelledBy | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, appointment: Appointment) -> "AppointmentOut":
        return cls(
            id=appointment.id,
            patient_id=appointment.patient_id,
            patient_name=appointment.patient.name,
            patient_phone=appointment.patient.phone,
            doctor_id=appointment.doctor_id,
            doctor_name=appointment.doctor.name,
            specialty=appointment.doctor.specialty,
            slot_start=appointment.slot_start,
            slot_end=appointment.slot_start + SLOT_LENGTH,
            status=appointment.status,
            cancelled_by=appointment.cancelled_by,
            created_at=appointment.created_at,
            updated_at=appointment.updated_at,
        )


class BookIn(BaseModel):
    doctor_id: int
    # Clinic wall-clock time. A time with an offset is converted to clinic time.
    slot_start: datetime
    # Patients may leave this out (they always book for themselves); Receptionists must give it.
    patient_id: int | None = None


class RescheduleIn(BaseModel):
    new_slot_start: datetime


def _wall_time(moment: datetime, clock: ClinicClock) -> datetime:
    return clock.to_clinic(moment) if moment.tzinfo is not None else moment


# --- Endpoints --------------------------------------------------------------


@router.get("", response_model=list[AppointmentOut])
def list_appointments(
    patient_id: int | None = None,
    doctor_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status: AppointmentStatus | None = None,
    cancelled_by: CancelledBy | None = None,
    caller: Caller = Depends(get_caller),
    service: AppointmentService = Depends(get_service),
) -> list[AppointmentOut]:
    """Patients get their own; Receptionists and Doctors get all, filtered.
    `cancelled_by=Clinic` lists the Appointments the Clinic cancelled (story 43)."""
    appointments = service.list(
        caller,
        patient_id=patient_id,
        doctor_id=doctor_id,
        date_from=date_from,
        date_to=date_to,
        status=status,
        cancelled_by=cancelled_by,
    )
    return [AppointmentOut.of(a) for a in appointments]


@router.post("", response_model=AppointmentOut, status_code=201)
def book(
    body: BookIn,
    caller: Caller = Depends(get_caller),
    service: AppointmentService = Depends(get_service),
    clock: ClinicClock = Depends(get_clock),
) -> AppointmentOut:
    appointment = service.book(
        caller, doctor_id=body.doctor_id, slot_start=_wall_time(body.slot_start, clock), patient_id=body.patient_id
    )
    return AppointmentOut.of(appointment)


@router.get("/{appointment_id}", response_model=AppointmentOut)
def get_appointment(
    appointment_id: int,
    caller: Caller = Depends(get_caller),
    service: AppointmentService = Depends(get_service),
) -> AppointmentOut:
    return AppointmentOut.of(service.get(caller, appointment_id))


@router.post("/{appointment_id}/reschedule", response_model=AppointmentOut)
def reschedule(
    appointment_id: int,
    body: RescheduleIn,
    caller: Caller = Depends(get_caller),
    service: AppointmentService = Depends(get_service),
    clock: ClinicClock = Depends(get_clock),
) -> AppointmentOut:
    appointment = service.reschedule(caller, appointment_id, new_slot_start=_wall_time(body.new_slot_start, clock))
    return AppointmentOut.of(appointment)


@router.post("/{appointment_id}/cancel", response_model=AppointmentOut)
def cancel(
    appointment_id: int,
    caller: Caller = Depends(get_caller),
    service: AppointmentService = Depends(get_service),
) -> AppointmentOut:
    return AppointmentOut.of(service.cancel(caller, appointment_id))


@router.post("/{appointment_id}/no-show", response_model=AppointmentOut)
def no_show(
    appointment_id: int,
    caller: Caller = Depends(get_caller),
    service: AppointmentService = Depends(get_service),
) -> AppointmentOut:
    return AppointmentOut.of(service.mark_no_show(caller, appointment_id))
