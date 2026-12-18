"""The performance check (MA-25): `python -m mediassist.performance`.

Measures, against a freshly seeded demo Clinic (the evaluation workspace, MA-24), the
two targets that need no LLM:

- **Emergency Reply within 3 s**: a Red Flag message sent through the chat API
  (POST /conversations, then POST /chat/{id}) until the last SSE frame has arrived.
  Red Flag keywords are answered with no LLM call, so this is the real path.
- **Screens load within 2 s**: for each Role's screens, the API requests the screen
  makes when it opens (see `SCREENS`, which mirrors the `api.get` calls in
  `frontend/src/pages`), timed one after another. The browser sends most of them in
  parallel, so this is an upper bound on the backend's share of a screen load; the
  browser's own share (download, parse, render) is measured with the browser's
  Navigation Timing in the manual check (README).

The third target, **90% of chat replies within 10 s**, depends on Groq and Gemini, so
it is measured by the evaluation harness (`python -m mediassist.evaluation`, needs the
free API keys): its report has "Replies within 10 s" next to p50 and p90.

Every request goes through the real FastAPI app in-process (no network hop), signed in
as a seeded identity with a stand-in token verifier: no Firebase, no LLM, no email.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient

from mediassist.auth import InvalidTokenError, VerifiedToken
from mediassist.config import Settings, get_settings
from mediassist.evaluation.metrics import percentile
from mediassist.evaluation.workspace import open_workspace, uid_for
from mediassist.llm import LLMFactory
from mediassist.reference_documents import Embedder

EMERGENCY_TARGET_SECONDS = 3.0
SCREEN_TARGET_SECONDS = 2.0

EMERGENCY_MESSAGE = "My father has chest pain and is sweating"


class SeededTokens:
    """Token verifier for the performance check: the token is the seeded Firebase UID."""

    def verify(self, token: str) -> VerifiedToken:
        if not token.startswith("seed-"):
            raise InvalidTokenError("not a seeded identity")
        return VerifiedToken(firebase_uid=token)


@dataclass(frozen=True)
class Context:
    """What a screen's requests need to know, read once per identity."""

    today: date
    doctor_ids: list[int]
    me: dict[str, Any]
    first_appointment_id: int | None
    first_patient_id: int | None


Paths = Callable[[Context], list[str]]


def _week(ctx: Context) -> tuple[str, str]:
    return ctx.today.isoformat(), (ctx.today + timedelta(days=6)).isoformat()


# (identity, screen, the GET requests the screen makes when it opens)
SCREENS: list[tuple[str, str, Paths]] = [
    ("patient-01", "Patient - My appointments", lambda c: ["/me", "/clinic", "/appointments"]),
    ("patient-01", "Patient - Book", lambda c: ["/clinic", "/doctors", f"/slots?doctor_id={c.doctor_ids[0]}"]),
    ("patient-01", "Patient - My visit plans", lambda c: ["/visit-notes/plans"]),
    ("patient-01", "Patient - Profile", lambda c: ["/profile"]),
    ("patient-01", "Patient - Assistant", lambda c: ["/conversations"]),
    ("receptionist", "Receptionist - Today", lambda c: [
        "/me", "/clinic", "/doctors", f"/appointments?date_from={c.today}&date_to={c.today}",
    ]),
    ("receptionist", "Receptionist - Calendar", lambda c: [
        "/clinic", "/doctors", "/appointments?date_from={}&date_to={}".format(*_week(c)),
        *["/slots?doctor_id={}&from={}&to={}".format(d, *_week(c)) for d in c.doctor_ids],
    ]),
    ("receptionist", "Receptionist - Patients", lambda c: ["/patients?search=ah"]),
    ("receptionist", "Receptionist - Cancelled by Clinic", lambda c: [
        "/clinic", "/appointments?cancelled_by=Clinic", f"/appointments?status=Booked&date_from={c.today}",
    ]),
    ("doctor-1", "Doctor - My day", lambda c: [
        "/me", "/clinic", f"/appointments?doctor_id={c.me['doctor_id']}&date_from={c.today}&date_to={c.today}",
    ]),
    ("doctor-1", "Doctor - Visit Note", lambda c: [f"/appointments/{c.first_appointment_id}"]),
    ("doctor-1", "Doctor - Patient history", lambda c: [f"/patients/{c.first_patient_id}/history"]),
    ("admin", "Admin - Doctors", lambda c: ["/me", "/doctors"]),
    ("admin", "Admin - Doctor schedule", lambda c: ["/doctors", f"/doctors/{c.doctor_ids[0]}/schedule"]),
    ("admin", "Admin - Leave", lambda c: ["/doctors", "/clinic", "/leave"]),
    ("admin", "Admin - Staff", lambda c: ["/staff"]),
    ("admin", "Admin - Reference documents", lambda c: ["/reference-documents"]),
    ("admin", "Admin - Activity log", lambda c: ["/activity-log/actions", "/activity-log?page=1"]),
]


