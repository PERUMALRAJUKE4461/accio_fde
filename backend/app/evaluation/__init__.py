"""Offline evaluation harness (PLAN.md §5 M9 / G1).

datasets.py loads the gold data; runner.py drives each case through the REAL eval hooks (FastAPI
app → orchestrator → outbox → FakeTMS) on a local Postgres; scoring.py turns a recorded run into
a verdict (pure functions); report.py aggregates verdicts into docs/eval-report.md.

Nothing here re-implements the agent: if the harness says a case passes, the same code path the
graders hit produced that result.
"""
