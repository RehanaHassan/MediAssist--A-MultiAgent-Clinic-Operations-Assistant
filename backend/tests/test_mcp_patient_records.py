"""MA-17: the MCP Patient records server, called through an in-process MCP client with
injected identities: the access table per Role per tool, Doctor approval for
add_visit_note, and Activity Log entries without clinical text.

The clock is Thursday 17 Dec 2026, 08:00 in Karachi; past visits are on Mondays."""

import json
from datetime import datetime, timedelta, timezone

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select

from mediassist.appointments import Caller
from mediassist.mcp_servers import patient_records_server_for
from mediassist.models import ActivityLogEntry, Appointment, AppointmentStatus, Patient, Role, VisitNote
from mediassist.visit_notes import SoapText
from tests.factories import make_appointment, make_doctor, make_patient, make_user
from tests.fakes import FixedClock

NOW_UTC = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)
LAST_MON_9 = datetime(2026, 12, 14, 9, 0)
EARLIER_MON_9 = datetime(2026, 12, 7, 9, 0)
NOTE = {"subjective": "SECRET-S", "objective": "SECRET-O", "assessment": "SECRET-A", "plan": "SECRET-PLAN rest"}
APPROVED = SoapText("APPROVED-S", "APPROVED-O", "APPROVED-A", "APPROVED-PLAN fluids")
WALK_IN = {"name": "Zainab Qureshi", "phone": "+92 321 7654321", "age": 52, "gender": "Female"}

TOOLS = {"get_patient", "search_patients", "register_walk_in_patient", "get_visit_history", "add_visit_note"}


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
        "other_patient": make_patient(db_session, name="Ayesha Malik"),
        "receptionist": make_user(db_session, Role.RECEPTIONIST),
        "admin": make_user(db_session, Role.ADMIN),
    }
    db_session.commit()
    return p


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
    server = patient_records_server_for(app, caller_for(who))

    async def go():
        async with create_connected_server_and_client_session(server) as client:
            return await client.call_tool(tool, arguments)

    return Result(anyio.run(go))


def list_tools(app, who):
    server = patient_records_server_for(app, caller_for(who))

    async def go():
        async with create_connected_server_and_client_session(server) as client:
            return (await client.list_tools()).tools

    return anyio.run(go)


def entries(session) -> list[ActivityLogEntry]:
    session.expire_all()
    return list(session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)))


def booked(db_session, patient, doctor, slot_start=LAST_MON_9) -> Appointment:
    appointment = make_appointment(db_session, patient, doctor, slot_start)
    db_session.commit()
    return appointment


def completed(db_session, patient, doctor, slot_start=EARLIER_MON_9) -> Appointment:
    appointment = make_appointment(db_session, patient, doctor, slot_start)
    appointment.status = AppointmentStatus.COMPLETED
    db_session.add(VisitNote(appointment=appointment, approved_by=doctor, **NOTE))
    db_session.commit()
    return appointment


def approve(app, doctor, appointment_id, text=APPROVED) -> str:
    """What the backend does when the Doctor clicks Approve (MA-23)."""
    return app.state.visit_note_approvals.approve(
        caller_for(doctor), appointment_id, text, now=app.state.clock.utc_now()
    ).id


# --- Schema ------------------------------------------------------------------


def test_server_has_the_five_tools_and_no_identity_arguments(app, people):
    tools = list_tools(app, people["doctor"])

    assert {tool.name for tool in tools} == TOOLS
    for tool in tools:
        properties = set(tool.inputSchema.get("properties", {}))
        assert not properties & {"user_id", "role", "caller", "user", "identity", "doctor_id"}, tool.name
        assert tool.description


def test_add_visit_note_takes_no_note_text_from_the_model(app, people):
    [tool] = [t for t in list_tools(app, people["doctor"]) if t.name == "add_visit_note"]
    assert set(tool.inputSchema["properties"]) == {"appointment_id", "approval_id"}


# --- Access table: Patient records -------------------------------------------


