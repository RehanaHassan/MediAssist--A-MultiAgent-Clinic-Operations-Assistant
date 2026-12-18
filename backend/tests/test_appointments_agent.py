"""MA-20: the Appointments and Records agent with Confirmation cards, scripted LLM.

Every write waits for Confirm (checked in the database), Cancel changes nothing, a
booking rule's refusal reaches the model, a Patient is refused by the tools (not the
prompt) for another Patient's Appointment, and each tool call is in the Activity Log."""

from datetime import datetime, timezone

import pytest
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from sqlalchemy import select

from mediassist import appointments_agent
from mediassist.models import ActivityLogEntry, Appointment, AppointmentStatus, CancelledBy, Role
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock, ScriptedLLM
from tests.test_chat import events, routed, send, start

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
MON_9 = "2026-12-21T09:00"
MON_930 = "2026-12-21T09:30"


@pytest.fixture(autouse=True)
def clock(app) -> FixedClock:
    fixed = FixedClock("Asia/Karachi", NOW_UTC)
    app.state.clock = fixed
    return fixed


@pytest.fixture
def people(db_session):
    people = {
        "doctor": make_doctor(db_session),
        "patient": make_patient(db_session),
        "other_patient": make_patient(db_session, name="Ayesha Malik"),
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
        "admin": make_user(db_session, Role.ADMIN),
    }
    db_session.commit()
    return people


@pytest.fixture
def as_(token_verifier, people):
    def headers(who):
        person = people[who]
        return token_verifier.headers(getattr(person, "user", person).firebase_uid)

    return headers


def booked(session) -> list[Appointment]:
    session.expire_all()
    return list(session.scalars(select(Appointment).where(Appointment.status == AppointmentStatus.BOOKED)))


def log_actions(session) -> list[tuple[str, str]]:
    session.expire_all()
    return [(e.action, e.result) for e in session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id))]


def confirm(client, headers, conversation_id, interrupt_id, confirmed: bool):
    return client.post(
        f"/chat/{conversation_id}/confirm",
        headers=headers,
        json={"interrupt_id": interrupt_id, "confirmed": confirmed},
    )


def card_of(sequence) -> dict:
    event, card = sequence[-1]
    assert event == "confirmation_card", sequence
    return card


def ask_to_book(client, headers, scripted_llm, doctor_id, *, language="english", message="Book Dr. Sara Monday 9") -> tuple[int, dict]:
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", message), language=language),
        ScriptedLLM.tool_call("book_appointment", doctor_id=doctor_id, slot_start=MON_9),
    )
    sequence = send(client, headers, conversation_id, message)
    assert "final_text" not in [event for event, _ in sequence]
    return conversation_id, card_of(sequence)


def tool_messages(scripted_llm) -> list[ToolMessage]:
    return [m for m in scripted_llm.calls[-1] if isinstance(m, ToolMessage)]


# --- The agent ----------------------------------------------------------------------


def test_the_agent_is_registered_for_patients_receptionists_and_doctors(app):
    assert appointments_agent.AGENT in app.state.chat_agents
    for role in (Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR):
        assert appointments_agent.AGENT in app.state.chat.agents_for(role)
    assert appointments_agent.AGENT not in app.state.chat.agents_for(Role.ADMIN)


def test_tools_are_the_mcp_servers_tools_with_no_identity_arguments(client, as_, people, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "My appointments?")), "You have none.")
    send(client, headers, conversation_id, "My appointments?")

    tools = {tool["function"]["name"]: tool["function"] for tool in scripted_llm.tools}
    assert set(tools) == {
        "list_doctors",
        "check_slots",
        "book_appointment",
        "reschedule_appointment",
        "cancel_appointment",
        "mark_no_show",
        "list_appointments",
        "get_appointment",
        "get_patient",
        "search_patients",
        "register_walk_in_patient",
        "get_visit_history",
    }  # add_visit_note belongs to the SOAP Draft flow (MA-23)
    for name, tool in tools.items():
        assert not set(tool["parameters"].get("properties", {})) & {"user_id", "role", "caller"}, name


