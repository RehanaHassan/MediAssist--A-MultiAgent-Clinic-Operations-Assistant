"""MA-19: the coordinator. Red Flag keywords in both languages (no LLM call), the LLM's own
Red Flag classification, language detection, routing with the scripted LLM, Compound
Requests split and merged, and the polite decline of more than two parts."""

import json
import time

import pytest
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool

from mediassist.chat import ChatAgent, ChatContext
from mediassist.coordinator import (
    Language,
    clear_language,
    detect_language,
    doctor_redirect,
    emergency_reply,
    parse_route,
    red_flag_language,
    red_flag_phrases,
)
from mediassist.llm import Purpose
from mediassist.models import Role
from tests.fakes import ScriptedLLM
from tests.test_chat import as_, events, people, routed, start  # noqa: F401  (fixtures)

CLINIC = ("MediAssist Clinic", "+92 300 0000000")


def send(client, headers, conversation_id, message):
    return events(client.post(f"/chat/{conversation_id}", headers=headers, json={"message": message}))


def agent(name: str, label: str, calls: list | None = None) -> ChatAgent:
    """A specialist with one tool, `lookup`, that records which caller used it."""

    def tools(context: ChatContext):
        def lookup(query: str) -> str:
            """Look something up."""
            if calls is not None:
                calls.append((name, query))
            return json.dumps({"found": query})

        return [StructuredTool.from_function(lookup)]

    return ChatAgent(name, label, f"{label} requests.", f"You are the {label} agent.", frozenset(Role), Purpose.APPOINTMENTS, tools)


@pytest.fixture(autouse=True)
def fake_agents_only(app):
    """These tests bring their own fake agents; the real Appointments and Records agent
    is tested in test_appointments_agent.py."""
    app.state.chat_agents.clear()


@pytest.fixture
def agents(app):
    calls: list = []
    app.state.chat_agents.extend(
        [agent("appointments", "Appointments and Records", calls), agent("clinical_info", "Clinical Information", calls)]
    )
    return calls


def decisions(sequence):
    return [data for event, data in sequence if event == "agent_step" and "decision" in data]


# --- Red Flags ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message, language",
    [
        ("I have chest pain since morning", Language.ENGLISH),
        ("My mother is bleeding heavily", Language.ENGLISH),
        ("HELP, he can't breathe!!", Language.ENGLISH),
        ("Heavy   bleeding after delivery", Language.ENGLISH),
        ("Mujhe seene mein dard ho raha hai", Language.ROMAN_URDU),
        ("bohat khoon beh raha hai", Language.ROMAN_URDU),
        ("Abbu ko saans nahi aa rahi", Language.ROMAN_URDU),
    ],
)
def test_keyword_red_flags_get_the_emergency_reply_without_an_llm_call(client, as_, scripted_llm, message, language):
    headers = as_("patient")
    conversation_id = start(client, headers)
    began = time.perf_counter()
    sequence = send(client, headers, conversation_id, message)
    assert time.perf_counter() - began < 3
    assert scripted_llm.calls == []  # nothing scripted, nothing called
    assert decisions(sequence) == [
        {"agent": "coordinator", "label": "Coordinator", "decision": "red_flag", "route": [], "via": "keywords"}
    ]
    reply = emergency_reply(language, *CLINIC)
    assert sequence[-1] == ("final_text", {"agent": "coordinator", "text": reply})
    assert "1122" in reply and CLINIC[1] in reply
    # The Emergency Reply is kept in the Conversation like any reply.
    messages = client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"]
    assert messages[-1] == {"role": "assistant", "text": reply, "agent": "coordinator", "citations": []}


def test_every_message_is_checked_not_only_the_first(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script("Hello!")
    send(client, headers, conversation_id, "Hi")
    calls = len(scripted_llm.calls)
    assert send(client, headers, conversation_id, "now I have chest pain")[-1][1]["text"].startswith("This could be an emergency")
    assert len(scripted_llm.calls) == calls


def test_red_flag_phrases_match_whole_words_only():
    assert red_flag_language("chest painting class") is None
    assert red_flag_language("strokes of luck") is None
    assert red_flag_language("Book me for tomorrow") is None
    assert red_flag_language("Seenay main dard hai") is Language.ROMAN_URDU
    assert red_flag_language("he fainted.") is Language.ENGLISH


def test_the_phrase_list_has_both_languages():
    phrases = red_flag_phrases()
    assert " chest pain " in phrases[Language.ENGLISH]
    assert " seene mein dard " in phrases[Language.ROMAN_URDU]


def test_the_llm_can_flag_what_the_keywords_miss(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("coordinator", "Mera bacha neela par gaya hai"), language="roman_urdu", red_flag=True))
    sequence = send(client, headers, conversation_id, "Mera bacha neela par gaya hai")
    assert decisions(sequence)[0]["via"] == "llm"
    assert sequence[-1][1]["text"] == emergency_reply(Language.ROMAN_URDU, *CLINIC)
    assert len(scripted_llm.calls) == 1  # no other handling


