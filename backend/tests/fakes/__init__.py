"""Test fakes for the three external dependencies (spec § Testing Decisions).

FakeTokenVerifier implements mediassist.auth.TokenVerifier (MA-03). FixedClock is a
ClinicClock stopped at a chosen moment (MA-06). ScriptedLLM is a LangChain chat model
with scripted replies, and the `app` fixture makes it the whole LLM chain (MA-15);
Unavailable fakes a provider's rate-limit or server error. FakeMailer captures emails (MA-09).
FakeAccounts stands in for Firebase account creation in the seed script (MA-04).
FakeEmbedder stands in for the local embedding model of the Reference Document index (MA-21).
"""

from tests.fakes.accounts import FakeAccounts
from tests.fakes.clock import FixedClock
from tests.fakes.embedder import FakeEmbedder
from tests.fakes.llm import ScriptedLLM, Unavailable
from tests.fakes.mailer import FakeMailer
from tests.fakes.token_verifier import FakeTokenVerifier

__all__ = ["FakeAccounts", "FakeEmbedder", "FakeMailer", "FixedClock", "FakeTokenVerifier", "ScriptedLLM", "Unavailable"]
