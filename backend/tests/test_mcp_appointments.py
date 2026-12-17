"""MA-16: the MCP Appointments server, called through an in-process MCP client with
injected identities: the access table, booking rules and Activity Log entries."""

import json
from datetime import datetime, timezone

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import func, select

from mediassist.appointments import AppointmentService, Caller
from mediassist.mcp_servers import appointments_server_for
from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    CancelledBy,
    EmailOutboxEntry,
    Role,
)
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # Thu 17 Dec 08:00 Karachi
MON_9 = "2026-12-21T09:00"
MON_930 = "2026-12-21T09:30"

TOOLS = {
    "list_doctors",
    "check_slots",
    "book_appointment",
    "reschedule_appointment",
    "cancel_appointment",
    "mark_no_show",
    "list_appointments",
    "get_appointment",
}


@pytest.fixture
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


class Result:
    def __init__(self, raw):
        self.error = raw.isError
        self.data = json.loads(raw.content[0].text) if raw.isError else raw.structuredContent

    @property
    def code(self) -> str | None:
        return self.data["error"] if self.error else None


def caller_for(who) -> Caller:
    return Caller.from_user(getattr(who, "user", who))


def call(app, who, tool: str, **arguments) -> Result:
    """One tool call by `who`, through an in-process MCP client session."""
    server = appointments_server_for(app, caller_for(who))

    async def go():
        async with create_connected_server_and_client_session(server) as client:
            return await client.call_tool(tool, arguments)

    return Result(anyio.run(go))


def list_tools(app, who):
    server = appointments_server_for(app, caller_for(who))

    async def go():
        async with create_connected_server_and_client_session(server) as client:
            return (await client.list_tools()).tools

    return anyio.run(go)


def entries(session) -> list[ActivityLogEntry]:
    session.expire_all()
    return list(session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)))


def appointments(session) -> list[Appointment]:
    session.expire_all()
    return list(session.scalars(select(Appointment).order_by(Appointment.id)))


# --- Schema ------------------------------------------------------------------


def test_server_has_its_tools_and_no_identity_arguments(app, people):
    tools = list_tools(app, people["patient"])

    assert {tool.name for tool in tools} == TOOLS
    for tool in tools:
        properties = set(tool.inputSchema.get("properties", {}))
        assert not properties & {"user_id", "role", "caller", "user", "identity"}, tool.name
        assert tool.description


def test_read_tools_are_marked_read_only(app, people):
    hints = {tool.name: tool.annotations.readOnlyHint for tool in list_tools(app, people["patient"])}
    assert hints["check_slots"] and hints["list_appointments"] and hints["list_doctors"] and hints["get_appointment"]
    assert not hints["book_appointment"] and not hints["cancel_appointment"]


# --- Acting for another Patient ----------------------------------------------


def test_patient_cannot_book_for_another_patient_even_with_their_id(app, db_session, people, clock):
    result = call(
        app, people["patient"], "book_appointment",
        doctor_id=people["doctor"].id, slot_start=MON_9, patient_id=people["other_patient"].id,
    )

    assert result.code == "forbidden"
    assert appointments(db_session) == []


def test_patient_cannot_cancel_or_reschedule_another_patients_appointment(app, db_session, people, clock):
    theirs = make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    cancel = call(app, people["patient"], "cancel_appointment", appointment_id=theirs.id)
    move = call(app, people["patient"], "reschedule_appointment", appointment_id=theirs.id, new_slot_start=MON_930)
    no_show = call(app, people["patient"], "mark_no_show", appointment_id=theirs.id)

    # "Not found", so the reply does not reveal that it exists.
    assert cancel.code == move.code == "appointment_not_found"
    assert no_show.code == "forbidden"
    [still] = appointments(db_session)
    assert still.status == AppointmentStatus.BOOKED and still.slot_start == datetime(2026, 12, 21, 9, 0)


def test_patient_lists_only_their_own_appointments(app, db_session, people, clock):
    mine = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 15))
    db_session.commit()

    own = call(app, people["patient"], "list_appointments")
    other = call(app, people["patient"], "list_appointments", patient_id=people["other_patient"].id)

    assert [a["id"] for a in own.data["appointments"]] == [mine.id]
    assert other.code == "forbidden"