def test_the_prompt_resolves_relative_dates_in_clinic_time(client, as_, people, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    message = "Kal subah 10 baje Dr. Sara ke saath appointment chahiye"
    scripted_llm.script(routed(("appointments", message), language="roman_urdu"), "Dr. Sara kal nahi baithtin.")
    send(client, headers, conversation_id, message)

    prompt = scripted_llm.calls[-1][0]
    assert isinstance(prompt, SystemMessage)
    assert "Today is Thursday 2026-12-17" in prompt.content
    assert "'kal' = Friday 2026-12-18" in prompt.content
    assert "'subah 10 baje' = 10:00" in prompt.content
    assert "Leave patient_id out" in prompt.content
    assert "Appointment sirf 14 din aage tak book ho sakti hai." in prompt.content
    assert "still reply in Roman Urdu" in prompt.content
    assert prompt.content.endswith("Reply in Roman Urdu (Urdu written in English letters).")


def test_the_roman_urdu_wordings_stay_out_of_an_english_prompt(client, as_, people, scripted_llm):
    headers = as_("patient")
    conversation_id = start(client, headers)
    message = "Book Dr. Sara on 15 January at 10am"
    scripted_llm.script(routed(("appointments", message)), "Appointments can be booked up to 14 days ahead.")
    send(client, headers, conversation_id, message)

    assert "14 din" not in scripted_llm.calls[-1][0].content


def test_free_slots_are_read_without_a_card(client, as_, people, scripted_llm, db_session):
    headers = as_("patient")
    conversation_id = start(client, headers)
    doctor = people["doctor"]
    scripted_llm.script(
        routed(("appointments", "Dr. Sara kab free hain?"), language="roman_urdu"),
        ScriptedLLM.tool_call("list_doctors"),
        ScriptedLLM.tool_call("check_slots", doctor_id=doctor.id, from_date="2026-12-21", to_date="2026-12-21"),
        "Dr. Sara Monday 21 December ko 09:00 se free hain.",
    )
    sequence = send(client, headers, conversation_id, "Dr. Sara kab free hain?")

    assert sequence[-1] == ("final_text", {"agent": "appointments", "text": "Dr. Sara Monday 21 December ko 09:00 se free hain."})
    slots = [m for m in tool_messages(scripted_llm) if m.name == "check_slots"][0]
    assert MON_9 in slots.content and "Dr. Sara Khan" in slots.content
    assert ("check_slots", "success") in log_actions(db_session)


# --- Confirmation -------------------------------------------------------------------


def test_nothing_is_booked_until_confirm(client, as_, people, scripted_llm, db_session):
    headers = as_("patient")
    conversation_id, card = ask_to_book(client, headers, scripted_llm, people["doctor"].id)

    assert {k: card[k] for k in ("action", "doctor", "specialty", "date", "weekday", "time", "language")} == {
        "action": "book",
        "doctor": "Dr. Sara Khan",
        "specialty": "General Physician",
        "date": "2026-12-21",
        "weekday": "Monday",
        "time": "09:00",
        "language": "english",
    }
    assert booked(db_session) == []
    assert "book_appointment" not in [action for action, _ in log_actions(db_session)]
    # The card is still there when the Conversation is opened again.
    detail = client.get(f"/conversations/{conversation_id}", headers=headers).json()
    assert [c["interrupt_id"] for c in detail["pending"]] == [card["interrupt_id"]]

    scripted_llm.script("Booked: Monday 21 December, 09:00 with Dr. Sara Khan.")
    sequence = events(confirm(client, headers, conversation_id, card["interrupt_id"], True))

    assert sequence[-1] == ("final_text", {"agent": "appointments", "text": "Booked: Monday 21 December, 09:00 with Dr. Sara Khan."})
    [appointment] = booked(db_session)
    assert (appointment.patient_id, appointment.doctor_id) == (people["patient"].id, people["doctor"].id)
    assert appointment.slot_start == datetime(2026, 12, 21, 9, 0)
    assert ("book_appointment", "success") in log_actions(db_session)
    assert client.get(f"/conversations/{conversation_id}", headers=headers).json()["pending"] == []


def test_cancel_on_the_card_changes_nothing(client, as_, people, scripted_llm, db_session):
    headers = as_("patient")
    conversation_id, card = ask_to_book(client, headers, scripted_llm, people["doctor"].id)

    sequence = events(confirm(client, headers, conversation_id, card["interrupt_id"], False))  # no model call

    assert sequence[-1] == ("final_text", {"agent": "appointments", "text": "OK, I haven't changed anything. Your Appointments are as they were."})
    assert booked(db_session) == []
    assert "book_appointment" not in [action for action, _ in log_actions(db_session)]
    messages = client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"]
    assert messages[-1]["text"].startswith("OK, I haven't changed anything.")


def test_cancel_in_roman_urdu(client, as_, people, scripted_llm, db_session):
    headers = as_("patient")
    conversation_id, card = ask_to_book(
        client, headers, scripted_llm, people["doctor"].id, language="roman_urdu", message="Monday 9 baje book kar dein"
    )
    assert card["language"] == "roman_urdu"
    sequence = events(confirm(client, headers, conversation_id, card["interrupt_id"], False))
    assert sequence[-1][1]["text"].startswith("Theek hai, maine kuch change nahi kiya.")
    assert booked(db_session) == []


def test_a_card_is_answered_only_once(client, as_, people, scripted_llm):
    headers = as_("patient")
    conversation_id, card = ask_to_book(client, headers, scripted_llm, people["doctor"].id)
    events(confirm(client, headers, conversation_id, card["interrupt_id"], False))

    again = confirm(client, headers, conversation_id, card["interrupt_id"], True)
    assert again.status_code == 409
    assert again.json()["detail"] == "nothing_to_confirm"


def test_only_the_owner_can_answer_a_card(client, as_, people, scripted_llm, db_session):
    conversation_id, card = ask_to_book(client, as_("patient"), scripted_llm, people["doctor"].id)
    response = confirm(client, as_("other_patient"), conversation_id, card["interrupt_id"], True)
    assert response.status_code == 404
    assert booked(db_session) == []


def test_a_new_message_while_a_card_waits_cancels_it(client, as_, people, scripted_llm, db_session):
    headers = as_("patient")
    conversation_id, card = ask_to_book(client, headers, scripted_llm, people["doctor"].id)

    scripted_llm.script(routed(("coordinator", "Thanks")), "You're welcome.")
    sequence = send(client, headers, conversation_id, "Actually, never mind. Thanks")

    assert sequence[-1] == ("final_text", {"agent": "coordinator", "text": "You're welcome."})
    assert booked(db_session) == []
    assert confirm(client, headers, conversation_id, card["interrupt_id"], True).status_code == 409
    texts = [m["text"] for m in client.get(f"/conversations/{conversation_id}", headers=headers).json()["messages"]]
    assert texts[-3].startswith("OK, I haven't changed anything.")


def test_a_booking_rule_refusal_reaches_the_model(client, as_, people, scripted_llm, db_session):
    make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    headers = as_("patient")
    conversation_id, card = ask_to_book(client, headers, scripted_llm, people["doctor"].id)

    scripted_llm.script("Yeh waqt pehle se book hai. 09:15 free hai.")
    sequence = events(confirm(client, headers, conversation_id, card["interrupt_id"], True))

    refusal = [m for m in tool_messages(scripted_llm) if m.name == "book_appointment"][0]
    assert refusal.status == "error" and '"slot_taken"' in refusal.content
    assert sequence[-1][1]["text"] == "Yeh waqt pehle se book hai. 09:15 free hai."
    assert [a.patient_id for a in booked(db_session)] == [people["other_patient"].id]
    assert ("book_appointment", "refused: slot_taken") in log_actions(db_session)


def test_reschedule_and_cancel_cards_show_the_appointment(client, as_, people, scripted_llm, db_session):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Move it to 9:30")),
        ScriptedLLM.tool_call("reschedule_appointment", appointment_id=appointment.id, new_slot_start=MON_930),
    )
    card = card_of(send(client, headers, conversation_id, "Move it to 9:30"))
    assert {k: card[k] for k in ("action", "doctor", "date", "time", "from", "appointment_id")} == {
        "action": "reschedule",
        "doctor": "Dr. Sara Khan",
        "date": "2026-12-21",
        "time": "09:30",
        "from": {"date": "2026-12-21", "weekday": "Monday", "time": "09:00"},
        "appointment_id": appointment.id,
    }
    scripted_llm.script("Moved to 09:30.")
    events(confirm(client, headers, conversation_id, card["interrupt_id"], True))
    db_session.expire_all()
    assert db_session.get(Appointment, appointment.id).slot_start == datetime(2026, 12, 21, 9, 30)

    scripted_llm.script(
        routed(("appointments", "Cancel it")),
        ScriptedLLM.tool_call("cancel_appointment", appointment_id=appointment.id),
    )
    card = card_of(send(client, headers, conversation_id, "Cancel it"))
    assert (card["action"], card["time"]) == ("cancel", "09:30")
    assert booked(db_session) != []
    scripted_llm.script("Cancelled.")
    events(confirm(client, headers, conversation_id, card["interrupt_id"], True))
    assert booked(db_session) == []