def test_patient_reads_only_their_own_record(app, people):
    own = call(app, people["patient"], "get_patient")
    assert not own.error and own.data["id"] == people["patient"].id

    by_id = call(app, people["patient"], "get_patient", patient_id=people["patient"].id)
    assert by_id.data["name"] == "Ali Raza"

    other = call(app, people["patient"], "get_patient", patient_id=people["other_patient"].id)
    assert other.code == "patient_not_found"
    assert "Ayesha" not in json.dumps(other.data)


def test_patient_cannot_find_another_patient_by_name(app, people):
    result = call(app, people["patient"], "search_patients", query="Ayesha")
    assert result.code == "forbidden"
    assert "Ayesha" not in json.dumps(result.data)


@pytest.mark.parametrize("role", ["receptionist", "doctor"])
def test_staff_search_and_read_any_patient(app, people, role):
    found = call(app, people[role], "search_patients", query="ayesha")
    assert [p["id"] for p in found.data["patients"]] == [people["other_patient"].id]

    read = call(app, people[role], "get_patient", patient_id=people["other_patient"].id)
    assert read.data["phone"] == "03001234567"
    assert "visit_note" not in read.data and "plan" not in read.data


def test_staff_must_say_which_patient(app, people):
    assert call(app, people["receptionist"], "get_patient").code == "patient_required"
    assert call(app, people["receptionist"], "get_patient", patient_id=9999).code == "patient_not_found"


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("get_patient", {"patient_id": 1}),
        ("search_patients", {"query": "Ali"}),
        ("register_walk_in_patient", WALK_IN),
        ("get_visit_history", {"patient_id": 1}),
        ("add_visit_note", {"appointment_id": 1, "approval_id": "x"}),
    ],
)
def test_admin_is_refused_every_tool(app, db_session, people, tool, arguments):
    result = call(app, people["admin"], tool, **arguments)

    assert result.code == "forbidden"
    [entry] = entries(db_session)
    assert (entry.user_id, entry.role, entry.action) == (people["admin"].id, Role.ADMIN, tool)
    assert entry.result == "refused: forbidden"


# --- Walk-in Patients ---------------------------------------------------------


def test_receptionist_registers_a_walk_in_patient(app, db_session, people):
    result = call(app, people["receptionist"], "register_walk_in_patient", **WALK_IN, cnic="4210112345671")

    assert not result.error
    patient = db_session.get(Patient, result.data["id"])
    assert (patient.phone, patient.cnic, patient.email) == ("03217654321", "42101-1234567-1", None)
    assert patient.is_walk_in and patient.user_id is None

    again = call(app, people["receptionist"], "register_walk_in_patient", **WALK_IN)
    assert again.code == "patient_exists"


@pytest.mark.parametrize("role", ["patient", "doctor"])
def test_only_receptionists_register_walk_ins(app, db_session, people, role):
    assert call(app, people[role], "register_walk_in_patient", **WALK_IN).code == "forbidden"
    assert db_session.scalar(select(Patient).where(Patient.name == WALK_IN["name"])) is None


def test_invalid_contact_details_are_readable_and_not_logged(app, db_session, people):
    result = call(app, people["receptionist"], "register_walk_in_patient", **{**WALK_IN, "phone": "12345"})

    assert result.code == "invalid_arguments"
    assert "mobile number" in result.data["message"]
    bad_type = call(app, people["receptionist"], "register_walk_in_patient", **{**WALK_IN, "age": "old"})
    assert bad_type.code == "invalid_arguments"

    for entry in entries(db_session):
        assert entry.action == "register_walk_in_patient"
        assert "Zainab" not in entry.args_summary and "321" not in entry.args_summary


# --- Access table: Visit Notes ------------------------------------------------


def test_receptionist_is_refused_visit_history(app, db_session, people):
    completed(db_session, people["patient"], people["doctor"])

    for arguments in ({"patient_id": people["patient"].id}, {}):
        result = call(app, people["receptionist"], "get_visit_history", **arguments)
        assert result.code == "forbidden"
        assert "SECRET" not in json.dumps(result.data)


