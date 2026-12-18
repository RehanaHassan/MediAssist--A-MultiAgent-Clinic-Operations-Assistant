"""`python -m mediassist.evaluation`: run both systems over the labelled queries and
write the report. See `python -m mediassist.evaluation --help`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from mediassist.config import REPO_ROOT, get_settings
from mediassist.evaluation.queries import QUERIES_FILE, Group, QueryFileError, load_queries
from mediassist.evaluation.run import SYSTEMS, evaluation_factory, run_evaluation

DEFAULT_OUT = REPO_ROOT / "docs" / "evaluation"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mediassist.evaluation",
        description="Run the labelled queries through the multi-agent chat and the single-agent baseline, "
        "with the evaluation cache on, and write report.md, summary.csv and results.csv.",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"report folder (default: {DEFAULT_OUT})")
    parser.add_argument("--systems", nargs="+", choices=SYSTEMS, default=list(SYSTEMS), help="which systems to run")
    parser.add_argument("--groups", nargs="+", choices=[g.value for g in Group], help="only these query groups")
    parser.add_argument("--only", nargs="+", metavar="ID", help="only these query ids")
    parser.add_argument("--queries", type=Path, default=QUERIES_FILE, help="the labelled queries file")
    parser.add_argument(
        "--cache-only",
        action="store_true",
        help="answer every LLM call from the evaluation cache; a call it can't answer fails instead of using quota",
    )
    parser.add_argument("--retries", type=int, default=3, help="retries of a query that found every model busy (default 3)")
    parser.add_argument("--wait", type=float, default=60, help="seconds to wait before such a retry (default 60)")
    args = parser.parse_args(argv)

    try:
        queries = load_queries(args.queries)
    except (OSError, QueryFileError) as error:
        print(f"Can't read the queries: {error}", file=sys.stderr)
        return 2
    if args.groups:
        queries = [q for q in queries if q.group.value in args.groups]
    if args.only:
        queries = [q for q in queries if q.id in set(args.only)]
    if not queries:
        print("No queries match.", file=sys.stderr)
        return 2

    settings = get_settings().model_copy(update={"eval_cache": True, "log_level": "ERROR"})
    llm = evaluation_factory(settings, cache_only_mode=args.cache_only)
    if not llm.links:
        print(
            "No LLM is configured: set GROQ_API_KEY and/or GEMINI_API_KEY in .env (free keys, see the README). "
            "The cache is keyed by the model chain, so --cache-only needs the same keys too.",
            file=sys.stderr,
        )
        return 2

    print(f"Evaluating {len(queries)} queries with {', '.join(args.systems)}; model chain: {', '.join(llm.labels)}")
    print(f"Evaluation cache: {settings.eval_cache_path}" + (" (cache only)" if args.cache_only else ""))
    run = run_evaluation(
        settings,
        llm,
        queries,
        systems=args.systems,
        out_dir=args.out,
        progress=print,
        busy_retries=0 if args.cache_only else args.retries,
        busy_wait_seconds=args.wait,
    )
    print(f"\nLLM calls: {run.llm_live} live, {run.llm_cached} from the cache.")
    for path in run.files:
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
