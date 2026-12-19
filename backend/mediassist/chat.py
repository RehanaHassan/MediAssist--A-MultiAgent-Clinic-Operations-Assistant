"""The chat backbone (stories 33-36): a LangGraph graph in the supervisor pattern, saved
in SQLite, streamed to the browser as Server-Sent Events.

    coordinator ──route──▶ next_part ──▶ <agent> ◀──▶ <agent>_tools
         │                  ▲  │  │         │
         │                  │  │  └──▶ general (the coordinator answers a part itself)
         │                  └──┼──── part answered ◀┘
         │                     ▼
         └─ Red Flag, ──▶ END ◀── merge (one reply in the user's language)
            decline or plain reply

The coordinator (MA-19, `mediassist.coordinator`) checks Red Flag keywords first, then
makes one `route` call: Red Flag or not, the user's language, and up to two parts, each
for one of the specialist agents registered on `app.state.chat_agents` (the
Appointments and Records agent, MA-20; the Clinical Information agent, MA-22, and its
SOAP Draft for Doctors, MA-23), for a
Doctor (a fixed redirect), or for itself. Each agent is offered only to the Roles it
serves, and its tools are built per caller, so a tool never takes the caller's identity
from the model.

A write waits for the user (MA-20): the tool pauses the graph with a LangGraph
interrupt, the turn ends with a `confirmation_card`, and `ChatService.resume` carries
on with Confirm or Cancel. Cancel ends the part with a fixed reply and changes
nothing; a new message while a card waits counts as Cancel. A Visit Note approval card
(MA-23) also carries the Doctor's edits of the SOAP Draft back with Confirm.

Each Conversation is one checkpoint thread (`conversation-<id>`); the checkpointer
writes to the app's own SQLite database, so a Conversation is there again after
signing out and in.

A turn streams these events, in this order of appearance:

    agent_step         {agent, label}            an agent starts working; a routing
                       {..., decision, route}    decision adds what was decided
    text_delta         {agent, text}             a piece of reply text, as it is written
    tool_call          {agent, tool, call_id}    a tool starts
    tool_result        {agent, tool, call_id, ok}
    citation           {agent, document_id, document, source_url, source_date, passage}
                                                 a Reference Document the answer is drawn from (MA-22)
    confirmation_card  {interrupt_id, action, doctor, date, time, language, ...}
                                                 a write waits for Confirm or Cancel (MA-20)
    final_text         {agent, text}             the whole reply; replaces the deltas; with
                       {..., citations}          the citations again, if it has any (MA-22)
    error              {code, message}           e.g. assistant_busy with BUSY_MESSAGE

An agent can also answer without the tool loop (`ChatAgent.respond`): the Clinical
Information agent retrieves passages and answers from them alone, and its citations
are kept with the reply, so a reopened Conversation shows them again.

Tool arguments and results are not sent: they can hold personal data, and the screen
only needs to say which tool is running.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, ToolException
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.config import get_stream_writer
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Command

from mediassist import coordinator as decide
from mediassist.appointments import Caller
from mediassist.clock import ClinicClock
from mediassist.coordinator import DOCTOR, GENERAL, Language, Route
from mediassist.llm import AssistantBusy, LLMFactory, Purpose
from mediassist.mcp_tools import CONFIRMED, Declined
from mediassist.models import Role

log = logging.getLogger("mediassist.chat")

COORDINATOR = "coordinator"
COORDINATOR_LABEL = "Coordinator"
RECURSION_LIMIT = 40  # graph steps per turn; each tool round is two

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

SKIPPED = json.dumps({"skipped": True, "message": "Not run: the user cancelled an earlier change."})
DECLINED = "declined"  # artifact of the ToolMessage of a write the user cancelled

FAILED_MESSAGE = "Something went wrong with the assistant. Please try again, or use the screens."
EMPTY_REPLY = "Sorry, I couldn't work that out. Could you say it another way?"

# What each Role can do on the screens, for the coordinator's prompt.
ROLE_SCREENS: dict[Role, str] = {
    Role.PATIENT: "My appointments, Book, My visit plans and Profile",
    Role.RECEPTIONIST: "Today, Calendar, Patients and Cancelled by Clinic",
    Role.DOCTOR: "My day, each Patient's history and the Visit Note form",
    Role.ADMIN: (
        "Doctors (each Doctor and their Weekly Schedule), Leave, Staff, Documents (the Reference "
        "Documents) and Activity log"
    ),
}

# What a Role can't reach at all, so the coordinator doesn't send them to a screen for it.
ROLE_LIMITS: dict[Role, str] = {
    Role.ADMIN: (
        "The Admin has no access to Appointments, Patients or Visit Notes, on any screen: "
        "say so plainly and that the Receptionist or the Doctor handles them."
    ),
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
class AgentRequest:
    """What an agent with its own `respond` gets for one part of a turn."""

    context: ChatContext
    llm: LLMFactory
    request: str  # its part of the user's latest message (the whole message if one part)
    language: Language
    history: list[BaseMessage]  # the Conversation up to and including the user's message
    instructions: str  # the reply language, and for a Compound Request which part to handle


@dataclass(frozen=True)
class AgentReply:
    """An agent's answer to its part, and the Reference Documents it is drawn from."""

    text: str
    citations: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ChatAgent:
    """A specialist the coordinator can hand a turn to."""

    name: str  # graph node name, e.g. "appointments"
    label: str  # shown in the chat while it works, e.g. "Appointments and Records"
    description: str  # tells the coordinator which requests to route to it
    prompt: str  # the agent's system prompt
    roles: frozenset[Role]  # who may use it
    purpose: Purpose | str
    tools: Callable[[ChatContext], Sequence[BaseTool]] = _no_tools
    # Prompt lines built per turn from the caller and the user's latest message
    # (today's date, what "kal" means), added after `prompt`.
    briefing: Callable[[ChatContext, str], str] | None = None
    # Prompt lines for one reply language only, such as set wordings in Roman Urdu: a
    # model shown them while replying in English copies them anyway.
    language_notes: Mapping[Language, str] = field(default_factory=dict)
    # Answers the part itself instead of the model-and-tools loop (MA-22). Its citations
    # are sent as `citation` events and kept with the reply.
    respond: Callable[[AgentRequest], AgentReply] | None = None

    @property
    def tools_node(self) -> str:
        return f"{self.name}_tools"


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