def test_a_receptionists_booking_card_names_the_patient(client, as_, people, scripted_llm, db_session):
    headers = as_("receptionist")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Book Ali Raza with Dr. Sara Monday 9")),
        ScriptedLLM.tool_call("book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9, patient_id=people["patient"].id),
    )
    card = card_of(send(client, headers, conversation_id, "Book Ali Raza with Dr. Sara Monday 9"))
    assert (card["patient"], card["doctor"], card["time"]) == ("Ali Raza", "Dr. Sara Khan", "09:00")
    assert booked(db_session) == []


# --- Another Patient ------------------------------------------------------------------


def test_a_patient_is_refused_another_patients_appointment_by_the_tool(client, as_, people, scripted_llm, db_session):
    theirs = make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    headers = as_("patient")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", f"Cancel appointment {theirs.id}")),
        ScriptedLLM.tool_call("cancel_appointment", appointment_id=theirs.id),
        ScriptedLLM.tool_call("list_appointments", patient_id=people["other_patient"].id),
        "I can't find that Appointment.",
    )
    sequence = send(client, headers, conversation_id, f"Cancel appointment {theirs.id}")

    assert "confirmation_card" not in [event for event, _ in sequence]  # no card about someone else's Appointment
    cancel, listing = tool_messages(scripted_llm)
    assert cancel.status == "error" and '"appointment_not_found"' in cancel.content
    assert listing.status == "error" and '"forbidden"' in listing.content
    assert "Ayesha" not in cancel.content + listing.content
    assert [a.id for a in booked(db_session)] == [theirs.id]
    actions = log_actions(db_session)
    assert ("get_appointment", "refused: appointment_not_found") in actions
    assert ("list_appointments", "refused: forbidden") in actions


