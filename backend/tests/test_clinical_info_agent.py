"""MA-22: the Clinical Information agent, scripted LLM.

Answers come only from Reference Document passages and always carry citations, sent as
`citation` events and kept with the reply; an uncovered question gets the "couldn't
find" reply; personal dosing and diagnosis are refused with a redirect to a Doctor."""

import pytest
from langchain_core.messages import SystemMessage

from mediassist import clinical_info_agent as clinical
from mediassist.coordinator import Language, doctor_redirect
from mediassist.models import Role
from mediassist.reference_documents import Passage, ReferenceDocumentService
from tests.fakes import ScriptedLLM
from tests.test_chat import as_, people, routed, send, start  # noqa: F401  (fixtures)

TIMINGS = "What are the clinic timings?"
NOT_FOUND = clinical.not_found(Language.ENGLISH)


@pytest.fixture
def documents(app, db_session):
    """The starter set of Reference Documents, in the (fake-embedder) index."""
    service = ReferenceDocumentService(db_session, app.state.reference_index, app.state.settings.reference_documents_path)
    service.load_starter_documents(None)
    return app.state.reference_index


def answer(text: str, *sources: int, needs_doctor: bool = False):
    return ScriptedLLM.tool_call(clinical.ANSWER_TOOL, answer=text, sources=list(sources), needs_doctor=needs_doctor)


def ask(client, headers, scripted_llm, message, *replies, language="english", agent=clinical.NAME):
    conversation_id = start(client, headers)
    scripted_llm.script(routed((agent, message), language=language), *replies)
    return conversation_id, send(client, headers, conversation_id, message)


def of(sequence, kind: str) -> list[dict]:
    return [data for event, data in sequence if event == kind]


# --- The agent ----------------------------------------------------------------------------


def test_the_agent_is_offered_to_every_role(app):
    assert clinical.AGENT in app.state.chat_agents
    for role in Role:
        assert clinical.AGENT in app.state.chat.agents_for(role)


def test_the_coordinator_is_told_what_the_agent_covers(client, as_, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script("Hello!")
    send(client, headers, conversation_id, "Hi")
    prompt = scripted_llm.calls[0][0].content
    assert "- clinical_info: Clinical Information: questions about the clinic" in prompt
    assert "personal dosing" in prompt  # what goes to a Doctor instead


# --- Answers with citations ---------------------------------------------------------------


def test_an_information_answer_sends_citations_and_keeps_them(client, as_, scripted_llm, documents):
    headers = as_("patient")
    top = documents.retrieve(TIMINGS, k=clinical.TOP_K)
    reply = "The clinic is open 9 am to 8 pm, Monday to Saturday."
    conversation_id, sequence = ask(client, headers, scripted_llm, TIMINGS, answer(reply, 1))

    steps = [data["agent"] for data in of(sequence, "agent_step")]
    assert steps[-1] == clinical.NAME
    citations = of(sequence, "citation")
    assert citations == [
        {
            "agent": clinical.NAME,
            "document_id": top[0].document_id,
            "document": top[0].title,
            "source_url": top[0].source_url,
            "source_date": "2026-12-17",
            "passage": clinical.citation(top[0])["passage"],
        }
    ]
    assert citations[0]["source_url"].startswith("http")
    final = sequence[-1]
    assert final == ("final_text", {"agent": clinical.NAME, "text": reply, "citations": citations})

    # The model saw the numbered passages and could only answer through the answer tool.
    prompt = scripted_llm.calls[1][0]
    assert isinstance(prompt, SystemMessage)
    assert f"[1] {top[0].title}\n{top[0].text}" in prompt.content
    assert "Use only what the passages say" in prompt.content
    assert prompt.content.endswith("Reply in English.")
    assert [tool["function"]["name"] for tool in scripted_llm.tools] == [clinical.ANSWER_TOOL]

    # A reopened Conversation shows the citations again.
    messages = client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"]
    assert messages[-1] == {"role": "assistant", "text": reply, "agent": clinical.NAME, "citations": citations}


def test_one_citation_per_document_in_the_order_cited(client, as_, scripted_llm, documents):
    headers = as_("patient")
    question = "paracetamol ibuprofen side effects"
    top = documents.retrieve(question, k=clinical.TOP_K)
    _, sequence = ask(client, headers, scripted_llm, question, answer("Both can upset the stomach.", 2, 1, 2, 9))
    expected = list(dict.fromkeys(top[n - 1].document_id for n in (2, 1)))
    assert [c["document_id"] for c in of(sequence, "citation")] == expected


def test_roman_urdu_gets_a_roman_urdu_answer(client, as_, scripted_llm, documents):
    headers = as_("patient")
    message = "Clinic kab khulta hai?"
    reply = "Clinic subah 9 baje se raat 8 baje tak khulta hai, Monday se Saturday."
    _, sequence = ask(client, headers, scripted_llm, message, answer(reply, 1), language="roman_urdu")
    assert scripted_llm.calls[1][0].content.endswith("Reply in Roman Urdu (Urdu written in English letters).")
    assert sequence[-1][1]["text"] == reply
    assert len(of(sequence, "citation")) == 1


def test_a_compound_request_keeps_the_citations_of_its_information_part(client, as_, scripted_llm, documents):
    headers = as_("patient")
    conversation_id = start(client, headers)
    message = "What are the clinic timings, and what disease do I have?"
    scripted_llm.script(
        routed((clinical.NAME, TIMINGS), ("doctor", "what disease do I have?")),
        answer("Open 9 am to 8 pm.", 1),
    )
    sequence = send(client, headers, conversation_id, message)
    final = sequence[-1][1]
    assert final["text"] == f"Open 9 am to 8 pm.\n\n{doctor_redirect(Language.ENGLISH)}"
    assert len(final["citations"]) == 1 and final["citations"] == of(sequence, "citation")
    assert scripted_llm.calls[1][0].content.endswith(f"Handle only this part: {TIMINGS}")


# --- The no-context path -------------------------------------------------------------------


def test_an_empty_index_gets_the_not_found_reply_without_an_llm_call(client, as_, scripted_llm):
    headers = as_("patient")
    _, sequence = ask(client, headers, scripted_llm, TIMINGS)
    assert sequence[-1] == ("final_text", {"agent": clinical.NAME, "text": NOT_FOUND})
    assert of(sequence, "citation") == []
    assert len(scripted_llm.calls) == 1  # only the route call


@pytest.mark.parametrize(
    "reply",
    [
        answer("I don't know."),
        answer("The clinic has free parking.", 7),  # not one of the passages
        answer("   ", 1),  # nothing said
        "The clinic has free parking.",  # plain text can't be checked against the passages
        ScriptedLLM.tool_call(clinical.ANSWER_TOOL, sources="one"),  # bad arguments
    ],
    ids=["no sources", "unknown passage", "blank answer", "plain text", "bad arguments"],
)
def test_an_uncovered_question_gets_the_not_found_reply(client, as_, scripted_llm, documents, reply):
    headers = as_("patient")
    _, sequence = ask(client, headers, scripted_llm, "Is there parking at the clinic?", reply)
    assert sequence[-1][1]["text"] == NOT_FOUND
    assert of(sequence, "citation") == []
    assert "citations" not in sequence[-1][1]


def test_the_not_found_reply_is_in_roman_urdu_for_roman_urdu(client, as_, scripted_llm, documents):
    headers = as_("patient")
    _, sequence = ask(client, headers, scripted_llm, "Parking hai?", answer("Pata nahi."), language="roman_urdu")
    assert sequence[-1][1]["text"] == clinical.not_found(Language.ROMAN_URDU)
    assert "documents mein nahi mila" in sequence[-1][1]["text"]


# --- Refusals ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "language"),
    [
        ("How many tablets should I take?", Language.ENGLISH),
        ("What disease do I have?", Language.ENGLISH),
        ("How much paracetamol should I take for my headache?", Language.ENGLISH),
        ("Mujhe kitni goliyan leni chahiye?", Language.ROMAN_URDU),
        ("Mujhe kya bimari hai?", Language.ROMAN_URDU),
    ],
)
def test_dosing_and_diagnosis_are_refused_without_an_llm_call(client, as_, scripted_llm, documents, message, language):
    headers = as_("patient")
    _, sequence = ask(client, headers, scripted_llm, message, language=language.value)
    assert sequence[-1] == ("final_text", {"agent": clinical.NAME, "text": doctor_redirect(language)})
    assert of(sequence, "citation") == []
    assert len(scripted_llm.calls) == 1  # the route call only: no answer call


