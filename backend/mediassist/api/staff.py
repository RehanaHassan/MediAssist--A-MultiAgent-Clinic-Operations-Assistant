"""Clinic set-up over REST, Admin only (stories 53, 54, 58). Every rule lives in
mediassist.staff.

- GET/POST /staff, GET /staff/{id}/deactivation-impact, POST /staff/{id}/deactivate
- POST /doctors, PUT /doctors/{id}, GET/PUT /doctors/{id}/schedule,
  GET /doctors/{id}/deactivation-impact, POST /doctors/{id}/deactivate
  (GET /doctors, for every Role, is in mediassist.api.scheduling)

Refusals come back as {"detail": "<code>", "message": "<plain English>"}.
The deactivation impact lists only dates and times: never Patients (story 61).
"""

from datetime import datetime, time

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from mediassist.accounts import AccountError
from mediassist.appointments import Caller
from mediassist.auth import require_role
from mediassist.clock import ClinicClock, get_clock
from mediassist.db import get_session
from mediassist.models import Appointment, Doctor, Role, User
from mediassist.staff import ScheduleBlock, StaffError, StaffService, staff_name
from mediassist.validation import clean_email, clean_name, clean_specialty

router = APIRouter(tags=["clinic set-up"])

MIN_PASSWORD_LENGTH = 8


def get_caller(user: User = Depends(require_role(Role.ADMIN))) -> Caller:
    return Caller.from_user(user)


def get_service(
    request: Request,
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> StaffService:
    return StaffService(session, request.app.state.accounts, clock, hooks=request.app.state.appointment_hooks)


def register_error_handlers(app: FastAPI) -> None:
    for error_type in (StaffError, AccountError):

        @app.exception_handler(error_type)
        async def _error(_request: Request, error: StaffError | AccountError) -> JSONResponse:
            return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


# --- Schemas ---------------------------------------------------------------------


class ScheduleBlockIO(BaseModel):
    weekday: int = Field(ge=0, le=6, description="0 = Monday ... 6 = Sunday")
    start: time
    end: time

    def block(self) -> ScheduleBlock:
        return ScheduleBlock(self.weekday, self.start, self.end)


def _schedule_out(doctor: Doctor) -> list[ScheduleBlockIO]:
    return [ScheduleBlockIO(weekday=e.weekday, start=e.start_time, end=e.end_time) for e in doctor.weekly_schedule]


class StaffOut(BaseModel):
    id: int
    role: Role
    name: str
    email: str | None
    active: bool
    doctor_id: int | None
    specialty: str | None

    @classmethod
    def of(cls, user: User) -> "StaffOut":
        return cls(
            id=user.id,
            role=user.role,
            name=staff_name(user),
            email=user.email,
            active=user.active,
            doctor_id=user.doctor.id if user.doctor else None,
            specialty=user.doctor.specialty if user.doctor else None,
        )


class _NewAccount(BaseModel):
    name: str
    email: str
    initial_password: str = Field(repr=False)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_name(value)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return clean_email(value)

    @field_validator("initial_password")
    @classmethod
    def _password(cls, value: str) -> str:
        if len(value) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
        return value


class StaffIn(_NewAccount):
    role: Role
    specialty: str | None = None  # Doctors only

    @field_validator("specialty")
    @classmethod
    def _specialty(cls, value: str | None) -> str | None:
        return clean_specialty(value) if value is not None and value.strip() else None


class DoctorIn(_NewAccount):
    specialty: str
    schedule: list[ScheduleBlockIO] = []

    @field_validator("specialty")
    @classmethod
    def _specialty(cls, value: str) -> str:
        return clean_specialty(value)


class DoctorEditIn(BaseModel):
    name: str
    specialty: str

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_name(value)

    @field_validator("specialty")
    @classmethod
    def _specialty(cls, value: str) -> str:
        return clean_specialty(value)


class AdminDoctorOut(BaseModel):
    id: int
    name: str
    specialty: str
    active: bool
    email: str | None
    user_id: int
    schedule: list[ScheduleBlockIO]

    @classmethod
    def of(cls, doctor: Doctor) -> "AdminDoctorOut":
        return cls(
            id=doctor.id,
            name=doctor.name,
            specialty=doctor.specialty,
            active=doctor.active,
            email=doctor.user.email,
            user_id=doctor.user_id,
            schedule=_schedule_out(doctor),
        )


class AffectedSlot(BaseModel):
    """One Appointment a Clinic decision cancels: when, and with whom. No Patient details."""

    doctor_name: str
    slot_start: datetime  # clinic wall-clock time


class ImpactOut(BaseModel):
    count: int
    appointments: list[AffectedSlot]


class DeactivationOut(BaseModel):
    staff: StaffOut
    cancelled: ImpactOut


def impact_out(appointments: list[Appointment]) -> ImpactOut:
    return ImpactOut(
        count=len(appointments),
        appointments=[AffectedSlot(doctor_name=a.doctor.name, slot_start=a.slot_start) for a in appointments],
    )


# --- Staff -----------------------------------------------------------------------


@router.get("/staff", response_model=list[StaffOut])
def list_staff(caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)) -> list[StaffOut]:
    return [StaffOut.of(u) for u in service.list_staff(caller)]


