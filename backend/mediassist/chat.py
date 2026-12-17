"""The chat backbone (stories 33-36): a LangGraph graph in the supervisor pattern, saved
in SQLite, streamed to the browser as Server-Sent Events.

    coordinator ──transfer_to_<agent>──▶ <agent> ◀──▶ <agent>_tools
         │                                  │
         └──────── reply ──▶ END ◀── reply ─┘

The coordinator answers itself or hands the turn to one of the specialist agents
registered on `app.state.chat_agents` (later tickets add the Appointments and Records
agent and the Clinical Information agent). Each agent is offered only to the Roles it
serves, and its tools are built per caller, so a tool never takes the caller's identity
from the model.

Each Conversation is one checkpoint thread (`conversation-<id>`); the checkpointer
writes to the app's own SQLite database, so a Conversation is there again after
signing out and in.

A turn streams these events, in this order of appearance:

    agent_step         {agent, label}            an agent starts working
    text_delta         {agent, text}             a piece of reply text, as it is written
    tool_call          {agent, tool, call_id}    a tool starts
    tool_result        {agent, tool, call_id, ok}
    citation           {...}                     a Reference Document passage (MA-22)
    confirmation_card  {...}                     a write waits for Confirm (MA-20)
    final_text         {agent, text}             the whole reply; replaces the deltas
    error              {code, message}           e.g. assistant_busy with BUSY_MESSAGE

Tool arguments and results are not sent: they can hold personal data, and the screen
only needs to say which tool is running.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.config import get_stream_writer
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Command

from mediassist.appointments import Caller
from mediassist.clock import ClinicClock
from mediassist.llm import AssistantBusy, LLMFactory, Purpose
from mediassist.models import Role

log = logging.getLogger("mediassist.chat")

COORDINATOR = "coordinator"
COORDINATOR_LABEL = "Coordinator"
RECURSION_LIMIT = 25  # graph steps per turn; each tool round is two

EVENT_TYPES = (
    "agent_step",
    "text_delta",
    "tool_call",
    "tool_result",
    "citation",
    "confirmation_card",
    "final_text",
    "error",
)

FAILED_MESSAGE = "Something went wrong with the assistant. Please try again, or use the screens."
EMPTY_REPLY = "Sorry, I couldn't work that out. Could you say it another way?"

# What each Role can do on the screens, for the coordinator's prompt.
ROLE_SCREENS: dict[Role, str] = {
    Role.PATIENT: "My appointments, Book, My visit plans and Profile",
    Role.RECEPTIONIST: "Today, Calendar, Patients and Cancelled by Clinic",
    Role.DOCTOR: "My day, each Patient's history and the Visit Note form",
    Role.ADMIN: "Doctors, Leave, Staff and Activity log",
}


@dataclass(frozen=True)
class ChatContext:
    """What an agent's tools are built from: who is asking, and the app (its database,
    clock and MCP servers)."""

    caller: Caller
    app: Any


def _no_tools(_context: ChatContext) -> Sequence[BaseTool]:
    return ()


@dataclass(frozen=True)
class ChatAgent:
    """A specialist the coordinator can hand a turn to."""

    name: str  # graph node name, e.g. "appointments"
    label: str  # shown in the chat while it works, e.g. "Appointments and Records"
    description: str  # tells the coordinator when to hand over
    prompt: str  # the agent's system prompt
    roles: frozenset[Role]  # who may use it
    purpose: Purpose | str
    tools: Callable[[ChatContext], Sequence[BaseTool]] = _no_tools

    @property
    def tools_node(self) -> str:
        return f"{self.name}_tools"

    @property
    def transfer_tool(self) -> str:
        return f"transfer_to_{self.name}"


def emit(event: str, **data: Any) -> None:
    """Send one event to the chat stream from inside a graph node or tool, e.g.
    `emit("citation", document="...", page=3)`. Does nothing outside a chat turn."""
    get_stream_writer()({"event": event, **data})


def sse(event: str, data: dict[str, Any]) -> str:
    """One Server-Sent Events frame."""
    return f"event: {event}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


def thread_id(conversation_id: int) -> str:
    return f"conversation-{conversation_id}"


def text_of(content: Any) -> str:
    """A message's text; Gemini sends a list of parts instead of a string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in content
            if isinstance(part, str) or (isinstance(part, dict) and part.get("type") == "text")
        )
    return ""


