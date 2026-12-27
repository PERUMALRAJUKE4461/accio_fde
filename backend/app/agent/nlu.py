"""NLU = deterministic rules first, LLM only when the rules are unsure, then a strict merge.

The LLM only interprets. It returns structured NLU on masked text. It never writes
customer-facing text and never triggers a TMS write without the confirm step.

Merge policy (rules were 'uncertain', the LLM answered):
| situation                                          | result                                          |
|----------------------------------------------------|-------------------------------------------------|
| rules 'certain'                                    | rules as-is; NO LLM call (₹0, no text leaves)   |
| LLM unavailable / over budget / invalid output     | rules result (core asks / clarifies)            |
| LLM confidence < 0.6                               | unclear                                         |
| LLM intent opt_out, rules found no explicit STOP   | confirm_optout_needed (ask them to send STOP)   |
| field in both, values differ                       | field cleared → core asks for it again          |
| field in one only                                  | that value                                      |
| any write-bearing intent                           | still needs the customer's yes in core          |
| LLM value not traceable to the customer's text     | dropped (pincodes must appear in the message)   |
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from app.agent.dates import SLOTS, valid_reattempt_dates
from app.agent.nlu_rules import parse
from app.agent.normalize import light
from app.agent.types import LANGS, ConvState, Intent, NDRContext, NLUResult
from app.config import Settings
from app.llm.cost import cost_inr
from app.llm.prompts import JSON_SCHEMA, LLM_INTENTS, PROMPT_VERSION, WEEKDAYS, build_messages, context_block
from app.llm.provider import LLMProvider, LLMUnavailable
from app.safety.pii import PIIVault, detokenize, has_placeholder, has_token, mask_for_storage, tokenize

log = logging.getLogger("app.agent.nlu")

MIN_LLM_CONFIDENCE = 0.6
NLU_MODES = ("hybrid", "rules", "llm")
_PINCODE = re.compile(r"^[1-9]\d{5}$")
_MERGED_FIELDS = ("day_offset", "slot", "line1", "landmark", "pincode", "invalid_pincode")


@dataclass(frozen=True)
class LLMUsage:
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_inr: Decimal = Decimal("0")
    model: str | None = None
    prompt_version: str = PROMPT_VERSION
    error: str | None = None  # "disabled" | "over_budget" | "unavailable" | "invalid_output"
    placeholder_leak: bool = False  # invalid_output because a field still held "[NUM]"-style text


async def interpret(
    text: str,
    conv: ConvState,
    ctx: NDRContext,
    today: date,
    *,
    llm: LLMProvider | None,
    llm_allowed: bool,
    customer_name: str | None,
    settings: Settings,
    nlu_mode: str = "hybrid",
) -> tuple[NLUResult, LLMUsage | None]:
    """Returns (nlu, usage). usage is None when the LLM was not needed at all.

    nlu_mode exists for the offline evaluation (Module 9) to compare NLU quality; production
    always runs "hybrid":
      hybrid: rules first, the LLM only when the rules are unsure (the merge table above).
      rules:  never call the LLM; an unsure parse takes the unclear/clarify path.
      llm:    the LLM interprets EVERY message, except an explicit STOP, which stays a
              deterministic hard rule. Core still demands the confirm step before any write.
    """
    if nlu_mode not in NLU_MODES:
        raise ValueError(f"unknown nlu_mode {nlu_mode!r}")
    rules = parse(text, conv, ctx, today)
    if nlu_mode == "rules":
        return rules, None
    llm_only = nlu_mode == "llm"
    if llm_only and rules.intent == Intent.OPT_OUT and rules.confidence == "certain":
        return rules, None  # strict STOP is never left to a model (PLAN §1b trap 1)
    if rules.confidence == "certain" and not llm_only:
        return rules, None  # ₹0 and no PII leaves the server
    if llm is None:
        return rules, LLMUsage(error="disabled")
    if not llm_allowed:
        log.warning("llm_daily_budget_exceeded")
        return rules, LLMUsage(error="over_budget")

    masked, vault = tokenize(text, customer_name=customer_name, awb=ctx.awb)
    c = conv.collected
    collected = {
        "date": c.date.isoformat() if c.date else None,
        "slot": c.slot,
        "line1": mask_for_storage(c.line1, customer_name=customer_name, awb=ctx.awb) if c.line1 else None,
        "landmark": c.landmark,
        "pincode": "[PIN]" if c.pincode else None,
    }
    context = context_block(
        reason_code=ctx.reason_code,
        courier_remark=ctx.courier_remark,
        state=str(conv.state),
        waiting_for=conv.asking,
        collected=collected,
        today=today,
        language=conv.lang,
    )
    try:
        resp = await llm.extract(build_messages(masked, context), JSON_SCHEMA)
    except LLMUnavailable as exc:
        log.warning("llm_unavailable", extra={"fields": {"error": str(exc)[:200]}})
        return rules, LLMUsage(calls=1, model=llm.model, error="unavailable")

    usage = LLMUsage(
        calls=1,
        tokens_in=resp.tokens_in,
        tokens_out=resp.tokens_out,
        cost_inr=cost_inr(resp.tokens_in, resp.tokens_out, settings),
        model=llm.model,
    )
    if leaked_placeholder(resp.data, vault):
        # e.g. line1 "Flat [NUM], Sector [NUM]": the model echoed a placeholder we never issued.
        # Trust nothing from this reply; the rules result (usually "uncertain" → re-ask) stands.
        log.warning("llm_placeholder_leak")
        return rules, replace(usage, error="invalid_output", placeholder_leak=True)
    llm_nlu = to_nlu(resp.data, vault, text, today)
    if llm_nlu is None:
        return rules, replace(usage, error="invalid_output")
    if llm_only:
        # The model's reading alone (that is what this mode measures), with the one hard rule the
        # merge also applies: a model-only opt-out asks the customer to send STOP.
        if llm_nlu.intent == Intent.OPT_OUT:
            llm_nlu = replace(llm_nlu, intent=Intent.CONFIRM_OPTOUT_NEEDED)
        return llm_nlu, usage
    return merge(rules, llm_nlu), usage


def _text_field(value: object, vault: PIIVault) -> str | None:
    if not isinstance(value, str):
        return None
    value = detokenize(value, vault).strip().strip(",").strip()
    # A token we never issued means the model invented or mangled one: drop the field.
    return None if not value or has_token(value) else value


_FREE_TEXT_FIELDS = ("line1", "landmark", "pincode", "invalid_pincode")


def leaked_placeholder(data: dict, vault: PIIVault) -> bool:
    """True if any free-text field still holds a placeholder AFTER detokenize (unknown or invented)."""
    return any(isinstance(data.get(k), str) and has_placeholder(detokenize(data[k], vault)) for k in _FREE_TEXT_FIELDS)


def to_nlu(data: dict, vault: PIIVault, original: str, today: date) -> NLUResult | None:
    """Validate + detokenize the LLM's JSON. None = unusable output (treated like an outage)."""
    intent = data.get("intent")
    if intent not in LLM_INTENTS:
        return None
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        return None
    if confidence < MIN_LLM_CONFIDENCE:
        return NLUResult(intent=Intent.UNCLEAR, confidence="uncertain", source="llm")

    offset = data.get("day_offset")
    offset = offset if isinstance(offset, int) and not isinstance(offset, bool) and 0 <= offset <= 3 else None
    weekday = data.get("weekday")
    if offset is None and weekday in WEEKDAYS:
        target = WEEKDAYS.index(weekday)
        in_window = [d for d in valid_reattempt_dates(today) if d.weekday() == target]
        # Outside the window ("Saturday" said on a Sunday): still pass the real date, so core
        # answers "date_out_of_window" instead of silently picking another day.
        offset = (in_window[0] - today).days if in_window else (target - today.weekday()) % 7 or 7

    original_digits = light(original)
    pincode = _text_field(data.get("pincode"), vault)
    if pincode and not (_PINCODE.match(pincode) and pincode in original_digits):
        pincode = None  # never invent or "fix" a pincode (PLAN §1b trap 4)
    invalid = _text_field(data.get("invalid_pincode"), vault)
    if invalid and not (invalid.isdigit() and invalid in original_digits):
        invalid = None

    slot = data.get("slot") if data.get("slot") in SLOTS else None
    lang = data.get("lang") if data.get("lang") in LANGS else None
    return NLUResult(
        intent=Intent(intent),
        day_offset=offset,
        slot=slot,
        line1=_text_field(data.get("line1"), vault),
        landmark=_text_field(data.get("landmark"), vault),
        pincode=pincode,
        invalid_pincode=invalid,
        lang=lang,
        confidence="certain",
        source="llm",
    )


def merge(rules: NLUResult, llm: NLUResult) -> NLUResult:
    if llm.intent == Intent.UNCLEAR and llm.confidence == "uncertain":
        return llm  # low-confidence LLM: unclear path (core re-asks, then hands off)
    intent = llm.intent
    if intent == Intent.OPT_OUT and rules.intent != Intent.OPT_OUT:
        intent = Intent.CONFIRM_OPTOUT_NEEDED
    values, conflicts = {}, []
    for name in _MERGED_FIELDS:
        r, m = getattr(rules, name), getattr(llm, name)
        if r is not None and m is not None and r != m:
            values[name] = None  # disagreement: ask the customer rather than guess
            conflicts.append(name)
        else:
            values[name] = r if r is not None else m
    return NLUResult(
        intent=intent,
        **values,
        lang=rules.lang or llm.lang,
        confidence="uncertain" if conflicts else "certain",
        source="merged",
        spans={"conflicts": conflicts} if conflicts else {},
    )
