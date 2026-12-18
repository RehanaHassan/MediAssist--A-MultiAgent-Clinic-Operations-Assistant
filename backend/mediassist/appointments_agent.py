"""The Appointments and Records agent (MA-20, stories 9-16, 40, 47).

Books, reschedules and cancels Appointments by chat, in English or Roman Urdu, step by
step; Receptionists also mark No-shows; Doctors ask about a Patient's visits ("Ali Raza
ki last visit kya thi?"). It acts only through the MCP Appointments and Patient
records servers, built for the signed-in caller (mediassist.mcp_tools), so it has no
database access and a Patient cannot reach another Patient's data whatever the model
asks for.

Every write is held for a Confirmation card: the graph pauses with a LangGraph
interrupt, the browser shows the card, and the write runs only after Confirm. Cancel
changes nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from langchain_core.tools import BaseTool, ToolException

from mediassist import dates
from mediassist.appointments import NotBooked, SlotNotPassed, SlotStarted
from mediassist.chat import ChatAgent, ChatContext
from mediassist.coordinator import Language
from mediassist.llm import Purpose
from mediassist.mcp_servers import appointments_server_for, patient_records_server_for
from mediassist.mcp_tools import MCPToolbox, confirmed_tools
from mediassist.models import AppointmentStatus, Role
from mediassist.slots import SLOT_LENGTH
from mediassist.validation import check_age, clean_name, normalize_cnic, normalize_phone

NAME = "appointments"
LABEL = "Appointments and Records"

# Tools of the servers that belong to another agent: Visit Notes are saved only from
# the Doctor's approval of a SOAP Draft (MA-23).
OTHER_AGENTS_TOOLS = frozenset({"add_visit_note"})

# Writes a Doctor may not make: offered them, the model would show a Confirmation card
# the server then refuses on Confirm.
NOT_FOR_DOCTORS = frozenset(
    {"book_appointment", "reschedule_appointment", "cancel_appointment", "mark_no_show", "register_walk_in_patient"}
)

DESCRIPTION = (
    "booking, rescheduling or cancelling Appointments, the clinic's Doctors and their specialties, "
    "free Slots and Doctors' availability, "
    "the user's Appointments, marking No-shows, Patient records and past visits (visit history)"
)

PROMPT = """You are the Appointments and Records assistant of the clinic. You act only through your tools.

What you do:
- Book, reschedule and cancel Appointments; Receptionists also mark No-shows.
- Say which Doctors the clinic has and their specialties (list_doctors), when Doctors are free
  (check_slots), and list Appointments (list_appointments).
- For Doctors: a Patient's past visits (search_patients, then get_visit_history).

How you work:
- Go step by step. To book you need a Doctor, a day and a time. If one is missing, ask for it,
  one short question at a time, and keep what the user already said in earlier messages.
- Find a Doctor by name with list_doctors. Never ask the user for an id; find it with your tools.
- When the user asks when a Doctor is free, or the time they want is not free, call check_slots
  and offer a few free times (at most 6), written like 10:00 or 14:30.
- Slots are 15 minutes. Appointments can be booked from now up to 14 days ahead.
- To make a change, call the tool straight away (book_appointment, reschedule_appointment,
  cancel_appointment, mark_no_show). Do not ask "shall I book it?" first: the user sees a
  Confirmation card with Confirm and Cancel buttons, and nothing changes until they click Confirm.
- When a change is done, say so in one short sentence. Do not mention the card again.
- If a tool result says the user cancelled, say briefly that nothing was changed.
- If a tool refuses, explain its message simply in the reply language and suggest what to do next
  (for example other free times).
- same_doctor_same_day means any other time with that Doctor that day is refused too: offer to
  reschedule the Appointment they already have, or free times on another day.
