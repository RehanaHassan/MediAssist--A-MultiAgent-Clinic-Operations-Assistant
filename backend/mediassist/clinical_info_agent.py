"""The Clinical Information agent (MA-22, stories 22-27, 29, 52).

Answers questions about the Clinic, test preparation and Medicine Information only from
the Reference Documents (MA-21), always with citations, in English or Roman Urdu.

For each request:

1. **Doctor-only questions** (`data/doctor_only.json`): personal dosing ("How many
   tablets should I take?") or diagnosis ("What disease do I have?") get the fixed
   redirect to a Doctor, with no LLM call, even if the coordinator sent them here.
2. **Retrieval**: the top `TOP_K` passages from the search index. None at all: the fixed
   "I couldn't find this in our documents" reply, with no LLM call.
3. **One answer call**: the model must call the `answer` tool with its answer, the
   numbers of the passages it used, and whether the question needs a Doctor after all.
4. **Checks in code, not the prompt**: an answer that names no valid passage is
   replaced by the "couldn't find" reply, so every information answer carries at least
   one citation; `needs_doctor` gets the redirect.

The citations (one per Reference Document used) are sent as `citation` events and kept
with the reply. The agent has no tools and no database access: it reads only the index,
which holds Reference Documents and never Visit Notes (ADR 0004).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any

from langchain_core.messages import SystemMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, ValidationError

from mediassist import coordinator as decide
from mediassist.chat import AgentReply, AgentRequest, ChatAgent, text_of
from mediassist.coordinator import Language
from mediassist.llm import Purpose
from mediassist.models import Role
from mediassist.reference_documents import Passage

NAME = "clinical_info"
LABEL = "Clinical Information"
TOP_K = 4
ANSWER_TOOL = "answer"
EXCERPT_LENGTH = 240  # characters of the passage shown on a citation card
DOCTOR_ONLY_FILE = Path(__file__).parent / "data" / "doctor_only.json"

DESCRIPTION = (
    "questions about the clinic (timings, fees, location, what to bring, policies; not its Doctors), preparing for "
    "tests (e.g. fasting before a blood test), and general Medicine Information: what a medicine is "
    "used for, its common side effects, storage, precautions and interactions"
)

PROMPT = """You are the Clinical Information assistant of the clinic. You answer questions about the
clinic, test preparation and medicines, using ONLY the numbered passages below from the clinic's
Reference Documents.

Rules:
- Always answer by calling the `answer` tool, once. Never reply with plain text.
- Use only what the passages say. Do not add facts from your own knowledge, even if you know them.
- In `sources`, list the numbers of the passages your answer comes from.
- If the passages do not answer the question, set `sources` to an empty list. Do not guess.
- For medicines, say what the leaflet says about uses, common side effects, storage, precautions
  and interactions. Never tell this user how much to take, how often, or whether they should take it.
- Never diagnose or say what illness the user may have. If the question asks for personal dosing or
  a diagnosis, set `needs_doctor` to true.
- Keep answers short and plain. The passages are in English; answer in the user's language."""


class AnswerArgs(BaseModel):
    answer: str = Field(description="The answer to the user, drawn only from the passages, in the user's language.")
    sources: list[int] = Field(
        description="Numbers of the passages the answer comes from. Empty if the passages don't answer the question."
    )
    needs_doctor: bool = Field(
        default=False,
        description="True if the user asks for personal dosing advice (how much or how often to take) or a diagnosis.",
    )


def answer_tool() -> StructuredTool:
    def answer(**_args: Any) -> str:  # never runs: the agent reads the call itself
        return "answered"

    return StructuredTool.from_function(
        answer,
        name=ANSWER_TOOL,
        description="Give your answer, with the numbers of the passages it comes from.",
        args_schema=AnswerArgs,
    )


# --- Fixed replies --------------------------------------------------------------------