def test_patient_gets_only_their_own_appointment(app, db_session, people, clock):
    mine = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    theirs = make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 15))
    db_session.commit()

    own = call(app, people["patient"], "get_appointment", appointment_id=mine.id)
    other = call(app, people["patient"], "get_appointment", appointment_id=theirs.id)
    by_staff = call(app, people["receptionist"], "get_appointment", appointment_id=theirs.id)

    assert (own.data["id"], own.data["doctor_name"], own.data["slot_start"]) == (mine.id, "Dr. Sara Khan", MON_9)
    assert other.code == "appointment_not_found"  # "not found", so it does not reveal that it exists
    assert by_staff.data["patient_name"] == "Ayesha Malik"


def test_list_doctors_gives_active_doctors_for_check_slots(app, db_session, people, clock):
    inactive = make_doctor(db_session, name="Dr. Omar Farooq", specialty="Paediatrics")
    inactive.active = False
    db_session.commit()

    for who in ("patient", "receptionist", "doctor"):
        result = call(app, people[who], "list_doctors")
        assert result.data == {
            "doctors": [{"id": people["doctor"].id, "name": "Dr. Sara Khan", "specialty": "General Physician"}]
        }


# --- Access table ------------------------------------------------------------


def test_patient_books_for_themselves(app, db_session, people, clock):
    result = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9)

    assert not result.error
    assert result.data["patient_id"] == people["patient"].id
    assert result.data["slot_start"] == MON_9 and result.data["slot_end"] == "2026-12-21T09:15"
    assert result.data["status"] == "Booked"
    assert "patient_phone" not in result.data
    [booked] = appointments(db_session)
    assert booked.id == result.data["id"]


def test_patient_reschedules_and_cancels_their_own(app, db_session, people, clock):
    booked = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9)
    appointment_id = booked.data["id"]

    moved = call(app, people["patient"], "reschedule_appointment", appointment_id=appointment_id, new_slot_start=MON_930)
    cancelled = call(app, people["patient"], "cancel_appointment", appointment_id=appointment_id)

    assert moved.data["slot_start"] == MON_930
    assert cancelled.data["status"] == "Cancelled" and cancelled.data["cancelled_by"] == "Patient"


def test_receptionist_books_for_any_patient_and_must_say_which(app, db_session, people, clock):
    missing = call(app, people["receptionist"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9)
    booked = call(
        app, people["receptionist"], "book_appointment",
        doctor_id=people["doctor"].id, slot_start=MON_9, patient_id=people["other_patient"].id,
    )
    cancelled = call(app, people["receptionist"], "cancel_appointment", appointment_id=booked.data["id"])

    assert missing.code == "patient_required"
    assert booked.data["patient_id"] == people["other_patient"].id
    assert cancelled.data["cancelled_by"] == "Clinic"


def test_doctor_reads_but_cannot_book(app, db_session, people, clock):
    make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    doctor = people["doctor"]

    listed = call(app, doctor, "list_appointments", doctor_id=doctor.id)
    slots = call(app, doctor, "check_slots", doctor_id=doctor.id)
    booked = call(
        app, doctor, "book_appointment", doctor_id=doctor.id, slot_start=MON_930, patient_id=people["patient"].id
    )

    assert len(listed.data["appointments"]) == 1
    assert not slots.error
    assert booked.code == "forbidden"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("list_doctors", {}),
        ("check_slots", {}),
        ("list_appointments", {}),
        ("get_appointment", {"appointment_id": 0}),
        ("book_appointment", {"slot_start": MON_9, "patient_id": 0}),
        ("reschedule_appointment", {"appointment_id": 0, "new_slot_start": MON_930}),
        ("cancel_appointment", {"appointment_id": 0}),
        ("mark_no_show", {"appointment_id": 0}),
    ],
)
def test_admin_is_refused_every_tool(app, db_session, people, clock, tool, arguments):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()
    filled = {
        key: (appointment.id if key == "appointment_id" else people["patient"].id if key == "patient_id" else value)
        for key, value in arguments.items()
    }
    if tool in ("check_slots", "book_appointment"):
        filled["doctor_id"] = people["doctor"].id

    result = call(app, people["admin"], tool, **filled)

    assert result.code == "forbidden"
    [entry] = entries(db_session)
    assert (entry.action, entry.role, entry.result) == (tool, Role.ADMIN, "refused: forbidden")


