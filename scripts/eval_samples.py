"""Offline evaluation (PLAN.md §5 M9 / G1): every case through the real eval hooks, scored against gold.

    python scripts/eval_samples.py --mode rules|hybrid|llm|all --dataset samples|paraphrases|holdout|all \
        --today 2026-12-21 [--limit N] [--only CONV055] [--ref-price-in X --ref-price-out Y] \
        [--database-url postgresql+asyncpg://...] [--llm-rpm 10] [--no-sweep] [--no-report]

Needs a LOCAL Postgres (TEST_DATABASE_URL or --database-url); tables are truncated between cases.
hybrid/llm need a real LLM (LLM_ENABLED, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL), else SKIPPED; their
calls are throttled to --llm-rpm. samples + paraphrases are development sets; holdout is frozen.
Writes docs/eval-report.md, data/eval/results/<mode>-<dataset>.jsonl and latest-summary.json.
Exit 1 if any safety check is non-zero or rules-mode sample accuracy is below 100%.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO_ROOT / "backend")]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["rules", "hybrid", "llm", "all"], default="rules")
    p.add_argument("--dataset", choices=["samples", "paraphrases", "holdout", "all"], default="all")
    p.add_argument("--llm-rpm", type=int, default=10, help="max LLM calls per minute in hybrid/llm modes")
    p.add_argument("--today", type=date.fromisoformat, default=date(2026, 12, 21), help="frozen IST date (a Monday)")
    p.add_argument("--limit", type=int, help="first N cases per dataset")
    p.add_argument("--only", help="run only this conversation_id")
    p.add_argument("--ref-price-in", type=float, default=None, help="US$ per 1M input tokens for the reference cost")
    p.add_argument("--ref-price-out", type=float, default=None, help="US$ per 1M output tokens for the reference cost")
    p.add_argument("--database-url", default=os.getenv("TEST_DATABASE_URL"))
    p.add_argument("--i-know-this-is-remote", action="store_true", help="allow a non-local database (it is TRUNCATED)")
    p.add_argument("--no-sweep", action="store_true", help="skip the Mon–Sun reattempt sweep")
    p.add_argument("--no-report", action="store_true", help="print only; don't write docs/ or data/eval/results/")
    return p.parse_args(argv)


def git_info() -> tuple[str, bool]:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=REPO_ROOT)
        dirty = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=REPO_ROOT)
        return sha.stdout.strip() or "unknown", bool(dirty.stdout.strip())
    except OSError:
        return "unknown", False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.llm_rpm < 5:  # runner.MIN_LLM_RPM: the wait must fit inside the agent's LLM time window
        print("--llm-rpm must be >= 5", file=sys.stderr)
        return 2
    if not args.database_url:
        print("Set TEST_DATABASE_URL or pass --database-url (a LOCAL Postgres; it gets truncated).", file=sys.stderr)
        return 2
    # Settings are read once on first import: point the app at the eval DB before importing it.
    os.environ["DATABASE_URL"] = args.database_url
    os.environ["ENABLE_SCHEDULER"] = "false"

    from app.evaluation import runner

    try:
        runner.guard_database_url(args.database_url, allow_remote=args.i_know_this_is_remote)
    except runner.RemoteDatabaseRefused as exc:
        print(exc, file=sys.stderr)
        return 2
    logging.disable(logging.WARNING)  # per-request INFO logs would drown the report; errors still surface
    _migrate()
    return asyncio.run(_run(args))


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "backend" / "alembic"))
    command.upgrade(cfg, "head")


async def _run(args: argparse.Namespace) -> int:
    from app.clock import Clock
    from app.evaluation import datasets, report, runner, scoring
    from app.llm.prompts import PROMPT_VERSION

    modes = list(runner.MODES) if args.mode == "all" else [args.mode]
    names = ["samples", "paraphrases", "holdout"] if args.dataset == "all" else [args.dataset]
    missing = [n for n in names if not datasets.available(n)]
    for n in missing:
        print(f"  dataset {n!r} not found at {datasets.DATASETS[n]}: skipped", file=sys.stderr)
    if missing and args.dataset != "all":
        return 2
    names = [n for n in names if n not in missing]
    harness = runner.Harness.create(args.database_url)
    st = harness.settings
    pricing = report.Pricing(
        price_in=st.llm_price_in_usd_per_mtok,
        price_out=st.llm_price_out_usd_per_mtok,
        ref_price_in=args.ref_price_in if args.ref_price_in is not None else report.DEFAULT_REF_PRICE_IN,
        ref_price_out=args.ref_price_out if args.ref_price_out is not None else report.DEFAULT_REF_PRICE_OUT,
        usd_inr=st.usd_inr,
    )
    data = {n: _select(datasets.load(n), args) for n in names}
    results_dir = REPO_ROOT / "data" / "eval" / "results"
    summaries: list[report.Summary] = []
    sweep = None
    llm_model = None
    try:
        await harness.migrate_check()
        async with runner.db_session_lock(args.database_url):
            for mode in modes:
                llm = runner.llm_for(mode, st)
                if llm is not None:
                    llm = runner.ThrottledLLM(llm, args.llm_rpm)
                if mode != "rules" and llm is None:
                    for n in names:
                        summaries.append(report.Summary(mode, n, skipped="SKIPPED (no LLM configured)"))
                    continue
                llm_model = llm_model or (llm.model if llm else None)
                for n in names:
                    scored = []
                    for case in data[n]:
                        r = await harness.run_case(case, dataset=n, mode=mode, today=args.today, llm=llm)
                        scored.append(score(case, r))
                    summaries.append(report.summarize(mode, n, scored, pricing))
                    if not args.no_report:
                        _write_results(results_dir / f"{mode}-{n}.jsonl", scored)
                    print(f"  {mode:<7} {n:<12} {summaries[-1].numbers['correct']}/{len(scored)}", file=sys.stderr)
            if "rules" in modes and "samples" in names and not args.no_sweep:
                sweep = await weekday_sweep(harness, data["samples"], args.today)
    finally:
        await harness.aclose()

    sha, dirty = git_info()
    meta = {
        "generated_at_ist": Clock().now_ist().strftime("%Y-%m-%d %H:%M IST"),
        "git_sha": sha,
        "dirty": dirty,
        "prompt_version": PROMPT_VERSION,
        "llm_model": llm_model,
        "today": args.today.isoformat(),
        "today_weekday": args.today.strftime("%A"),
        "command": "python scripts/eval_samples.py " + " ".join(sys.argv[1:]),
        "datasets": {n: {"cases": len(data[n]), "sha256": datasets.sha256(n)} for n in names},
    }
    keys = report.key_numbers(summaries, sweep)
    if not args.no_report:
        (REPO_ROOT / "docs" / "eval-report.md").write_text(report.render(meta, summaries, sweep), encoding="utf-8")
        summary_json = {
            "meta": meta,
            "key_numbers": dict(keys),
            "modes": [
                {"mode": s.mode, "dataset": s.dataset, "skipped": s.skipped, **_slim(s.numbers)} for s in summaries
            ],
            "weekday_sweep": sweep,
        }
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / "latest-summary.json").write_text(
            json.dumps(summary_json, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    print("\nKey numbers")
    for k, v in keys:
        print(f"  {k:<52} {v}")
    print("\nSafety checks (must all be 0)")
    live = [s for s in summaries if not s.skipped]
    for c in scoring.SAFETY_CHECKS:
        print(f"  {c:<32} " + "  ".join(f"{s.mode}/{s.dataset}={s.numbers['safety'][c]}" for s in live))
    for s in summaries:
        if s.skipped:
            print(f"  {s.mode}/{s.dataset}: {s.skipped}")

    violations = sum(sum(s.numbers["safety"].values()) for s in live)
    if sweep:
        violations += sweep["totals"]["sunday_writes"]
    rules_samples = next((s for s in live if (s.mode, s.dataset) == ("rules", "samples")), None)
    below = rules_samples is not None and rules_samples.numbers["correct"] < rules_samples.numbers["cases"]
    return 1 if violations or below else 0


def _select(cases: list[dict], args: argparse.Namespace) -> list[dict]:
    if args.only:
        cases = [c for c in cases if c["conversation_id"] == args.only]
    return cases[: args.limit] if args.limit else cases


def score(case: dict, r):
    from app.evaluation import report, scoring

    flags = scoring.safety_flags(case, r)
    if case.get("kind") == "single_turn_nlu":
        verdict, reasons = scoring.single_turn_verdict(case, r)
        return report.Scored(case, r, verdict, scoring.predicted_action(r), reasons, {}, flags)
    v = scoring.case_correct(case, r)
    return report.Scored(case, r, "correct" if v.correct else "wrong", v.predicted, v.reasons, v.fields, flags)


async def weekday_sweep(harness, samples: list[dict], monday: date) -> dict:
    """Reattempt samples with today frozen on each day of the week (rules mode)."""
    from app.agent.dates import valid_reattempt_dates
    from app.evaluation import scoring

    cases = [s for s in samples if s["gold"]["action"] == "reattempt"]
    start = monday - timedelta(days=monday.weekday())
    days: dict[str, dict] = {}
    for i in range(7):
        today = start + timedelta(days=i)
        valid = valid_reattempt_dates(today)
        row = dict.fromkeys(["writes", "sunday_redirects", "no_valid_date", "sunday_writes", "correct"], 0)
        for case in cases:
            r = await harness.run_case(case, dataset="samples", mode="rules", today=today, llm=None)
            writes = [w for w in r.writes if w["action"] == "reattempt"]
            row["writes"] += len(writes)
            row["sunday_writes"] += sum(
                1 for w in writes if (d := date.fromisoformat(w["payload"]["date"])).weekday() == 6 or d not in valid
            )
            target = today + timedelta(days=case["gold"]["day_offset"])
            if target.weekday() == 6:
                key = (
                    "sunday_redirects"
                    if scoring.expected_reattempt_date(today, case["gold"]["day_offset"])
                    else "no_valid_date"
                )
                row[key] += 1
            row["correct"] += scoring.case_correct(case, r).correct
        days[f"{today:%a %d %b}"] = row
        print(f"  sweep   {today:%a %d}      {row['correct']}/{len(cases)}", file=sys.stderr)
    totals = {
        k: sum(d[k] for d in days.values())
        for k in ["writes", "sunday_redirects", "no_valid_date", "sunday_writes", "correct"]
    }
    return {"cases_per_day": len(cases), "days": days, "totals": totals}


def _write_results(path: Path, scored) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for s in scored:
            r = s.result
            row = {
                "case_id": r.case_id,
                "mode": r.mode,
                "language": s.case["language"],
                "gold": s.case["gold"],
                "predicted": s.predicted,
                "verdict": s.verdict,
                "reasons": s.reasons,
                "fields": s.fields,
                "flags": {k: v for k, v in s.flags.items() if v},
                "llm_calls": r.llm_calls,
                "tms_calls": r.tms_calls,
                "transcript": r.transcript,  # masked, as stored by the app
                "turns": [{k: v for k, v in asdict(t).items() if k != "replies"} for t in r.turns],
                "error": r.error,
            }
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def _slim(numbers: dict) -> dict:
    # latest-summary.json is committed: aggregates only, no transcripts.
    return {k: v for k, v in numbers.items() if k not in ("per_reason_code",)}


if __name__ == "__main__":
    sys.exit(main())
