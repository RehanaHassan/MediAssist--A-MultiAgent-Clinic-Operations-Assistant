"""SOAP Draft → Visit Note approval (MA-23, stories 48-51): the Clinical Information
agent drafts a Visit Note from the Doctor's Consultation Note, and nothing AI-written
is saved until the Doctor approves it.

Two ways in, one rule:

- **The Visit Note screen**: the Doctor pastes the Consultation Note, clicks "Generate
  SOAP Draft" (`SoapDraftService.draft`, POST /appointments/{id}/soap-draft), edits the
  Subjective / Objective / Assessment / Plan fields, and "Approve and save" sends the
  edited text to the Visit Note service (MA-14).
- **The chat, for Doctors** (`AGENT`): the agent finds the Appointment, writes the draft
  into a `propose_visit_note` call, and the turn ends with an approval card holding the
  editable draft. "Approve and save" resumes the turn with the Doctor's edited text: the
  backend records a `VisitNoteApproval` of exactly that text and the agent's
  `add_visit_note` MCP tool (MA-17) saves it. Cancel saves nothing.

Either way, approval saves the Visit Note with approved_by and approved_at and marks the
Appointment Completed in one transaction, and only the Appointment's own Doctor can
approve. A draft is never stored: generating one writes nothing to the Visit Note table,
and the Activity Log gets a summary only (ids and lengths, never the text).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.types import interrupt
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from mediassist import dates
from mediassist.activity_log import ActivityLog
from mediassist.appointments import AppointmentError, AppointmentService, Caller, Forbidden, NotBooked
from mediassist.chat import ChatAgent, ChatContext, text_of
from mediassist.clock import ClinicClock
from mediassist.llm import AssistantBusy, LLMFactory, Purpose
from mediassist.mcp_servers import appointments_server_for, patient_records_server_for
from mediassist.mcp_tools import CONFIRMED, Declined, MCPToolbox, confirmed_tools
from mediassist.models import AppointmentStatus, Role
from mediassist.visit_notes import SoapText

NAME = "soap_draft"
LABEL = "Clinical Information"
DRAFT_TOOL = "soap_draft"
PROPOSE_TOOL = "propose_visit_note"
ACTION = "visit_note"  # the approval card's action
MAX_NOTE_LENGTH = 10000
MAX_SECTION_LENGTH = 5000
SECTIONS = ("subjective", "objective", "assessment", "plan")

# The chat agent reads Appointments through these; it saves only through PROPOSE_TOOL.
READ_TOOLS = frozenset({"list_appointments", "get_appointment", "search_patients"})

SOAP_RULES = """How to write the SOAP Draft:
- Subjective: what the Patient reports: complaints, their duration, relevant history.
- Objective: what the Doctor found: examination, vitals, test results.
- Assessment: the Doctor's own diagnosis or impression, as written in the note.
- Plan: medicines with the doses the Doctor wrote, tests, advice and follow-up. The Patient
  sees the Plan, so write it plainly.
- Use only what the Consultation Note says. Never add findings, diagnoses, medicines or doses
  of your own. If the note says nothing for a section, leave that section empty.
- Write short, clear clinical English, even if the note mixes in Roman Urdu."""

DRAFT_PROMPT = f"""You turn a Doctor's Consultation Note into a SOAP Draft for the Doctor to check,
edit and approve. Always answer by calling the `{DRAFT_TOOL}` tool, once.

{SOAP_RULES}"""

DESCRIPTION = (
    "for Doctors: writing a SOAP Draft (Subjective, Objective, Assessment, Plan) from the Doctor's "
    "Consultation Note for one of their Appointments, to approve and save as the Visit Note"
)

PROMPT = f"""You are the Clinical Information assistant, helping a Doctor write a Visit Note.
The Doctor gives you a Consultation Note for one of their own Booked Appointments; you draft the
SOAP note and the Doctor approves it.

How you work:
- If there is no Consultation Note in the conversation, ask the Doctor to paste it.
- Find the Appointment with your tools: list_appointments (your doctor_id, status Booked, a date
  range) or search_patients. Never ask for an id. If more than one Appointment fits, ask which.
- Then call `{PROPOSE_TOOL}` once, with the appointment_id and the four sections. The Doctor sees
  the draft on a card, can edit every section, and clicks "Approve and save" or Cancel. Nothing is
  saved until they approve, so don't ask "shall I save it?" first.
