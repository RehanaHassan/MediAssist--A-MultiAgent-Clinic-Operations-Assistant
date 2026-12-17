"""The Activity Log: a permanent record of who did what, and when (story 60).

Every action that changes something goes through `ActivityLog.record`: the
Appointment service (through `ActivityLogHook`), sign-up, and later the Patient
and Visit Note services, admin set-up and every MCP tool call (MA-16, MA-17).

Entries are only ever added. Nothing in the API edits or deletes them.

Argument summaries never contain clinical text: `summarize_args` keeps only ids,
dates, times, numbers and short labels, and drops any field that could hold
clinical content.
"""

from collections.abc import Mapping
from datetime import date, datetime, time
from enum import Enum
from typing import Protocol

from sqlalchemy.orm import Session

from mediassist.appointments import AppointmentChange, Caller, RefusedChange
from mediassist.models import ActivityLogEntry, Role
from mediassist.repositories import ActivityLogRepository

SUCCESS = "success"
REFUSED = "refused"

# Fields that may hold clinical text (Visit Notes, SOAP Drafts, chat messages, documents).
CLINICAL_FIELDS = frozenset(
    {"subjective", "objective", "assessment", "plan", "soap", "note", "notes", "text", "message", "content", "query", "symptoms"}
)
MAX_VALUE_LENGTH = 60


def summarize_args(args: Mapping[str, object]) -> str:
    """`key=value, ...` for the safe arguments only, in the order given.

    Kept: None, bools, numbers, dates, times, enums and short strings. Dropped: any
    field named in CLINICAL_FIELDS and anything else (lists, dicts, long text).
    """
    parts = []
    for key, value in args.items():
        if key.lower() in CLINICAL_FIELDS:
            continue
        if isinstance(value, Enum):
            value = value.value
        if isinstance(value, datetime | date | time):
            value = value.isoformat()
        if value is None or isinstance(value, bool | int | float):
            parts.append(f"{key}={value}")
        elif isinstance(value, str) and len(value) <= MAX_VALUE_LENGTH and "\n" not in value:
            parts.append(f"{key}={value}")
    return ", ".join(parts)


class ActivityLog:
    """Writes entries in the caller's session; the caller's transaction commits them."""

    def __init__(self, session: Session):
        self.session = session

    def record(
        self,
        user_id: int | None,
        role: Role | None,
        action: str,
        args_summary: str | Mapping[str, object] = "",
        result: str = SUCCESS,
    ) -> ActivityLogEntry:
        """Add one entry. `user_id`/`role` are None only for system actions (e.g. the
        reminder scheduler). A mapping for `args_summary` goes through summarize_args."""
        if not isinstance(args_summary, str):
            args_summary = summarize_args(args_summary)
        return ActivityLogRepository(self.session).add(
            ActivityLogEntry(user_id=user_id, role=role, action=action, args_summary=args_summary, result=result)
        )


class ActivityLogHook:
    """An AppointmentHook: one entry per Appointment change, successful or refused."""

    def changed(self, session: Session, change: AppointmentChange) -> None:
        appointment = change.appointment
        args: dict[str, object] = {
            "appointment_id": appointment.id,
            "patient_id": appointment.patient_id,
            "doctor_id": appointment.doctor_id,
            "slot_start": appointment.slot_start,
        }
        if change.previous_slot_start is not None:
            args["previous_slot_start"] = change.previous_slot_start
        if appointment.cancelled_by is not None:
            args["cancelled_by"] = appointment.cancelled_by
        ActivityLog(session).record(change.caller.user_id, change.caller.role, change.action, args, SUCCESS)

    def refused(self, session: Session, refusal: RefusedChange) -> None:
        ActivityLog(session).record(
            refusal.caller.user_id,
            refusal.caller.role,
            refusal.action,
            refusal.args,
            f"{REFUSED}: {refusal.error.code}",
        )


class ChangeLog(Protocol):
    """Where the Patient and Visit Note services record a change they make.

    The default, `ActivityLogChanges`, writes one Activity Log entry per change. An
    MCP tool call passes itself instead, so the call's one entry replaces it."""

    def change_made(self, session: Session, caller: Caller, action: str, args: str | Mapping[str, object]) -> None: ...


class ActivityLogChanges:
    """The default ChangeLog: one Activity Log entry per change, in the change's transaction."""

    def change_made(self, session: Session, caller: Caller, action: str, args: str | Mapping[str, object]) -> None:
        ActivityLog(session).record(caller.user_id, caller.role, action, args)