def test_no_show_only_by_receptionist_after_the_slot(app, db_session, people, clock):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    early = call(app, people["receptionist"], "mark_no_show", appointment_id=appointment.id)
    clock.set(datetime(2026, 12, 21, 5, 30, tzinfo=timezone.utc))  # Mon 10:30 Karachi
    by_patient = call(app, people["patient"], "mark_no_show", appointment_id=appointment.id)
    marked = call(app, people["receptionist"], "mark_no_show", appointment_id=appointment.id)

    assert early.code == "slot_not_passed"
    assert by_patient.code == "forbidden"
    assert marked.data["status"] == "No-show"


# --- Booking rules -------------------------------------------------------------


@pytest.mark.parametrize(
    ("slot_start", "code"),
    [
        ("2026-12-14T09:00", "slot_in_past"),
        ("2027-01-04T09:00", "slot_too_far_ahead"),
        ("2026-12-21T14:00", "outside_schedule"),
        ("2026-12-21T09:05", "outside_schedule"),
    ],
)
def test_booking_rules_are_enforced(app, db_session, people, clock, slot_start, code):
    result = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=slot_start)

    assert result.code == code
    assert result.data["message"]  # plain English for the model to pass on
    assert appointments(db_session) == []


def test_taken_slot_and_same_doctor_same_day(app, db_session, people, clock):
    make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    taken = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9)
    first = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_930)
    second = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start="2026-12-21T10:00")

    assert taken.code == "slot_taken"
    assert not first.error
    assert second.code == "same_doctor_same_day"


def test_slot_with_an_offset_is_read_as_clinic_time(app, db_session, people, clock):
    result = call(
        app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start="2026-12-21T04:00:00Z"
    )

    assert result.data["slot_start"] == MON_9  # 04:00 UTC is 09:00 in Karachi


def test_unknown_doctor_and_appointment(app, db_session, people, clock):
    assert call(app, people["patient"], "check_slots", doctor_id=999).code == "doctor_not_found"
    assert call(app, people["patient"], "book_appointment", doctor_id=999, slot_start=MON_9).code == "doctor_not_found"
    assert call(app, people["patient"], "cancel_appointment", appointment_id=999).code == "appointment_not_found"


# --- check_slots ---------------------------------------------------------------