def test_without_a_clinic_number_the_reply_still_names_1122():
    reply = emergency_reply(Language.ENGLISH, "MediAssist Clinic", "")
    assert "1122" in reply and "on ." not in reply


# --- Language ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message, language",
    [
        ("Kal Dr. Sara se appointment chahiye", Language.ROMAN_URDU),
        ("Mera appointment kab hai?", Language.ROMAN_URDU),
        ("shukriya", Language.ROMAN_URDU),
        ("Book with Dr. Sara kal and what are the clinic timings?", Language.ENGLISH),
        ("When is my next appointment?", Language.ENGLISH),
        ("", Language.ENGLISH),
    ],
)
def test_language_detection(message, language):
    assert detect_language(message) is language


@pytest.mark.parametrize(
    "message, language",
    [
        ("What did the doctor say at my last visit?", Language.ENGLISH),
        ("Mera appointment kab hai?", Language.ROMAN_URDU),
        ("Book with Dr. Sara kal and what are the clinic timings?", None),  # mixed: the model decides
        ("Thanks", None),  # too short to tell
    ],
)
def test_clear_language(message, language):
    assert clear_language(message) is language


def test_clear_words_overrule_the_models_language(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "When is my next appointment?"), language="roman_urdu"), "Tomorrow at 9.")
    send(client, headers, conversation_id, "When is my next appointment?")
    assert scripted_llm.calls[1][0].content.endswith("Reply in English.")


def test_agents_are_told_the_users_language(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "Mera appointment kab hai?"), language="roman_urdu"), "Aap ka appointment kal 9 baje hai.")
    send(client, headers, conversation_id, "Mera appointment kab hai?")
    assert scripted_llm.calls[1][0].content.endswith("Reply in Roman Urdu (Urdu written in English letters).")


# --- Routing -------------------------------------------------------------------------------------


def test_routing_to_the_clinical_information_agent(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("clinical_info", "What are the clinic timings?")), "We are open 9 to 5.")
    sequence = send(client, headers, conversation_id, "What are the clinic timings?")
    assert decisions(sequence)[0]["route"] == ["clinical_info"]
    assert ("agent_step", {"agent": "clinical_info", "label": "Clinical Information"}) in sequence
    assert sequence[-1] == ("final_text", {"agent": "clinical_info", "text": "We are open 9 to 5."})
    # The route call offered every agent, a Doctor and the coordinator itself.
    offered = scripted_llm.calls[0][0].content
    assert all(f"- {name}:" in offered for name in ("appointments", "clinical_info", "doctor", "coordinator"))


@pytest.mark.parametrize(
    "language, message",
    [(Language.ENGLISH, "Should I take panadol?"), (Language.ROMAN_URDU, "Kya mujhe panadol leni chahiye?")],
)
def test_diagnosis_questions_are_redirected_to_a_doctor(client, as_, scripted_llm, agents, language, message):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("doctor", message), language=language.value))
    sequence = send(client, headers, conversation_id, message)
    assert sequence[-1] == ("final_text", {"agent": "coordinator", "text": doctor_redirect(language)})
    assert len(scripted_llm.calls) == 1  # the redirect is fixed text


