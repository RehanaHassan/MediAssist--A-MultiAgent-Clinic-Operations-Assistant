"""The MCP Patient records server (MA-17): the only way an agent reaches Patient
records and Visit Notes (ADR 0004).

Tools: get_patient, search_patients, register_walk_in_patient, get_visit_history,
add_visit_note.

Like the Appointments server (MA-16), it is built for one verified `Caller`, so no
tool schema has an identity or Role argument for the model to fill in. Every tool
goes through the Patient and Visit Note services (mediassist.patients,
mediassist.visit_notes), so the access table is the one the screens use:

| Role         | Patient records         | Visit Notes                              |
|--------------|-------------------------|------------------------------------------|
| Patient      | own only                | Plans of own visits only                 |
| Receptionist | all; registers Walk-ins | refused                                  |
| Doctor       | all                     | all; saves only what the Doctor approved |
| Admin        | refused                 | refused                                  |

A Patient asking for another Patient, by id, is told no such Patient exists; a
Patient cannot search by name at all.

`add_visit_note` saves only text the Doctor approved: it takes the id of a
`VisitNoteApproval` that the backend records when the Doctor clicks Approve
(MA-23), never Visit Note text from the model.

Each call writes exactly one Activity Log entry with the tool's name as the action.
Its argument summary has ids only: no search text, names, mobile numbers or
clinical text. A refusal comes back as an error result whose text is
{"error": "<rule code>", "message": "<plain English>"}, with the REST codes.
"""

from collections.abc import Callable, Sequence
from typing import Annotated, Any

from fastapi import FastAPI
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy.orm import Session, sessionmaker

from mediassist.appointments import AppointmentHook, AppointmentService, Caller, PatientRequired
from mediassist.clock import ClinicClock
from mediassist.mcp_servers.appointments import appointment_dict
from mediassist.mcp_servers.base import CallerMCP, ToolCall, ToolRefusal, require_role, tool_hooks
from mediassist.models import Appointment, Gender, Patient, Role, VisitNote
from mediassist.patients import ContactDetails, PatientNotFound, PatientService
from mediassist.validation import check_age, clean_name, normalize_cnic, normalize_phone
from mediassist.visit_notes import VisitNoteApprovals, VisitNoteService

SERVER_NAME = "mediassist-patient-records"

INSTRUCTIONS = (
    "Patient records and Visit Notes at the clinic, for the signed-in user only. "
    "A Patient sees only their own record and the Plans of their own visits. "
    "Visit Notes are saved only after the Doctor approves them. "
    "A refused call returns {error, message}: tell the user the message."
)

# Never in the Activity Log, even when a call's arguments are invalid.
PERSONAL_ARGS = frozenset({"query", "name", "phone", "cnic", "age", "gender"})

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

_NO_VISIT_NOTES = "Receptionists and Admins have no access to Visit Notes."


def patient_dict(patient: Patient) -> dict[str, Any]:
    """A Patient's contact details, as on the screens. Never Visit Notes."""
    return {
        "id": patient.id,
        "name": patient.name,
        "phone": patient.phone,
        "age": patient.age,
        "gender": patient.gender.value if patient.gender else None,
        "cnic": patient.cnic,
        "email": patient.email,
        "is_walk_in": patient.is_walk_in,
        "has_sign_in": patient.user_id is not None,
    }


def visit_note_dict(note: VisitNote) -> dict[str, Any]:
    """The full Visit Note: Doctors only."""
    return {
        "id": note.id,
        "subjective": note.subjective,
        "objective": note.objective,
        "assessment": note.assessment,
        "plan": note.plan,
        "approved_by": note.approved_by.name,
        "approved_at": note.approved_at.isoformat(timespec="minutes"),
    }


def _visit(appointment: Appointment) -> dict[str, Any]:
    note = appointment.visit_note
    return {**appointment_dict(appointment), "visit_note": visit_note_dict(note) if note is not None else None}