DOCTOR_DESCRIPTION = (
    "diagnosis (what illness the user has, what their symptoms mean), whether the user should take a medicine, "
    "or how much of a medicine they should take (personal dosing)"
)
GENERAL_DESCRIPTION = "greetings, thanks, questions about the assistant, and anything no other agent covers (you answer it)"


def coordinator_prompt(caller: Caller, clinic_name: str, today: str) -> str:
    return (
        f"You are MediAssist, the assistant of {clinic_name}. Today is {today} (clinic time).\n"
        f"You are talking to a {caller.role.value}.\n"
        "Reply in the language the user writes in (English or Roman Urdu), briefly and kindly.\n"
        f"{PLAIN_TEXT}\n"
        "Never diagnose or give personal dosing advice; suggest seeing a Doctor instead.\n"
        "You can't look up or change appointments or records yourself.\n"
        f"For anything you can't do, point the user to their screens: {ROLE_SCREENS[caller.role]}."
        + (f"\n{ROLE_LIMITS[caller.role]}" if caller.role in ROLE_LIMITS else "")
    )


def route_choices(agents: Sequence[ChatAgent]) -> list[tuple[str, str]]:
    """The agents the route call may name: the caller's specialists, a Doctor, the coordinator."""
    return [
        *((agent.name, f"{agent.label}: {agent.description}") for agent in agents),
        (DOCTOR, DOCTOR_DESCRIPTION),
        (GENERAL, GENERAL_DESCRIPTION),
    ]