def test_a_plain_reply_without_routing_is_the_answer(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script("Hello! How can I help?")
    sequence = send(client, headers, conversation_id, "Hi")
    assert decisions(sequence) == []
    assert sequence[-1] == ("final_text", {"agent": "coordinator", "text": "Hello! How can I help?"})


def test_a_bad_route_call_goes_to_the_coordinator(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(ScriptedLLM.tool_call("route", parts="nonsense"), "Sorry, could you say that again?")
    assert send(client, headers, conversation_id, "asdf")[-1][1] == {"agent": "coordinator", "text": "Sorry, could you say that again?"}


def test_parse_route_cleans_up_the_models_answer():
    route = parse_route(
        {"red_flag": False, "language": "english", "parts": [{"agent": "billing", "request": "Pay"}, {"agent": "doctor", "request": " "}]},
        "Pay, and should I take this?",
        ["appointments"],
    )
    assert route.parts == (("coordinator", "Pay"), ("doctor", "Pay, and should I take this?"))
    assert parse_route({"red_flag": False, "language": "english", "parts": []}, "Hi", []).parts == (("coordinator", "Hi"),)


# --- Compound Requests ---------------------------------------------------------------------------


def test_a_compound_request_is_split_routed_and_merged_into_one_reply(client, as_, people, scripted_llm, agents):
    message = "Book with Dr. Sara kal and what are the clinic timings?"
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Book with Dr. Sara kal"), ("clinical_info", "What are the clinic timings?")),
        ScriptedLLM.tool_call("lookup", query="Dr. Sara tomorrow"),
        "Dr. Sara Khan is free tomorrow at 09:00. Shall I book it?",
        "The clinic is open 9 am to 5 pm, Monday to Saturday.",
    )
    sequence = send(client, headers, conversation_id, message)

    assert decisions(sequence) == [
        {"agent": "coordinator", "label": "Coordinator", "decision": "route", "route": ["appointments", "clinical_info"]}
    ]
    steps = [data["agent"] for event, data in sequence if event == "agent_step" and "decision" not in data]
    assert steps == ["coordinator", "appointments", "appointments", "clinical_info"]
    reply = "Dr. Sara Khan is free tomorrow at 09:00. Shall I book it?\n\nThe clinic is open 9 am to 5 pm, Monday to Saturday."
    assert sequence[-1] == ("final_text", {"agent": "coordinator", "text": reply})
    assert [e for e, _ in sequence].count("final_text") == 1
    assert agents == [("appointments", "Dr. Sara tomorrow")]

    # Each agent handled only its part, and the second did not see the first one's tools.
    appointments_prompt, clinical_prompt = scripted_llm.calls[1], scripted_llm.calls[3]
    assert appointments_prompt[0].content.endswith("Handle only this part: Book with Dr. Sara kal")
    assert clinical_prompt[0].content.endswith("Handle only this part: What are the clinic timings?")
    assert [m.content for m in clinical_prompt[1:]] == [message]
    assert not any(isinstance(m, ToolMessage) for m in clinical_prompt)

    # The Conversation shows one reply for the one message.
    assert client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"] == [
        {"role": "user", "text": message, "agent": None, "citations": []},
        {"role": "assistant", "text": reply, "agent": "coordinator", "citations": []},
    ]


def test_a_compound_request_can_mix_an_agent_and_a_doctor_redirect(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("doctor", "Kya mujhe antibiotic leni chahiye?"), ("appointments", "Kal ka appointment"), language="roman_urdu"),
        "Kal 10 baje Dr. Sara free hain.",
    )
    text = send(client, headers, conversation_id, "Kya mujhe antibiotic leni chahiye aur kal ka appointment?")[-1][1]["text"]
    assert text == doctor_redirect(Language.ROMAN_URDU) + "\n\nKal 10 baje Dr. Sara free hain."


def test_the_next_turn_starts_a_fresh_route(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Book"), ("clinical_info", "Timings")),
        "Booked.",
        "9 to 5.",
        routed(("appointments", "Cancel it")),
        "Cancelled.",
    )
    send(client, headers, conversation_id, "Book and timings?")
    assert send(client, headers, conversation_id, "Cancel it")[-1] == ("final_text", {"agent": "appointments", "text": "Cancelled."})
    # The agent sees the earlier exchange, then the new message.
    assert [m.content for m in scripted_llm.calls[-1][1:]] == ["Book and timings?", "Booked.\n\n9 to 5.", "Cancel it"]


def test_more_than_two_parts_are_declined_with_an_explanation(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Book Dr. Sara"), ("clinical_info", "Timings"), ("appointments", "Cancel Friday"))
    )
    sequence = send(client, headers, conversation_id, "Book Dr. Sara, tell me the timings and cancel Friday")
    assert decisions(sequence)[0]["decision"] == "decline"
    text = sequence[-1][1]["text"]
    assert "3 separate requests" in text and "at most 2" in text and "separate messages" in text
    assert len(scripted_llm.calls) == 1 and agents == []  # no agent ran


def test_the_decline_is_in_roman_urdu_too(client, as_, scripted_llm, agents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(*[("appointments", str(n)) for n in range(3)], language="roman_urdu"))
    assert "alag alag messages" in send(client, headers, conversation_id, "teen kaam")[-1][1]["text"]