def build_patient_records_server(
    caller: Caller,
    *,
    session_factory: sessionmaker[Session],
    clock: Callable[[], ClinicClock],
    approvals: VisitNoteApprovals,
    hooks: Sequence[AppointmentHook] = (),
) -> CallerMCP:
    """The Patient records server for one verified caller.

    `approvals` holds the Doctor's Visit Note approvals (one per app). `hooks` are the
    app's Appointment hooks, used when a Visit Note completes an Appointment; the
    Activity Log hook among them is dropped, because each call writes its own entry."""
    hooks = tool_hooks(hooks)
    server = CallerMCP(
        SERVER_NAME, caller, session_factory, unlogged_args=PERSONAL_ARGS, instructions=INSTRUCTIONS
    )

    def run(tool: str, args: dict, work: Callable[[Session, ToolCall], dict]) -> dict[str, Any]:
        call = ToolCall(caller, tool, args)
        return call.run(session_factory, lambda session: work(session, call))

    def visit_notes(session: Session, call: ToolCall) -> VisitNoteService:
        appointments = AppointmentService(session, clock(), hooks=[call, *hooks])
        return VisitNoteService(session, clock(), appointments, change_log=call)

    @server.tool(annotations=_READ)
    def get_patient(patient_id: int | None = None) -> dict[str, Any]:
        """A Patient's contact details (name, mobile, age, gender, CNIC, email).

        A Patient sees only their own record and leaves patient_id out. Receptionists
        and Doctors give the Patient's id, from search_patients."""

        def work(session: Session, _call: ToolCall) -> dict[str, Any]:
            require_role(
                caller, (Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR), "Admins have no access to Patient records."
            )
            target = patient_id
            if target is None:
                if caller.role != Role.PATIENT:
                    raise PatientRequired("Say which Patient: give their id from search_patients.")
                if caller.patient_id is None:
                    raise PatientNotFound()
                target = caller.patient_id
            return patient_dict(PatientService(session).get(caller, target))

        return run("get_patient", {"patient_id": patient_id}, work)

    @server.tool(annotations=_READ)
    def search_patients(query: Annotated[str, Field(min_length=2, max_length=60)]) -> dict[str, Any]:
        """Receptionists and Doctors: up to 20 Patients whose name (from the start of a
        word), mobile number or CNIC matches the query, by name."""
        return run(
            "search_patients",
            {},
            lambda session, _call: {
                "patients": [patient_dict(p) for p in PatientService(session).search(caller, query)]
            },
        )

    @server.tool(annotations=_WRITE)
    def register_walk_in_patient(
        name: str, phone: str, age: int, gender: Gender, cnic: str | None = None
    ) -> dict[str, Any]:
        """Receptionists only: register a Walk-in Patient (no email, no sign-in) so they
        can be booked. phone is a Pakistani mobile number (0300 1234567); cnic is
        optional. The same name and mobile number twice is refused: search first."""

        def work(session: Session, call: ToolCall) -> dict[str, Any]:
            require_role(caller, (Role.RECEPTIONIST,), "Only a Receptionist can register Walk-in Patients.")
            try:
                details = ContactDetails(
                    clean_name(name),
                    normalize_phone(phone),
                    check_age(age),
                    gender,
                    normalize_cnic(cnic) if cnic and cnic.strip() else None,
                )
            except ValueError as error:
                raise ToolRefusal("invalid_arguments", str(error)) from None
            return patient_dict(PatientService(session, change_log=call).register_walk_in(caller, details))

        # Only the new Patient's id is logged, by the service.
        return run("register_walk_in_patient", {}, work)

    @server.tool(annotations=_READ)
    def get_visit_history(patient_id: int | None = None) -> dict[str, Any]:
        """Past visits and their Visit Notes, newest first.

        Doctors give the Patient's id and get every Appointment with its full Visit
        Note (Subjective, Objective, Assessment, Plan). A Patient leaves patient_id out
        and gets the date, Doctor and Plan of their own visits only. Receptionists and
        Admins are refused."""

        def work(session: Session, call: ToolCall) -> dict[str, Any]:
            require_role(caller, (Role.PATIENT, Role.DOCTOR), _NO_VISIT_NOTES)
            service = visit_notes(session, call)
            if caller.role == Role.PATIENT:
                if patient_id is not None and patient_id != caller.patient_id:
                    raise PatientNotFound()
                return {
                    "visits": [
                        {
                            "appointment_id": plan.appointment_id,
                            "slot_start": plan.slot_start.isoformat(timespec="minutes"),
                            "doctor_name": plan.doctor_name,
                            "specialty": plan.specialty,
                            "plan": plan.plan,
                        }
                        for plan in service.plans_for(caller)
                    ]
                }
            if patient_id is None:
                raise PatientRequired("Say which Patient: give their id from search_patients.")
            history = service.history(caller, patient_id)
            return {"patient": patient_dict(history.patient), "visits": [_visit(a) for a in history.appointments]}

        return run("get_visit_history", {"patient_id": patient_id}, work)

    @server.tool(annotations=_WRITE)
    def add_visit_note(appointment_id: int, approval_id: str) -> dict[str, Any]:
        """Doctors only: save the Visit Note the Doctor approved and mark the
        Appointment Completed, in one action.

        approval_id comes from the Doctor's approval of the SOAP Draft; the note saved
        is exactly the text the Doctor approved. Without an approval, the call is
        refused. Each approval saves once."""

        def work(session: Session, call: ToolCall) -> dict[str, Any]:
            require_role(caller, (Role.DOCTOR,), "Only a Doctor can save a Visit Note.")
            text = approvals.take(caller, approval_id, appointment_id, now=clock().utc_now())
            note = visit_notes(session, call).save(caller, appointment_id, text)
            return {
                **appointment_dict(note.appointment),
                "visit_note_id": note.id,
                "approved_at": note.approved_at.isoformat(timespec="minutes"),
            }

        # The approval id is a one-time capability: it stays out of the log.
        return run("add_visit_note", {"appointment_id": appointment_id}, work)

    return server


def patient_records_server_for(app: FastAPI, caller: Caller) -> CallerMCP:
    """The Patient records server for `caller`, wired to the app's database, clock,
    Visit Note approvals and Appointment hooks. The chat (MA-20, MA-23) builds one per
    verified caller."""
    return build_patient_records_server(
        caller,
        session_factory=app.state.session_factory,
        clock=lambda: app.state.clock,
        approvals=app.state.visit_note_approvals,
        hooks=app.state.appointment_hooks,
    )
