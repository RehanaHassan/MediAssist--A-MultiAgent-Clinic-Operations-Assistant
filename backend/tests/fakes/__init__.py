"""Test fakes for the three external dependencies (spec § Testing Decisions).

They are placeholders in MA-01; the tickets that add the real interfaces fill them in:
- FakeTokenVerifier  -> MA-03 (Firebase TokenVerifier)
- ScriptedLLM        -> MA-15 (LLM factory)
- FakeMailer         -> MA-09 (Mailer)
"""

from tests.fakes.llm import ScriptedLLM
from tests.fakes.mailer import FakeMailer
from tests.fakes.token_verifier import FakeTokenVerifier

__all__ = ["FakeMailer", "FakeTokenVerifier", "ScriptedLLM"]
