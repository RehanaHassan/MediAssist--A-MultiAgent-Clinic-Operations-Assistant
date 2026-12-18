"""The performance check (MA-25): Emergency Reply within 3 s and every screen's requests
within 2 s, against the seeded demo Clinic, with no LLM, no Firebase and no email."""

import pytest

from mediassist.auth import InvalidTokenError
from mediassist.config import Settings
from mediassist.performance import (
    EMERGENCY_TARGET_SECONDS,
    SCREEN_TARGET_SECONDS,
    SCREENS,
    SeededTokens,
    Timing,
    report,
    run_check,
)
from tests.fakes import FakeEmbedder


def test_the_emergency_reply_and_every_screen_meet_their_targets(settings: Settings):
    timings = run_check(settings, runs=3, embedder=FakeEmbedder())

    emergency, *screens = timings
    assert emergency.target == EMERGENCY_TARGET_SECONDS and len(emergency.seconds) == 3
    assert len(screens) == len(SCREENS)
    assert {t.target for t in screens} == {SCREEN_TARGET_SECONDS}
    missed = [f"{t.name}: {t.worst:.2f}s" for t in timings if not t.met]
    assert not missed, missed


def test_every_role_has_its_screens_checked():
    prefixes = {name.split(" - ")[0] for _identity, name, _paths in SCREENS}
    assert prefixes == {"Patient", "Receptionist", "Doctor", "Admin"}


def test_the_report_marks_a_missed_target():
    text = report([Timing("Fast", [0.1, 0.2], 2.0), Timing("Slow", [2.5], 2.0)], runs=2)

    assert "| Fast | 2 | 0.190 | 0.200 | yes |" in text
    assert "| Slow | 2 | 2.500 | 2.500 | **no** |" in text
    assert "python -m mediassist.evaluation" in text


def test_only_seeded_identities_sign_in():
    assert SeededTokens().verify("seed-admin").firebase_uid == "seed-admin"
    with pytest.raises(InvalidTokenError):
        SeededTokens().verify("someone-else")