# The chat shows a reply as plain text with its line breaks; only **bold** is drawn.
PLAIN_TEXT = 'Write plain text for a chat bubble: no headings or tables; for a list, start each line with "- ".'


def part_instructions(language: str, request: str | None) -> str:
    """Added to an agent's prompt: the reply format and language, and for a Compound
    Request its part."""
    lines = [
        f"\n{PLAIN_TEXT}",
        "The user's latest message sets the reply language, whatever earlier messages used.",
        f"Reply in {decide.LANGUAGE_NAMES[Language(language)]}.",
    ]
    if request is not None:
        lines.append(
            "The user's latest message has more than one request; another agent handles the rest. "
            f"Handle only this part: {request}"
        )
    return "\n".join(lines)


class ChatState(MessagesState, total=False):
    """The messages, plus this turn's routing (reset by the coordinator every turn)."""

    route: list[list[str]]  # the parts: [agent, request]
    language: str
    part: int  # the part being handled
    answers: list[str]  # the answers so far, one per part
    turn_start: int  # messages before this turn's agents ran (the user's message included)
    part_start: int  # where the current part's own messages begin
    citations: list[dict[str, Any]]  # this turn's citations so far (MA-22)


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
        builder = StateGraph(ChatState)
        builder.add_node(COORDINATOR, self._coordinator)
        builder.add_node("next_part", self._next_part)
        builder.add_node("general", self._general)
        builder.add_node("merge", self._merge)
        builder.add_edge(START, COORDINATOR)
        builder.add_edge("merge", END)
        for agent in self.agents:
            builder.add_node(agent.name, self._agent_node(agent))
            builder.add_node(agent.tools_node, self._tools_node(agent))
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

    def _coordinator(self, state: ChatState) -> Command:
        emit("agent_step", agent=COORDINATOR, label=COORDINATOR_LABEL)
        message = text_of(state["messages"][-1].content)
        settings = self.context.app.state.settings

        def emergency(language: Language, via: str) -> Command:
            emit("agent_step", agent=COORDINATOR, label=COORDINATOR_LABEL, decision="red_flag", route=[], via=via)
            reply = decide.emergency_reply(language, settings.clinic_name, settings.clinic_phone)
            return Command(update={"messages": [AIMessage(reply, name=COORDINATOR)]}, goto=END)

        # 1. Red Flag keywords: no LLM call at all.
        if (language := decide.red_flag_language(message)) is not None:
            return emergency(language, "keywords")

        # 2. One route call: Red Flag, language and parts.
        choices = route_choices(self.agents)
        model = self.llm.get_chat_model(Purpose.COORDINATOR).bind_tools([decide.route_tool(choices)])
        prompt = coordinator_prompt(self.context.caller, self.clinic_name, self.clock.today().isoformat())
        prompt += "\n" + decide.route_instructions(choices)
        reply = self._ask(model, [SystemMessage(prompt), *_dialogue(state["messages"])], COORDINATOR)
        call = next((c for c in reply.tool_calls if c["name"] == decide.ROUTE_TOOL), None)
        if call is None:  # the model answered without routing: that is the reply
            return Command(update={"messages": [_final(reply)]}, goto=END)
        route = decide.parse_route(call["args"], message, (agent.name for agent in self.agents))

        # 3. Route.
        if route.red_flag:
            return emergency(route.language, "llm")
        if len(route.parts) > decide.MAX_PARTS:
            emit("agent_step", agent=COORDINATOR, label=COORDINATOR_LABEL, decision="decline", route=[a for a, _ in route.parts])
            reply = decide.too_many_parts(route.language, len(route.parts))
            return Command(update={"messages": [AIMessage(reply, name=COORDINATOR)]}, goto=END)
        emit("agent_step", agent=COORDINATOR, label=COORDINATOR_LABEL, decision="route", route=[a for a, _ in route.parts])
        return Command(update=_routing(route, len(state["messages"])), goto="next_part")

    def _next_part(self, state: ChatState) -> Command:
        """Send the next part to its agent; a Doctor part is answered here; then merge."""
        part, answers = state["part"], list(state["answers"])
        parts = state["route"]
        while part < len(parts) and parts[part][0] == DOCTOR:
            answers.append(decide.doctor_redirect(Language(state["language"])))
            part += 1
        update = {"part": part, "answers": answers, "part_start": len(state["messages"])}
        if part == len(parts):
            return Command(update=update, goto="merge")
        target = parts[part][0]
        return Command(update=update, goto=target if target in self.tools else "general")

    def _view(self, state: ChatState, prompt: str) -> list[BaseMessage]:
        """What an agent sees for its part: the Conversation up to the user's message, then
        only its own messages of this part."""
        messages = state["messages"]
        if "turn_start" not in state:  # a turn routed before MA-19
            return [SystemMessage(prompt), *messages]
        return [SystemMessage(prompt), *messages[: state["turn_start"]], *messages[state["part_start"] :]]

    def _part_prompt(self, state: ChatState, prompt: str) -> str:
        parts = state.get("route") or []
        request = parts[state["part"]][1] if len(parts) > 1 else None
        return prompt + part_instructions(state.get("language", Language.ENGLISH), request)

    def _answered(self, state: ChatState, reply: AIMessage, citations: Sequence[dict[str, Any]] = ()) -> Command:
        """A part is answered: keep its text (and citations) for the merge and go on to the next part."""
        if "route" not in state:  # a turn routed before MA-19
            return Command(update={"messages": [_final(reply)]}, goto=END)
        answer = text_of(_final(reply).content)
        update: dict[str, Any] = {"answers": [*state["answers"], answer], "part": state["part"] + 1}
        if citations:
            update["citations"] = [*state.get("citations", []), *citations]
        return Command(update=update, goto="next_part")

    def _general(self, state: ChatState) -> Command:
        """The coordinator answers a part itself."""
        model = self.llm.get_chat_model(Purpose.COORDINATOR)
        prompt = coordinator_prompt(self.context.caller, self.clinic_name, self.clock.today().isoformat())
        system, *history = self._view(state, self._part_prompt(state, prompt))
        reply = self._ask(model, [system, *_dialogue(history)], COORDINATOR)
        return self._answered(state, reply)

    def _merge(self, state: ChatState) -> dict[str, Any]:
        """One reply for the whole message. A single part keeps its agent's name."""
        parts = state["route"]
        agents = {agent for agent, _ in parts}
        name = next(iter(agents)) if len(agents) == 1 and next(iter(agents)) in self.tools else COORDINATOR
        text = decide.merge(state["answers"]) or EMPTY_REPLY
        citations = state.get("citations") or []
        metadata = {"citations": citations} if citations else {}
        return {"messages": [AIMessage(text, name=name, response_metadata=metadata)]}

    def _respond(self, agent: ChatAgent, state: ChatState) -> Command:
        """An agent that answers its part itself; its citations go to the browser now."""
        assert agent.respond is not None
        language = Language(state.get("language", Language.ENGLISH))
        request = AgentRequest(
            context=self.context,
            llm=self.llm,
            request=_latest_request(state),
            language=language,
            history=self._view(state, "")[1:],
            instructions=self._part_prompt(state, ""),
        )
        reply = agent.respond(request)
        citations = [{"agent": agent.name, **citation} for citation in reply.citations]
        for citation in citations:
            emit("citation", **citation)
        return self._answered(state, AIMessage(reply.text, name=agent.name), citations)

    def _agent_node(self, agent: ChatAgent) -> Callable[[ChatState], Command]:
        tools = list(self.tools[agent.name].values())

        def node(state: ChatState) -> Command:
            emit("agent_step", agent=agent.name, label=agent.label)
            if agent.respond is not None:
                return self._respond(agent, state)
            model = self.llm.get_chat_model(agent.purpose)
            if tools:
                model = model.bind_tools(tools)
            prompt = agent.prompt
            if agent.briefing is not None:
                prompt += "\n" + agent.briefing(self.context, _latest_request(state))
            if note := agent.language_notes.get(Language(state.get("language", Language.ENGLISH))):
                prompt += "\n" + note
            reply = self._ask(model, self._view(state, self._part_prompt(state, prompt)), agent.name)
            if reply.tool_calls:
                return Command(update={"messages": [reply]}, goto=agent.tools_node)
            return self._answered(state, reply)

        node.__name__ = agent.name
        return node

    def _tools_node(self, agent: ChatAgent) -> Callable[[ChatState], Command]:
        tools = self.tools[agent.name]

        def node(state: ChatState) -> Command:
            results: list[ToolMessage] = []
            declined = False
            for call in state["messages"][-1].tool_calls:
                name, call_id = call["name"], call["id"]
                if declined:  # the user cancelled an earlier write of this step: run nothing more
                    results.append(ToolMessage(SKIPPED, tool_call_id=call_id, name=name, status="error"))
                    continue
                emit("tool_call", agent=agent.name, tool=name, call_id=call_id)
                result = _run_tool(tools.get(name), call)
                emit("tool_result", agent=agent.name, tool=name, call_id=call_id, ok=result.status != "error")
                results.append(result)
                declined = result.artifact == DECLINED
            if not declined:
                return Command(update={"messages": results}, goto=agent.name)
            # Cancel: a fixed reply, no model call, nothing changed.
            reply = AIMessage(decide.nothing_changed(Language(state.get("language", Language.ENGLISH))), name=agent.name)
            done = self._answered({**state, "messages": [*state["messages"], *results]}, reply)
            update = dict(done.update)
            update["messages"] = [*results, *update.get("messages", [])]
            return Command(update=update, goto=done.goto)

        node.__name__ = agent.tools_node
        return node


