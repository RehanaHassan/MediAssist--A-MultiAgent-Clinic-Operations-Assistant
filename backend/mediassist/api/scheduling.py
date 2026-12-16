"""Doctors, free Slots and the Clinic for the screens: GET /doctors, GET /slots, GET /clinic.

Access (spec § Access table): every signed-in Role may list the active Doctors.
Free Slots come from Appointment data, which the Admin has no access to, so
/slots is for Patients, Receptionists and Doctors only.
"""

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mediassist.auth import current_user, require_role
from mediassist.clock import ClinicClock, get_clock
from mediassist.db import get_session
from mediassist.models import Role, User
from mediassist.repositories import DoctorRepository
from mediassist.slots import BOOKING_WINDOW_DAYS, DateRange, booking_window, compute_slots

router = APIRouter(tags=["scheduling"])

DOCTOR_NOT_FOUND = "doctor_not_found"
INVALID_DATE_RANGE = "invalid_date_range"


class DoctorOut(BaseModel):
    id: int
    name: str
    specialty: str


class SlotOut(BaseModel):
    # Clinic wall-clock time, no offset (the clinic's timezone is in SlotsOut.timezone).
    start: datetime
    end: datetime


class SlotsOut(BaseModel):
    doctor_id: int
    timezone: str
    from_date: date
    to_date: date
    slots: list[SlotOut]


class ClinicOut(BaseModel):
    name: str
    phone: str
    timezone: str
    now: datetime  # clinic wall-clock time, no offset (compare with slot_start)
    today: date
    booking_window_days: int  # Slots can be booked from today to today + this many days


@router.get("/clinic", response_model=ClinicOut)
def clinic(
    request: Request,
    _user: User = Depends(current_user),
    clock: ClinicClock = Depends(get_clock),
) -> ClinicOut:
    """The Clinic's contact details and its current time, so screens judge
    "upcoming" and "today" by the Clinic's clock rather than the device's."""
    settings = request.app.state.settings
    now = clock.now().replace(microsecond=0)
    return ClinicOut(
        name=settings.clinic_name,
        phone=settings.clinic_phone,
        timezone=str(clock.tz),
        now=now,
        today=now.date(),
        booking_window_days=BOOKING_WINDOW_DAYS,
    )


@router.get("/doctors", response_model=list[DoctorOut])
def list_doctors(
    _user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> list[DoctorOut]:
    """Active Doctors with their specialty."""
    return [DoctorOut(id=d.id, name=d.name, specialty=d.specialty) for d in DoctorRepository(session).list_active()]


@router.get("/slots", response_model=SlotsOut)
def list_slots(
    doctor_id: int,
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    _user: User = Depends(require_role(Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR)),
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> SlotsOut:
    """Free Slots for one Doctor. `from` / `to` are clinic dates, inclusive, and default
    to the whole booking window (today to today + 14 days). Dates outside the window
    simply have no Slots. An inactive Doctor has no Slots; an unknown one is 404."""
    doctor = DoctorRepository(session).get(doctor_id)
    if doctor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=DOCTOR_NOT_FOUND)

    now = clock.now()
    window = booking_window(now.date())
    try:
        date_range = DateRange(from_date or window.start, to_date or window.end)
    except ValueError:
        raise HTTPException(422, detail=INVALID_DATE_RANGE) from None

    slots = compute_slots(session, doctor, date_range, now=now)
    return SlotsOut(
        doctor_id=doctor.id,
        timezone=str(clock.tz),
        from_date=date_range.start,
        to_date=date_range.end,
        slots=[SlotOut(start=slot.start, end=slot.end) for slot in slots],
    )