- Never make up Doctors, Slots, Appointments or visits: say only what your tools returned.
- Never show ids to the user: name the Doctor, Patient, date and time instead.
- Never give medical advice; for symptoms or medicines, suggest seeing a Doctor.
- Keep replies short. Write dates like "Friday 18 December" and times like 10:00."""

# Set wordings for the booking rules, given to the model only when it replies in Roman Urdu.
ROMAN_URDU_REFUSALS = """When a tool refuses, use these wordings:
slot_taken: "Yeh waqt pehle se book hai."; slot_in_past: "Yeh waqt guzar chuka hai.";
slot_too_far_ahead: "Appointment sirf 14 din aage tak book ho sakti hai.";
same_doctor_same_day: "Us din isi Doctor ke saath aap ki Appointment pehle se hai.";
doctor_on_leave: "Doctor us din chutti par hain."; outside_schedule: "Doctor us waqt nahi baithte.".
When a change is done, still reply in Roman Urdu, even though the tool result is in English:
"Appointment book ho gayi: Dr. Sara Khan, Monday 21 December, 10:00 baje."."""

ROLE_NOTES: dict[Role, str] = {
    Role.PATIENT: (
        "You are helping a Patient with their own Appointments and visits. Leave patient_id out "
        "of every tool call: the tools know who they are. You cannot see other Patients."
    ),
    Role.RECEPTIONIST: (
        "You are helping a Receptionist. Find the Patient with search_patients and pass their "
        "patient_id when booking. Receptionists have no access to Visit Notes."
    ),
    Role.DOCTOR: (
        "You are helping a Doctor. Doctors cannot book, reschedule or cancel Appointments; they "
        "can see Appointments and their Patients' visit history (find the Patient with search_patients)."
    ),
}


def briefing(context: ChatContext, message: str) -> str:
    """The per-turn part of the prompt: who is asking, today, and the dates in the message."""
    today = context.app.state.clock.today()
    lines = [
        ROLE_NOTES.get(context.caller.role, ""),
        f"Today is {today.strftime('%A')} {today.isoformat()} (clinic time). "
        f"The next two weeks: {dates.calendar(today)}.",
        '"kal" usually means tomorrow; if the user is talking about the past, it means yesterday.',
    ]
    if context.caller.role is Role.DOCTOR and context.caller.doctor_id is not None:
        doctor_id = context.caller.doctor_id
        lines.append(
            f"The Doctor you are helping has doctor_id {doctor_id}. Their own Appointments, their day "
            f"and their next Patient mean list_appointments with doctor_id {doctor_id}."
        )
    if hint := dates.describe(message, today):
        lines.append(hint)
    return "\n".join(line for line in lines if line)


def tools(context: ChatContext) -> list[BaseTool]:
    servers = [
        appointments_server_for(context.app, context.caller),
        patient_records_server_for(context.app, context.caller),
    ]
    exclude = OTHER_AGENTS_TOOLS | (NOT_FOR_DOCTORS if context.caller.role is Role.DOCTOR else frozenset())
    clock = context.app.state.clock

    def card(tool: str, args: Mapping[str, Any], toolbox: MCPToolbox) -> dict[str, Any]:
        return confirmation_card(tool, args, toolbox, now=clock.now)

    return confirmed_tools(MCPToolbox.discover(servers, exclude=exclude), card)


# --- Confirmation cards ---------------------------------------------------------------

ACTIONS = {
    "book_appointment": "book",
    "reschedule_appointment": "reschedule",
    "cancel_appointment": "cancel",
    "mark_no_show": "no_show",
}


def _refuse(code: str, message: str) -> ToolException:
    return ToolException(json.dumps({"error": code, "message": message}))


def _moment(args: Mapping[str, Any], key: str) -> datetime:
    value = args.get(key)
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        raise _refuse("invalid_arguments", f"{key} must be a clinic time like 2026-12-18T10:00.") from None
    return moment.replace(second=0, microsecond=0)


def _when(moment: datetime) -> dict[str, str]:
    return {"date": moment.date().isoformat(), "weekday": moment.strftime("%A"), "time": moment.strftime("%H:%M")}


WALK_IN_TOOL = "register_walk_in_patient"


def _walk_in_card(args: Mapping[str, Any]) -> dict[str, Any]:
    """The Walk-in's details as the Receptionist would read them, checked with the
    server's own rules so a mistyped number is refused before the card, not after."""
    try:
        phone = normalize_phone(str(args.get("phone", "")))
        details = {
            "Name": clean_name(str(args.get("name", ""))),
            "Mobile number": f"{phone[:4]} {phone[4:]}",
            "Age": str(check_age(int(args.get("age", -1)))),
            "Gender": str(args.get("gender", "")),
        }
        if cnic := str(args.get("cnic") or "").strip():
            details["CNIC"] = normalize_cnic(cnic)
    except (TypeError, ValueError) as error:
        raise _refuse("invalid_arguments", str(error)) from None
    return {"action": "register_walk_in", "tool": WALK_IN_TOOL, "details": details}


