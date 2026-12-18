"""The coordinator's decisions (MA-19, stories 27-30): Red Flags, language and routing.

Every chat message goes through these steps, in order:

1. **Red Flag keywords** (`red_flag_language`): a phrase list in English and Roman Urdu,
   kept in `data/red_flags.json`. A match gets the fixed Emergency Reply at once, with no
   LLM call.
2. **The route call**: the coordinator model calls the `route` tool once. It says
   whether the message is a Red Flag after all (the LLM's own classification), which
   language it is in, and which parts the message has, each with the agent that should
   handle it.
3. **Routing**: a Red Flag gets the Emergency Reply; more than `MAX_PARTS` parts are
   declined; each other part goes to its agent ("doctor" parts get the fixed redirect to
   a Doctor). The answers are merged into one reply.

The graph that runs this lives in `mediassist.chat`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, ValidationError

RED_FLAGS_FILE = Path(__file__).parent / "data" / "red_flags.json"
MAX_PARTS = 2
ROUTE_TOOL = "route"

# Pseudo-agents the route call may name besides the registered specialists.
GENERAL = "coordinator"  # the coordinator answers this part itself
DOCTOR = "doctor"  # diagnosis or "should I take this?": the fixed redirect to a Doctor


class Language(StrEnum):
    ENGLISH = "english"
    ROMAN_URDU = "roman_urdu"


LANGUAGE_NAMES = {Language.ENGLISH: "English", Language.ROMAN_URDU: "Roman Urdu (Urdu written in English letters)"}


# --- Text matching ----------------------------------------------------------------------


def words(text: str) -> list[str]:
    """Lower-case words; apostrophes are kept inside words ("can't"), other punctuation goes."""
    text = text.lower().replace("’", "'")
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text)


def _phrase(text: str) -> str:
    return " " + " ".join(words(text)) + " "


@cache
def red_flag_phrases() -> dict[Language, tuple[str, ...]]:
    data = json.loads(RED_FLAGS_FILE.read_text(encoding="utf-8"))
    return {language: tuple(_phrase(p) for p in data[language.value]) for language in Language}


def red_flag_language(message: str) -> Language | None:
    """The language of the first Red Flag phrase found in the message, or None.

    Roman Urdu phrases are checked first, so a mixed message gets the Roman Urdu reply."""
    text = _phrase(message)
    for language in (Language.ROMAN_URDU, Language.ENGLISH):
        if any(phrase in text for phrase in red_flag_phrases()[language]):
            return language
    return None


# Common Roman Urdu words that are not English words.
ROMAN_URDU_WORDS = frozenset(
    """
    aap ap aapka aapki apna apni apne aaj kal parson abhi
    hai hain hay ho hon hoga hogi hota hoti tha thi raha rahi rahe
    mein mai mujhe mujh mera meri mere hum hamara hamari humein
    tum tumhara kya kyun kyon kab kahan kaise kaun kitna kitni kitne
    nahi nahin haan han jee ji theek thik acha accha shukriya
    se ka ki ke ko ne bhi aur ya lekin magar agar toh
    chahiye chahte chahti karna karni karein karen kar karo kiya kijiye
    dena dein lena lein milna milega milegi batayein bataen bataye batao
    dard bukhar dawai dawa khoon saans bohat bahut bohot thora thoda
    waqt wala wali wale sakta sakti sakte gaya gayi
    """.split()
)


def detect_language(message: str) -> Language:
    """English or Roman Urdu, by how many common Roman Urdu words the message has."""
    found = words(message)
    if not found:
        return Language.ENGLISH
    urdu = sum(word in ROMAN_URDU_WORDS for word in found)
    if urdu >= 2 and urdu / len(found) >= 0.25 or urdu >= 1 and len(found) <= 2:
        return Language.ROMAN_URDU
    return Language.ENGLISH


def clear_language(message: str) -> Language | None:
    """The message's language when the words leave no doubt: English with no Roman Urdu
    word in three or more words, or plainly Roman Urdu. None when it is mixed or short."""
    found = words(message)
    urdu = sum(word in ROMAN_URDU_WORDS for word in found)
    if urdu == 0 and len(found) >= 3:
        return Language.ENGLISH
    if urdu >= 2 and urdu / len(found) >= 0.25:
        return Language.ROMAN_URDU
    return None


# --- Fixed replies ------------------------------------------------------------------------


def emergency_reply(language: Language, clinic_name: str, clinic_phone: str) -> str:
    if language is Language.ROMAN_URDU:
        clinic = f" Aap {clinic_name} ko {clinic_phone} par bhi call kar sakte hain." if clinic_phone else ""
        return (
            "Yeh emergency ho sakti hai. Foran qareebi hospital ki emergency mein jayein ya 1122 par call karein."
            f"{clinic} Chat mein is ka ilaaj nahi ho sakta."
        )
    clinic = f" You can also call {clinic_name} on {clinic_phone}." if clinic_phone else ""
    return (
        "This could be an emergency. Please go to the nearest emergency department now or call 1122."
        f"{clinic} This can't be handled in chat."
    )


def doctor_redirect(language: Language) -> str:
    if language is Language.ROMAN_URDU:
        return (
            "Main tashkhees nahi kar sakta, aur na yeh bata sakta hoon ke aap ko koi dawai leni chahiye ya nahi. "
            "Yeh sirf Doctor bata sakte hain: meherbani karke kisi Doctor se appointment lein."
        )
    return (
        "I can't diagnose, or tell you whether you should take a medicine: only a Doctor can. "
        "Please book an appointment with one of our Doctors."
    )


def nothing_changed(language: Language) -> str:
    """The reply when the user clicks Cancel on a Confirmation card (MA-20)."""
    if language is Language.ROMAN_URDU:
        return "Theek hai, maine kuch change nahi kiya. Aap ki Appointments pehle jaisi hain."
    return "OK, I haven't changed anything. Your Appointments are as they were."


def too_many_parts(language: Language, count: int) -> str:
    if language is Language.ROMAN_URDU:
        return (
            f"Aap ke message mein {count} alag kaam hain, aur main ek message mein zyada se zyada {MAX_PARTS} kar sakta hoon. "
            "Meherbani karke inhein alag alag messages mein bhejein."
        )
    return (
        f"Your message has {count} separate requests, and I can handle at most {MAX_PARTS} in one message. "
        "Please send them as separate messages."
    )


def merge(answers: Sequence[str]) -> str:
    """The answers to a message's parts as one reply."""
    return "\n\n".join(answer.strip() for answer in answers if answer.strip())


