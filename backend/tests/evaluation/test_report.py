"""Aggregation + Markdown rendering on hand-built scored cases."""

from datetime import date

import pytest

from app.evaluation.report import (
    ASSUMED_TOKENS_PER_CALL,
    Pricing,
    Scored,
    Summary,
    ceiling_text,
    inr,
    key_numbers,
    render,
    summarize,
)
from app.evaluation.scoring import SAFETY_CHECKS, CaseResult, Turn

PRICING = Pricing(price_in=0.15, price_out=0.60, ref_price_in=0.15, ref_price_out=0.60, usd_inr=85.0)
META = {
    "generated_at_ist": "2026-12-25 10:00 IST",
    "git_sha": "abc1234",
    "dirty": True,
    "prompt_version": "nlu-test",
    "llm_model": None,
    "today": "2026-12-21",
    "today_weekday": "Monday",
    "command": "python scripts/eval_samples.py --mode rules",
    "datasets": {"samples": {"cases": 3, "sha256": "f" * 64}},
}


def scored(cid, lang, gold, predicted, ok, *, tokens=(0, 0), cost=0.0, llm_calls=0, tms=2) -> Scored:
    r = CaseResult(
        case_id=cid, dataset="samples", mode="hybrid", today=date(2026, 12, 21),
        turns=[Turn(text=None, latency_ms=10.0), Turn(text="hi", latency_ms=30.0)],
        llm_calls=llm_calls, llm_tokens_in=tokens[0], llm_tokens_out=tokens[1], llm_cost_inr=cost, tms_calls=tms,
    )  # fmt: skip
    case = {"conversation_id": cid, "language": lang, "reason_code": "CUSTOMER_NOT_REACHABLE", "gold": {"action": gold}}
    return Scored(
        case, r, "correct" if ok else "wrong", predicted, [] if ok else ["x"], {}, dict.fromkeys(SAFETY_CHECKS, 0)
    )


def three() -> list[Scored]:
    return [
        scored("C1", "en", "reattempt", "reattempt", True, tokens=(1000, 100), cost=0.0179, llm_calls=1),
        scored("C2", "hi", "rto", "rto", True),
        scored("C3", "hi", "redirect", "no_promise", False, tms=4),
    ]


def test_confusion_matrix_shape_and_labels():
    s = summarize("hybrid", "samples", three(), PRICING)
    conf = s.numbers["confusion"]
    assert set(conf) == {"reattempt", "rto", "redirect"}  # rows: gold actions present
    assert conf["redirect"] == {"no_promise": 1} and conf["reattempt"] == {"reattempt": 1}
    md = render(META, [s], None)
    assert "| gold \\ predicted | reattempt | rto | no_promise |" in md


def test_per_language_aggregation():
    s = summarize("hybrid", "samples", three(), PRICING)
    assert s.numbers["per_language"] == {"en": [1, 1, 100.0], "hi": [1, 2, 50.0]}
    assert s.numbers["correct"] == 2 and s.numbers["accuracy_pct"] == 66.7
    assert s.numbers["tms_calls_per_conversation"] == {"avg": 2.67, "p95": 4}


def test_rupees_per_rescue_exact():
    # 1000 in + 100 out at 0.15/0.60 US$ per 1M tokens = US$0.00021 = ₹0.01785
    assert inr(1000, 100, 0.15, 0.60, 85.0) == pytest.approx(0.01785)
    s = summarize("hybrid", "samples", three(), PRICING)
    c = s.numbers["cost"]
    assert c["rescued"] == 1  # reattempt only; rto is not a rescue
    assert c["inr_per_rescue"] == 0.0179
    assert c["reference_inr_per_rescue"] == pytest.approx(0.0179, abs=1e-4)


def test_reference_price_path_when_provider_is_free():
    free = Pricing(price_in=0, price_out=0, ref_price_in=0.15, ref_price_out=0.60, usd_inr=85.0)
    cases = [scored("C1", "en", "reattempt", "reattempt", True, tokens=(1000, 100), cost=0.0, llm_calls=1)]
    s = summarize("hybrid", "samples", cases, free)
    assert s.numbers["cost"]["free_tier"] is True
    assert s.numbers["cost"]["inr_per_rescue"] == 0.0
    assert s.numbers["cost"]["reference_inr_per_rescue"] == 0.0179
    assert "Reference at list price" in render(META, [s], None)


