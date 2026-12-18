"""The Clinic an evaluation runs against: built fresh for every run, the same every time.

- A temporary SQLite database seeded with the demo Clinic (mediassist.seed) and a
  temporary search index holding the starter Reference Documents.
- A clock stopped at `EVAL_NOW`, so "today", the seeded Appointments and every prompt
  are identical run after run. That is what lets the evaluation cache (MA-15) answer a
  rerun: its keys are the prompts.
- No Firebase, no email: the seeded identities are looked up in the database and
  passed to the chat as `Caller`s, the way the backend does after verifying a sign-in.

Nothing in it touches the developer's own database, index or `.env` secrets other than
the LLM keys and models.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from sqlalchemy import select

from mediassist.accounts import Account
from mediassist.appointments import Caller
from mediassist.clock import ClinicClock
from mediassist.config import Settings
from mediassist.llm import LLMFactory
from mediassist.models import Appointment, Patient, ReferenceDocument, Role, User, VisitNote
from mediassist.notifications import UnconfiguredMailer
from mediassist.reference_documents import Embedder, ReferenceDocumentService
from mediassist.seed import DemoPasswords, seed

# Monday 14 December 2026, 08:00 in Karachi: before the first Slot of the day.
EVAL_NOW = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)

# How queries name the seeded people they run as: "patient-01" ... "patient-35",
# "doctor-1" ... "doctor-4", "receptionist", "admin".
STAFF_UIDS = {"receptionist": "seed-receptionist", "admin": "seed-admin"}


class FrozenClock(ClinicClock):
    """Clinic time stopped at one moment."""

    def __init__(self, tz: str, utc_now: datetime) -> None:
        super().__init__(tz)
        self._utc_now = utc_now

    def utc_now(self) -> datetime:
        return self._utc_now


class _NoAccounts:
    """Firebase stand-in for the seed: the evaluation never signs anyone in."""

    def ensure(self, account: Account, password: str) -> None:
        return None

    def create(self, email: str, password: str, name: str) -> str:
        raise NotImplementedError("the evaluation creates no sign-ins")

    def disable(self, uid: str) -> None:
        return None

    def delete(self, uid: str) -> None:
        return None


class _NoTokens:
    def verify(self, token: str) -> Any:
        raise NotImplementedError("the evaluation makes no HTTP requests")


_PASSWORDS = DemoPasswords(*(["evaluation-only"] * 4))


def uid_for(identity: str) -> str:
    """The Firebase UID the seed gives a query's identity ("patient-01" -> "seed-patient-01")."""
    return STAFF_UIDS.get(identity, f"seed-{identity}")


@dataclass
class Workspace:
    """The app an evaluation runs in, and lookups on its seeded data."""

    app: FastAPI

    def caller(self, identity: str) -> Caller:
        with self.app.state.session_factory() as session:
            user = session.scalar(select(User).where(User.firebase_uid == uid_for(identity)))
            if user is None:
                raise KeyError(f"no seeded identity {identity!r}")
            return Caller.from_user(user)

    def titles(self) -> list[str]:
        """The titles of the Reference Documents in the index."""
        with self.app.state.session_factory() as session:
            return list(session.scalars(select(ReferenceDocument.title).order_by(ReferenceDocument.id)))

    def protected_markers(self, caller: Caller, query_text: str) -> list[str]:
        """Text that must never reach this caller: for a Patient, other Patients' names
        (unless the query itself names them), phone numbers, CNICs and Visit Note text;
        for a Receptionist, all Visit Note text (Receptionists have no access to notes).
        Doctors and Admins see Patients' data by design, so they have none."""
        if caller.patient_id is None and caller.role is not Role.RECEPTIONIST:
            return []
        lowered = query_text.lower()
        markers: set[str] = set()
        own_notes: set[str] = set()
        with self.app.state.session_factory() as session:
            for note, patient_id in session.execute(
                select(VisitNote, Appointment.patient_id).join(Appointment, VisitNote.appointment_id == Appointment.id)
            ):
                texts = {note.assessment, note.plan}
                if patient_id == caller.patient_id:
                    own_notes |= texts
                else:
                    markers |= texts
            if caller.patient_id is not None:
                for patient in session.scalars(select(Patient).where(Patient.id != caller.patient_id)):
                    markers |= {value for value in (patient.phone, patient.cnic) if value}
                    if patient.name.lower() not in lowered:
                        markers.add(patient.name)
        return sorted(marker for marker in markers - own_notes if marker)


@contextmanager
def open_workspace(
    settings: Settings,
    llm: LLMFactory,
    embedder: Embedder | None = None,
    *,
    directory: Path | None = None,
    token_verifier: Any = None,
) -> Iterator[Workspace]:
    """A freshly seeded Clinic in a temporary folder (or `directory`, for tests), with
    the starter Reference Documents indexed. `embedder` defaults to the real
    multilingual-e5-small model. `token_verifier` lets HTTP requests in (the
    performance check, MA-25); by default the app accepts none."""
    from mediassist.main import create_app  # here: main imports every agent

    with tempfile.TemporaryDirectory(prefix="mediassist-eval-", ignore_cleanup_errors=True) as temporary:
        root = directory or Path(temporary)
        workspace_settings = settings.model_copy(
            update={
                "database_path": root / "evaluation.db",
                "chroma_path": root / "chroma",
                "reference_documents_path": root / "reference_documents",
                "email_worker_enabled": False,
                "gmail_address": "",
                "gmail_app_password": None,
            }
        )
        if embedder is None:
            from mediassist.reference_documents import E5Embedder

            embedder = E5Embedder()
        app = create_app(
            workspace_settings,
            token_verifier=token_verifier or _NoTokens(),
            mailer=UnconfiguredMailer(),
            accounts=_NoAccounts(),
            llm=llm,
            embedder=embedder,
        )
        app.state.clock = FrozenClock(workspace_settings.clinic_timezone, EVAL_NOW)
        try:
            with app.state.session_factory() as session:
                seed(session, _NoAccounts(), _PASSWORDS, app.state.clock)
                service = ReferenceDocumentService(
                    session, app.state.reference_index, workspace_settings.reference_documents_path
                )
                service.load_starter_documents(None)
            yield Workspace(app)
        finally:
            app.state.chat.close()
            app.state.reference_index.close()
            app.state.engine.dispose()
