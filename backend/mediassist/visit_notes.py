"""The Visit Note service: saving Visit Notes and reading a Patient's history (stories
31, 32, 44, 45, 46, 61). REST (mediassist.api.visit_notes), the MCP Patient
records server (MA-17) and, later, the SOAP Draft approval flow (MA-23) call it, so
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

`VisitNoteApprovals` holds what a Doctor approved until the `add_visit_note` MCP tool
saves it (MA-17, MA-23): the agent can save only text the Doctor approved.
"""

import secrets
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLogChanges, ChangeLog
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


class ApprovalRequired(AppointmentError):
    code, status, message = (
        "approval_required",
        403,
        "The Doctor has not approved this Visit Note. Show the draft to the Doctor for approval first.",
    )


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
    def __init__(
        self,
        session: Session,
        clock: ClinicClock,
        appointment_service: AppointmentService,
        *,
        change_log: ChangeLog | None = None,
    ):
        self.session = session
        self.clock = clock
        self.appointment_service = appointment_service
        self.change_log = change_log or ActivityLogChanges()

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
            self.change_log.change_made(
                self.session,
                caller,
                "save_visit_note",
                {"appointment_id": appointment.id, "patient_id": appointment.patient_id},
            )
            saved.append(note)

        self.appointment_service.complete(caller, appointment_id, with_completion=add_note)
        return saved[0]


# --- Doctor approval (MA-17, MA-23) --------------------------------------------


@dataclass(frozen=True)
class VisitNoteApproval:
    """A Doctor's approval of the exact text to save for one Appointment."""

    id: str
    doctor_user_id: int
    appointment_id: int
    text: SoapText
    expires_at: datetime  # UTC


class VisitNoteApprovals:
    """Approvals waiting for the `add_visit_note` tool. One per app (app.state).

    The backend calls `approve` when the Doctor clicks "Approve and save" on the
    approval card (MA-23), with the text as the Doctor edited it. The tool then gets
    only the approval's id, so the model cannot change the text, and `take` hands
    the text over once: to the Doctor who approved it, for that Appointment, before
    it expires. Approvals live in memory only, so nothing AI-written is stored
    before approval and a restart drops the ones not yet used."""

    TTL = timedelta(minutes=30)

    def __init__(self, ttl: timedelta = TTL):
        self._ttl = ttl
        self._pending: dict[str, VisitNoteApproval] = {}
        self._lock = threading.Lock()

    def approve(self, caller: Caller, appointment_id: int, text: SoapText, *, now: datetime) -> VisitNoteApproval:
        """Record the Doctor's approval. `now` is UTC (ClinicClock.utc_now())."""
        if caller.role != Role.DOCTOR:
            raise Forbidden("Only a Doctor can approve a Visit Note.")
        approval = VisitNoteApproval(secrets.token_urlsafe(16), caller.user_id, appointment_id, text, now + self._ttl)
        with self._lock:
            self._drop_expired(now)
            self._pending[approval.id] = approval
        return approval

    def take(self, caller: Caller, approval_id: str, appointment_id: int, *, now: datetime) -> SoapText:
        """The approved text, used up. ApprovalRequired if there is no such approval for
        this Doctor and Appointment, or it has expired or been used."""
        with self._lock:
            self._drop_expired(now)
            approval = self._pending.get(approval_id)
            if approval is None or approval.doctor_user_id != caller.user_id or approval.appointment_id != appointment_id:
                raise ApprovalRequired()
            del self._pending[approval_id]
        return approval.text

    def _drop_expired(self, now: datetime) -> None:
        for key in [key for key, a in self._pending.items() if a.expires_at <= now]:
            del self._pending[key]
