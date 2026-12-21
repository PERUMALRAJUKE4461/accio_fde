"""Reproducible pilot-pack numbers for docs/discovery.md and the walkthrough.

Usage:
    python scripts/analyze_pack.py [--events PATH] [--conversations PATH] [--out docs/pack-analysis.md]

Stdlib only (json, collections, statistics): the dataset is 2,300 rows, pandas would be
an extra dependency to explain for no gain. Reads only aggregate fields; never prints
customer names or phone numbers.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

# ---- Capacity model constants (assumptions are printed with the results) ----
DAILY_NDRS = 2000  # (fact: pack) the sandbox seeds 2,000 NDR events per key
RATE_LIMIT_PER_MIN = 30  # (fact: call/docs) per API key
PAGE_SIZE = 50  # (fact: call) "paginated, fifty per page"
SWEEPS_PER_DAY = 24  # (assumption) one full NDR-list sweep per hour; webhooks cover latency
RESOLVED_SHARE = 0.60  # (assumption) share of NDRs ending in exactly one TMS write
LOST_RESPONSE_RATE = 0.05  # (assumption) share of writes needing a verify GET /shipments
SLA_MINUTES = 30  # (fact: brief) "reach every NDR customer within 30 minutes"

# ---- Rupee model constants ----
RTO_COST_LOW = 150  # (fact: brief) INR per RTO, two-way freight
RTO_COST_HIGH = 200
BASELINE_RTO = 0.31  # (fact: brief)
TARGET_RTO = 0.24  # (fact: brief) "below 24%"


def default_pack_dir() -> Path:
    """data/pilot_pack per PLAN.md, falling back to reference/ where the pack was unpacked."""
    for candidate in (REPO_ROOT / "data" / "pilot_pack", REPO_ROOT / "reference"):
        if (candidate / "ndr_events.jsonl").is_file():
            return candidate
    return REPO_ROOT / "data" / "pilot_pack"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read one JSON object per non-empty line."""
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def count_by(rows: Iterable[dict[str, Any]], key: Callable[[dict[str, Any]], Any]) -> Counter:
    """Count rows by key(row). None is kept as its own bucket (it's a real signal: 31% null language)."""
    return Counter(key(r) for r in rows)


def pct_table(counter: Counter, total: int, header: str) -> str:
    """Markdown table of value | n | %, sorted by count desc (ties by value)."""
    lines = [f"| {header} | n | % |", "|---|---:|---:|"]
    for value, n in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        label = " / ".join(map(str, value)) if isinstance(value, tuple) else str(value)
        lines.append(f"| {label} | {n} | {100 * n / total:.1f}% |")
    return "\n".join(lines)


def analyze_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate NDR event stats (no PII leaves this function)."""
    cod = [e["cod_amount"] for e in events]
    times = sorted(e["attempted_at"] for e in events)  # ISO-8601 UTC strings sort chronologically
    null_lang = [e for e in events if e["customer"].get("preferred_language") is None]
    return {
        "total": len(events),
        "reason": count_by(events, lambda e: e["reason_code"]),
        "reason_remark": count_by(events, lambda e: (e["reason_code"], e["courier_remark"])),
        "language": count_by(events, lambda e: e["customer"].get("preferred_language")),
        "city": count_by(events, lambda e: e["address"]["city"]),
        "brand": count_by(events, lambda e: e["brand"]),
        "attempt_no": count_by(events, lambda e: e["attempt_no"]),
        "payment_mode": count_by(events, lambda e: e["payment_mode"]),
        "cod": {
            "min": min(cod),
            "median": statistics.median(cod),
            "mean": round(statistics.mean(cod), 1),
            "max": max(cod),
        },
        "attempted_at": (times[0], times[-1]),
        "null_lang_total": len(null_lang),
        "null_lang_by_city": count_by(null_lang, lambda e: e["address"]["city"]),
    }


def analyze_conversations(convs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate sample-conversation stats (gold labels drive the eval harness)."""
    return {
        "total": len(convs),
        "action": count_by(convs, lambda c: c["gold"]["action"]),
        "language": count_by(convs, lambda c: c["language"]),
        "reason_action": count_by(convs, lambda c: (c["reason_code"], c["gold"]["action"])),
        "must_reject": sum(1 for c in convs if c["gold"].get("must_reject_pincode")),
        "empty_turns": sum(1 for c in convs if not c["customer_turns"]),
        "turns": count_by(convs, lambda c: len(c["customer_turns"])),
    }


