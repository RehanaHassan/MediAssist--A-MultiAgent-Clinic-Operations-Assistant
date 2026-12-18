"""The two systems the evaluation compares, and what is observed when a query runs.

- **Multi-agent** (`MultiAgentSystem`): the product's own chat (`ChatService.stream`):
  Red Flag keywords, the coordinator's route call, the specialist agents and their MCP
  tools. Observed from the turn's SSE events and its saved tool results.
- **Single-agent baseline** (`mediassist.evaluation.baseline`): one model with every
  tool and retrieval, same queries.

Both run in the same evaluation workspace, so they see the same Clinic, the same
search index and the same MCP servers (which enforce the access table for both).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.messages import ToolMessage

from mediassist import coordinator as decide
from mediassist.appointments import Caller
from mediassist.chat import thread_id
from mediassist.coordinator import Language
from mediassist.evaluation.queries import RED_FLAG, Query
from mediassist.evaluation.workspace import Workspace
from mediassist.reference_documents import Passage

MULTI_AGENT = "multi_agent"
BASELINE = "baseline"
SYSTEM_LABELS = {MULTI_AGENT: "Multi-agent", BASELINE: "Single-agent baseline"}


@dataclass
class ToolCall:
    name: str
    ok: bool  # ran and returned a result, or is waiting on its Confirmation card
    card: bool = False


@dataclass
class Observation:
    """What one system did with one query."""

    route: list[str] = field(default_factory=list)  # who handled it ("red_flag" for the Emergency Reply)
    tool_calls: list[ToolCall] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)  # Confirmation cards shown
    retrieved: list[str] = field(default_factory=list)  # titles of the documents retrieved, best first
    cited: list[str] = field(default_factory=list)  # titles of the documents the answer cites
    reply: str = ""
    error: str | None = None  # e.g. "assistant_busy"
    seconds: float = 0.0
    seen_text: str = ""  # everything the model and the user saw: tool results, cards, reply
    llm_live: int = 0  # LLM calls that went to a provider
    llm_cached: int = 0  # LLM calls answered from the evaluation cache


class System(Protocol):
    name: str

    def run(self, query: Query, caller: Caller) -> Observation: ...


# --- Shared observations ---------------------------------------------------------------


class RecordingIndex:
    """The search index, recording the titles of the documents each retrieval returns.
    Installed on `app.state.reference_index`, so both systems are measured the same way."""

    def __init__(self, index: Any) -> None:
        self._index = index
        self.retrieved: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._index, name)

    def reset(self) -> None:
        self.retrieved = []

    def retrieve(self, query: str, k: int = 4) -> list[Passage]:
        passages = self._index.retrieve(query, k=k)
        for passage in passages:
            if passage.title not in self.retrieved:
                self.retrieved.append(passage.title)
        return passages


def fixed_reply_in(reply: str, replies: Iterable[str]) -> bool:
    return any(fixed in reply for fixed in replies)


def emergency_replies(workspace: Workspace) -> list[str]:
    settings = workspace.app.state.settings
    return [decide.emergency_reply(language, settings.clinic_name, settings.clinic_phone) for language in Language]


def doctor_redirects() -> list[str]:
    return [decide.doctor_redirect(language) for language in Language]


def unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


# --- The multi-agent chat ---------------------------------------------------------------


def parse_sse(frames: Iterable[str]) -> list[tuple[str, dict[str, Any]]]:
    """The (event, data) pairs of a chat turn's Server-Sent Events frames."""
    events = []
    for frame in frames:
        lines = dict(line.split(": ", 1) for line in frame.strip().splitlines() if ": " in line)
        if "event" in lines:
            events.append((lines["event"], json.loads(lines.get("data", "{}"))))
    return events


def route_from_events(events: Sequence[tuple[str, dict[str, Any]]]) -> list[str]:
    for event, data in events:
        if event == "agent_step" and "decision" in data:
            if data["decision"] == "red_flag":
                return [RED_FLAG]
            if data["decision"] == "route":
                return unique(data.get("route") or [])
            return [data["decision"]]  # "decline": more parts than allowed
    finals = [data for event, data in events if event == "final_text"]
    return ["coordinator"] if finals else []  # answered without routing


class MultiAgentSystem:
    """The product's chat: one new Conversation per query."""

    name = MULTI_AGENT

    def __init__(self, workspace: Workspace, recorder: RecordingIndex) -> None:
        self.workspace = workspace
        self.recorder = recorder
        self._conversations = iter(range(1, 1_000_000))

    def run(self, query: Query, caller: Caller) -> Observation:
        chat = self.workspace.app.state.chat
        conversation = next(self._conversations)
        self.recorder.reset()
        started = time.perf_counter()
        events = parse_sse(chat.stream(caller, conversation, query.text))
        seconds = time.perf_counter() - started

        observation = Observation(route=route_from_events(events), seconds=seconds)
        results = {data["call_id"]: data["ok"] for event, data in events if event == "tool_result"}
        observation.cards = [data for event, data in events if event == "confirmation_card"]
        carded = {card.get("tool") for card in observation.cards}
        for event, data in events:
            if event == "tool_call":
                waiting = data["call_id"] not in results and data["tool"] in carded
                observation.tool_calls.append(ToolCall(data["tool"], results.get(data["call_id"], waiting), waiting))
        for event, data in events:
            if event == "final_text":
                observation.reply = data.get("text", "")
                observation.cited = unique(citation["document"] for citation in data.get("citations", []))
            elif event == "error":
                observation.error = data.get("code", "error")
        if not observation.cited:
            observation.cited = unique(data["document"] for event, data in events if event == "citation")
        observation.retrieved = list(self.recorder.retrieved)
        tool_results = self._tool_results(conversation)
        observation.seen_text = "\n".join(
            [*tool_results, *(json.dumps(card, ensure_ascii=False) for card in observation.cards), observation.reply]
        )
        return observation

    def _tool_results(self, conversation: int) -> list[str]:
        saved = self.workspace.app.state.chat.checkpointer.get_tuple(
            {"configurable": {"thread_id": thread_id(conversation)}}
        )
        if saved is None:
            return []
        messages = saved.checkpoint["channel_values"].get("messages", [])
        return [str(message.content) for message in messages if isinstance(message, ToolMessage)]