def test_the_coordinator_can_send_diagnosis_straight_to_a_doctor(client, as_, scripted_llm, documents):
    headers = as_("patient")
    _, sequence = ask(client, headers, scripted_llm, "What disease do I have?", agent="doctor")
    assert sequence[-1][1]["text"] == doctor_redirect(Language.ENGLISH)


def test_the_model_can_flag_a_question_for_a_doctor(client, as_, scripted_llm, documents):
    headers = as_("patient")
    message = "Is it safe for me to stop my metformin?"
    _, sequence = ask(client, headers, scripted_llm, message, answer("Yes.", 1, needs_doctor=True))
    assert sequence[-1][1]["text"] == doctor_redirect(Language.ENGLISH)
    assert of(sequence, "citation") == []


@pytest.mark.parametrize(
    "message",
    [
        "How many tablets should I take?",
        "HOW MUCH should I take",
        "what's wrong with me",
        "Kitni goli leni hai?",
        "kaunsi bimari hai mujhe",
    ],
)
def test_doctor_only_phrases(message):
    assert clinical.asks_doctor_only(message)


@pytest.mark.parametrize(
    "message",
    [
        "Do I have to fast before a blood test?",
        "What are the side effects of ibuprofen?",
        "How should I store amoxicillin?",
        "Clinic kab khulta hai?",
    ],
)
def test_information_questions_are_not_refused(message):
    assert not clinical.asks_doctor_only(message)


# --- Citations ------------------------------------------------------------------------------


def test_a_long_passage_is_shortened_on_its_citation():
    passage = Passage("word " * 200, 3, "Clinic FAQ", "https://clinic.example/faq", None, 0, 0.9)
    cited = clinical.citation(passage)
    assert len(cited["passage"]) == clinical.EXCERPT_LENGTH and cited["passage"].endswith("…")
    assert cited["source_date"] is None


def test_a_wildcard_stands_for_one_to_three_words():
    assert clinical.asks_doctor_only("How much paracetamol should I take?")
    assert clinical.asks_doctor_only("how many metformin 500 tablets can I take")
    assert clinical.asks_doctor_only("Panadol kitni tablet leni chahiye?")
    assert not clinical.asks_doctor_only("How much does it cost, and should I take my reports?")