def test_doctor_reads_any_patients_full_history(app, db_session, people):
    earlier = completed(db_session, people["patient"], people["other_doctor"])
    recent = booked(db_session, people["patient"], people["doctor"])

    result = call(app, people["doctor"], "get_visit_history", patient_id=people["patient"].id)

    assert result.data["patient"]["id"] == people["patient"].id
    assert [v["id"] for v in result.data["visits"]] == [recent.id, earlier.id]  # newest first
    assert result.data["visits"][0]["visit_note"] is None
    note = result.data["visits"][1]["visit_note"]
    assert (note["subjective"], note["assessment"], note["approved_by"]) == ("SECRET-S", "SECRET-A", "Dr. Bilal Ahmed")
    assert call(app, people["doctor"], "get_visit_history").code == "patient_required"


def test_patient_gets_only_the_plans_of_their_own_visits(app, db_session, people):
    own = completed(db_session, people["patient"], people["doctor"])
    completed(db_session, people["other_patient"], people["doctor"], LAST_MON_9)

    result = call(app, people["patient"], "get_visit_history")

    [visit] = result.data["visits"]
    assert (visit["appointment_id"], visit["plan"], visit["doctor_name"]) == (own.id, "SECRET-PLAN rest", "Dr. Sara Khan")
    text = json.dumps(result.data)
    assert "SECRET-S" not in text and "SECRET-O" not in text and "SECRET-A" not in text

    other = call(app, people["patient"], "get_visit_history", patient_id=people["other_patient"].id)
    assert other.code == "patient_not_found"
    assert "SECRET" not in json.dumps(other.data)


# --- add_visit_note: only after Doctor approval -------------------------------


def test_add_visit_note_without_approval_is_refused(app, db_session, people):
    appointment = booked(db_session, people["patient"], people["doctor"])

    result = call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id="made-up")

    assert result.code == "approval_required"
    db_session.expire_all()
    assert appointment.status == AppointmentStatus.BOOKED
    assert db_session.scalar(select(VisitNote)) is None


def test_approved_note_is_saved_as_approved_and_completes_the_appointment(app, db_session, people):
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id)

    result = call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    assert not result.error and result.data["status"] == "Completed"
    db_session.expire_all()
    note = db_session.scalar(select(VisitNote))
    assert (note.subjective, note.objective, note.assessment, note.plan) == tuple(vars(APPROVED).values())
    assert note.approved_by_id == people["doctor"].id
    assert appointment.status == AppointmentStatus.COMPLETED
    assert result.data["visit_note_id"] == note.id
    assert "APPROVED" not in json.dumps(result.data)


def test_an_approval_saves_once(app, db_session, people):
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id)
    call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    again = call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    assert again.code == "approval_required"


def test_approval_is_bound_to_its_doctor_and_appointment(app, db_session, people):
    appointment = booked(db_session, people["patient"], people["doctor"])
    other = booked(db_session, people["other_patient"], people["doctor"], LAST_MON_9 + timedelta(minutes=15))
    approval_id = approve(app, people["doctor"], appointment.id)

    by_other_doctor = call(
        app, people["other_doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id
    )
    other_appointment = call(app, people["doctor"], "add_visit_note", appointment_id=other.id, approval_id=approval_id)

    assert by_other_doctor.code == other_appointment.code == "approval_required"
    db_session.expire_all()
    assert db_session.scalar(select(VisitNote)) is None
    # Neither wrong call used it up.
    ok = call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)
    assert not ok.error


