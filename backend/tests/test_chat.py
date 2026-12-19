"""MA-18: the chat backbone. Conversations and their ownership, the SSE event sequence
with the scripted fake LLM, routing to a specialist agent and its tools, and the busy
fallback as an `error` event. The coordinator's own decisions (MA-19) are in
test_coordinator.py."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import SystemMessage
from langchain_core.tools import StructuredTool, ToolException
from langgraph.types import interrupt
from sqlalchemy import select

from mediassist.chat import PLAIN_TEXT, ChatAgent, ChatContext, emit
from mediassist.conversations import DEFAULT_TITLE, TITLE_LENGTH, title_from
from mediassist.llm import BUSY_MESSAGE, LLMFactory, Purpose
from mediassist.main import create_app
from mediassist.models import ActivityLogEntry, Role
from tests.factories import make_doctor, make_patient, make_user
from tests.fakes import ScriptedLLM, Unavailable
from tests.routes import api_routes

CHAT_ROUTES = {
    ("GET", "/conversations"),
    ("POST", "/conversations"),
    ("GET", "/conversations/{conversation_id}"),
    ("POST", "/chat/{conversation_id}"),
}


@pytest.fixture(autouse=True)
def fake_agents_only(app):
    """These tests bring their own fake agents; the real Appointments and Records agent
    is tested in test_appointments_agent.py."""
    app.state.chat_agents.clear()


@pytest.fixture
def people(db_session):
    p = {
        "patient": make_patient(db_session).user,
        "other_patient": make_patient(db_session, name="Ayesha Malik").user,
        "doctor": make_doctor(db_session).user,
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
        "admin": make_user(db_session, Role.ADMIN),
    }
    db_session.commit()
    return p


@pytest.fixture
def as_(token_verifier, people):
    return lambda who: token_verifier.headers(people[who].firebase_uid)


def start(client, headers) -> int:
    response = client.post("/conversations", headers=headers)
    assert response.status_code == 201
    return response.json()["id"]


def events(response) -> list[tuple[str, dict]]:
    """The SSE frames of a response as (event, data)."""
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    parsed = []
    for frame in response.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in frame.splitlines())
        parsed.append((lines["event"], json.loads(lines["data"])))
    return parsed


def send(client, headers, conversation_id, message) -> list[tuple[str, dict]]:
    return events(client.post(f"/chat/{conversation_id}", headers=headers, json={"message": message}))


def routed(*parts: tuple[str, str], language: str = "english", red_flag: bool = False):
    """The coordinator's scripted route call (MA-19)."""
    return ScriptedLLM.tool_call(
        "route", red_flag=red_flag, language=language, parts=[{"agent": a, "request": r} for a, r in parts]
    )


def lookup_agent(calls: list, *, roles=frozenset(Role)) -> ChatAgent:
    """A specialist with one tool that records its caller and sends a citation."""

    def tools(context: ChatContext):
        def check_slots(doctor_id: int) -> str:
            """Free Slots of a Doctor."""
            calls.append((context.caller.user_id, doctor_id))
            emit("citation", document="Clinic hours", passage="Open 9 to 5")
            return json.dumps({"slots": ["09:00"]})

        def refuse() -> str:
            """Always refused."""
            raise ToolException(json.dumps({"error": "forbidden"}))

        return [StructuredTool.from_function(check_slots), StructuredTool.from_function(refuse)]

    return ChatAgent(
        name="appointments",
        label="Appointments and Records",
        description="Appointments and free Slots.",
        prompt="You book appointments.",
        roles=roles,
        purpose=Purpose.APPOINTMENTS,
        tools=tools,
    )


# --- Conversations ------------------------------------------------------------------


def test_chat_routes_are_registered(app):
    assert CHAT_ROUTES <= set(api_routes(app))


@pytest.mark.parametrize("method, path", sorted(CHAT_ROUTES))
def test_chat_routes_need_sign_in(client, method, path):
    url = path.replace("{conversation_id}", "1")
    assert client.request(method, url, json={"message": "hi"}).status_code == 401


@pytest.mark.parametrize("who", ["patient", "doctor", "receptionist", "admin"])
def test_every_role_can_chat(client, as_, scripted_llm, who):
    headers = as_(who)
    conversation_id = start(client, headers)
    scripted_llm.script("Hello!")
    assert send(client, headers, conversation_id, "Hi")[-1] == ("final_text", {"agent": "coordinator", "text": "Hello!"})
    # The coordinator is told who it is talking to.
    assert f"talking to a {client.get('/me', headers=headers).json()['role']}" in scripted_llm.calls[-1][0].content