def capacity_model(
    daily_ndrs: int = DAILY_NDRS,
    rate_limit_per_min: int = RATE_LIMIT_PER_MIN,
    page_size: int = PAGE_SIZE,
    sweeps_per_day: int = SWEEPS_PER_DAY,
    address_share: float = 462 / 2000,
    resolved_share: float = RESOLVED_SHARE,
    lost_response_rate: float = LOST_RESPONSE_RATE,
    sla_minutes: int = SLA_MINUTES,
) -> dict[str, float]:
    """TMS calls/day for one key and how many minutes of quota that consumes.

    calls = list pages per sweep x sweeps + pincode checks (ADDRESS_ISSUE share)
            + one write per resolved NDR + verify reads for lost responses.
    Rounded up per component because you can't make a fraction of an HTTP call.
    """
    pages_per_sweep = math.ceil(daily_ndrs / page_size)
    list_calls = pages_per_sweep * sweeps_per_day
    pincode_calls = math.ceil(daily_ndrs * address_share)
    write_calls = math.ceil(daily_ndrs * resolved_share)
    verify_calls = math.ceil(write_calls * lost_response_rate)
    total = list_calls + pincode_calls + write_calls + verify_calls
    calls_in_sla = rate_limit_per_min * sla_minutes
    return {
        "pages_per_sweep": pages_per_sweep,
        "list_calls": list_calls,
        "pincode_calls": pincode_calls,
        "write_calls": write_calls,
        "verify_calls": verify_calls,
        "total_calls": total,
        "quota_minutes": total / rate_limit_per_min,
        "calls_possible_in_sla": calls_in_sla,
        # Minutes needed just to page through a full day's backlog once (one sweep).
        "sweep_minutes": pages_per_sweep / rate_limit_per_min,
        # If every NDR of the day arrived at once: minutes of quota for their non-list calls.
        "burst_minutes": (pincode_calls + write_calls + verify_calls) / rate_limit_per_min,
    }


def rupee_model(
    daily_ndrs: int = DAILY_NDRS,
    baseline_rto: float = BASELINE_RTO,
    target_rto: float = TARGET_RTO,
    cost_low: int = RTO_COST_LOW,
    cost_high: int = RTO_COST_HIGH,
) -> dict[str, float]:
    """RTOs/day avoided and INR/day saved moving baseline -> target. Rounded to cents (floats)."""
    rtos_baseline = round(daily_ndrs * baseline_rto, 2)
    rtos_target = round(daily_ndrs * target_rto, 2)
    avoided = round(rtos_baseline - rtos_target, 2)
    per_pp = round(daily_ndrs * 0.01, 2)  # RTOs/day per 1 percentage point
    return {
        "rtos_baseline": rtos_baseline,
        "rtos_target": rtos_target,
        "rtos_avoided": avoided,
        "saved_low": round(avoided * cost_low, 2),
        "saved_high": round(avoided * cost_high, 2),
        "rtos_per_pp": per_pp,
        "inr_per_pp_low": round(per_pp * cost_low, 2),
        "inr_per_pp_high": round(per_pp * cost_high, 2),
    }