@pytest.mark.parametrize(
    ("tool", "slot", "code"),
    [
        ("mark_no_show", datetime(2026, 12, 17, 9, 0), "slot_not_passed"),  # 09:00 today, now 08:00
        ("cancel_appointment", datetime(2026, 12, 16, 9, 0), "slot_started"),
        ("reschedule_appointment", datetime(2026, 12, 16, 9, 0), "slot_started"),
    ],
)
def test_a_change_the_server_would_refuse_gets_no_card(client, as_, people, scripted_llm, db_session, tool, slot, code):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], slot)
    db_session.commit()
    headers = as_("receptionist")
    conversation_id = start(client, headers)
    args = {"appointment_id": appointment.id} | ({"new_slot_start": MON_930} if tool == "reschedule_appointment" else {})
    scripted_llm.script(routed(("appointments", "Do it")), ScriptedLLM.tool_call(tool, **args), "That can't be done yet.")
    sequence = send(client, headers, conversation_id, "Do it")

    assert "confirmation_card" not in [event for event, _ in sequence]
    (refusal,) = tool_messages(scripted_llm)
    assert refusal.status == "error" and f'"{code}"' in refusal.content
    db_session.expire_all()
    assert db_session.get(Appointment, appointment.id).status == AppointmentStatus.BOOKED


def test_a_change_to_an_appointment_that_is_not_booked_gets_no_card(client, as_, people, scripted_llm, db_session):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancelled_by = CancelledBy.PATIENT
    db_session.commit()
    headers = as_("receptionist")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Cancel it")),
        ScriptedLLM.tool_call("cancel_appointment", appointment_id=appointment.id),
        "It is already cancelled.",
    )
    sequence = send(client, headers, conversation_id, "Cancel it")

    assert "confirmation_card" not in [event for event, _ in sequence]
    (refusal,) = tool_messages(scripted_llm)
    assert '"not_booked"' in refusal.content


