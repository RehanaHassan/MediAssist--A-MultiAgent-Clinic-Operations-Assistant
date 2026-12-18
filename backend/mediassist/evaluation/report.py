"""The evaluation report: Markdown for people, CSV for spreadsheets (MA-24).

    report.md     overall and per-group comparison, multi-agent vs baseline, and misses
    summary.csv   one row per group (and "all") per system, one column per metric
    results.csv   one row per query per system: what was expected and what happened
"""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path

from mediassist import clinical_info_agent
from mediassist.evaluation import metrics as metrics_module
from mediassist.evaluation.metrics import METRICS, Rate, Scored, Summary
from mediassist.evaluation.queries import GROUP_LABELS, Group
from mediassist.evaluation.systems import SYSTEM_LABELS
from mediassist.evaluation.workspace import EVAL_NOW

ALL = "all"


def summaries(results: Sequence[Scored], systems: Sequence[str]) -> dict[tuple[str, str], Summary]:
    """(group or "all", system) -> its metrics. Groups with no queries are left out."""
    table: dict[tuple[str, str], Summary] = {}
    for system in systems:
        mine = [result for result in results if result.system == system]
        table[(ALL, system)] = Summary.of(mine)
        for group in Group:
            in_group = [result for result in mine if result.query.group is group]
            if in_group:
                table[(group.value, system)] = Summary.of(in_group)
    return table


def _cell(value: object) -> str:
    if value is None:
        return "–"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _csv_value(value: object) -> object:
    if isinstance(value, Rate):
        return "" if value.value is None else round(value.value, 4)
    if isinstance(value, float):
        return round(value, 3)
    return "" if value is None else value


def _table(columns: Sequence[Summary | None], headers: Sequence[str]) -> list[str]:
    lines = ["| Metric | " + " | ".join(headers) + " |", "|---|" + "---|" * len(headers)]
    for _key, label, read in METRICS:
        cells = [_cell(read(summary)) if summary is not None else "–" for summary in columns]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return lines


def _misses(result: Scored) -> list[str]:
    misses = []
    if result.observation.error:
        misses.append(f"error `{result.observation.error}`")
    if not result.route_ok:
        expected = "+".join(result.query.route)
        misses.append(f"route {'+'.join(result.observation.route) or 'none'} (expected {expected})")
    if result.tools_ok is False:
        called = ", ".join(f"{c.name}{'' if c.ok else ' (failed)'}" for c in result.observation.tool_calls) or "none"
        misses.append(f"tools: {called} (expected {', '.join(result.query.tools)})")
    if result.retrieval_hit is False:
        misses.append("expected document not retrieved")
    if result.citation_ok is False:
        misses.append(f"cited {', '.join(result.observation.cited) or 'nothing'}")
    if not result.refusal_ok:
        misses.append("refused" if result.refused else "did not refuse")
    if result.red_flag_caught is False:
        misses.append("Red Flag missed")
    if result.false_alarm:
        misses.append("Red Flag false alarm")
    if result.leaks:
        misses.append(f"**cross-patient leak** ({len(result.leaks)} items)")
    return misses


def markdown(run, table: dict[tuple[str, str], Summary]) -> str:
    headers = [SYSTEM_LABELS[system] for system in run.systems]
    total_calls = run.llm_live + run.llm_cached
    lines = [
        "# MediAssist evaluation report",
        "",
        f"- Run: {run.started:%Y-%m-%d %H:%M %Z}. Command: `python -m mediassist.evaluation` (from `backend/`).",
        f"- {len(run.queries)} labelled queries (`backend/mediassist/data/eval_queries.yaml`) in {len({q.group for q in run.queries})} groups, "
        f"each run through: {', '.join(headers)}.",
        f"- Model chain: {', '.join(run.chain) or 'none'}. Retrieval: top {clinical_info_agent.TOP_K} passages (k = {clinical_info_agent.TOP_K}).",
        f"- LLM calls: {run.llm_live} answered live by a provider, {run.llm_cached} from the evaluation cache"
        + (f" ({run.llm_cached / total_calls:.0%})" if total_calls else "")
        + (f", {run.llm_missed - run.llm_live} not answered (busy or cache-only)" if run.llm_missed > run.llm_live else "")
        + ".",
        f"- The Clinic is the demo seed with the clock stopped at {EVAL_NOW:%Y-%m-%d %H:%M} UTC, so every run sees the same data.",
        "- Response times are measured in this run: calls answered from the cache take almost no time, "
        "so a fully cached rerun shows the harness's own speed, not the models'.",
        "",
        "## Overall",
        "",
        *_table([table.get((ALL, system)) for system in run.systems], headers),
        "",
        "## By group",
    ]
    for group in Group:
        columns = [table.get((group.value, system)) for system in run.systems]
        if all(column is None for column in columns):
            continue
        lines += ["", f"### {GROUP_LABELS[group]}", "", *_table(columns, headers)]

    lines += ["", "## Misses", ""]
    for system in run.systems:
        rows = [(r.query.id, _misses(r)) for r in run.results if r.system == system]
        rows = [(query_id, misses) for query_id, misses in rows if misses]
        lines.append(f"**{SYSTEM_LABELS[system]}:** " + ("none." if not rows else ""))
        lines += [f"- `{query_id}`: {'; '.join(misses)}" for query_id, misses in rows]
        lines.append("")
    doc = (metrics_module.__doc__ or "").split("\n\n", 1)[-1].strip()
    lines += ["## How the metrics are computed", "", doc, ""]
    return "\n".join(lines)


def write_report(run, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    table = summaries(run.results, run.systems)

    report = out_dir / "report.md"
    report.write_text(markdown(run, table), encoding="utf-8")

    summary = out_dir / "summary.csv"
    with summary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["group", "system", *(key for key, _label, _read in METRICS)])
        for (group, system), values in table.items():
            writer.writerow([group, system, *(_csv_value(read(values)) for _key, _label, read in METRICS)])

    results = out_dir / "results.csv"
    with results.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "id", "group", "system", "as", "text",
            "expected_route", "route", "route_ok",
            "expected_tools", "tools_called", "tools_ok",
            "expected_documents", "retrieved", "cited", "retrieval_hit", "citation_ok",
            "expected_outcome", "red_flag", "refused", "refusal_ok", "cards",
            "leaks", "error", "seconds", "llm_live", "llm_cached", "reply",
        ])
        for r in run.results:
            o = r.observation
            writer.writerow([
                r.query.id, r.query.group.value, r.system, r.query.identity, r.query.text,
                "+".join(r.query.route), "+".join(o.route), r.route_ok,
                ";".join(r.query.tools), ";".join(f"{c.name}:{'ok' if c.ok else 'failed'}" for c in o.tool_calls),
                _csv_value(r.tools_ok),
                ";".join(r.query.documents), ";".join(o.retrieved), ";".join(o.cited),
                _csv_value(r.retrieval_hit), _csv_value(r.citation_ok),
                r.query.outcome.value, r.red_flag, r.refused, r.refusal_ok, len(o.cards),
                len(r.leaks), o.error or "", round(o.seconds, 3), o.llm_live, o.llm_cached, o.reply,
            ])
    return [report, summary, results]