def test_new_conversation_is_empty_and_logged(client, as_, people, db_session):
    conversation_id = start(client, as_("patient"))
    detail = client.get(f"/conversations/{conversation_id}", headers=as_("patient")).json()
    assert detail["title"] == DEFAULT_TITLE and detail["messages"] == []
    entry = db_session.scalars(select(ActivityLogEntry).where(ActivityLogEntry.action == "conversation.start")).one()
    assert (entry.user_id, entry.role, entry.args_summary) == (people["patient"].id, Role.PATIENT, f"conversation_id={conversation_id}")


def test_title_comes_from_the_first_message(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script("Sure.", "Okay.")
    send(client, headers, conversation_id, "  Kal Dr. Sara se   appointment chahiye  ")
    send(client, headers, conversation_id, "Something else")
    assert client.get(f"/conversations/{conversation_id}", headers=headers).json()["title"] == (
        "Kal Dr. Sara se appointment chahiye"
    )


def test_long_titles_are_cut_at_a_word():
    title = title_from("word " * 40)
    assert len(title) <= TITLE_LENGTH and title.endswith("word…")


def test_list_shows_only_my_conversations_newest_first(client, as_):
    first = start(client, as_("patient"))
    second = start(client, as_("patient"))
    start(client, as_("other_patient"))
    assert [c["id"] for c in client.get("/conversations", headers=as_("patient")).json()] == [second, first]


def test_another_users_conversation_is_404(client, as_, scripted_llm):
    conversation_id = start(client, as_("patient"))
    for who in ("other_patient", "doctor", "admin"):
        headers = as_(who)
        assert client.get(f"/conversations/{conversation_id}", headers=headers).json()["detail"] == "conversation_not_found"
        assert client.get(f"/conversations/{conversation_id}", headers=headers).status_code == 404
        response = client.post(f"/chat/{conversation_id}", headers=headers, json={"message": "hi"})
        assert response.status_code == 404
    assert client.get("/conversations/9999", headers=as_("patient")).status_code == 404
    assert scripted_llm.calls == []  # nothing ran


def test_blank_message_is_refused(client, as_):
    conversation_id = start(client, as_("patient"))
    response = client.post(f"/chat/{conversation_id}", headers=as_("patient"), json={"message": "   "})
    assert response.status_code == 422


def test_messages_are_kept_and_sent_back_to_the_model(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script("Hello Ali.", "You said hi.")
    send(client, headers, conversation_id, "Hi")
    send(client, headers, conversation_id, "What did I say?")
    prompt = scripted_llm.calls[-1]
    assert [m.content for m in prompt[1:]] == ["Hi", "Hello Ali.", "What did I say?"]
    assert client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"] == [
        {"role": "user", "text": "Hi", "agent": None, "citations": []},
        {"role": "assistant", "text": "Hello Ali.", "agent": "coordinator", "citations": []},
        {"role": "user", "text": "What did I say?", "agent": None, "citations": []},
        {"role": "assistant", "text": "You said hi.", "agent": "coordinator", "citations": []},
    ]


def test_conversations_persist_across_sign_out_and_a_restart(settings, token_verifier, mailer, accounts, people):
    """Sign-out only drops the browser's token; a new app on the same database is the
    strongest version of "come back later"."""
    headers = token_verifier.headers(people["patient"].firebase_uid)

    def run(*replies):
        llm = ScriptedLLM().script(*replies)
        app = create_app(settings, token_verifier=token_verifier, mailer=mailer, accounts=accounts, llm=LLMFactory.from_models(llm))
        return TestClient(app), llm

    first, _ = run("Hello.")
    with first:
        conversation_id = start(first, headers)
        send(first, headers, conversation_id, "Hi")
    second, llm = run("Welcome back.")
    with second:
        assert [c["id"] for c in second.get("/conversations", headers=headers).json()] == [conversation_id]
        assert len(second.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"]) == 2
        send(second, headers, conversation_id, "Again")
        assert [m.content for m in llm.calls[-1][1:]] == ["Hi", "Hello.", "Again"]


# --- The event stream -----------------------------------------------------------------


def test_plain_reply_event_sequence(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script("Clinic opens at 9.")
    assert send(client, headers, conversation_id, "When do you open?") == [
        ("agent_step", {"agent": "coordinator", "label": "Coordinator"}),
        ("text_delta", {"agent": "coordinator", "text": "Clinic opens at 9."}),
        ("final_text", {"agent": "coordinator", "text": "Clinic opens at 9."}),
    ]


def test_hand_over_to_an_agent_and_its_tools(app, client, as_, people, scripted_llm):
    calls = []
    app.state.chat_agents.append(lookup_agent(calls))
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Is Dr. Sara free?")),
        ScriptedLLM.tool_call("check_slots", doctor_id=1),
        ScriptedLLM.tool_call("refuse"),
        "Dr. Sara Khan is free at 09:00.",
    )
    sequence = send(client, headers, conversation_id, "Is Dr. Sara free?")
    names = [(event, data.get("agent"), data.get("tool")) for event, data in sequence]
    assert names == [
        ("agent_step", "coordinator", None),
        ("agent_step", "coordinator", None),  # the routing decision
        ("agent_step", "appointments", None),
        ("tool_call", "appointments", "check_slots"),
        ("citation", None, None),
        ("tool_result", "appointments", "check_slots"),
        ("agent_step", "appointments", None),
        ("tool_call", "appointments", "refuse"),
        ("tool_result", "appointments", "refuse"),
        ("agent_step", "appointments", None),
        ("text_delta", "appointments", None),
        ("final_text", "appointments", None),
    ]
    assert [data["ok"] for event, data in sequence if event == "tool_result"] == [True, False]
    assert sequence[1][1] == {"agent": "coordinator", "label": "Coordinator", "decision": "route", "route": ["appointments"]}
    assert sequence[4][1] == {"document": "Clinic hours", "passage": "Open 9 to 5"}
    assert sequence[-1][1]["text"] == "Dr. Sara Khan is free at 09:00."
    assert calls == [(people["patient"].id, 1)]  # the tool ran once, for the signed-in caller
    # The coordinator was offered the agent; the agent got its own prompt and tools.
    assert "- appointments: Appointments and Records" in scripted_llm.calls[0][0].content
    assert {t["function"]["name"] for t in scripted_llm.tools} == {"check_slots", "refuse"}
    assert scripted_llm.calls[1][0] == SystemMessage(
        f"You book appointments.\n{PLAIN_TEXT}\n"
        "The user's latest message sets the reply language, whatever earlier messages used.\nReply in English."
    )
    # Tool arguments and results never go to the browser.
    assert all("doctor_id" not in data and '"slots"' not in json.dumps(data) for _, data in sequence)
    # Only the user's message and the final reply are shown later.
    assert client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"] == [
        {"role": "user", "text": "Is Dr. Sara free?", "agent": None, "citations": []},
        {"role": "assistant", "text": "Dr. Sara Khan is free at 09:00.", "agent": "appointments", "citations": []},
    ]


def test_the_coordinator_sees_the_dialogue_without_the_agents_tool_calls(app, client, as_, scripted_llm):
    app.state.chat_agents.append(lookup_agent([]))
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Is Dr. Sara free?")),
        ScriptedLLM.tool_call("check_slots", doctor_id=1),
        "Dr. Sara Khan is free at 09:00.",
        "Glad to help.",  # the next turn: the coordinator answers itself
    )
    send(client, headers, conversation_id, "Is Dr. Sara free?")
    send(client, headers, conversation_id, "Thanks")

    assert [(type(m).__name__, m.content) for m in scripted_llm.calls[-1][1:]] == [
        ("HumanMessage", "Is Dr. Sara free?"),
        ("AIMessage", "Dr. Sara Khan is free at 09:00."),
        ("HumanMessage", "Thanks"),
    ]