def coordinator_prompt(caller: Caller, clinic_name: str, today: str, agents: Sequence[ChatAgent]) -> str:
    handover = (
        "Hand the turn to a specialist with its transfer tool when it fits:\n"
        + "\n".join(f"- {agent.transfer_tool}: {agent.description}" for agent in agents)
        if agents
        else "You have no tools yet: you can't look up or change appointments or records."
    )
    return (
        f"You are MediAssist, the assistant of {clinic_name}. Today is {today} (clinic time).\n"
        f"You are talking to a {caller.role.value}.\n"
        "Reply in the language the user writes in (English or Roman Urdu), briefly and kindly.\n"
        "Never diagnose or give personal dosing advice; suggest seeing a Doctor instead.\n"
        f"{handover}\n"
        f"For anything you can't do, point the user to their screens: {ROLE_SCREENS[caller.role]}."
    )


# --- The graph --------------------------------------------------------------------


@dataclass
class _Turn:
    """Builds the graph for one caller's turn: their agents, their tools."""

    llm: LLMFactory
    context: ChatContext
    agents: Sequence[ChatAgent]
    clinic_name: str
    clock: ClinicClock
    tools: dict[str, dict[str, BaseTool]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tools = {agent.name: {tool.name: tool for tool in agent.tools(self.context)} for agent in self.agents}

    def compile(self, checkpointer: SqliteSaver):
        builder = StateGraph(MessagesState)
        builder.add_node(COORDINATOR, self._coordinator)
        builder.add_edge(START, COORDINATOR)
        for agent in self.agents:
            builder.add_node(agent.name, self._agent_node(agent))
            builder.add_node(agent.tools_node, self._tools_node(agent))
            builder.add_edge(agent.tools_node, agent.name)
        return builder.compile(checkpointer=checkpointer)

    def _ask(self, model: Any, messages: list[BaseMessage], agent: str) -> AIMessage:
        """Stream one model reply, sending its text as it comes."""
        writer = get_stream_writer()
        reply: Any = None
        for chunk in model.stream(messages):
            if text := text_of(chunk.content):
                writer({"event": "text_delta", "agent": agent, "text": text})
            reply = chunk if reply is None else reply + chunk
        if reply is None:
            return AIMessage(content="", name=agent)
        return AIMessage(content=text_of(reply.content), tool_calls=list(reply.tool_calls or []), name=agent)

    def _coordinator(self, state: MessagesState) -> Command:
        emit("agent_step", agent=COORDINATOR, label=COORDINATOR_LABEL)
        model = self.llm.get_chat_model(Purpose.COORDINATOR)
        transfers = {agent.transfer_tool: agent for agent in self.agents}
        if transfers:
            model = model.bind_tools([_transfer_tool(agent) for agent in self.agents])
        prompt = coordinator_prompt(self.context.caller, self.clinic_name, self.clock.today().isoformat(), self.agents)
        reply = self._ask(model, [SystemMessage(prompt), *state["messages"]], COORDINATOR)

        calls = [call for call in reply.tool_calls if call["name"] in transfers]
        if not calls:
            return Command(update={"messages": [_final(reply)]}, goto=END)
        target = transfers[calls[0]["name"]]
        answers = [
            ToolMessage(f"Handed over to {target.label}.", tool_call_id=call["id"], name=call["name"]) for call in calls
        ]
        handover = AIMessage(content=reply.content, tool_calls=calls, name=COORDINATOR)
        return Command(update={"messages": [handover, *answers]}, goto=target.name)

    def _agent_node(self, agent: ChatAgent) -> Callable[[MessagesState], Command]:
        tools = list(self.tools[agent.name].values())

        def node(state: MessagesState) -> Command:
            emit("agent_step", agent=agent.name, label=agent.label)
            model = self.llm.get_chat_model(agent.purpose)
            if tools:
                model = model.bind_tools(tools)
            reply = self._ask(model, [SystemMessage(agent.prompt), *state["messages"]], agent.name)
            if reply.tool_calls:
                return Command(update={"messages": [reply]}, goto=agent.tools_node)
            return Command(update={"messages": [_final(reply)]}, goto=END)

        node.__name__ = agent.name
        return node

    def _tools_node(self, agent: ChatAgent) -> Callable[[MessagesState], dict[str, Any]]:
        tools = self.tools[agent.name]

        def node(state: MessagesState) -> dict[str, Any]:
            results = []
            for call in state["messages"][-1].tool_calls:
                name, call_id = call["name"], call["id"]
                emit("tool_call", agent=agent.name, tool=name, call_id=call_id)
                result = _run_tool(tools.get(name), call)
                emit("tool_result", agent=agent.name, tool=name, call_id=call_id, ok=result.status != "error")
                results.append(result)
            return {"messages": results}

        node.__name__ = agent.tools_node
        return node


def _transfer_tool(agent: ChatAgent) -> StructuredTool:
    def transfer() -> str:  # never runs: the coordinator routes on the call itself
        return agent.label

    return StructuredTool.from_function(transfer, name=agent.transfer_tool, description=agent.description)


def _final(reply: AIMessage) -> AIMessage:
    """The reply as the turn's answer: its text only (unknown tool calls are dropped)."""
    return AIMessage(content=text_of(reply.content).strip() or EMPTY_REPLY, name=reply.name)


def _run_tool(tool: BaseTool | None, call: dict[str, Any]) -> ToolMessage:
    name, call_id = call["name"], call["id"]
    if tool is None:
        return ToolMessage(json.dumps({"error": "unknown_tool"}), tool_call_id=call_id, name=name, status="error")
    try:
        result = tool.invoke({**call, "type": "tool_call"})
    except GraphBubbleUp:  # an interrupt (Confirmation card) must reach LangGraph
        raise
    except ToolException as error:  # a refusal the model should read and explain
        return ToolMessage(str(error), tool_call_id=call_id, name=name, status="error")
    except Exception:
        log.exception("tool_failed", extra={"tool": name})
        return ToolMessage(json.dumps({"error": "tool_failed"}), tool_call_id=call_id, name=name, status="error")
    if isinstance(result, ToolMessage):
        return result
    return ToolMessage(result if isinstance(result, str) else json.dumps(result, default=str), tool_call_id=call_id, name=name)


# --- The service --------------------------------------------------------------------


class ChatService:
    """Runs chat turns and reads Conversation messages back. The app keeps one at
    `app.state.chat`; it opens the checkpoint database on first use."""

    def __init__(self, app: Any, database_path: Path) -> None:
        self.app = app
        self.database_path = database_path
        self._checkpointer: SqliteSaver | None = None
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    @property
    def checkpointer(self) -> SqliteSaver:
        with self._lock:
            if self._checkpointer is None:
                self._connection = sqlite3.connect(str(self.database_path), check_same_thread=False)
                self._checkpointer = SqliteSaver(self._connection)
                self._checkpointer.setup()
            return self._checkpointer

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
            self._connection = self._checkpointer = None

    def agents_for(self, role: Role) -> list[ChatAgent]:
        return [agent for agent in self.app.state.chat_agents if role in agent.roles]

    def messages(self, conversation_id: int) -> list[dict[str, Any]]:
        """The user's messages and the assistant's replies, oldest first. Hand-overs,
        tool calls and tool results are left out."""
        saved = self.checkpointer.get_tuple({"configurable": {"thread_id": thread_id(conversation_id)}})
        if saved is None:
            return []
        shown = []
        for message in saved.checkpoint["channel_values"].get("messages", []):
            if isinstance(message, HumanMessage):
                shown.append({"role": "user", "text": text_of(message.content), "agent": None})
            elif isinstance(message, AIMessage) and not message.tool_calls and text_of(message.content):
                shown.append({"role": "assistant", "text": text_of(message.content), "agent": message.name})
        return shown

    def stream(self, caller: Caller, conversation_id: int, message: str) -> Iterator[str]:
        """One turn as SSE frames. The caller must already own the Conversation."""
        started = time.perf_counter()
        outcome = "answered"
        turn = _Turn(
            llm=self.app.state.llm,
            context=ChatContext(caller, self.app),
            agents=self.agents_for(caller.role),
            clinic_name=self.app.state.settings.clinic_name,
            clock=self.app.state.clock,
        )
        graph = turn.compile(self.checkpointer)
        config = {"configurable": {"thread_id": thread_id(conversation_id)}, "recursion_limit": RECURSION_LIMIT}
        try:
            for mode, chunk in graph.stream(
                {"messages": [HumanMessage(message)]}, config, stream_mode=["custom", "updates"]
            ):
                if mode == "custom":
                    event = dict(chunk)
                    yield sse(event.pop("event"), event)
                elif "__interrupt__" in chunk:
                    outcome = "waiting"
                    for pending in chunk["__interrupt__"]:
                        value = pending.value if isinstance(pending.value, dict) else {"value": pending.value}
                        yield sse("confirmation_card", {"interrupt_id": pending.id, **value})
            if outcome == "answered":
                last = graph.get_state(config).values["messages"][-1]
                yield sse("final_text", {"agent": last.name, "text": text_of(last.content)})
        except AssistantBusy as busy:
            outcome = "busy"
            yield sse("error", {"code": busy.code, "message": busy.message})
        except Exception:
            outcome = "failed"
            log.exception("chat_failed", extra={"conversation_id": conversation_id})
            yield sse("error", {"code": "chat_failed", "message": FAILED_MESSAGE})
        finally:
            log.info(
                "chat_turn",
                extra={
                    "conversation_id": conversation_id,
                    "role": caller.role.value,
                    "outcome": outcome,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