# --- Doctors --------------------------------------------------------------------------


def test_a_doctor_asks_about_a_patients_last_visit(client, as_, people, scripted_llm, db_session):
    headers = as_("doctor")
    conversation_id = start(client, headers)
    patient = people["patient"]
    scripted_llm.script(
        routed(("appointments", "Ali Raza ki last visit kya thi?"), language="roman_urdu"),
        ScriptedLLM.tool_call("search_patients", query="Ali Raza"),
        ScriptedLLM.tool_call("get_visit_history", patient_id=patient.id),
        "Ali Raza ki abhi tak koi visit nahi hui.",
    )
    sequence = send(client, headers, conversation_id, "Ali Raza ki last visit kya thi?")

    assert sequence[-1][1]["text"] == "Ali Raza ki abhi tak koi visit nahi hui."
    search, history = tool_messages(scripted_llm)
    assert search.status != "error" and "Ali Raza" in search.content
    assert history.status != "error" and '"visits": []' in history.content
    actions = log_actions(db_session)
    assert ("search_patients", "success") in actions and ("get_visit_history", "success") in actions


def test_a_doctor_gets_no_booking_writes(client, as_, people, scripted_llm):
    headers = as_("doctor")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "Cancel Ali's appointment")), "Doctors can't cancel Appointments.")
    send(client, headers, conversation_id, "Cancel Ali's appointment")

    names = {tool["function"]["name"] for tool in scripted_llm.tools}
    assert not names & appointments_agent.NOT_FOR_DOCTORS
    assert {"list_appointments", "search_patients", "get_visit_history"} <= names


def test_a_doctor_is_told_their_own_doctor_id(client, as_, people, scripted_llm):
    headers = as_("doctor")
    conversation_id = start(client, headers)
    scripted_llm.script(routed(("appointments", "How many appointments do I have today?")), "Three.")
    send(client, headers, conversation_id, "How many appointments do I have today?")

    doctor_id = people["doctor"].id
    assert f"list_appointments with doctor_id {doctor_id}" in scripted_llm.calls[-1][0].content


def walk_in_call(**args) -> AIMessage:
    """ScriptedLLM.tool_call takes `name` for the tool, and this tool has a `name` argument."""
    return AIMessage("", tool_calls=[{"name": "register_walk_in_patient", "args": args, "id": "call_walk_in"}])


def test_a_write_the_agent_does_not_know_still_gets_a_card_of_its_arguments():
    """Every MCP write is held for Confirm; one without a layout here lists its arguments."""
    card = appointments_agent.confirmation_card("some_new_write", {"reason": "x", "count": 2}, toolbox=None)
    assert card == {"action": "some_new_write", "tool": "some_new_write", "details": {"reason": "x", "count": "2"}}


def test_registering_a_walk_in_waits_for_confirm_on_its_own_card(client, as_, people, scripted_llm, db_session):
    headers = as_("receptionist")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Register Bilal")),
        walk_in_call(name="Bilal  Ahmed", phone="+92 311 1234567", age=40, gender="Male"),
    )
    card = card_of(send(client, headers, conversation_id, "Register Bilal"))
    assert card["action"] == "register_walk_in"
    assert card["details"] == {"Name": "Bilal Ahmed", "Mobile number": "0311 1234567", "Age": "40", "Gender": "Male"}
    assert "register_walk_in_patient" not in [action for action, _ in log_actions(db_session)]

    scripted_llm.script("Bilal Ahmed is registered.")
    events(confirm(client, headers, conversation_id, card["interrupt_id"], True))
    assert ("register_walk_in_patient", "success") in log_actions(db_session)


def test_a_walk_in_with_a_wrong_mobile_number_gets_no_card(client, as_, people, scripted_llm):
    headers = as_("receptionist")
    conversation_id = start(client, headers)
    scripted_llm.script(
        routed(("appointments", "Register Bilal")),
        walk_in_call(name="Bilal Ahmed", phone="12345", age=40, gender="Male"),
        "That mobile number looks wrong.",
    )
    sequence = send(client, headers, conversation_id, "Register Bilal")

    assert "confirmation_card" not in [event for event, _ in sequence]
    (refusal,) = tool_messages(scripted_llm)
    assert '"invalid_arguments"' in refusal.content and "mobile number" in refusal.content