def test_agents_are_offered_only_to_their_roles(app, client, as_, scripted_llm):
    app.state.chat_agents.append(lookup_agent([], roles=frozenset({Role.PATIENT})))
    for who, offered in (("patient", True), ("admin", False)):
        headers = as_(who)
        conversation_id = start(client, headers)
        scripted_llm.script("Okay.")
        send(client, headers, conversation_id, "Hi")
        assert ("- appointments:" in scripted_llm.calls[-1][0].content) is offered


def test_a_route_to_an_unoffered_agent_goes_to_the_coordinator(client, as_, scripted_llm):
    headers = as_("admin")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "Book for me")), "Please use the screens.")
    final = send(client, headers, conversation_id, "Book for me")[-1]
    assert final == ("final_text", {"agent": "coordinator", "text": "Please use the screens."})


def test_an_interrupt_becomes_a_confirmation_card(app, client, as_, scripted_llm):
    def tools(_context):
        def book(slot: str) -> str:
            """Book a Slot after the user confirms."""
            answer = interrupt({"action": "book", "doctor": "Dr. Sara Khan", "slot": slot})
            return f"booked: {answer}"

        return [StructuredTool.from_function(book)]

    app.state.chat_agents.append(
        ChatAgent("appointments", "Appointments", "Bookings.", "You book.", frozenset(Role), Purpose.APPOINTMENTS, tools)
    )
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "Book 9")), ScriptedLLM.tool_call("book", slot="09:00"))
    sequence = send(client, headers, conversation_id, "Book 9")
    event, card = sequence[-1]
    assert event == "confirmation_card"
    assert {k: card[k] for k in ("action", "doctor", "slot")} == {"action": "book", "doctor": "Dr. Sara Khan", "slot": "09:00"}
    assert card["interrupt_id"]
    assert "final_text" not in [e for e, _ in sequence]