# --- The route call -------------------------------------------------------------------------


class RoutePart(BaseModel):
    agent: str = Field(description="Who handles this part: one of the agent names listed in the instructions.")
    request: str = Field(description="This part of the user's message, in the user's own words.")


class RouteArgs(BaseModel):
    red_flag: bool = Field(
        description="True if the message describes a possible medical emergency (e.g. chest pain, heavy bleeding, "
        "trouble breathing, fainting, stroke signs, thoughts of suicide)."
    )
    language: Language = Field(description="The language the user writes in: english or roman_urdu.")
    parts: list[RoutePart] = Field(
        description="Each separate request in the message, in order. Never merge or drop requests."
    )


@dataclass(frozen=True)
class Route:
    """The coordinator's decision for one message."""

    red_flag: bool
    language: Language
    parts: tuple[tuple[str, str], ...]  # (agent, request)


def route_tool(agents: Iterable[tuple[str, str]]) -> StructuredTool:
    """The tool the coordinator calls to route a message; `agents` are (name, description)."""
    names = "; ".join(f"{name}: {description}" for name, description in agents)

    def route(**_args: Any) -> str:  # never runs: the coordinator reads the call itself
        return "routed"

    return StructuredTool.from_function(
        route,
        name=ROUTE_TOOL,
        description=f"Route the user's message. Agents: {names}",
        args_schema=RouteArgs,
    )


def route_instructions(agents: Iterable[tuple[str, str]]) -> str:
    listed = "\n".join(f"- {name}: {description}" for name, description in agents)
    return (
        f"Always call the `{ROUTE_TOOL}` tool first, once, to route the user's latest message:\n"
        "- red_flag: true if it describes a possible medical emergency.\n"
        "- language: english or roman_urdu, the language of the latest message itself, even when "
        "earlier messages used the other one.\n"
        "- parts: every separate request in it, each with the agent that handles it. List all of them, "
        f"even if there are more than {MAX_PARTS}.\n"
        f"The agents:\n{listed}"
    )


def parse_route(args: Any, message: str, known: Iterable[str]) -> Route:
    """The route call's arguments, made safe: unknown agents become the coordinator, and a
    call with bad or missing arguments routes the whole message to the coordinator."""
    names = set(known) | {GENERAL, DOCTOR}
    try:
        parsed = RouteArgs.model_validate(args)
    except ValidationError:
        return Route(False, detect_language(message), ((GENERAL, message),))
    parts = tuple(
        (part.agent if part.agent in names else GENERAL, part.request.strip() or message) for part in parsed.parts
    )
    # A model shown a Roman Urdu conversation tends to call an English message Roman Urdu
    # too: when the words are clear, they decide.
    language = clear_language(message) or parsed.language
    return Route(parsed.red_flag, language, parts or ((GENERAL, message),))
