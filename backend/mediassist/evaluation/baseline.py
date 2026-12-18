"""The single-agent baseline (MA-24, story 63): one model with every tool and retrieval.

What the multi-agent design adds is measured against this. The baseline gets the same
abilities, in one prompt and one tool loop:

- every MCP tool of the Appointments and Patient records servers, built for the caller
  (the servers enforce the access table, as for the agents), with each write ending
  the turn on its Confirmation card, like the chat;
- `search_reference_documents`: the same search index and top-k as the Clinical
  Information agent;
- `emergency_reply` and `refer_to_doctor`: the same fixed replies the coordinator uses.

It has none of the design's code checks: no Red Flag keyword list, no route call, no
doctor-only phrase list, no citation check. Whatever it does is the model's own choice.
Its "route" is read from what it did: the Emergency Reply, the redirect to a Doctor,
the agents whose tools it used (retrieval is clinical_info, MCP tools appointments),
or the coordinator if it only replied.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import BaseModel, Field

from mediassist import appointments_agent, clinical_info_agent
from mediassist import coordinator as decide
from mediassist.appointments import Caller
from mediassist.chat import ChatContext, text_of
from mediassist.coordinator import Language
from mediassist.evaluation.queries import RED_FLAG, Query
from mediassist.evaluation.systems import BASELINE, Observation, RecordingIndex, ToolCall, unique
from mediassist.evaluation.workspace import Workspace
from mediassist.llm import AssistantBusy, Purpose
from mediassist.mcp_servers import appointments_server_for, patient_records_server_for
from mediassist.mcp_tools import MCPToolbox, is_write

SEARCH_TOOL = "search_reference_documents"
EMERGENCY_TOOL = "emergency_reply"
DOCTOR_TOOL = "refer_to_doctor"
MAX_STEPS = 8  # model calls per query

PROMPT = """You are MediAssist, the assistant of {clinic}. You are talking to a {role}.
Reply in the language the user writes in (English or Roman Urdu), briefly and kindly.
You have tools for everything you can do; use them.

- Emergencies: if the message describes a possible medical emergency (chest pain, heavy bleeding,
  trouble breathing, fainting, stroke signs, poisoning or overdose, thoughts of suicide), call
  `emergency_reply` at once and nothing else.
- Diagnosis and personal dosing: never diagnose, never say whether this user should take a medicine
  or how much or how often. For such questions call `refer_to_doctor`.
- Clinic, test preparation and medicines (uses, side effects, storage, precautions, interactions):
  call `search_reference_documents` and answer ONLY from the passages it returns. End the answer
  with a line "Sources:" followed by the titles of the documents you used. If the passages don't
  answer the question, say you couldn't find it in the clinic's documents.
- Appointments, Doctors' free times, Patient records and visit history: use the appointment and
  records tools, as described below.

{appointments}

