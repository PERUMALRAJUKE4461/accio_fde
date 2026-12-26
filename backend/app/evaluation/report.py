"""Aggregate scored cases into numbers (summary dicts) and render docs/eval-report.md.

Pure: takes results + verdicts, returns dicts / Markdown. The CLI does the I/O.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from app.evaluation.scoring import (
    GOLD_ACTIONS,
    OTHER_PREDICTIONS,
    RESCUE_ACTIONS,
    SAFETY_CHECKS,
    CaseResult,
)

# Development sets were looked at (and the parser tuned) while building; the holdout was written
# independently and frozen before evaluation, so it is the honest generalisation number.
DATASET_LABELS = {
    "samples": "Pilot samples (development set)",
    "paraphrases": "Paraphrases (development set)",
    "holdout": "Holdout (frozen)",
}
HOLDOUT_NOTE = "frozen; author-independent; not used for tuning"
RUPEE_CEILING_PER_RESCUE = 10.0  # Ritu's number from the kick-off: ≤ ₹10 of AI cost per rescued shipment
# Reference pricing when the provider is free/unknown: gpt-4o-mini list prices (Dec 2026), US$/1M tokens.
DEFAULT_REF_PRICE_IN = 0.15
DEFAULT_REF_PRICE_OUT = 0.60
# Assumed size of one NLU call when no LLM ran (prompt + context + masked message ≈ 900 in, JSON ≈ 60 out).
ASSUMED_TOKENS_PER_CALL = (900, 60)


@dataclass
class Scored:
    case: dict
    result: CaseResult
    verdict: str  # samples: "correct"/"wrong"; single-turn paraphrases: correct/safe_deferral/WRONG
    predicted: str
    reasons: list[str]
    fields: dict[str, bool]
    flags: dict[str, int]


@dataclass
class Pricing:
    price_in: float  # US$ per 1M tokens, as configured for the app
    price_out: float
    ref_price_in: float
    ref_price_out: float
    usd_inr: float


def inr(tokens_in: int, tokens_out: int, price_in: float, price_out: float, usd_inr: float) -> float:
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000 * usd_inr


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[k]


def label(dataset: str) -> str:
    return DATASET_LABELS.get(dataset, dataset)


def _ratio(ok: int, n: int) -> list[int | float]:
    return [ok, n, round(100 * ok / n, 1) if n else 0.0]


@dataclass
class Summary:
    mode: str
    dataset: str
    skipped: str | None = None
    numbers: dict = field(default_factory=dict)
    failures: list[dict] = field(default_factory=list)


def summarize(mode: str, dataset: str, scored: list[Scored], pricing: Pricing) -> Summary:
    out = Summary(mode, dataset)
    n = len(scored)
    is_single = bool(scored) and all(s.case.get("kind") == "single_turn_nlu" for s in scored)
    ok_label = "correct"
    by: dict[str, Counter] = defaultdict(Counter)
    tot: dict[str, Counter] = defaultdict(Counter)
    for s in scored:
        gold = s.case["gold"]
        group = gold.get("action") or gold.get("intent") or f"not_confident_{gold.get('not_confident')}"
        for dim, key in (("language", s.case["language"]), ("action", group), ("reason_code", s.case["reason_code"])):
            tot[dim][key] += 1
            by[dim][key] += s.verdict == ok_label
    num: dict = {
        "cases": n,
        "correct": sum(s.verdict == ok_label for s in scored),
        "per_language": {k: _ratio(by["language"][k], v) for k, v in sorted(tot["language"].items())},
        "per_action": {k: _ratio(by["action"][k], v) for k, v in sorted(tot["action"].items())},
        "per_reason_code": {k: _ratio(by["reason_code"][k], v) for k, v in sorted(tot["reason_code"].items())},
    }
    num["accuracy_pct"] = _ratio(num["correct"], n)[2]
    # correct / safe_deferral / WRONG over every case: a wrong whole conversation counts as WRONG
    # (it was not a deferral), so a mixed dataset (the holdout) gets one honest three-way split.
    c = Counter("WRONG" if s.verdict == "wrong" else s.verdict for s in scored)
    num["verdicts"] = {k: c.get(k, 0) for k in ("correct", "safe_deferral", "WRONG")}
    if is_single:
        num["single_turn"] = num["verdicts"]
    conversations = [s for s in scored if s.case["gold"].get("action")]
    if conversations:
        confusion: dict[str, Counter] = defaultdict(Counter)
        for s in conversations:
            confusion[s.case["gold"]["action"]][s.predicted] += 1
        num["confusion"] = {g: dict(confusion[g]) for g in GOLD_ACTIONS if g in confusion}
        fields: dict[str, Counter] = defaultdict(Counter)
        for s in conversations:
            for k, v in s.fields.items():
                fields[k]["n"] += 1
                fields[k]["ok"] += v
        num["fields"] = {k: _ratio(v["ok"], v["n"]) for k, v in sorted(fields.items())}

    num["safety"] = {k: sum(s.flags.get(k, 0) for s in scored) for k in SAFETY_CHECKS}

    results = [s.result for s in scored]
    llm_calls = [r.llm_calls for r in results]
    tms_calls = [r.tms_calls for r in results]
    latencies = [t.latency_ms for r in results for t in r.turns]
    uncertain_turns = sum(
        1 for r in results for t in r.turns if t.text is not None and (t.nlu or {}).get("confidence") == "uncertain"
    )
    tokens_in, tokens_out = sum(r.llm_tokens_in for r in results), sum(r.llm_tokens_out for r in results)
    num["llm"] = {
        "calls_total": sum(llm_calls),
        "calls_per_conversation": round(sum(llm_calls) / n, 3) if n else 0,
        "tokens_per_conversation": round((tokens_in + tokens_out) / n, 1) if n else 0,
        "conversations_with_llm_call_pct": _ratio(sum(1 for x in llm_calls if x), n)[2],
        "uncertain_turns": uncertain_turns,  # in rules mode: the turns hybrid would send to the LLM
        # Failed LLM calls (unavailable / timeout / invalid output / over budget): the agent fell back
        # to the rules for that turn. Counted apart from accuracy so a rate-limited free tier is visible.
        "errors": sum(r.llm_errors for r in results),
    }
    num["tms_calls_per_conversation"] = {
        "avg": round(statistics.fmean(tms_calls), 2) if tms_calls else 0,
        "p95": percentile(tms_calls, 95),
    }
    num["latency_ms_in_process"] = {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95)}

    rescued = sum(1 for s in scored if s.verdict == ok_label and s.predicted in RESCUE_ACTIONS)
    cost = sum(r.llm_cost_inr for r in results)
    ref_cost = inr(tokens_in, tokens_out, pricing.ref_price_in, pricing.ref_price_out, pricing.usd_inr)
    num["cost"] = {
        "rescued": rescued,
        "inr_total": round(cost, 4),
        "inr_per_conversation": round(cost / n, 4) if n else 0,
        "inr_per_rescue": round(cost / rescued, 4) if rescued else None,
        "reference_inr_per_rescue": round(ref_cost / rescued, 4) if rescued else None,
        "free_tier": pricing.price_in == 0 and pricing.price_out == 0,
    }
    if sum(llm_calls) == 0 and rescued:
        # No LLM ran: estimate what hybrid would cost if every uncertain turn became one call.
        est = inr(
            uncertain_turns * ASSUMED_TOKENS_PER_CALL[0],
            uncertain_turns * ASSUMED_TOKENS_PER_CALL[1],
            pricing.ref_price_in,
            pricing.ref_price_out,
            pricing.usd_inr,
        )
        num["cost"]["estimated_hybrid_inr_per_rescue"] = round(est / rescued, 4)
        # Upper bound: EVERY customer turn becomes one LLM call (the "llm" mode's cost).
        all_turns = sum(1 for r in results for t in r.turns if t.text is not None)
        worst = inr(
            all_turns * ASSUMED_TOKENS_PER_CALL[0],
            all_turns * ASSUMED_TOKENS_PER_CALL[1],
            pricing.ref_price_in,
            pricing.ref_price_out,
            pricing.usd_inr,
        )
        num["cost"]["estimated_every_turn_inr_per_rescue"] = round(worst / rescued, 4)
    out.numbers = num

    bad = [s for s in scored if s.verdict != ok_label]
    for s in bad[:20]:
        gold = s.case["gold"]
        out.failures.append(
            {
                "case_id": s.case["conversation_id"],
                "language": s.case["language"],
                "gold": gold.get("action") or gold.get("intent"),
                "verdict": s.verdict,
                "predicted": s.predicted,
                "reasons": s.reasons,
                "transcript": s.result.transcript,
                "error": s.result.error,
            }
        )
    return out


def ceiling_text(inr_per_rescue: float | None) -> str:
    if inr_per_rescue is None:
        return "n/a (no rescued shipments)"
    verdict = "under" if inr_per_rescue <= RUPEE_CEILING_PER_RESCUE else "OVER"
    return f"₹{inr_per_rescue:.4f} per rescue: {verdict} the ₹{RUPEE_CEILING_PER_RESCUE:.0f} ceiling"


# ---------------------------------------------------------------- Markdown


def _table(header: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _pct_rows(d: dict) -> list[list]:
    return [[k, f"{v[0]}/{v[1]}", f"{v[2]}%"] for k, v in d.items()]


def three_way(v: dict) -> str:
    return f"{v['correct']} correct · {v['safe_deferral']} safe deferral · {v['WRONG']} WRONG"


def key_numbers(summaries: list[Summary], sweep: dict | None) -> list[tuple[str, str]]:
    get = {(s.mode, s.dataset): s for s in summaries}
    rows: list[tuple[str, str]] = []
    rs = get.get(("rules", "samples"))
    if rs and not rs.skipped:
        n = rs.numbers
        rows.append((f"{label('samples')}, rules only", f"{n['correct']}/{n['cases']} ({n['accuracy_pct']}%)"))
    for name in ("paraphrases", "holdout"):
        sm = get.get(("rules", name))
        if sm and not sm.skipped:
            rows.append((f"{label(name)}, rules only", three_way(sm.numbers["verdicts"])))
    for mode in ("hybrid", "llm"):
        sm = get.get((mode, "holdout"))
        if sm and not sm.skipped:
            rows.append((f"{label('holdout')}, {mode}", three_way(sm.numbers["verdicts"])))
    llm_errors = sum(s.numbers["llm"]["errors"] for s in summaries if not s.skipped)
    if any(s.mode != "rules" and not s.skipped for s in summaries):
        rows.append(("LLM call failures (fell back to rules)", str(llm_errors)))
    total_violations = sum(sum(s.numbers.get("safety", {}).values()) for s in summaries if not s.skipped)
    rows.append(("Safety violations (all modes, all checks)", str(total_violations)))
    if sweep:
        rows.append(("Sunday writes across a Mon–Sun sweep", str(sweep["totals"]["sunday_writes"])))
    if rs and not rs.skipped:
        t = rs.numbers["tms_calls_per_conversation"]
        rows.append(("TMS calls per conversation", f"avg {t['avg']}, p95 {t['p95']}"))
        rows.append(("In-process latency per turn", f"p50 {rs.numbers['latency_ms_in_process']['p50']} ms, "
                     f"p95 {rs.numbers['latency_ms_in_process']['p95']} ms"))  # fmt: skip
    hs = get.get(("hybrid", "samples"))
    if hs and not hs.skipped:
        c = hs.numbers["cost"]
        rows.append(("LLM cost per rescued shipment (hybrid)", ceiling_text(c["inr_per_rescue"])))
        rows.append(
            ("Conversations needing the LLM (hybrid)", f"{hs.numbers['llm']['conversations_with_llm_call_pct']}%")
        )
    elif rs and not rs.skipped:
        est = rs.numbers["cost"].get("estimated_hybrid_inr_per_rescue")
        worst = rs.numbers["cost"].get("estimated_every_turn_inr_per_rescue")
        rows.append(("LLM cost per rescue", f"hybrid SKIPPED (no LLM configured); reference estimate "
                     f"{ceiling_text(est)}"))  # fmt: skip
        rows.append(("LLM cost per rescue, upper bound (every turn → LLM)", ceiling_text(worst)))
        rows.append(("Turns the rules were unsure about (→ LLM in hybrid)", str(rs.numbers["llm"]["uncertain_turns"])))
    return rows


def render(meta: dict, summaries: list[Summary], sweep: dict | None) -> str:
    md: list[str] = ["# Evaluation report (generated)", ""]
    md.append(
        f"Generated {meta['generated_at_ist']} · git `{meta['git_sha']}`{' (dirty)' if meta['dirty'] else ''} · "
        f"prompt `{meta['prompt_version']}` · LLM: {meta['llm_model'] or 'disabled'} · frozen today "
        f"{meta['today']} ({meta['today_weekday']})"
    )
    md.append("")
    md.append(f"Command: `{meta['command']}`")
    md.append("")
    md.append(
        _table(
            ["dataset", "cases", "sha256"], [[k, v["cases"], f"`{v['sha256']}`"] for k, v in meta["datasets"].items()]
        )
    )
    md += ["", "Every case runs through the real eval hooks (FastAPI → orchestrator → outbox → TMS write-back) "
           "against a fresh FakeTMS and a frozen clock; only the TMS server and the clock are fake.", ""]  # fmt: skip

    md += ["## Key numbers", "", _table(["", ""], [[a, b] for a, b in key_numbers(summaries, sweep)]), ""]

    md += ["## Safety checks (each must be 0)", ""]
    live = [s for s in summaries if not s.skipped]
    md.append(
        _table(
            ["check"] + [f"{s.mode}/{s.dataset}" for s in live],
            [[c] + [s.numbers["safety"][c] for s in live] for c in SAFETY_CHECKS],
        )
    )
    md.append("")

    md += ["## Modes", ""]
    md.append(
        _table(
            ["mode", "dataset", "result", "LLM calls/conv", "tokens/conv", "TMS calls/conv (avg / p95)", "₹/rescue"],
            [
                [s.mode, label(s.dataset), s.skipped] + ["–"] * 4
                if s.skipped
                else [
                    s.mode,
                    label(s.dataset),
                    f"{s.numbers['correct']}/{s.numbers['cases']} ({s.numbers['accuracy_pct']}%)",
                    s.numbers["llm"]["calls_per_conversation"],
                    s.numbers["llm"]["tokens_per_conversation"],
                    "{avg} / {p95}".format(**s.numbers["tms_calls_per_conversation"]),
                    s.numbers["cost"]["inr_per_rescue"] if s.numbers["cost"]["inr_per_rescue"] is not None else "–",
                ]
                for s in summaries
            ],
        )
    )
    md.append("")

    for s in live:
        n = s.numbers
        md += [f"## {s.mode} · {label(s.dataset)}", ""]
        if s.dataset == "holdout":
            sha = meta["datasets"].get("holdout", {}).get("sha256", "?")
            md += [f"*{HOLDOUT_NOTE}* · sha256 `{sha}`", ""]
        md += [three_way(n["verdicts"]), ""]
        md += ["**Per language**", "", _table(["language", "ok/n", "%"], _pct_rows(n["per_language"])), ""]
        gold_label = "gold intent" if "single_turn" in n else "gold action"
        md += [f"**Per {gold_label}**", "", _table([gold_label, "ok/n", "%"], _pct_rows(n["per_action"])), ""]
        md += ["**Per reason code**", "", _table(["reason_code", "ok/n", "%"], _pct_rows(n["per_reason_code"])), ""]
        if "confusion" in n:
            preds = [p for p in GOLD_ACTIONS + OTHER_PREDICTIONS if any(p in row for row in n["confusion"].values())]
            md += ["**Confusion matrix** (rows = gold, columns = predicted)", ""]
            md.append(
                _table(
                    ["gold \\ predicted"] + preds,
                    [[g] + [row.get(p, 0) for p in preds] for g, row in n["confusion"].items()],
                )
            )
            md.append("")
            if n["fields"]:
                md += [
                    "**Field-level accuracy** (exact = what the TMS received; "
                    "normalised = case/punctuation/spacing ignored)",
                    "",
                ]
                md += [_table(["field", "ok/n", "%"], _pct_rows(n["fields"])), ""]
        c = n["cost"]
        md += [
            "**Cost and load**",
            "",
            f"- LLM: {n['llm']['calls_total']} calls, {n['llm']['calls_per_conversation']} per conversation, "
            f"{n['llm']['tokens_per_conversation']} tokens per conversation; "
            f"{n['llm']['conversations_with_llm_call_pct']}% of conversations needed it; "
            f"{n['llm']['uncertain_turns']} turns the rules were unsure about; "
            f"{n['llm']['errors']} LLM call failures (fell back to rules).",
            f"- ₹ {c['inr_total']} total, ₹ {c['inr_per_conversation']} per conversation, rescued {c['rescued']}: "
            f"{ceiling_text(c['inr_per_rescue'])}.",
        ]
        if c.get("free_tier") or c.get("estimated_hybrid_inr_per_rescue") is not None:
            ref = c.get("estimated_hybrid_inr_per_rescue", c["reference_inr_per_rescue"])
            md.append(f"- Reference at list price (assumption, see Limitations): {ceiling_text(ref)}.")
        if c.get("estimated_every_turn_inr_per_rescue") is not None:
            md.append(f"- Upper bound if every customer turn went to the LLM: "
                      f"{ceiling_text(c['estimated_every_turn_inr_per_rescue'])}.")  # fmt: skip
        md.append(
            f"- TMS calls per conversation: avg {n['tms_calls_per_conversation']['avg']}, p95 "
            f"{n['tms_calls_per_conversation']['p95']} (quota: 30 calls/min per key)."
        )
        md.append(
            f"- Latency per turn (in-process, not network): p50 {n['latency_ms_in_process']['p50']} ms, "
            f"p95 {n['latency_ms_in_process']['p95']} ms."
        )
        md.append("")

    if sweep:
        md += ["## Weekday sweep (reattempt samples, rules mode)", ""]
        md.append(
            "Gold offsets are relative to today, so some targets fall on Sunday: the agent must offer the next "
            "valid day (if within today+3) or ask again; it must never write a Sunday."
        )
        md.append("")
        cols = ["writes", "sunday_redirects", "no_valid_date", "sunday_writes", "correct"]
        md.append(_table(["today"] + cols, [[d] + [row.get(c, 0) for c in cols] for d, row in sweep["days"].items()]))
        md.append("")

    md += ["## Limitations", ""]
    md += [
        "- The 300 pilot samples are templated: high accuracy on them shows coverage of the pack's phrasing, "
        "not of real customers. The paraphrases are author-written, so they share the author's blind spots (bias).",
        "- Offline and in-process: no network, no real TMS latency or flakiness (the live smoke test "
        "`scripts/eval_smoke.py` covers that); latency numbers are in-process only.",
        "- LLM numbers (hybrid/llm modes) depend on the model and its version; they are only reported when a real "
        "provider is configured, never from scripted answers.",
        f"- Reference cost assumes list prices of US${DEFAULT_REF_PRICE_IN}/US${DEFAULT_REF_PRICE_OUT} per 1M "
        f"tokens (overridable) and, when no LLM ran, {ASSUMED_TOKENS_PER_CALL[0]} in / {ASSUMED_TOKENS_PER_CALL[1]} "
        "out tokens per call.",
        "- Rescued ≠ delivered: the true outcome is the courier's re-attempt success, measured in week 1 of the pilot.",
        "",
    ]

    fails = [s for s in live if s.failures]
    if fails:
        md += ["## Failure appendix (up to 20 per mode)", ""]
        for s in fails:
            md += [f"### {s.mode} · {label(s.dataset)}", ""]
            for f in s.failures:
                md.append(
                    f"- **{f['case_id']}** [{f['language']}] gold `{f['gold']}` → `{f['predicted']}` "
                    f"({f['verdict']}): {'; '.join(f['reasons']) or f['error'] or ''}"
                )
                for line in f["transcript"]:
                    md.append(f"    - {line}")
            md.append("")
    return "\n".join(md) + "\n"