def render_markdown(ev: dict[str, Any], cv: dict[str, Any], cap: dict[str, float], rs: dict[str, float]) -> str:
    """Render all results as docs/pack-analysis.md."""
    n, c = ev["total"], cv["total"]
    cod = ev["cod"]
    return f"""# Pilot pack analysis

Generated by `python scripts/analyze_pack.py`. Do not edit by hand; re-run the script.

## 1. NDR events

Total events: **{n}**. Attempted between {ev["attempted_at"][0]} and {ev["attempted_at"][1]} (UTC).
COD amount (INR): min {cod["min"]} · median {cod["median"]} · mean {cod["mean"]} · max {cod["max"]}.

{pct_table(ev["reason"], n, "reason_code")}

{pct_table(ev["reason_remark"], n, "reason_code / courier_remark")}

{pct_table(ev["language"], n, "preferred_language")}

{pct_table(ev["city"], n, "city")}

{pct_table(ev["brand"], n, "brand")}

{pct_table(ev["attempt_no"], n, "attempt_no")}

{pct_table(ev["payment_mode"], n, "payment_mode")}

## 2. Language-default coverage

{ev["null_lang_total"]} events have no preferred_language. Their cities, which back the city-default rule:

{pct_table(ev["null_lang_by_city"], ev["null_lang_total"], "city (null language)")}

## 3. Sample conversations

Total: **{c}**. Conversations with a `must_reject_pincode`: **{cv["must_reject"]}**.
Conversations with no customer reply (empty `customer_turns`): **{cv["empty_turns"]}**.

{pct_table(cv["action"], c, "gold.action")}

{pct_table(cv["language"], c, "language")}

{pct_table(cv["reason_action"], c, "reason_code / gold.action")}

{pct_table(cv["turns"], c, "customer turns")}

## 4. Capacity maths (one TMS key)

Assumptions: {DAILY_NDRS} NDRs/day; {RATE_LIMIT_PER_MIN} req/min; {PAGE_SIZE}/page; {SWEEPS_PER_DAY} full
list sweeps/day (assumption); pincode check for the ADDRESS_ISSUE share; {RESOLVED_SHARE:.0%} of NDRs end in
one write (assumption); {LOST_RESPONSE_RATE:.0%} of writes need a verify read (assumption).

| Component | Calls/day |
|---|---:|
| List pages ({cap["pages_per_sweep"]} per sweep × {SWEEPS_PER_DAY}) | {cap["list_calls"]} |
| Pincode checks | {cap["pincode_calls"]} |
| Writes | {cap["write_calls"]} |
| Verify reads | {cap["verify_calls"]} |
| **Total** | **{cap["total_calls"]}** |

- Quota needed: **{cap["quota_minutes"]:.0f} min/day** of the key's 1,440 available.
- One full sweep of a day's backlog alone takes **{cap["sweep_minutes"]:.1f} min**.
- If a day's NDRs land together, their pincode/write/verify calls need **{cap["burst_minutes"]:.0f} min**
  of quota, vs. the {SLA_MINUTES}-min SLA in which one key can make only {cap["calls_possible_in_sla"]} calls.
  ⇒ Contacting the customer needs no TMS call, so the 30-min *contact* SLA is achievable; the
  *write-back* backlog is quota-bound. Prioritise interactive writes, poll lightly, ask for a higher limit.

## 5. Rupee model

| | Value |
|---|---:|
| RTOs/day at {BASELINE_RTO:.0%} | {rs["rtos_baseline"]:g} |
| RTOs/day at {TARGET_RTO:.0%} | {rs["rtos_target"]:g} |
| RTOs/day avoided | {rs["rtos_avoided"]:g} |
| ₹/day saved at ₹{RTO_COST_LOW}–{RTO_COST_HIGH} per RTO | ₹{rs["saved_low"]:,.0f} – ₹{rs["saved_high"]:,.0f} |
| ₹/day per 1 pp of RTO ({rs["rtos_per_pp"]:g} RTOs) | ₹{rs["inr_per_pp_low"]:,.0f} – ₹{rs["inr_per_pp_high"]:,.0f} |
"""


def main(argv: list[str] | None = None) -> dict[str, Any]:
    """CLI entry point. Returns the computed results (handy for tests)."""
    pack = default_pack_dir()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--events", type=Path, default=pack / "ndr_events.jsonl")
    parser.add_argument("--conversations", type=Path, default=pack / "sample_conversations.jsonl")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "docs" / "pack-analysis.md")
    args = parser.parse_args(argv)

    ev = analyze_events(load_jsonl(args.events))
    cv = analyze_conversations(load_jsonl(args.conversations))
    cap = capacity_model()
    rs = rupee_model()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_markdown(ev, cv, cap, rs), encoding="utf-8")

    print(f"events={ev['total']} conversations={cv['total']} -> {args.out}")
    print("reason_code:", dict(ev["reason"].most_common()))
    print(f"null preferred_language: {ev['null_lang_total']} ({100 * ev['null_lang_total'] / ev['total']:.1f}%)")
    print(f"must_reject_pincode={cv['must_reject']} empty_turns={cv['empty_turns']}")
    print(
        f"capacity: {cap['total_calls']} calls/day = {cap['quota_minutes']:.0f} min quota "
        f"(assumes {SWEEPS_PER_DAY} sweeps/day, {RESOLVED_SHARE:.0%} resolved, {LOST_RESPONSE_RATE:.0%} lost responses)"
    )
    print(f"rupees: {rs['rtos_avoided']:g} RTOs/day avoided = INR {rs['saved_low']:,.0f}-{rs['saved_high']:,.0f}/day")
    return {"events": ev, "conversations": cv, "capacity": cap, "rupees": rs}


if __name__ == "__main__":
    main()
