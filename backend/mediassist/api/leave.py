"""Leave and clinic holidays over REST, Admin only (stories 21, 55, 56, 57). Every rule
lives in mediassist.leave.

- GET /leave (?include_past=true for Leave that has ended)
- POST /leave/preview: the Booked Appointments saving it would cancel (Doctor and time, no Patients)
- POST /leave: save it and cancel those Appointments (Cancelled by the Clinic, emailed)
- DELETE /leave/{id}

A Leave body is {doctor_id (null = every Doctor), start_date, end_date, reason}.
Refusals come back as {"detail": "<code>", "message": "<plain English>"}.
"""

from datetime import date

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from mediassist.api.staff import ImpactOut, impact_out
from mediassist.appointments import Caller
from mediassist.auth import require_role
from mediassist.clock import ClinicClock, get_clock
from mediassist.db import get_session
from mediassist.leave import LeaveError, LeaveRequest, LeaveService
from mediassist.models import Leave, Role, User

router = APIRouter(prefix="/leave", tags=["leave"])


def get_caller(user: User = Depends(require_role(Role.ADMIN))) -> Caller:
    return Caller.from_user(user)


def get_service(
    request: Request,
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> LeaveService:
    return LeaveService(session, clock, hooks=request.app.state.appointment_hooks)


def register_error_handler(app: FastAPI) -> None:
    @app.exception_handler(LeaveError)
    async def _leave_error(_request: Request, error: LeaveError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


class LeaveIn(BaseModel):
    doctor_id: int | None = None  # None = every Doctor (clinic-wide holiday)
    start_date: date
    end_date: date
    reason: str = ""

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        return " ".join(value.split())

    def request(self) -> LeaveRequest:
        return LeaveRequest(self.doctor_id, self.start_date, self.end_date, self.reason)


class LeaveOut(BaseModel):
    id: int
    doctor_id: int | None
    doctor_name: str | None  # None for a clinic-wide holiday
    clinic_wide: bool
    start_date: date
    end_date: date
    reason: str

    @classmethod
    def of(cls, leave: Leave) -> "LeaveOut":
        return cls(
            id=leave.id,
            doctor_id=leave.doctor_id,
            doctor_name=leave.doctor.name if leave.doctor else None,
            clinic_wide=leave.is_clinic_wide,
            start_date=leave.start_date,
            end_date=leave.end_date,
            reason=leave.reason,
        )


class AddedLeaveOut(BaseModel):
    leave: LeaveOut
    cancelled: ImpactOut


@router.get("", response_model=list[LeaveOut])
def list_leave(
    include_past: bool = False, caller: Caller = Depends(get_caller), service: LeaveService = Depends(get_service)
) -> list[LeaveOut]:
    return [LeaveOut.of(leave) for leave in service.list_leave(caller, include_past=include_past)]


@router.post("/preview", response_model=ImpactOut)
def preview_leave(body: LeaveIn, caller: Caller = Depends(get_caller), service: LeaveService = Depends(get_service)) -> ImpactOut:
    """What saving this Leave would cancel. Changes nothing."""
    return impact_out(service.preview(caller, body.request()))


@router.post("", response_model=AddedLeaveOut, status_code=201)
def add_leave(body: LeaveIn, caller: Caller = Depends(get_caller), service: LeaveService = Depends(get_service)) -> AddedLeaveOut:
    result = service.add_leave(caller, body.request())
    return AddedLeaveOut(leave=LeaveOut.of(result.leave), cancelled=impact_out(result.cancelled))


@router.delete("/{leave_id}", status_code=204)
def delete_leave(leave_id: int, caller: Caller = Depends(get_caller), service: LeaveService = Depends(get_service)) -> Response:
    """The days become bookable again; Appointments the Leave cancelled stay cancelled."""
    service.delete_leave(caller, leave_id)
    return Response(status_code=204)
