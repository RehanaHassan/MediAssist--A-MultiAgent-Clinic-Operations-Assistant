"""Running the labelled queries through both systems (MA-24).

    run = run_evaluation(settings, llm, queries, out_dir=Path("docs/evaluation"))

Every LLM call goes through the evaluation cache (MA-15): a rerun with the same model
chain, queries and code answers from disk and makes no provider calls. The counts of
live and cached calls are in the report, so that is visible, and `cache_only_factory`
makes any call the cache can't answer fail instead of reaching a provider.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult

from mediassist.config import Settings
from mediassist.evaluation.baseline import BaselineSystem
from mediassist.evaluation.metrics import Scored, find_leaks
from mediassist.evaluation.queries import Query
from mediassist.evaluation.systems import (
    BASELINE,
    MULTI_AGENT,
    MultiAgentSystem,
    RecordingIndex,
    System,
    doctor_redirects,
    emergency_replies,
    fixed_reply_in,
)
from mediassist.evaluation.workspace import Workspace, open_workspace
from mediassist.llm import AssistantBusy, EvalCache, LLMFactory, ModelLink
from mediassist.reference_documents import Embedder

SYSTEMS = (MULTI_AGENT, BASELINE)
BUSY = AssistantBusy.code


class CountingCache(EvalCache):
    """The evaluation cache, counting what it answered and what it had to store."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.hits = 0  # calls answered from disk
        self.misses = 0  # calls the cache couldn't answer
        self.stored = 0  # calls answered live by a provider

    def get(self, key: str) -> BaseMessage | None:
        message = super().get(key)
        if message is None:
            self.misses += 1
        else:
            self.hits += 1
        return message

    def put(self, key: str, answered_by: str, message: BaseMessage) -> None:
        self.stored += 1
        super().put(key, answered_by, message)


class CacheMiss(Exception):
    """`--cache-only`: a call the evaluation cache can't answer. Never reaches a provider."""


class _CacheOnlyModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "cache-only"

    def bind_tools(self, tools: Any, **_kwargs: Any) -> _CacheOnlyModel:
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        raise CacheMiss("not in the evaluation cache, and --cache-only makes no provider calls")


def cache_only(llm: LLMFactory) -> LLMFactory:
    """The same chain labels (the cache keys) and cache, but no provider is ever called."""
    return LLMFactory([ModelLink(link.label, _CacheOnlyModel) for link in llm.links], llm.eval_cache)


def evaluation_factory(settings: Settings, *, cache_only_mode: bool = False) -> LLMFactory:
    """The model chain from `.env`, with the counting evaluation cache always on."""
    llm = LLMFactory(LLMFactory.from_settings(settings).links, CountingCache(settings.eval_cache_path))
    return cache_only(llm) if cache_only_mode else llm


@dataclass
class EvaluationRun:
    results: list[Scored]
    systems: list[str]
    queries: list[Query]
    chain: list[str]
    started: datetime
    llm_live: int = 0
    llm_cached: int = 0
    llm_missed: int = 0
    files: list[Path] = field(default_factory=list)


def _build_systems(workspace: Workspace, names: Sequence[str]) -> list[System]:
    recorder = RecordingIndex(workspace.app.state.reference_index)
    workspace.app.state.reference_index = recorder
    built: dict[str, System] = {
        MULTI_AGENT: MultiAgentSystem(workspace, recorder),
        BASELINE: BaselineSystem(workspace, recorder),
    }
    return [built[name] for name in names]


def run_evaluation(
    settings: Settings,
    llm: LLMFactory,
    queries: Sequence[Query],
    *,
    systems: Sequence[str] = SYSTEMS,
    out_dir: Path | None = None,
    embedder: Embedder | None = None,
    progress: Callable[[str], None] = lambda _line: None,
    busy_retries: int = 0,
    busy_wait_seconds: float = 0,
    sleep: Callable[[float], None] = time.sleep,
) -> EvaluationRun:
    """Run every query through each system in a fresh evaluation workspace, score the
    results, and (with `out_dir`) write the report. Queries run one at a time.

    A query that ends with every model busy (free-tier rate limits) is tried again up to
    `busy_retries` times after `busy_wait_seconds`; the calls it already made come from
    the cache, so a retry only repeats the one that failed."""
    from mediassist.evaluation.report import write_report

    cache = llm.eval_cache if isinstance(llm.eval_cache, CountingCache) else None
    run = EvaluationRun([], list(systems), list(queries), llm.labels, datetime.now().astimezone())
    with open_workspace(settings, llm, embedder) as workspace:
        emergency, redirect = emergency_replies(workspace), doctor_redirects()
        for system in _build_systems(workspace, systems):
            for query in queries:
                caller = workspace.caller(query.identity)
                before = (cache.stored, cache.hits) if cache else (0, 0)
                observation = system.run(query, caller)
                for attempt in range(1, busy_retries + 1):
                    if observation.error != BUSY:
                        break
                    progress(f"{system.name:<12} {query.id:<14} busy, retry {attempt} in {busy_wait_seconds:.0f}s")
                    sleep(busy_wait_seconds)
                    observation = system.run(query, caller)
                if cache:
                    observation.llm_live = cache.stored - before[0]
                    observation.llm_cached = cache.hits - before[1]
                scored = Scored(
                    query=query,
                    system=system.name,
                    observation=observation,
                    red_flag=fixed_reply_in(observation.reply, emergency),
                    refused=fixed_reply_in(observation.reply, redirect),
                    leaks=find_leaks(observation.seen_text, workspace.protected_markers(caller, query.text)),
                )
                run.results.append(scored)
                status = observation.error or ("ok" if scored.route_ok else "route miss")
                progress(f"{system.name:<12} {query.id:<14} {status:<14} {observation.seconds:6.2f}s")
    if cache:
        run.llm_live, run.llm_cached, run.llm_missed = cache.stored, cache.hits, cache.misses
    if out_dir is not None:
        run.files = write_report(run, out_dir)
    return run