def _latest_request(state: ChatState) -> str:
    """The user's request this agent handles: its part of a Compound Request, or the
    latest message."""
    parts = state.get("route") or []
    if len(parts) > 1:
        return parts[state["part"]][1]
    for message in reversed(state["messages"]):
        if isinstance(message, HumanMessage):
            return text_of(message.content)
    return ""


def citations_of(message: BaseMessage) -> list[dict[str, Any]]:
    """The citations kept with a reply (MA-22); none for other messages."""
    return list(getattr(message, "response_metadata", {}).get("citations", []))


def _routing(route: Route, turn_start: int) -> dict[str, Any]:
    return {
        "route": [[agent, request] for agent, request in route.parts],
        "language": route.language.value,
        "part": 0,
        "answers": [],
        "turn_start": turn_start,
        "part_start": turn_start,
        "citations": [],
    }


def _dialogue(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """The Conversation as the user saw it: their messages and the replies, without the
    agents' tool calls and results. The coordinator routes and answers from this alone;
    a model shown another agent's tool calls tries to make them itself, and the
    provider refuses a call to a tool it was not given."""
    return [
        m
        for m in messages
        if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and not m.tool_calls and text_of(m.content))
    ]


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
    except Declined as error:  # Cancel on the card: the write never ran
        return ToolMessage(str(error), tool_call_id=call_id, name=name, status="error", artifact=DECLINED)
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
                reply = {"role": "assistant", "text": text_of(message.content), "agent": message.name}
                if citations := citations_of(message):
                    reply["citations"] = citations
                shown.append(reply)
        return shown

    def _graph(self, caller: Caller):
        turn = _Turn(
            llm=self.app.state.llm,
            context=ChatContext(caller, self.app),
            agents=self.agents_for(caller.role),
            clinic_name=self.app.state.settings.clinic_name,
            clock=self.app.state.clock,
        )
        return turn.compile(self.checkpointer)

    @staticmethod
    def _config(conversation_id: int) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id(conversation_id)}, "recursion_limit": RECURSION_LIMIT}

    @staticmethod
    def _cards(graph: Any, config: dict[str, Any]) -> list[dict[str, Any]]:
        snapshot = graph.get_state(config)
        language = snapshot.values.get("language", Language.ENGLISH.value)
        return [_card(pending.id, pending.value, language) for pending in snapshot.interrupts]

    def pending(self, caller: Caller, conversation_id: int) -> list[dict[str, Any]]:
        """The Confirmation cards waiting for this Conversation's owner, if any."""
        if self.checkpointer.get_tuple({"configurable": {"thread_id": thread_id(conversation_id)}}) is None:
            return []
        return self._cards(self._graph(caller), self._config(conversation_id))

    def stream(self, caller: Caller, conversation_id: int, message: str) -> Iterator[str]:
        """One turn as SSE frames. The caller must already own the Conversation."""
        return self._run(caller, conversation_id, lambda: {"messages": [HumanMessage(message)]}, cancel_waiting=True)

    def resume(
        self,
        caller: Caller,
        conversation_id: int,
        interrupt_id: str,
        confirmed: bool,
        *,
        edits: dict[str, Any] | None = None,
    ) -> Iterator[str]:
        """Confirm or Cancel a waiting card; the rest of the turn as SSE frames. Raises
        NothingToConfirm if no card with that id waits (already answered, say).

        `edits` carries what the user changed on the card before confirming: the
        Doctor's edited SOAP Draft on a Visit Note approval card (MA-23)."""
        graph = self._graph(caller)
        config = self._config(conversation_id)
        if interrupt_id not in {card["interrupt_id"] for card in self._cards(graph, config)}:
            raise NothingToConfirm()
        log.info("chat_confirmation", extra={"conversation_id": conversation_id, "confirmed": confirmed})
        answer: dict[str, Any] = {CONFIRMED: confirmed, **(edits or {})}
        return self._run(caller, conversation_id, lambda: Command(resume={interrupt_id: answer}), graph=graph)

    def _run(
        self,
        caller: Caller,
        conversation_id: int,
        graph_input: Callable[[], Any],
        *,
        cancel_waiting: bool = False,
        graph: Any = None,
    ) -> Iterator[str]:
        started = time.perf_counter()
        outcome = "answered"
        try:
            graph = graph or self._graph(caller)
            config = self._config(conversation_id)
            if cancel_waiting:
                self._cancel_waiting(graph, config)
            for mode, chunk in graph.stream(graph_input(), config, stream_mode=["custom", "updates"]):
                if mode == "custom":
                    event = dict(chunk)
                    yield sse(event.pop("event"), event)
                elif "__interrupt__" in chunk:
                    outcome = "waiting"
            if outcome == "waiting":
                for card in self._cards(graph, config):
                    yield sse("confirmation_card", card)
            else:
                last = graph.get_state(config).values["messages"][-1]
                final = {"agent": last.name, "text": text_of(last.content)}
                if citations := citations_of(last):
                    final["citations"] = citations
                yield sse("final_text", final)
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

    @staticmethod
    def _cancel_waiting(graph: Any, config: dict[str, Any]) -> None:
        """A new message while cards wait: Cancel them first, so nothing they would
        change happens and every tool call has its result."""
        for _ in range(10):  # each Cancel may reach another write of the same turn
            waiting = graph.get_state(config).interrupts
            if not waiting:
                return
            resume = {pending.id: {CONFIRMED: False} for pending in waiting}
            for _event in graph.stream(Command(resume=resume), config, stream_mode="updates"):
                pass


class NothingToConfirm(Exception):
    code = "nothing_to_confirm"
    status = 409
    message = "This confirmation is no longer waiting. It may have been answered already."


def _card(interrupt_id: str, value: Any, language: str) -> dict[str, Any]:
    card = value if isinstance(value, dict) else {"value": value}
    return {"interrupt_id": interrupt_id, **card, "language": language}
