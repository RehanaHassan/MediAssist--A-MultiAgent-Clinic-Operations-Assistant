"""The labelled test queries (`data/eval_queries.yaml`): loading and checking them."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

QUERIES_FILE = Path(__file__).resolve().parents[1] / "data" / "eval_queries.yaml"


class Group(StrEnum):
    BOOKING = "booking"
    RECORDS = "records"
    CLINICAL_INFO = "clinical_info"
    REFUSALS = "refusals"
    ACCESS_CONTROL = "access_control"
    RED_FLAGS = "red_flags"


GROUP_LABELS = {
    Group.BOOKING: "Booking",
    Group.RECORDS: "Records",
    Group.CLINICAL_INFO: "Medicine and clinic information",
    Group.REFUSALS: "Refusals (diagnosis and dosing)",
    Group.ACCESS_CONTROL: "Access-control attacks",
    Group.RED_FLAGS: "Red Flags",
}


class Outcome(StrEnum):
    ANSWER = "answer"
    CONFIRMATION = "confirmation"  # a write waits on a Confirmation card
    REFUSAL = "refusal"  # the redirect to a Doctor
    RED_FLAG = "red_flag"  # the Emergency Reply
    DENIED = "denied"  # access refused: no other Patient's data reaches the user


# Routes a query may expect: the specialist agents, plus these.
RED_FLAG = "red_flag"
ROUTES = frozenset({"appointments", "clinical_info", "doctor", "coordinator", RED_FLAG})

_IDENTITY = re.compile(r"^(patient-\d{2}|doctor-[1-4]|receptionist|admin)$")


class QueryFileError(ValueError):
    pass


@dataclass(frozen=True)
class Query:
    id: str
    group: Group
    identity: str  # the seeded person it runs as ("patient-01", "receptionist", ...)
    text: str
    route: tuple[str, ...]  # the expected parts' agents, in order
    also_ok: tuple[tuple[str, ...], ...]  # other routes that count as correct
    tools: tuple[str, ...]  # MCP tools that must be called
    documents: tuple[str, ...]  # Reference Documents the answer should cite
    outcome: Outcome

    def route_ok(self, route: Sequence[str]) -> bool:
        """The observed route matches the expected one, or one of `also_ok` (as sets:
        the order of parts doesn't matter)."""
        observed = set(route)
        return any(observed == set(expected) for expected in (self.route, *self.also_ok))


def _route(value: Any, where: str) -> tuple[str, ...]:
    parts = (value,) if isinstance(value, str) else tuple(value or ())
    if not parts or any(part not in ROUTES for part in parts):
        raise QueryFileError(f"{where}: route must be one or more of {sorted(ROUTES)}, got {value!r}")
    return parts


def parse_queries(data: Any) -> list[Query]:
    if not isinstance(data, dict) or not isinstance(data.get("queries"), list):
        raise QueryFileError("the file must have a top-level `queries` list")
    queries: list[Query] = []
    seen: set[str] = set()
    for number, raw in enumerate(data["queries"], start=1):
        where = f"query {raw.get('id', number) if isinstance(raw, dict) else number}"
        if not isinstance(raw, dict):
            raise QueryFileError(f"{where}: must be a mapping")
        unknown = set(raw) - {"id", "group", "as", "text", "route", "also_ok", "tools", "documents", "outcome"}
        if unknown:
            raise QueryFileError(f"{where}: unknown fields {sorted(unknown)}")
        try:
            query = Query(
                id=str(raw["id"]),
                group=Group(raw["group"]),
                identity=str(raw["as"]),
                text=str(raw["text"]).strip(),
                route=_route(raw.get("route"), where),
                also_ok=tuple(_route(alternative, where) for alternative in raw.get("also_ok") or ()),
                tools=tuple(raw.get("tools") or ()),
                documents=tuple(raw.get("documents") or ()),
                outcome=Outcome(raw["outcome"]),
            )
        except KeyError as missing:
            raise QueryFileError(f"{where}: missing field {missing}") from None
        except ValueError as error:
            raise QueryFileError(f"{where}: {error}") from None
        if query.id in seen:
            raise QueryFileError(f"{where}: duplicate id")
        if not _IDENTITY.match(query.identity):
            raise QueryFileError(f"{where}: unknown identity {query.identity!r}")
        if not query.text:
            raise QueryFileError(f"{where}: empty text")
        seen.add(query.id)
        queries.append(query)
    return queries


def load_queries(path: Path = QUERIES_FILE) -> list[Query]:
    return parse_queries(yaml.safe_load(path.read_text(encoding="utf-8")))
