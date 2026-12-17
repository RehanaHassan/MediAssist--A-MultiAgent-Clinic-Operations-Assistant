"""What every MCP server here shares: one Activity Log entry per tool call, and
refusals the model can read.

A tool function runs its work through `ToolCall.run`, which opens a database
session, records the call's one Activity Log entry (who, Role, tool, argument
summary, result; the entry's timestamp is the time) and turns every failure into a
`ToolRefusal`. `CallerMCP.call_tool` covers the calls that never reach the
function (arguments that fail validation, an unknown tool), so those are logged
too, and sends every refusal back as JSON: {"error": "<rule code>", "message": "..."}.
"""

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session, sessionmaker

from mediassist.activity_log import REFUSED, SUCCESS, ActivityLog, ActivityLogHook
from mediassist.appointments import AppointmentChange, AppointmentError, AppointmentHook, Caller, RefusedChange
from mediassist.models import Role
from mediassist.patients import PatientError

log = logging.getLogger("mediassist.mcp")

T = TypeVar("T")

INVALID_ARGUMENTS = "invalid_arguments"
UNKNOWN_TOOL = "unknown_tool"
INTERNAL_ERROR = "internal_error"


class ToolRefusal(Exception):
    """A tool call that did not happen: a stable rule code and plain-English text."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_json(self) -> str:
        return json.dumps({"error": self.code, "message": self.message})


class ToolCall:
    """One tool call by one caller. Also an AppointmentHook and a ChangeLog (for the
    Patient and Visit Note services), so a change the call makes is logged inside the
    change's own transaction."""

    def __init__(self, caller: Caller, tool: str, args: Mapping[str, object]):
        self.caller = caller
        self.tool = tool
        self.args = dict(args)
        self.logged = False

    def record(self, session: Session, result: str, extra: Mapping[str, object] | None = None) -> None:
        if self.logged:
            return
        ActivityLog(session).record(
            self.caller.user_id, self.caller.role, self.tool, {**self.args, **(extra or {})}, result
        )
        self.logged = True

    # AppointmentHook --------------------------------------------------------

    def changed(self, session: Session, change: AppointmentChange) -> None:
        appointment = change.appointment
        self.record(
            session,
            SUCCESS,
            {
                "appointment_id": appointment.id,
                "patient_id": appointment.patient_id,
                "doctor_id": appointment.doctor_id,
                "slot_start": appointment.slot_start,
            },
        )

    def refused(self, session: Session, refusal: RefusedChange) -> None:
        self.record(session, f"{REFUSED}: {refusal.error.code}")

    # ChangeLog --------------------------------------------------------------

    def change_made(self, session: Session, caller: Caller, action: str, args: str | Mapping[str, object]) -> None:
        self.record(session, SUCCESS, args if isinstance(args, Mapping) else None)

    # Running ----------------------------------------------------------------

    def run(self, session_factory: sessionmaker[Session], work: Callable[[Session], T]) -> T:
        """Run `work` in a fresh session and log the call exactly once.

        A change made through the Appointment service is logged by the hook above,
        in its transaction. Anything else (reads, refusals before the service is
        reached) is logged here once `work` returns or fails."""
        session = session_factory()
        try:
            try:
                result = work(session)
            except (AppointmentError, PatientError, ToolRefusal) as error:
                session.rollback()
                self.record(session, f"{REFUSED}: {error.code}")
                session.commit()
                raise error if isinstance(error, ToolRefusal) else ToolRefusal(error.code, error.message) from None
            except Exception:
                session.rollback()
                log.exception("mcp_tool_failed", extra={"tool": self.tool})
                self.record(session, f"error: {INTERNAL_ERROR}")
                session.commit()
                raise ToolRefusal(INTERNAL_ERROR, "Something went wrong on our side. Please use the screens instead.") from None
            self.record(session, SUCCESS)
            session.commit()
            return result
        finally:
            session.close()


def tool_hooks(hooks: Sequence[AppointmentHook]) -> list[AppointmentHook]:
    """The app's Appointment hooks without the Activity Log one: a tool call's own
    entry replaces the per-change entry, so each call makes exactly one."""
    return [hook for hook in hooks if not isinstance(hook, ActivityLogHook)]


def require_role(caller: Caller, roles: Sequence[Role], message: str) -> None:
    if caller.role not in roles:
        raise ToolRefusal("forbidden", message)


class CallerMCP(FastMCP):
    """A FastMCP server bound to one verified caller.

    `unlogged_args` names arguments that never go into the Activity Log, even when a
    call's arguments fail validation (a Patient's name or mobile number, say)."""

    def __init__(
        self,
        name: str,
        caller: Caller,
        session_factory: sessionmaker[Session],
        *,
        unlogged_args: frozenset[str] = frozenset(),
        **kwargs: Any,
    ):
        super().__init__(name, log_level="WARNING", **kwargs)
        self.caller = caller
        self.session_factory = session_factory
        self.unlogged_args = unlogged_args

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        try:
            return await super().call_tool(name, arguments)
        except ToolError as error:
            refusal = error.__cause__
            if isinstance(refusal, ToolRefusal):  # the tool ran and logged itself
                raise ToolError(refusal.to_json()) from None
            # The tool never ran: unknown name, or arguments that failed validation.
            if self._tool_manager.get_tool(name) is None:
                refusal = ToolRefusal(UNKNOWN_TOOL, f"There is no tool called {name}.")
            else:
                refusal = ToolRefusal(INVALID_ARGUMENTS, f"The arguments were not valid: {_reason(error)}")
            logged = {key: value for key, value in (arguments or {}).items() if key not in self.unlogged_args}
            call = ToolCall(self.caller, name, logged)
            session = self.session_factory()
            try:
                call.record(session, f"{REFUSED}: {refusal.code}")
                session.commit()
            finally:
                session.close()
            raise ToolError(refusal.to_json()) from None


def _reason(error: ToolError) -> str:
    """The validation problem in a line, without echoing long argument values."""
    cause = error.__cause__
    errors = getattr(cause, "errors", None)
    if callable(errors):
        return "; ".join(
            f"{'.'.join(str(part) for part in e.get('loc', ())) or 'arguments'}: {e.get('msg', 'invalid')}"
            for e in errors()
        )
    return str(cause or error)[:200]