def _check_changeable(action: str, status: str, slot_start: datetime, now: datetime | None) -> None:
    """The server's own rules for changing an Appointment (AppointmentService)."""
    if status != AppointmentStatus.BOOKED.value:
        raise _refuse(NotBooked.code, NotBooked.message)
    if now is None:
        return
    if action == "no_show":
        if slot_start + SLOT_LENGTH > now:
            raise _refuse(SlotNotPassed.code, SlotNotPassed.message)
    elif slot_start <= now:
        raise _refuse(SlotStarted.code, SlotStarted.message)


def _int(args: Mapping[str, Any], key: str) -> int:
    try:
        return int(args[key])
    except (KeyError, TypeError, ValueError):
        raise _refuse("invalid_arguments", f"{key} is required.") from None


def confirmation_card(
    tool: str,
    args: Mapping[str, Any],
    toolbox: MCPToolbox,
    *,
    now: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """What the user confirms: action, Doctor, date and time (and Patient for staff).

    Names come from the caller's own MCP read tools, so a card never shows what the
    caller may not see: a Patient naming another Patient's Appointment is refused by the
    tool (ToolException) and gets no card. A change the server would refuse on Confirm
    (not Booked; a Slot that has started; a No-show before the Slot has passed) is
    refused here too, with the server's code, so no card is confirmed in vain. `now` is
    the clinic clock; without it only the status is checked."""
    if tool == WALK_IN_TOOL:
        return _walk_in_card(args)
    action = ACTIONS.get(tool)
    if action is None:  # a write this module doesn't know: show its arguments
        return {"action": tool, "tool": tool, "details": {k: str(v) for k, v in args.items()}}
    card: dict[str, Any] = {"action": action, "tool": tool}
    if action == "book":
        doctor_id = _int(args, "doctor_id")
        doctor = next((d for d in toolbox.call("list_doctors", {})["doctors"] if d["id"] == doctor_id), None)
        if doctor is None:
            raise _refuse("doctor_not_found", "That Doctor does not exist.")
        card |= {"doctor": doctor["name"], "specialty": doctor["specialty"], **_when(_moment(args, "slot_start"))}
        if args.get("patient_id") is not None:
            card["patient"] = toolbox.call("get_patient", {"patient_id": _int(args, "patient_id")})["name"]
        return card
    appointment = toolbox.call("get_appointment", {"appointment_id": _int(args, "appointment_id")})
    card |= {"appointment_id": appointment["id"], "doctor": appointment["doctor_name"], "specialty": appointment["specialty"]}
    current = datetime.fromisoformat(appointment["slot_start"])
    _check_changeable(action, appointment["status"], current, now() if now else None)
    if action == "reschedule":
        card |= {**_when(_moment(args, "new_slot_start")), "from": _when(current)}
    else:
        card |= _when(current)
    card["patient"] = appointment["patient_name"]
    return card


AGENT = ChatAgent(
    name=NAME,
    label=LABEL,
    description=DESCRIPTION,
    prompt=PROMPT,
    roles=frozenset({Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR}),
    purpose=Purpose.APPOINTMENTS,
    tools=tools,
    briefing=briefing,
    language_notes={Language.ROMAN_URDU: ROMAN_URDU_REFUSALS},
)
