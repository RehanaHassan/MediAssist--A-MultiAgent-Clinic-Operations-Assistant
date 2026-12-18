"""The evaluation harness (MA-24, stories 62-64).

    python -m mediassist.evaluation            # from backend/, with the venv active

Runs the labelled queries (`data/eval_queries.yaml`) through the multi-agent chat and a
single-agent baseline against a freshly seeded Clinic, with real LLMs and the
evaluation cache on, and writes a Markdown + CSV report comparing the two per group.

- `queries`: the labelled queries
- `workspace`: the Clinic they run against (seeded, clock stopped)
- `systems`, `baseline`: the two systems, and what is observed per query
- `metrics`: scoring and the metrics
- `run`, `report`: running everything and writing the report
"""
