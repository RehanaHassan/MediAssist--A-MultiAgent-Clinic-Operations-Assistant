"""The Visit Note service: saving Visit Notes and reading a Patient's history (stories
31, 32, 44, 45, 46, 61). REST (mediassist.api.visit_notes) and, later, the MCP
Patient records server (MA-17) and the SOAP Draft approval flow (MA-23) call it, so
the access table lives here.

Access table (spec § Access table), Visit Notes column:

| Role         | Visit Notes                                   |
|--------------|-----------------------------------------------|
| Patient      | Plan of own only (date, Doctor, Plan)         |
| Receptionist | none                                          |
| Doctor       | all (read), write own Appointments only       |
| Admin        | none                                          |

A Patient never receives Subjective, Objective or Assessment text: `plans_for` builds
a `VisitPlan`, which has no field for them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLog
from mediassist.appointments import (
    AppointmentError,
    AppointmentService,
    Caller,
    Forbidden,
    PatientNotFound,
)
from mediassist.clock import ClinicClock
from mediassist.models import Appointment, Patient, Role, VisitNote
from mediassist.repositories import AppointmentRepository, PatientRepository, VisitNoteRepository


class VisitNoteExists(AppointmentError):
    code, status, message = "visit_note_exists", 409, "This Appointment already has a Visit Note."


class EmptyPlan(AppointmentError):
    code, status, message = "empty_plan", 422, "Write the Plan: it is what the Patient sees."


@dataclass(frozen=True)
class SoapText:
    subjective: str
    objective: str
    assessment: str
    plan: str


@dataclass(frozen=True)
class VisitPlan:
    """The only part of a Visit Note a Patient sees."""

    appointment_id: int
    slot_start: datetime
    doctor_name: str
    specialty: str
    plan: str


@dataclass(frozen=True)
class PatientHistory:
    patient: Patient
    appointments: Sequence[Appointment]  # newest first; each carries its visit_note, if any


class VisitNoteService:
    def __init__(self, session: Session, clock: ClinicClock, appointment_service: AppointmentService):
        self.session = session
        self.clock = clock
        self.appointment_service = appointment_service

    # Reads ------------------------------------------------------------------

    def history(self, caller: Caller, patient_id: int) -> PatientHistory:
        """Every Appointment of the Patient with its full Visit Note. Doctors only."""
        if caller.role != Role.DOCTOR:
            raise Forbidden("Only Doctors can read a Patient's history.")
        patient = PatientRepository(self.session).get(patient_id)
        if patient is None:
            raise PatientNotFound()
        appointments = sorted(
            AppointmentRepository(self.session).for_patient(patient_id),
            key=lambda a: (a.slot_start, a.id),
            reverse=True,
        )
        return PatientHistory(patient, appointments)

    def plans_for(self, caller: Caller) -> list[VisitPlan]:
        """The caller's own past visits: date, Doctor and Plan, newest first. Patients only."""
        if caller.role != Role.PATIENT:
            raise Forbidden("Only Patients have Visit Plans.")
        if caller.patient_id is None:
            return []
        rows = self.session.execute(
            select(Appointment, VisitNote.plan)
            .join(VisitNote, VisitNote.appointment_id == Appointment.id)
            .where(Appointment.patient_id == caller.patient_id)
            .order_by(Appointment.slot_start.desc(), Appointment.id.desc())
        ).all()
        return [
            VisitPlan(
                appointment_id=appointment.id,
                slot_start=appointment.slot_start,
                doctor_name=appointment.doctor.name,
                specialty=appointment.doctor.specialty,
                plan=plan,
            )
            for appointment, plan in rows
        ]

    # Changes ----------------------------------------------------------------

    def save(self, caller: Caller, appointment_id: int, text: SoapText) -> VisitNote:
        """Save the Visit Note and mark the Appointment Completed, in one transaction.

        Only the Appointment's own Doctor, and only while it is Booked: a second save
        is refused (the Appointment is then Completed)."""
        text = SoapText(*(part.strip() for part in (text.subjective, text.objective, text.assessment, text.plan)))
        saved: list[VisitNote] = []

        def add_note(appointment: Appointment) -> None:
            if VisitNoteRepository(self.session).get_by_appointment(appointment.id) is not None:
                raise VisitNoteExists()
            if not text.plan:
                raise EmptyPlan()
            note = VisitNoteRepository(self.session).add(
                VisitNote(
                    appointment=appointment,
                    subjective=text.subjective,
                    objective=text.objective,
                    assessment=text.assessment,
                    plan=text.plan,
                    approved_by_id=caller.doctor_id,
                    approved_at=self.clock.utc_now(),
                )
            )
            # Ids only: the note's text never goes into the Activity Log.
            ActivityLog(self.session).record(
                caller.user_id,
                caller.role,
                "save_visit_note",
                {"appointment_id": appointment.id, "patient_id": appointment.patient_id},
            )
            saved.append(note)

        self.appointment_service.complete(caller, appointment_id, with_completion=add_note)
        return saved[0]