def test_check_slots_matches_the_screens(app, client, db_session, people, clock, token_verifier):
    make_appointment(db_session, people["other_patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    result = call(app, people["patient"], "check_slots", doctor_id=people["doctor"].id, from_date="2026-12-21", to_date="2026-12-21")
    screen = client.get(
        "/slots",
        params={"doctor_id": people["doctor"].id, "from": "2026-12-21", "to": "2026-12-21"},
        headers=token_verifier.headers(people["patient"].user.firebase_uid),
    ).json()

    assert result.data["slots"][0] == "2026-12-21T09:15"
    assert "2026-12-21T09:00" not in result.data["slots"]
    assert result.data["slots"] == [s["start"][:16] for s in screen["slots"]]
    assert result.data["slot_minutes"] == 15


def test_check_slots_refuses_a_backwards_range(app, db_session, people, clock):
    result = call(
        app, people["patient"], "check_slots", doctor_id=people["doctor"].id, from_date="2026-12-22", to_date="2026-12-21"
    )

    assert result.code == "invalid_date_range"


# --- Activity Log ----------------------------------------------------------------


def test_each_tool_call_creates_exactly_one_entry(app, db_session, people, clock):
    patient, receptionist, doctor = people["patient"], people["receptionist"], people["doctor"]
    calls = [
        (patient, "check_slots", {"doctor_id": doctor.id}),
        (patient, "book_appointment", {"doctor_id": doctor.id, "slot_start": MON_9}),
        (patient, "book_appointment", {"doctor_id": doctor.id, "slot_start": MON_9}),  # refused: slot_taken
        (patient, "list_appointments", {}),
        (patient, "list_appointments", {"patient_id": people["other_patient"].id}),  # refused
        (receptionist, "reschedule_appointment", {"appointment_id": 1, "new_slot_start": MON_930}),
        (receptionist, "mark_no_show", {"appointment_id": 1}),  # refused: slot_not_passed
        (patient, "cancel_appointment", {"appointment_id": 1}),
        (patient, "cancel_appointment", {"appointment_id": "not a number"}),  # refused: invalid_arguments
        (patient, "delete_everything", {}),  # refused: unknown_tool
    ]

    for who, tool, arguments in calls:
        before = len(entries(db_session))
        call(app, who, tool, **arguments)
        assert len(entries(db_session)) == before + 1, tool

    log = entries(db_session)
    assert [(e.action, e.result) for e in log] == [
        ("check_slots", "success"),
        ("book_appointment", "success"),
        ("book_appointment", "refused: slot_taken"),
        ("list_appointments", "success"),
        ("list_appointments", "refused: forbidden"),
        ("reschedule_appointment", "success"),
        ("mark_no_show", "refused: slot_not_passed"),
        ("cancel_appointment", "success"),
        ("cancel_appointment", "refused: invalid_arguments"),
        ("delete_everything", "refused: unknown_tool"),
    ]


def test_entry_records_who_role_tool_arguments_and_time(app, db_session, people, clock):
    booked = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9)

    [entry] = entries(db_session)
    assert entry.user_id == people["patient"].user.id
    assert entry.role == Role.PATIENT
    assert entry.action == "book_appointment"
    assert entry.result == "success"
    assert f"doctor_id={people['doctor'].id}" in entry.args_summary
    assert "slot_start=2026-12-21T09:00:00" in entry.args_summary
    assert f"appointment_id={booked.data['id']}" in entry.args_summary
    assert entry.timestamp is not None


def test_refused_entry_records_the_ids_the_model_supplied(app, db_session, people, clock):
    call(
        app, people["patient"], "book_appointment",
        doctor_id=people["doctor"].id, slot_start=MON_9, patient_id=people["other_patient"].id,
    )

    [entry] = entries(db_session)
    assert entry.user_id == people["patient"].user.id  # the verified caller, not the id supplied
    assert entry.result == "refused: forbidden"
    assert f"patient_id={people['other_patient'].id}" in entry.args_summary


def test_invalid_arguments_come_back_readable(app, db_session, people, clock):
    result = call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start="next tuesday")

    assert result.code == "invalid_arguments"
    assert "slot_start" in result.data["message"]


def test_unexpected_failure_is_logged_and_hidden(app, db_session, people, clock, monkeypatch):
    def broken(self, *args, **kwargs):
        raise RuntimeError("database exploded")

    monkeypatch.setattr(AppointmentService, "cancel", broken)

    result = call(app, people["patient"], "cancel_appointment", appointment_id=1)

    assert result.code == "internal_error"
    assert "exploded" not in result.data["message"]
    [entry] = entries(db_session)
    assert entry.result == "error: internal_error"


def test_rest_changes_still_log_through_the_service(client, db_session, people, token_verifier, clock):
    # The tool server drops the Activity Log hook only for its own service.
    client.post(
        "/appointments",
        json={"doctor_id": people["doctor"].id, "slot_start": MON_9},
        headers=token_verifier.headers(people["patient"].user.firebase_uid),
    )

    assert [e.action for e in entries(db_session)] == ["book"]


# --- Hooks ------------------------------------------------------------------------


def test_booking_through_a_tool_queues_the_notification_email(app, db_session, people, clock):
    people["patient"].email = "ali@example.com"
    db_session.commit()

    call(app, people["patient"], "book_appointment", doctor_id=people["doctor"].id, slot_start=MON_9)

    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(EmailOutboxEntry)) == 1


def test_cancelled_by_is_set_from_the_verified_role(app, db_session, people, clock):
    appointment = make_appointment(db_session, people["patient"], people["doctor"], datetime(2026, 12, 21, 9, 0))
    db_session.commit()

    call(app, people["receptionist"], "cancel_appointment", appointment_id=appointment.id)

    [cancelled] = appointments(db_session)
    assert cancelled.cancelled_by == CancelledBy.CLINIC