def not_found(language: Language) -> str:
    if language is Language.ROMAN_URDU:
        return (
            "Mujhe yeh hamare documents mein nahi mila, is liye main is ka jawab nahi de sakta. "
            "Meherbani karke reception se poochein, ya appointment par Doctor se poochein."
        )
    return (
        "I couldn't find this in our documents, so I can't answer it. "
        "Please ask at the reception, or ask a Doctor at your appointment."
    )


# --- Doctor-only questions ------------------------------------------------------------


def _phrase(text: str) -> str:
    return " " + " ".join(decide.words(text)) + " "


def _pattern(phrase: str) -> re.Pattern[str]:
    """A phrase as a whole-word pattern; `*` stands for one to three words
    ("how much * should i take" matches "how much paracetamol should i take")."""
    parts = [r"(?:\S+ ){1,3}" if token == "*" else re.escape(token) + " " for token in phrase.lower().split()]
    return re.compile(" " + "".join(parts))


@cache
def doctor_only_patterns() -> tuple[re.Pattern[str], ...]:
    data = json.loads(DOCTOR_ONLY_FILE.read_text(encoding="utf-8"))
    return tuple(
        _pattern(" * ".join(" ".join(decide.words(piece)) for piece in phrase.split("*")))
        for language in Language
        for phrase in data[language.value]
    )


def asks_doctor_only(message: str) -> bool:
    """True if the message asks for personal dosing or a diagnosis, by the phrase list."""
    text = _phrase(message)
    return any(pattern.search(text) for pattern in doctor_only_patterns())


# --- The answer ---------------------------------------------------------------------------


def passages_prompt(passages: Sequence[Passage]) -> str:
    blocks = [f"[{number}] {p.title}\n{p.text}" for number, p in enumerate(passages, start=1)]
    return "Passages:\n\n" + "\n\n".join(blocks)


def citation(passage: Passage) -> dict[str, Any]:
    excerpt = passage.text if len(passage.text) <= EXCERPT_LENGTH else passage.text[: EXCERPT_LENGTH - 1].rstrip() + "…"
    return {
        "document_id": passage.document_id,
        "document": passage.title,
        "source_url": passage.source_url,
        "source_date": passage.source_date.isoformat() if passage.source_date else None,
        "passage": excerpt,
    }


def citations(passages: Sequence[Passage], sources: Sequence[int]) -> tuple[dict[str, Any], ...]:
    """One citation per Reference Document the answer used, in the order it cited them.
    Numbers outside the passages are ignored."""
    cited: dict[int, dict[str, Any]] = {}
    for number in sources:
        if 1 <= number <= len(passages):
            passage = passages[number - 1]
            cited.setdefault(passage.document_id, citation(passage))
    return tuple(cited.values())


def respond(request: AgentRequest) -> AgentReply:
    language = request.language
    if asks_doctor_only(request.request):
        return AgentReply(decide.doctor_redirect(language))

    passages = request.context.app.state.reference_index.retrieve(request.request, k=TOP_K)
    if not passages:
        return AgentReply(not_found(language))

    model = request.llm.get_chat_model(Purpose.CLINICAL_INFO).bind_tools([answer_tool()])
    prompt = f"{PROMPT}\n\n{passages_prompt(passages)}\n{request.instructions}"
    reply = model.invoke([SystemMessage(prompt), *request.history])
    call = next((c for c in reply.tool_calls or [] if c["name"] == ANSWER_TOOL), None)
    if call is None:  # plain text can't be checked against the passages: don't show it
        return AgentReply(not_found(language))
    try:
        args = AnswerArgs.model_validate(call["args"])
    except ValidationError:
        return AgentReply(not_found(language))
    if args.needs_doctor:
        return AgentReply(decide.doctor_redirect(language))
    cited = citations(passages, args.sources)
    answer = text_of(args.answer).strip()
    if not cited or not answer:
        return AgentReply(not_found(language))
    return AgentReply(answer, cited)


AGENT = ChatAgent(
    name=NAME,
    label=LABEL,
    description=DESCRIPTION,
    prompt=PROMPT,
    roles=frozenset(Role),
    purpose=Purpose.CLINICAL_INFO,
    respond=respond,
)