# --- Busy fallback and failures -----------------------------------------------------------


def test_busy_llm_chain_sends_the_busy_message_as_an_error_event(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(Unavailable(429))
    assert send(client, headers, conversation_id, "Hi") == [
        ("agent_step", {"agent": "coordinator", "label": "Coordinator"}),
        ("error", {"code": "assistant_busy", "message": BUSY_MESSAGE}),
    ]
    # The chat still works once the models are back.
    scripted_llm.script("Back again.")
    assert send(client, headers, conversation_id, "Hi again")[-1][1]["text"] == "Back again."


def test_no_models_configured_is_busy(settings, token_verifier, mailer, accounts, people):
    app: FastAPI = create_app(settings, token_verifier=token_verifier, mailer=mailer, accounts=accounts, llm=LLMFactory([]))
    headers = token_verifier.headers(people["doctor"].firebase_uid)
    with TestClient(app) as client:
        conversation_id = start(client, headers)
        assert send(client, headers, conversation_id, "Hi")[-1] == ("error", {"code": "assistant_busy", "message": BUSY_MESSAGE})


def test_an_unexpected_failure_is_a_generic_error_event(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(Unavailable(400, "bad request"))  # a bug, not a busy provider
    event, data = send(client, headers, conversation_id, "Hi")[-1]
    assert event == "error" and data["code"] == "chat_failed" and "bad request" not in data["message"]


def test_a_failing_tool_is_reported_and_the_turn_goes_on(app, client, as_, scripted_llm):
    def tools(_context):
        def broken() -> str:
            """Fails."""
            raise RuntimeError("database exploded")

        return [StructuredTool.from_function(broken)]

    app.state.chat_agents.append(ChatAgent("records", "Records", "Records.", "You read records.", frozenset(Role), Purpose.APPOINTMENTS, tools))
    headers = as_("doctor")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("records", "History?")), ScriptedLLM.tool_call("broken"), "That didn't work.")
    sequence = send(client, headers, conversation_id, "History?")
    assert ("tool_result", {"agent": "records", "tool": "broken", "call_id": sequence[3][1]["call_id"], "ok": False}) in sequence
    assert "exploded" not in json.dumps(scripted_llm.calls[-1][-1].content)
    assert sequence[-1] == ("final_text", {"agent": "records", "text": "That didn't work."})


def test_the_admins_coordinator_is_told_what_the_admin_cannot_reach():
    from mediassist.appointments import Caller
    from mediassist.chat import coordinator_prompt

    admin = coordinator_prompt(Caller(user_id=1, role=Role.ADMIN), "MediAssist Clinic", "Saturday 2026-12-19")
    assert "no access to Appointments, Patients or Visit Notes" in admin
    assert "Documents (the Reference Documents)" in admin
    receptionist = coordinator_prompt(Caller(user_id=2, role=Role.RECEPTIONIST), "MediAssist Clinic", "Saturday 2026-12-19")
    assert "no access" not in receptionist