def test_other_doctors_approval_of_my_appointment_is_refused_by_the_service(app, db_session, people):
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["other_doctor"], appointment.id)

    result = call(app, people["other_doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    assert result.code == "forbidden"
    db_session.expire_all()
    assert appointment.status == AppointmentStatus.BOOKED and db_session.scalar(select(VisitNote)) is None


def test_approval_expires(app, db_session, people, clock):
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id)
    app.state.clock = FixedClock("Asia/Karachi", NOW_UTC + timedelta(minutes=31))

    result = call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    assert result.code == "approval_required"


def test_only_doctors_approve(app, people):
    from mediassist.appointments import Forbidden

    with pytest.raises(Forbidden):
        approve(app, people["receptionist"], 1)


@pytest.mark.parametrize("role", ["patient", "receptionist"])
def test_add_visit_note_refused_for_other_roles(app, db_session, people, role):
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id)

    result = call(app, people[role], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    assert result.code == "forbidden"
    db_session.expire_all()
    assert db_session.scalar(select(VisitNote)) is None


def test_empty_approved_plan_is_refused(app, db_session, people):
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id, SoapText("s", "o", "a", "  "))

    result = call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    assert result.code == "empty_plan"
    db_session.expire_all()
    assert appointment.status == AppointmentStatus.BOOKED


# --- Activity Log -------------------------------------------------------------


def test_each_tool_call_creates_exactly_one_entry(app, db_session, people):
    completed(db_session, people["patient"], people["doctor"])
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id)
    calls = [
        (people["patient"], "get_patient", {}),
        (people["patient"], "get_patient", {"patient_id": people["other_patient"].id}),  # refused
        (people["doctor"], "search_patients", {"query": "Ali Raza"}),
        (people["receptionist"], "register_walk_in_patient", WALK_IN),
        (people["receptionist"], "get_visit_history", {"patient_id": people["patient"].id}),  # refused
        (people["patient"], "get_visit_history", {}),
        (people["doctor"], "get_visit_history", {"patient_id": people["patient"].id}),
        (people["doctor"], "add_visit_note", {"appointment_id": appointment.id, "approval_id": approval_id}),
        (people["doctor"], "add_visit_note", {"appointment_id": appointment.id, "approval_id": "nope"}),  # refused
        (people["doctor"], "no_such_tool", {}),  # unknown
    ]
    for who, tool, arguments in calls:
        before = len(entries(db_session))
        call(app, who, tool, **arguments)
        assert len(entries(db_session)) == before + 1, tool

    log = entries(db_session)
    assert [(e.action, e.result) for e in log] == [
        ("get_patient", "success"),
        ("get_patient", "refused: patient_not_found"),
        ("search_patients", "success"),
        ("register_walk_in_patient", "success"),
        ("get_visit_history", "refused: forbidden"),
        ("get_visit_history", "success"),
        ("get_visit_history", "success"),
        ("add_visit_note", "success"),
        ("add_visit_note", "refused: approval_required"),
        ("no_such_tool", "refused: unknown_tool"),
    ]


def test_entries_hold_ids_only_never_clinical_or_personal_text(app, db_session, people):
    completed(db_session, people["patient"], people["doctor"])
    appointment = booked(db_session, people["patient"], people["doctor"])
    approval_id = approve(app, people["doctor"], appointment.id)

    call(app, people["doctor"], "search_patients", query="Ali Raza")
    walk_in = call(app, people["receptionist"], "register_walk_in_patient", **WALK_IN)
    call(app, people["doctor"], "get_visit_history", patient_id=people["patient"].id)
    call(app, people["doctor"], "add_visit_note", appointment_id=appointment.id, approval_id=approval_id)

    search, register, history, note = entries(db_session)
    assert search.user_id == people["doctor"].user.id and search.role == Role.DOCTOR
    assert search.args_summary == ""
    assert register.args_summary == f"patient_id={walk_in.data['id']}"
    assert history.args_summary == f"patient_id={people['patient'].id}"
    assert note.args_summary == f"appointment_id={appointment.id}, patient_id={people['patient'].id}"
    assert all(e.timestamp is not None for e in (search, register, history, note))
    for entry in entries(db_session):
        for secret in ("SECRET", "APPROVED", "Ali", "Zainab", "0321", approval_id):
            assert secret not in entry.args_summary, (entry.action, secret)
