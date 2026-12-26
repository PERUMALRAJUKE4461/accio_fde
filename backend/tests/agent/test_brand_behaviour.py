"""Per-brand config that changes behaviour: tone, languages, allowed_actions (G2)."""

from datetime import date

import pytest

from app.agent import templates as T
from app.agent.core import step
from app.agent.types import ConvState, Start
from tests.agent.harness import ctx_for, run

MON = date(2026, 12, 21)


def _opening_text(ctx) -> str:
    res = step(ctx, ConvState(), Start(), MON)
    reply = next(c for c in res.commands if type(c).__name__ == "SendReply")
    return T.render(reply.template_id, reply.lang, reply.params, tone=ctx.tone)


def test_tone_changes_the_rendered_opening():
    friendly = _opening_text(ctx_for(tone="friendly"))
    formal = _opening_text(ctx_for(tone="formal"))
    assert friendly.startswith("Hi, Dellivery here") and formal.startswith("Good day.")
    assert friendly != formal


# ---------------- languages ----------------
def test_opening_falls_back_to_english_when_the_brand_has_no_tamil():
    res = step(ctx_for(preferred_language="ta", languages=("en", "hi")), ConvState(), Start(), MON)
    assert res.conv.lang == "en"
    assert any(getattr(c, "type", None) == "language_fallback" for c in res.commands)


def test_opening_falls_back_to_the_first_language_when_english_is_not_allowed():
    res = step(ctx_for(preferred_language="ta", languages=("hi", "hinglish")), ConvState(), Start(), MON)
    assert res.conv.lang == "hi"


def test_customer_writing_a_disallowed_language_gets_replies_in_an_allowed_one():
    ctx = ctx_for(preferred_language="en", languages=("en", "hinglish"))
    r = run(ctx, ["நாளை மாலை வாருங்கள்."], MON)
    assert {x.lang for x in r.replies} == {"en"}
    assert "language_fallback" in r.events


def test_allowed_language_is_kept_with_no_fallback_event():
    r = run(ctx_for(preferred_language="hi", languages=("en", "hi")), ["कल शाम को भेज दीजिए।"], MON)
    assert {x.lang for x in r.replies} == {"hi"} and "language_fallback" not in r.events


# ---------------- allowed_actions ----------------
def test_cod_opening_never_offers_prepaid_when_prepaid_is_not_allowed():
    actions = frozenset({"reattempt", "address_update", "rto", "opt_out"})
    r = run(ctx_for(reason_code="COD_NOT_READY", allowed_actions=actions), ["UPI link bhej do", "yes"], MON)
    assert r.template_ids[0] == "opening_cod_later_slot"
    assert "confirm_prepaid" not in r.template_ids and "offer_prepaid" not in r.template_ids
    assert not [w for w in r.writes if w.action == "prepaid"]


@pytest.mark.parametrize(
    "missing, reason_code, text",
    [
        ("reattempt", "CUSTOMER_NOT_REACHABLE", "kal shaam"),
        ("address_update", "ADDRESS_ISSUE", "Flat 302, Shanti Apartments, near SBI ATM, pincode 560038"),
        ("rto", "CUSTOMER_REFUSED", "Nahi chahiye ab, wapas le jao"),
    ],
)
def test_a_disallowed_action_is_never_written_and_goes_to_a_human(missing, reason_code, text):
    actions = frozenset({"reattempt", "address_update", "prepaid", "rto", "opt_out"}) - {missing}
    r = run(ctx_for(reason_code=reason_code, allowed_actions=actions), [text, "yes"], MON)
    assert not [w for w in r.writes if w.action == missing]
    assert "handed_to_ops" in r.events
