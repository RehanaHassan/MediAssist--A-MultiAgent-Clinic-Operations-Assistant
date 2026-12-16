"""Test fakes for the three external dependencies (spec § Testing Decisions).

FakeTokenVerifier implements mediassist.auth.TokenVerifier (MA-03). FixedClock is a
ClinicClock stopped at a chosen moment (MA-06). The others are
placeholders that the tickets adding the real interfaces fill in:
- ScriptedLLM        -> MA-15 (LLM factory)
- FakeMailer         -> MA-09 (Mailer)
"""

from tests.fakes.clock import FixedClock
from tests.fakes.llm import ScriptedLLM
from tests.fakes.mailer import FakeMailer
from tests.fakes.token_verifier import FakeTokenVerifier

__all__ = ["FakeMailer", "FixedClock", "FakeTokenVerifier", "ScriptedLLM"]