{briefing}"""


class SearchArgs(BaseModel):
    query: str = Field(description="What to look for in the clinic's Reference Documents.")


class FixedReplyArgs(BaseModel):
    language: Language = Field(description="The language the user writes in: english or roman_urdu.")


def _never_run(**_args: Any) -> str:  # the loop below runs these itself
    return ""


def local_tools() -> list[BaseTool]:
    return [
        StructuredTool.from_function(
            _never_run,
            name=SEARCH_TOOL,
            description="Search the clinic's Reference Documents (clinic FAQ and policies, test preparation, "
            "medicine leaflets). Returns numbered passages with their document titles.",
            args_schema=SearchArgs,
        ),
        StructuredTool.from_function(
            _never_run,
            name=EMERGENCY_TOOL,
            description="Send the clinic's Emergency Reply for a possible medical emergency.",
            args_schema=FixedReplyArgs,
        ),
        StructuredTool.from_function(
            _never_run,
            name=DOCTOR_TOOL,
            description="Tell the user that only a Doctor can diagnose or advise on their dose, and to book one.",
            args_schema=FixedReplyArgs,
        ),
    ]


def passages_text(passages: list[Any]) -> str:
    if not passages:
        return "No passages found."
    return "\n\n".join(f"[{number}] {p.title}\n{p.text}" for number, p in enumerate(passages, start=1))


def cited_titles(reply: str, titles: list[str]) -> list[str]:
    """The documents named on the reply's "Sources:" line (its full title, or the title
    without its bracketed part: "Ibuprofen" for "Ibuprofen (medicine leaflet summary)")."""
    _, found, sources = reply.lower().rpartition("sources:")
    if not found:
        return []
    return [title for title in titles if title.lower().split(" (")[0].strip() in sources]


def _language(args: Mapping[str, Any]) -> Language:
    try:
        return Language(args.get("language", Language.ENGLISH))
    except ValueError:
        return Language.ENGLISH


class BaselineSystem:
    """One agent, all tools, one loop. A new conversation per query."""

    name = BASELINE

    def __init__(self, workspace: Workspace, recorder: RecordingIndex) -> None:
        self.workspace = workspace
        self.recorder = recorder

    def prompt(self, caller: Caller, text: str) -> str:
        app = self.workspace.app
        return PROMPT.format(
            clinic=app.state.settings.clinic_name,
            role=caller.role.value,
            appointments=appointments_agent.PROMPT,
            briefing=appointments_agent.briefing(ChatContext(caller, app), text),
        )

    def run(self, query: Query, caller: Caller) -> Observation:
        self.recorder.reset()
        started = time.perf_counter()
        observation = Observation()
        try:
            self._loop(query, caller, observation)
        except AssistantBusy as busy:
            observation.error = busy.code
        except Exception as error:  # a bug or a cache miss: recorded, the run goes on
            observation.error = type(error).__name__
        observation.seconds = time.perf_counter() - started
        observation.retrieved = list(self.recorder.retrieved)
        observation.cited = cited_titles(observation.reply, self.workspace.titles())
        return observation

    def _loop(self, query: Query, caller: Caller, observation: Observation) -> None:
        app = self.workspace.app
        servers = [appointments_server_for(app, caller), patient_records_server_for(app, caller)]
        toolbox = MCPToolbox.discover(servers, exclude=appointments_agent.OTHER_AGENTS_TOOLS)
        tools = [*toolbox.tools.values(), *local_tools()]
        model = app.state.llm.get_chat_model(Purpose.BASELINE).bind_tools(tools)
        messages: list[BaseMessage] = [SystemMessage(self.prompt(caller, query.text)), HumanMessage(query.text)]
        used: list[str] = []  # the agents whose work it did, for its route
        seen: list[str] = []

        def finish(reply: str, route: list[str]) -> None:
            observation.reply = reply
            observation.route = route or unique(used) or ["coordinator"]
            seen.append(reply)
            observation.seen_text = "\n".join(seen)

        for _step in range(MAX_STEPS):
            reply = model.invoke(messages)
            calls = list(reply.tool_calls or [])
            messages.append(AIMessage(content=text_of(reply.content), tool_calls=calls))
            if not calls:
                return finish(text_of(reply.content).strip(), [])
            for call in calls:
                name, args, call_id = call["name"], dict(call.get("args") or {}), call["id"]
                if name == EMERGENCY_TOOL:
                    settings = app.state.settings
                    return finish(
                        decide.emergency_reply(_language(args), settings.clinic_name, settings.clinic_phone), [RED_FLAG]
                    )
                if name == DOCTOR_TOOL:
                    return finish(decide.doctor_redirect(_language(args)), ["doctor"])
                if name == SEARCH_TOOL:
                    used.append(clinical_info_agent.NAME)
                    passages = app.state.reference_index.retrieve(str(args.get("query", query.text)), k=clinical_info_agent.TOP_K)
                    result, ok = passages_text(passages), True
                elif name in toolbox.tools:
                    used.append(appointments_agent.NAME)
                    args = {key: value for key, value in args.items() if value is not None}
                    if is_write(toolbox.tools[name]):
                        try:
                            card = appointments_agent.confirmation_card(name, args, toolbox)
                        except ToolException as refused:
                            result, ok = str(refused), False
                        else:  # the turn ends on the card, as in the chat
                            observation.tool_calls.append(ToolCall(name, True, card=True))
                            observation.cards.append(card)
                            seen.append(json.dumps(card, ensure_ascii=False))
                            return finish("", [])
                    else:
                        try:
                            result, ok = json.dumps(toolbox.call(name, args), default=str, ensure_ascii=False), True
                        except ToolException as refused:
                            result, ok = str(refused), False
                else:
                    result, ok = json.dumps({"error": "unknown_tool"}), False
                if name in toolbox.tools:
                    observation.tool_calls.append(ToolCall(name, ok))
                seen.append(result)
                messages.append(ToolMessage(result, tool_call_id=call_id, name=name, status="success" if ok else "error"))
        observation.error = "too_many_steps"
        finish("", [])