@dataclass(frozen=True)
class Timing:
    name: str
    seconds: list[float]
    target: float

    @property
    def p90(self) -> float:
        return percentile(self.seconds, 0.9) or 0.0

    @property
    def worst(self) -> float:
        return max(self.seconds, default=0.0)

    @property
    def met(self) -> bool:
        return self.worst <= self.target


class _Session:
    """HTTP requests as one seeded identity."""

    def __init__(self, client: TestClient, identity: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {uid_for(identity)}"}

    def get(self, path: str) -> Any:
        response = self.client.get(path, headers=self.headers)
        if response.status_code != 200:
            raise RuntimeError(f"GET {path} answered {response.status_code}: {response.text[:200]}")
        return response.json()

    def post(self, path: str, body: Any = None) -> Any:
        response = self.client.post(path, json=body, headers=self.headers)
        if response.status_code >= 300:
            raise RuntimeError(f"POST {path} answered {response.status_code}: {response.text[:200]}")
        return response


def _context(session: _Session) -> Context:
    me = session.get("/me")
    today = date.fromisoformat(session.get("/clinic")["today"])
    doctors = [d["id"] for d in session.get("/doctors")]
    appointment_id = patient_id = None
    if me.get("doctor_id") is not None:
        mine = session.get(f"/appointments?doctor_id={me['doctor_id']}")
        if mine:
            appointment_id, patient_id = mine[0]["id"], mine[0]["patient_id"]
    return Context(today, doctors, me, appointment_id, patient_id)


def measure_screens(client: TestClient, runs: int) -> list[Timing]:
    contexts: dict[str, Context] = {}
    timings = []
    for identity, name, paths in SCREENS:
        session = _Session(client, identity)
        ctx = contexts.setdefault(identity, _context(session))
        requests = paths(ctx)
        for path in requests:  # warm-up, not counted: the first request of a kind
            session.get(path)
        seconds = []
        for _ in range(runs):
            started = time.perf_counter()
            for path in requests:
                session.get(path)
            seconds.append(time.perf_counter() - started)
        count = f"{len(requests)} request" + ("" if len(requests) == 1 else "s")
        timings.append(Timing(f"{name} ({count})", seconds, SCREEN_TARGET_SECONDS))
    return timings


def measure_emergency(client: TestClient, runs: int, identity: str = "patient-01") -> Timing:
    session = _Session(client, identity)
    seconds = []
    for _ in range(runs):
        started = time.perf_counter()
        conversation = session.post("/conversations").json()
        stream = session.post(f"/chat/{conversation['id']}", {"message": EMERGENCY_MESSAGE}).text
        seconds.append(time.perf_counter() - started)
        if "1122" not in stream:
            raise RuntimeError(f"expected the Emergency Reply, got: {stream[:300]}")
    return Timing("Emergency Reply (Red Flag keywords, new Conversation + message)", seconds, EMERGENCY_TARGET_SECONDS)


def run_check(settings: Settings, runs: int, embedder: Embedder | None = None) -> list[Timing]:
    """Seed a Clinic, then time the Emergency Reply and every screen's requests."""
    llm = LLMFactory.from_models()  # no model: nothing measured here may call an LLM
    with open_workspace(settings, llm, embedder, token_verifier=SeededTokens()) as workspace:
        with TestClient(workspace.app) as client:
            return [measure_emergency(client, runs), *measure_screens(client, runs)]


def report(timings: Sequence[Timing], runs: int) -> str:
    lines = [
        f"Runs per row: {runs} (after one warm-up). Times in seconds, in-process, seeded demo Clinic.",
        "",
        "| What | Target | p90 | Worst | Met |",
        "|---|---|---|---|---|",
    ]
    for timing in timings:
        met = "yes" if timing.met else "**no**"
        lines.append(f"| {timing.name} | {timing.target:g} | {timing.p90:.3f} | {timing.worst:.3f} | {met} |")
    lines += [
        "",
        "Chat replies (90% within 10 s) need the LLM keys: run `python -m mediassist.evaluation` "
        "and read 'Replies within 10 s' in docs/evaluation/report.md.",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mediassist.performance",
        description="Time the Emergency Reply and every screen's API requests against a seeded demo Clinic.",
    )
    parser.add_argument("--runs", type=int, default=20, help="timed runs per row (default 20)")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    settings = get_settings().model_copy(update={"log_level": "ERROR", "eval_cache": False})
    timings = run_check(settings, args.runs)
    print(report(timings, args.runs))
    return 0 if all(timing.met for timing in timings) else 1


if __name__ == "__main__":
    sys.exit(main())