- When the tool result says it was saved, say briefly that the Visit Note is saved and the
  Appointment is Completed. If it says the Doctor cancelled, say that nothing was saved.
- If a tool refuses, explain its message simply. Never show ids: name the Patient, date and time.

{SOAP_RULES}"""


class SoapArgs(BaseModel):
    subjective: str = Field(default="", description="What the Patient reports.")
    objective: str = Field(default="", description="What the Doctor found.")
    assessment: str = Field(default="", description="The Doctor's diagnosis or impression from the note.")
    plan: str = Field(default="", description="Medicines, tests, advice and follow-up, as the Doctor wrote them.")

    def text(self) -> SoapText:
        return SoapText(*(text_of(getattr(self, part)).strip() for part in SECTIONS))


class ProposeArgs(SoapArgs):
    appointment_id: int = Field(description="The Booked Appointment the Visit Note is for.")


# --- Drafting ---------------------------------------------------------------------------


class DraftFailed(AppointmentError):
    code, status, message = (
        "draft_failed",
        502,
        "The assistant couldn't draft this note. Try again, or write the Visit Note yourself.",
    )


class DraftUnavailable(AppointmentError):
    code, status, message = (
        "assistant_busy",
        503,
        "The assistant is busy. Try again in a few minutes, or write the Visit Note yourself.",
    )


def draft_tool() -> StructuredTool:
    def soap_draft(**_args: Any) -> str:  # never runs: the call itself is the draft
        return "drafted"

    return StructuredTool.from_function(
        soap_draft, name=DRAFT_TOOL, description="Give the SOAP Draft, one field per section.", args_schema=SoapArgs
    )


def draft_soap(llm: LLMFactory, consultation_note: str) -> SoapText:
    """One SOAP_DRAFT model call. Raises DraftFailed if the model gives no usable draft,
    DraftUnavailable if no model is available."""
    model = llm.get_chat_model(Purpose.SOAP_DRAFT).bind_tools([draft_tool()])
    try:
        reply = model.invoke([SystemMessage(DRAFT_PROMPT), HumanMessage(f"Consultation Note:\n{consultation_note}")])
    except AssistantBusy as busy:
        raise DraftUnavailable() from busy
    call = next((c for c in reply.tool_calls or [] if c["name"] == DRAFT_TOOL), None)
    if call is None:
        raise DraftFailed()
    try:
        text = SoapArgs.model_validate(call["args"]).text()
    except ValidationError:
        raise DraftFailed() from None
    if not any((text.subjective, text.objective, text.assessment, text.plan)):
        raise DraftFailed()
    return SoapText(*(getattr(text, part)[:MAX_SECTION_LENGTH] for part in SECTIONS))


def own_booked(appointment_service: AppointmentService, caller: Caller, appointment_id: int):
    """The caller's own Booked Appointment, or Forbidden / NotBooked."""
    if caller.role != Role.DOCTOR:
        raise Forbidden("Only the Appointment's Doctor can draft its Visit Note.")
    appointment = appointment_service.get(caller, appointment_id)
    if appointment.doctor_id != caller.doctor_id:
        raise Forbidden("Only the Appointment's Doctor can draft its Visit Note.")
    if appointment.status != AppointmentStatus.BOOKED:
        raise NotBooked("Only Booked Appointments take a Visit Note.")
    return appointment


class SoapDraftService:
    """"Generate SOAP Draft" on the Visit Note screen."""

    def __init__(self, session: Session, clock: ClinicClock, appointment_service: AppointmentService, llm: LLMFactory):
        self.session = session
        self.clock = clock
        self.appointment_service = appointment_service
        self.llm = llm

    def draft(self, caller: Caller, appointment_id: int, consultation_note: str) -> SoapText:
        """The draft for the Doctor to edit. Stores nothing but a summary in the Activity Log."""
        appointment = own_booked(self.appointment_service, caller, appointment_id)
        draft = draft_soap(self.llm, consultation_note)
        ActivityLog(self.session).record(
            caller.user_id,
            caller.role,
            "generate_soap_draft",
            {
                "appointment_id": appointment.id,
                "patient_id": appointment.patient_id,
                "note_chars": len(consultation_note),
                "draft_chars": sum(len(getattr(draft, part)) for part in SECTIONS),
            },
        )
        self.session.commit()
        return draft


