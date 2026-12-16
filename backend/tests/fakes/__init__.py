"""Test fakes for the three external dependencies (spec § Testing Decisions).

FakeTokenVerifier implements mediassist.auth.TokenVerifier (MA-03). The others are
placeholders that the tickets adding the real interfaces fill in:
- ScriptedLLM        -> MA-15 (LLM factory)
- FakeMailer         -> MA-09 (Mailer)
"""

from tests.fakes.llm import ScriptedLLM
from tests.fakes.mailer import FakeMailer
from tests.fakes.token_verifier import FakeTokenVerifier

__all__ = ["FakeMailer", "FakeTokenVerifier", "ScriptedLLM"]
