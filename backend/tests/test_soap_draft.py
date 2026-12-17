"""MA-23: SOAP Draft → Visit Note approval, on the Visit Note screen and in chat, scripted LLM.

Generating a draft writes nothing to the Visit Note table; the saved Visit Note is the
Doctor's edited text, not the draft; approval marks the Appointment Completed; only the
Appointment's own Doctor can draft or approve; the Activity Log never holds the text."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from mediassist import soap_draft
from mediassist.models import ActivityLogEntry, Appointment, AppointmentStatus, Role, VisitNote
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock, ScriptedLLM
from tests.fakes.llm import Unavailable
from tests.test_chat import events, routed, send, start

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
LAST_MON_9 = datetime(2026, 12, 14, 9, 0)

CONSULTATION = "Ali, 34. Fever 3 days, body ache. Temp 101F, throat red. Viral fever. Paracetamol 500mg tds x3d, fluids, review if not better."
DRAFT = {
    "subjective": "Fever for 3 days with body ache.",
    "objective": "Temperature 101F. Throat red.",
    "assessment": "Viral fever.",
    "plan": "Paracetamol 500 mg three times a day for 3 days. Plenty of fluids. Come back if not better.",
}
EDITED = {**DRAFT, "assessment": "Viral pharyngitis.", "plan": "Paracetamol 500 mg tds for 3 days. Review in 5 days."}


@pytest.fixture(autouse=True)
def clock(app) -> FixedClock:
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC)
    return app.state.clock


@pytest.fixture
def people(db_session):
    p = {
        "doctor": make_doctor(db_session),
        "other_doctor": make_doctor(db_session, name="Dr. Bilal Ahmed", specialty="Paediatrician"),
        "patient": make_patient(db_session, name="Ali Raza"),
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
        "admin": make_user(db_session, Role.ADMIN),
    }
    db_session.commit()
    return p


@pytest.fixture
def as_(token_verifier, people):
    def headers(who):
        person = people[who]
        return token_verifier.headers(getattr(person, "user", person).firebase_uid)

    return headers


@pytest.fixture
def appointment(db_session, people) -> Appointment:
    appointment = make_appointment(db_session, people["patient"], people["doctor"], LAST_MON_9)
    db_session.commit()
    return appointment


def drafted(**sections):
    return ScriptedLLM.tool_call(soap_draft.DRAFT_TOOL, **{**DRAFT, **sections})


def visit_notes(db_session) -> int:
    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(VisitNote))


def status_of(db_session, appointment_id) -> AppointmentStatus:
    db_session.expire_all()
    return db_session.get(Appointment, appointment_id).status


def log(db_session) -> list[ActivityLogEntry]:
    db_session.expire_all()
    return list(db_session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)))


def assert_no_clinical_text(db_session):
    texts = [CONSULTATION, *DRAFT.values(), *EDITED.values()]
    for entry in log(db_session):
        for text in texts:
            assert text not in entry.args_summary
        assert "Paracetamol" not in entry.args_summary and "fever" not in entry.args_summary.lower()


def generate(client, headers, appointment_id, note=CONSULTATION):
    return client.post(f"/appointments/{appointment_id}/soap-draft", headers=headers, json={"consultation_note": note})


def approve(client, headers, appointment_id, text):
    return client.post(f"/appointments/{appointment_id}/visit-note", headers=headers, json=text)


# --- The Visit Note screen: Generate SOAP Draft ------------------------------------------


def test_generating_a_draft_writes_nothing_to_the_visit_note_table(client, as_, scripted_llm, db_session, appointment):
    scripted_llm.script(drafted())
    response = generate(client, as_("doctor"), appointment.id)

    assert response.status_code == 200, response.text
    assert response.json() == DRAFT
    assert visit_notes(db_session) == 0
    assert status_of(db_session, appointment.id) == AppointmentStatus.BOOKED


def test_the_draft_call_uses_the_soap_prompt_and_the_note(client, as_, scripted_llm, appointment):
    scripted_llm.script(drafted())
    generate(client, as_("doctor"), appointment.id)

    system, human = scripted_llm.calls[-1]
    assert "Never add findings, diagnoses, medicines or doses" in system.content
    assert CONSULTATION in human.content
    assert [tool["function"]["name"] for tool in scripted_llm.tools] == [soap_draft.DRAFT_TOOL]


def test_the_activity_log_gets_a_summary_of_the_draft_only(client, as_, scripted_llm, db_session, appointment):
    scripted_llm.script(drafted())
    generate(client, as_("doctor"), appointment.id)

    [entry] = [e for e in log(db_session) if e.action == "generate_soap_draft"]
    assert f"appointment_id={appointment.id}" in entry.args_summary
    assert "note_chars" in entry.args_summary
    assert_no_clinical_text(db_session)


def test_approve_saves_the_doctors_edited_text_not_the_draft(client, as_, scripted_llm, db_session, appointment, people):
    scripted_llm.script(drafted())
    assert generate(client, as_("doctor"), appointment.id).json() == DRAFT

    response = approve(client, as_("doctor"), appointment.id, EDITED)

    assert response.status_code == 201, response.text
    db_session.expire_all()
    note = db_session.get(Appointment, appointment.id).visit_note
    assert {part: getattr(note, part) for part in soap_draft.SECTIONS} == EDITED
    assert note.approved_by_id == people["doctor"].id and note.approved_at is not None
    assert status_of(db_session, appointment.id) == AppointmentStatus.COMPLETED
    assert_no_clinical_text(db_session)


@pytest.mark.parametrize("who", ["other_doctor", "patient", "receptionist", "admin"])
def test_only_the_appointments_doctor_can_draft(client, as_, scripted_llm, db_session, appointment, who):
    response = generate(client, as_(who), appointment.id)

    assert response.status_code == 403
    assert scripted_llm.calls == []  # refused before any model call
    assert visit_notes(db_session) == 0


def test_another_doctor_cannot_approve(client, as_, scripted_llm, db_session, appointment):
    response = approve(client, as_("other_doctor"), appointment.id, EDITED)

    assert response.status_code == 403
    assert visit_notes(db_session) == 0
    assert status_of(db_session, appointment.id) == AppointmentStatus.BOOKED


def test_only_a_booked_appointment_takes_a_draft(client, as_, scripted_llm, db_session, appointment):
    appointment.status = AppointmentStatus.NO_SHOW
    db_session.commit()

    response = generate(client, as_("doctor"), appointment.id)

    assert response.status_code == 409 and response.json()["detail"] == "not_booked"
    assert scripted_llm.calls == []


def test_a_blank_consultation_note_is_refused(client, as_, scripted_llm, appointment):
    assert generate(client, as_("doctor"), appointment.id, note="   ").status_code == 422
    assert scripted_llm.calls == []


@pytest.mark.parametrize(
    "reply",
    [
        "Here is the SOAP note: ...",  # plain text, no draft call
        ScriptedLLM.tool_call(soap_draft.DRAFT_TOOL, subjective="", objective="", assessment="", plan=""),
    ],
)
def test_no_usable_draft_is_a_plain_error(client, as_, scripted_llm, db_session, appointment, reply):
    scripted_llm.script(reply)
    response = generate(client, as_("doctor"), appointment.id)

    assert response.status_code == 502 and response.json()["detail"] == "draft_failed"
    assert visit_notes(db_session) == 0


def test_no_model_available_is_assistant_busy(client, as_, scripted_llm, db_session, appointment):
    scripted_llm.script(Unavailable(429))
    response = generate(client, as_("doctor"), appointment.id)

    assert response.status_code == 503 and response.json()["detail"] == "assistant_busy"
    assert visit_notes(db_session) == 0


# --- In chat, for Doctors --------------------------------------------------------------


def confirm(client, headers, conversation_id, interrupt_id, confirmed, soap=None):
    body = {"interrupt_id": interrupt_id, "confirmed": confirmed}
    if soap is not None:
        body["soap"] = soap
    return events(client.post(f"/chat/{conversation_id}/confirm", headers=headers, json=body))


def ask_for_draft(client, headers, scripted_llm, appointment_id, **sections):
    message = f"SOAP draft for Ali Raza's appointment: {CONSULTATION}"
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed((soap_draft.NAME, message)),
        ScriptedLLM.tool_call(soap_draft.PROPOSE_TOOL, appointment_id=appointment_id, **{**DRAFT, **sections}),
    )
    return conversation_id, send(client, headers, conversation_id, message)


def card_of(sequence) -> dict:
    event, card = sequence[-1]
    assert event == "confirmation_card", sequence
    return card


def test_the_agent_is_offered_to_doctors_only(app):
    assert soap_draft.AGENT in app.state.chat_agents
    assert soap_draft.AGENT in app.state.chat.agents_for(Role.DOCTOR)
    for role in (Role.PATIENT, Role.RECEPTIONIST, Role.ADMIN):
        assert soap_draft.AGENT not in app.state.chat.agents_for(role)


def test_the_agent_has_read_tools_and_the_approval_tool_only(client, as_, scripted_llm, appointment):
    ask_for_draft(client, as_("doctor"), scripted_llm, appointment.id)
    names = {tool["function"]["name"] for tool in scripted_llm.tools}
    assert names == {*soap_draft.READ_TOOLS, soap_draft.PROPOSE_TOOL}


def test_chat_ends_with_an_editable_approval_card_and_writes_nothing(client, as_, scripted_llm, db_session, appointment):
    conversation_id, sequence = ask_for_draft(client, as_("doctor"), scripted_llm, appointment.id)

    card = card_of(sequence)
    assert card["action"] == soap_draft.ACTION
    assert card["appointment_id"] == appointment.id and card["patient"] == "Ali Raza"
    assert (card["date"], card["time"]) == ("2026-12-14", "09:00")
    assert card["draft"] == DRAFT
    assert visit_notes(db_session) == 0
    assert status_of(db_session, appointment.id) == AppointmentStatus.BOOKED

    # Still waiting, with the draft, when the Conversation is opened again.
    detail = client.get(f"/conversations/{conversation_id}", headers=as_("doctor")).json()
    assert [c["draft"] for c in detail["pending"]] == [DRAFT]


def test_approve_in_chat_saves_the_edited_text_and_completes(client, as_, scripted_llm, db_session, appointment, people):
    headers = as_("doctor")
    conversation_id, sequence = ask_for_draft(client, headers, scripted_llm, appointment.id)
    scripted_llm.script("Saved. The appointment is Completed.")

    after = confirm(client, headers, conversation_id, card_of(sequence)["interrupt_id"], True, soap=EDITED)

    assert after[-1] == ("final_text", {"agent": soap_draft.NAME, "text": "Saved. The appointment is Completed."})
    db_session.expire_all()
    note = db_session.get(Appointment, appointment.id).visit_note
    assert {part: getattr(note, part) for part in soap_draft.SECTIONS} == EDITED
    assert note.approved_by_id == people["doctor"].id and note.approved_at is not None
    assert status_of(db_session, appointment.id) == AppointmentStatus.COMPLETED
    actions = [e.action for e in log(db_session)]
    assert actions.count("add_visit_note") == 1
    assert_no_clinical_text(db_session)


def test_approve_without_edits_saves_the_draft_as_shown(client, as_, scripted_llm, db_session, appointment):
    headers = as_("doctor")
    conversation_id, sequence = ask_for_draft(client, headers, scripted_llm, appointment.id)
    scripted_llm.script("Saved.")

    confirm(client, headers, conversation_id, card_of(sequence)["interrupt_id"], True)

    db_session.expire_all()
    note = db_session.get(Appointment, appointment.id).visit_note
    assert {part: getattr(note, part) for part in soap_draft.SECTIONS} == DRAFT


def test_cancel_in_chat_saves_nothing(client, as_, scripted_llm, db_session, appointment):
    headers = as_("doctor")
    conversation_id, sequence = ask_for_draft(client, headers, scripted_llm, appointment.id)

    after = confirm(client, headers, conversation_id, card_of(sequence)["interrupt_id"], False, soap=EDITED)

    assert after[-1][0] == "final_text"
    assert visit_notes(db_session) == 0
    assert status_of(db_session, appointment.id) == AppointmentStatus.BOOKED


def test_an_empty_plan_is_not_saved(client, as_, scripted_llm, db_session, appointment):
    headers = as_("doctor")
    conversation_id, sequence = ask_for_draft(client, headers, scripted_llm, appointment.id)
    scripted_llm.script("Please write the Plan.")

    confirm(client, headers, conversation_id, card_of(sequence)["interrupt_id"], True, soap={**EDITED, "plan": " "})

    assert visit_notes(db_session) == 0
    assert status_of(db_session, appointment.id) == AppointmentStatus.BOOKED
    assert "empty_plan" in scripted_llm.calls[-1][-1].content


def test_another_doctors_appointment_gets_no_card(client, as_, scripted_llm, db_session, appointment):
    headers = as_("other_doctor")
    message = f"SOAP draft: {CONSULTATION}"
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed((soap_draft.NAME, message)),
        ScriptedLLM.tool_call(soap_draft.PROPOSE_TOOL, appointment_id=appointment.id, **DRAFT),
        "That is not your appointment.",
    )

    sequence = send(client, headers, conversation_id, message)

    assert "confirmation_card" not in [event for event, _ in sequence]
    assert '"error": "forbidden"' in scripted_llm.calls[-1][-1].content
    assert visit_notes(db_session) == 0
    assert status_of(db_session, appointment.id) == AppointmentStatus.BOOKED