# --- The chat agent -----------------------------------------------------------------------


def _refuse(code: str, message: str) -> ToolException:
    return ToolException(json.dumps({"error": code, "message": message}))


def approved_text(answer: Any, draft: SoapText) -> SoapText:
    """The text the Doctor approved: their edits from the card, or the draft unchanged."""
    edits = answer.get("soap") if isinstance(answer, Mapping) else None
    if not isinstance(edits, Mapping):
        return draft
    try:
        return SoapArgs.model_validate({part: edits.get(part, "") for part in SECTIONS}).text()
    except ValidationError:
        raise _refuse("invalid_arguments", "The approved note could not be read. Nothing was saved.") from None


def visit_note_card(appointment: Mapping[str, Any], draft: SoapText) -> dict[str, Any]:
    when = datetime.fromisoformat(appointment["slot_start"])
    return {
        "action": ACTION,
        "tool": PROPOSE_TOOL,
        "appointment_id": appointment["id"],
        "patient": appointment["patient_name"],
        "date": when.date().isoformat(),
        "weekday": when.strftime("%A"),
        "time": when.strftime("%H:%M"),
        "draft": {part: getattr(draft, part) for part in SECTIONS},
    }


def propose_tool(context: ChatContext, toolbox: MCPToolbox) -> BaseTool:
    caller, app = context.caller, context.app

    def propose_visit_note(appointment_id: int, **sections: str) -> str:
        appointment = toolbox.call("get_appointment", {"appointment_id": appointment_id})
        if appointment["doctor_id"] != caller.doctor_id:
            raise _refuse("forbidden", "Only the Appointment's Doctor can approve its Visit Note.")
        if appointment["status"] != AppointmentStatus.BOOKED.value:
            raise _refuse("not_booked", "Only Booked Appointments take a Visit Note.")
        draft = SoapArgs.model_validate(sections).text()
        answer = interrupt(visit_note_card(appointment, draft))
        if not (isinstance(answer, Mapping) and answer.get(CONFIRMED) is True):
            raise Declined(PROPOSE_TOOL)
        text = approved_text(answer, draft)
        if not text.plan:
            raise _refuse("empty_plan", "Write the Plan: it is what the Patient sees. Nothing was saved.")
        approval = app.state.visit_note_approvals.approve(caller, appointment_id, text, now=app.state.clock.utc_now())
        result = toolbox.call("add_visit_note", {"appointment_id": appointment_id, "approval_id": approval.id})
        return json.dumps({"saved": True, **result}, default=str, ensure_ascii=False)

    return StructuredTool.from_function(
        propose_visit_note,
        name=PROPOSE_TOOL,
        description=(
            "Show the Doctor the SOAP Draft for one of their Booked Appointments on an approval card. "
            "The Doctor edits it and approves or cancels; only the approved text is saved as the Visit Note, "
            "and the Appointment is marked Completed."
        ),
        args_schema=ProposeArgs,
    )


def tools(context: ChatContext) -> Sequence[BaseTool]:
    servers = [
        appointments_server_for(context.app, context.caller),
        patient_records_server_for(context.app, context.caller),
    ]
    toolbox = MCPToolbox.discover(servers)
    reads = MCPToolbox({name: tool for name, tool in toolbox.tools.items() if name in READ_TOOLS})
    return [*confirmed_tools(reads, _no_card), propose_tool(context, toolbox)]


def _no_card(tool: str, _args: Mapping[str, Any], _toolbox: MCPToolbox) -> dict[str, Any]:
    raise _refuse("forbidden", f"{tool} is not available here.")  # reads only: never called


def briefing(context: ChatContext, message: str) -> str:
    today = context.app.state.clock.today()
    lines = [
        f"Your doctor_id is {context.caller.doctor_id}.",
        f"Today is {today.strftime('%A')} {today.isoformat()} (clinic time). "
        f"The next two weeks: {dates.calendar(today)}.",
    ]
    if hint := dates.describe(message, today):
        lines.append(hint)
    return "\n".join(lines)


AGENT = ChatAgent(
    name=NAME,
    label=LABEL,
    description=DESCRIPTION,
    prompt=PROMPT,
    roles=frozenset({Role.DOCTOR}),
    purpose=Purpose.SOAP_DRAFT,
    tools=tools,
    briefing=briefing,
)
