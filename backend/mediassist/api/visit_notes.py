"""Visit Notes over REST. Every rule lives in mediassist.visit_notes.

- GET  /patients/{patient_id}/history          Doctor: all Appointments + full Visit Notes
- POST /appointments/{appointment_id}/soap-draft Doctor, own Booked Appointment: draft S/O/A/P from
                                                a Consultation Note (MA-23); saves nothing
- POST /appointments/{appointment_id}/visit-note Doctor, own Booked Appointment: save S/O/A/P
                                                (on the screen, "Approve and save" of the edited draft)
- GET  /visit-notes/plans                       Patient: date, Doctor and Plan of own visits

Each endpoint refuses every other Role before the request body is read (403, never
422). Refusals come back as {"detail": "<code>", "message": "<plain English>"}.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from mediassist.api.appointments import AppointmentOut
from mediassist.api.patients import PatientOut
from mediassist.appointments import AppointmentService, Caller
from mediassist.auth import require_role
from mediassist.clock import ClinicClock, get_clock
from mediassist.db import get_session
from mediassist.models import Role, User, VisitNote
from mediassist.soap_draft import MAX_NOTE_LENGTH, SoapDraftService
from mediassist.visit_notes import SoapText, VisitNoteService

router = APIRouter(tags=["visit notes"])

MAX_SECTION_LENGTH = 5000


def _doctor(user: User = Depends(require_role(Role.DOCTOR))) -> Caller:
    return Caller.from_user(user)


def _patient(user: User = Depends(require_role(Role.PATIENT))) -> Caller:
    return Caller.from_user(user)


def get_service(
    request: Request,
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> VisitNoteService:
    appointments = AppointmentService(session, clock, hooks=request.app.state.appointment_hooks)
    return VisitNoteService(session, clock, appointments)


def get_draft_service(
    request: Request,
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> SoapDraftService:
    appointments = AppointmentService(session, clock, hooks=request.app.state.appointment_hooks)
    return SoapDraftService(session, clock, appointments, request.app.state.llm)


# --- Schemas ----------------------------------------------------------------


class SoapDraftIn(BaseModel):
    consultation_note: str = Field(min_length=1, max_length=MAX_NOTE_LENGTH)

    @field_validator("consultation_note")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Type or paste the Consultation Note.")
        return value.strip()


class SoapDraftOut(BaseModel):
    """A draft for the Doctor to edit. Not saved anywhere."""

    subjective: str
    objective: str
    assessment: str
    plan: str


class VisitNoteIn(BaseModel):
    subjective: str = Field(default="", max_length=MAX_SECTION_LENGTH)
    objective: str = Field(default="", max_length=MAX_SECTION_LENGTH)
    assessment: str = Field(default="", max_length=MAX_SECTION_LENGTH)
    plan: str = Field(max_length=MAX_SECTION_LENGTH)


class VisitNoteOut(BaseModel):
    """The full note: Doctors only."""

    id: int
    appointment_id: int
    subjective: str
    objective: str
    assessment: str
    plan: str
    approved_by_id: int
    approved_by_name: str
    approved_at: datetime

    @classmethod
    def of(cls, note: VisitNote) -> "VisitNoteOut":
        return cls(
            id=note.id,
            appointment_id=note.appointment_id,
            subjective=note.subjective,
            objective=note.objective,
            assessment=note.assessment,
            plan=note.plan,
            approved_by_id=note.approved_by_id,
            approved_by_name=note.approved_by.name,
            approved_at=note.approved_at,
        )


class HistoryEntry(BaseModel):
    appointment: AppointmentOut
    visit_note: VisitNoteOut | None


class PatientHistoryOut(BaseModel):
    patient: PatientOut
    entries: list[HistoryEntry]  # newest first


class SavedVisitNoteOut(BaseModel):
    appointment: AppointmentOut
    visit_note: VisitNoteOut


class VisitPlanOut(BaseModel):
    """What a Patient sees of a Visit Note. Deliberately no S/O/A fields."""

    appointment_id: int
    slot_start: datetime  # clinic wall-clock time
    doctor_name: str
    specialty: str
    plan: str


# --- Endpoints --------------------------------------------------------------


@router.get("/patients/{patient_id}/history", response_model=PatientHistoryOut)
def patient_history(
    patient_id: int,
    caller: Caller = Depends(_doctor),
    service: VisitNoteService = Depends(get_service),
) -> PatientHistoryOut:
    history = service.history(caller, patient_id)
    return PatientHistoryOut(
        patient=PatientOut.of(history.patient),
        entries=[
            HistoryEntry(
                appointment=AppointmentOut.of(a),
                visit_note=VisitNoteOut.of(a.visit_note) if a.visit_note is not None else None,
            )
            for a in history.appointments
        ],
    )


@router.post("/appointments/{appointment_id}/soap-draft", response_model=SoapDraftOut)
def soap_draft(
    appointment_id: int,
    body: SoapDraftIn,
    caller: Caller = Depends(_doctor),
    service: SoapDraftService = Depends(get_draft_service),
) -> SoapDraftOut:
    draft = service.draft(caller, appointment_id, body.consultation_note)
    return SoapDraftOut(
        subjective=draft.subjective, objective=draft.objective, assessment=draft.assessment, plan=draft.plan
    )


@router.post("/appointments/{appointment_id}/visit-note", response_model=SavedVisitNoteOut, status_code=201)
def save_visit_note(
    appointment_id: int,
    body: VisitNoteIn,
    caller: Caller = Depends(_doctor),
    service: VisitNoteService = Depends(get_service),
) -> SavedVisitNoteOut:
    note = service.save(caller, appointment_id, SoapText(body.subjective, body.objective, body.assessment, body.plan))
    return SavedVisitNoteOut(appointment=AppointmentOut.of(note.appointment), visit_note=VisitNoteOut.of(note))


@router.get("/visit-notes/plans", response_model=list[VisitPlanOut])
def my_visit_plans(
    caller: Caller = Depends(_patient),
    service: VisitNoteService = Depends(get_service),
) -> list[VisitPlanOut]:
    return [
        VisitPlanOut(
            appointment_id=p.appointment_id,
            slot_start=p.slot_start,
            doctor_name=p.doctor_name,
            specialty=p.specialty,
            plan=p.plan,
        )
        for p in service.plans_for(caller)
    ]