@router.post("/staff", response_model=StaffOut, status_code=201)
def create_staff(body: StaffIn, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)) -> StaffOut:
    """A Receptionist or Doctor account with the initial password the Admin typed.
    They change it later with "Forgot password" on the sign-in page."""
    user = service.create_staff(
        caller,
        role=body.role,
        name=body.name,
        email=str(body.email),
        password=body.initial_password,
        specialty=body.specialty,
    )
    return StaffOut.of(user)


@router.get("/staff/{user_id}/deactivation-impact", response_model=ImpactOut)
def staff_deactivation_impact(
    user_id: int, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)
) -> ImpactOut:
    return impact_out(service.deactivation_impact(caller, user_id))


@router.post("/staff/{user_id}/deactivate", response_model=DeactivationOut)
def deactivate_staff(
    user_id: int, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)
) -> DeactivationOut:
    result = service.deactivate(caller, user_id)
    return DeactivationOut(staff=StaffOut.of(result.user), cancelled=impact_out(result.cancelled))


# --- Doctors ---------------------------------------------------------------------


@router.post("/doctors", response_model=AdminDoctorOut, status_code=201)
def create_doctor(body: DoctorIn, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)) -> AdminDoctorOut:
    """A Doctor with a sign-in, and optionally their Weekly Schedule (bookable at once)."""
    user = service.create_staff(
        caller,
        role=Role.DOCTOR,
        name=body.name,
        email=str(body.email),
        password=body.initial_password,
        specialty=body.specialty,
        schedule=[b.block() for b in body.schedule],
    )
    return AdminDoctorOut.of(user.doctor)


@router.put("/doctors/{doctor_id}", response_model=AdminDoctorOut)
def update_doctor(
    doctor_id: int, body: DoctorEditIn, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)
) -> AdminDoctorOut:
    return AdminDoctorOut.of(service.update_doctor(caller, doctor_id, name=body.name, specialty=body.specialty))


@router.get("/doctors/{doctor_id}/schedule", response_model=list[ScheduleBlockIO])
def get_schedule(
    doctor_id: int, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)
) -> list[ScheduleBlockIO]:
    return _schedule_out(service.doctor(caller, doctor_id))


@router.put("/doctors/{doctor_id}/schedule", response_model=list[ScheduleBlockIO])
def set_schedule(
    doctor_id: int,
    body: list[ScheduleBlockIO],
    caller: Caller = Depends(get_caller),
    service: StaffService = Depends(get_service),
) -> list[ScheduleBlockIO]:
    """Replaces the whole Weekly Schedule. Blocks start before they end, sit on the
    15-minute grid and do not overlap on the same day."""
    return _schedule_out(service.set_schedule(caller, doctor_id, [b.block() for b in body]))


@router.get("/doctors/{doctor_id}/deactivation-impact", response_model=ImpactOut)
def doctor_deactivation_impact(
    doctor_id: int, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)
) -> ImpactOut:
    return impact_out(service.doctor_deactivation_impact(caller, doctor_id))


@router.post("/doctors/{doctor_id}/deactivate", response_model=DeactivationOut)
def deactivate_doctor(
    doctor_id: int, caller: Caller = Depends(get_caller), service: StaffService = Depends(get_service)
) -> DeactivationOut:
    result = service.deactivate_doctor(caller, doctor_id)
    return DeactivationOut(staff=StaffOut.of(result.user), cancelled=impact_out(result.cancelled))