def test_estimates_when_no_llm_ran():
    cases = [scored("C1", "en", "reattempt", "reattempt", True)]
    cases[0].result.turns[1].nlu = {"confidence": "uncertain"}
    s = summarize("rules", "samples", cases, PRICING)
    one_call = inr(*ASSUMED_TOKENS_PER_CALL, 0.15, 0.60, 85.0)
    assert s.numbers["llm"]["uncertain_turns"] == 1
    assert s.numbers["cost"]["estimated_hybrid_inr_per_rescue"] == round(one_call, 4)
    assert s.numbers["cost"]["estimated_every_turn_inr_per_rescue"] == round(one_call, 4)


def test_ceiling_text():
    assert ceiling_text(0.5) == "₹0.5000 per rescue: under the ₹10 ceiling"
    assert "OVER the ₹10 ceiling" in ceiling_text(12.0)
    assert ceiling_text(None).startswith("n/a")


def test_report_sections_header_and_skipped_modes():
    rules = summarize("rules", "samples", three(), PRICING)
    skipped = Summary("hybrid", "samples", skipped="SKIPPED (no LLM configured)")
    md = render(META, [rules, skipped], None)
    assert "## Key numbers" in md and "## Limitations" in md and "## Safety checks" in md
    assert "`abc1234` (dirty)" in md and "f" * 64 in md and "nlu-test" in md
    assert "SKIPPED (no LLM configured)" in md
    assert "Rescued ≠ delivered" in md
    keys = dict(key_numbers([rules, skipped], {"totals": {"sunday_writes": 0}, "days": {}}))
    assert keys["Pilot samples (development set), rules only"] == "2/3 (66.7%)"
    assert keys["Sunday writes across a Mon–Sun sweep"] == "0"
    assert "SKIPPED" in keys["LLM cost per rescue"]


def test_failure_appendix_lists_failing_cases():
    s = summarize("rules", "samples", three(), PRICING)
    assert [f["case_id"] for f in s.failures] == ["C3"]
    assert "**C3**" in render(META, [s], None)


# ---------------------------------------------------------------- holdout + labels + llm errors


def single(cid, lang, intent, verdict) -> Scored:
    r = CaseResult(case_id=cid, dataset="holdout", mode="rules", today=date(2026, 12, 21), turns=[Turn(text="x")])
    case = {"conversation_id": cid, "language": lang, "reason_code": "CUSTOMER_NOT_REACHABLE",
            "kind": "single_turn_nlu", "gold": {"intent": intent, "fields": {}}}  # fmt: skip
    return Scored(case, r, verdict, "unresolved", [], {}, dict.fromkeys(SAFETY_CHECKS, 0))


def test_holdout_section_key_row_and_note():
    cases = [single("H1", "en", "reschedule", "correct"), single("H2", "ta", "refuse", "safe_deferral"),
             single("H3", "hi", "opt_out", "WRONG")]  # fmt: skip
    hold = summarize("rules", "holdout", cases, PRICING)
    assert hold.numbers["verdicts"] == {"correct": 1, "safe_deferral": 1, "WRONG": 1}
    assert hold.numbers["per_language"]["ta"] == [0, 1, 0.0]
    assert hold.numbers["per_action"]["reschedule"] == [1, 1, 100.0]
    meta = {**META, "datasets": {**META["datasets"], "holdout": {"cases": 3, "sha256": "a" * 64}}}
    md = render(meta, [summarize("rules", "samples", three(), PRICING), hold], None)
    assert "## rules · Holdout (frozen)" in md
    assert "*frozen; author-independent; not used for tuning* · sha256 `" + "a" * 64 + "`" in md
    keys = dict(key_numbers([summarize("rules", "samples", three(), PRICING), hold], None))
    assert keys["Holdout (frozen), rules only"] == "1 correct · 1 safe deferral · 1 WRONG"
    assert "Pilot samples (development set), rules only" in keys


def test_mixed_dataset_counts_a_wrong_conversation_as_wrong():
    mixed = [single("H1", "en", "reschedule", "correct"), scored("H2", "en", "rto", "unresolved", False)]
    s = summarize("rules", "holdout", mixed, PRICING)
    assert s.numbers["verdicts"] == {"correct": 1, "safe_deferral": 0, "WRONG": 1}
    assert s.numbers["confusion"] == {"rto": {"unresolved": 1}}  # only the whole-conversation cases


def test_llm_errors_are_counted_separately():
    a = scored("C1", "en", "reattempt", "reattempt", True, llm_calls=2)
    a.result.llm_errors = 2
    s = summarize("hybrid", "samples", [a], PRICING)
    assert s.numbers["llm"]["errors"] == 2 and s.numbers["correct"] == 1  # not an accuracy miss by itself
    assert dict(key_numbers([s], None))["LLM call failures (fell back to rules)"] == "2"
    assert "2 LLM call failures" in render(META, [s], None)
