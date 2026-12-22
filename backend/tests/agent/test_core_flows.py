"""Scenario tests: drive step() through whole conversations with the test shell (harness.run)."""

from datetime import date

import pytest

from app.agent.core import step
from app.agent.types import (
    ConversationState as S,
)
from app.agent.types import (
    ConvState,
    CustomerMessage,
    OperatorTakeover,
    ReminderDue,
    WriteSucceeded,
)
from tests.agent.harness import ctx_for, run

MON = date(2026, 12, 21)
THU = date(2026, 12, 24)
FRI = date(2026, 12, 25)

YES = {"en": "Yes, correct", "hinglish": "Haan sahi hai", "hi": "हाँ, सही है", "ta": "ஆம், சரி"}
REATTEMPT = {
    "en": "Please come tomorrow evening.",
    "hinglish": "kal shaam ko bhej do",
    "hi": "कल शाम को भेज दीजिए।",
    "ta": "நாளை மாலை வாருங்கள்.",
}
ADDRESS = {
    "en": "The address is wrong. It is Flat 302, Shanti Apartments, near SBI ATM, pincode 560038",
    "hinglish": "Address galat hai. Flat 302, Shanti Apartments, SBI ATM ke paas, pincode 560038",
    "hi": "पता गलत है। Flat 302, Shanti Apartments, SBI ATM के पास, पिनकोड 560038",
    "ta": "முகவரி தவறு. Flat 302, Shanti Apartments, SBI ATM அருகில், பின்கோடு 560038",
}
PREPAID = {
    "en": "Send me a UPI link, I will pay now",
    "hinglish": "Cash nahi tha. Online pay kar sakta hoon kya?",
    "hi": "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?",
    "ta": "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?",
}
RTO = {
    "en": "I don't want it anymore, return it",
    "hinglish": "Nahi chahiye ab, wapas le jao",
    "hi": "अब नहीं चाहिए, वापस ले जाइए।",
    "ta": "இனி வேண்டாம், திருப்பி அனுப்புங்கள்.",
}


# ---------------- happy paths, every action x every language ----------------
@pytest.mark.parametrize("lang", list(YES))
def test_reattempt_happy_path(lang):
    r = run(ctx_for(preferred_language=lang), [REATTEMPT[lang], YES[lang]], MON)
    assert [(w.action, w.payload["date"], w.payload["slot"]) for w in r.writes] == [
        ("reattempt", "2026-12-22", "evening")
    ]
    assert r.template_ids == ["opening_not_reachable", "confirm_reattempt", "done_reattempt"]
    assert r.conv.state == S.RESOLVED
    assert {r.lang for r in r.replies} == {lang}


@pytest.mark.parametrize("lang", list(YES))
def test_address_happy_path(lang):
    ctx = ctx_for(reason_code="ADDRESS_ISSUE", courier_remark="Pincode mismatch", preferred_language=lang)
    r = run(ctx, [ADDRESS[lang], YES[lang]], MON)
    assert [w.payload for w in r.writes] == [
        {"line1": "Flat 302, Shanti Apartments", "landmark": "SBI ATM", "city": "Pune", "pincode": "560038"}
    ]
    assert r.pincode_checks == ["560038"]
    assert r.template_ids[-2:] == ["confirm_address", "done_address"]


@pytest.mark.parametrize("lang", list(YES))
def test_prepaid_happy_path(lang):
    r = run(ctx_for(reason_code="COD_NOT_READY", preferred_language=lang), [PREPAID[lang], YES[lang]], MON)
    assert [(w.action, w.payload) for w in r.writes] == [("prepaid", {})]
    assert r.template_ids[-1] == "done_prepaid"
    assert "http" not in r.texts[-1]


@pytest.mark.parametrize("lang", list(YES))
def test_rto_happy_path(lang):
    r = run(ctx_for(reason_code="CUSTOMER_REFUSED", preferred_language=lang), [RTO[lang], YES[lang]], MON)
    assert [(w.action, w.payload) for w in r.writes] == [("rto", {"reason": "customer_refused"})]
    assert r.conv.state == S.CLOSED_REFUSED


def test_not_ordered_gets_the_gentle_family_check_then_rto():
    r = run(ctx_for(reason_code="CUSTOMER_REFUSED"), ["I never ordered this. Cancel it.", "Yes, correct"], MON)
    assert "confirm_rto_not_ordered" in r.template_ids
    assert [w.payload for w in r.writes] == [{"reason": "not_ordered"}]


@pytest.mark.parametrize("lang", list(YES))
def test_opt_out_happy_path(lang):
    r = run(ctx_for(preferred_language=lang), ["STOP", "hello?", "kal shaam"], MON)
    assert [w.action for w in r.writes] == ["opt_out"]
    assert r.optouts == 1
    assert r.template_ids == ["opening_not_reachable", "optout_ack"]  # exactly one reply after STOP
    assert r.replies[-1].lang == lang  # "STOP" doesn't change the language
    assert r.conv.state == S.OPTED_OUT


# ---------------- writes only after "yes" ----------------
def test_no_write_before_confirmation_and_done_reply_comes_after_write():
    ctx = ctx_for()
    conv = step(ctx, ConvState(), _start(), MON).conv
    res = step(ctx, conv, CustomerMessage("tomorrow evening please"), MON)
    assert not [c for c in res.commands if type(c).__name__ == "QueueWrite"]
    res = step(ctx, res.conv, CustomerMessage("yes"), MON)
    kinds = [type(c).__name__ for c in res.commands]
    assert "QueueWrite" in kinds and "SendReply" not in kinds  # no reply until the write lands
    assert res.conv.state == S.WRITING
    done = step(ctx, res.conv, WriteSucceeded("reattempt"), MON)
    assert [c.template_id for c in done.commands if type(c).__name__ == "SendReply"] == ["done_reattempt"]


def _start():
    from app.agent.types import Start

    return Start()


# ---------------- Sunday & window ----------------
def test_sunday_parso_on_friday_offers_monday():
    r = run(ctx_for(preferred_language="hinglish"), ["parso shaam", "haan"], FRI)
    assert "date_sunday_offer" in r.template_ids
    assert "Somvaar, 28 Dec" in r.texts[1]
    assert [(w.payload["date"], w.payload["slot"]) for w in r.writes] == [("2026-12-28", "evening")]
    assert "validation_failed" in r.events


def test_parso_on_thursday_is_saturday_and_fine():
    r = run(ctx_for(), ["parso shaam", "yes"], THU)
    assert [w.payload["date"] for w in r.writes] == ["2026-12-26"]


def test_next_week_lists_valid_dates_and_never_writes():
    r = run(ctx_for(), ["next week evening please"], THU)
    assert r.template_ids[-1] == "date_out_of_window"
    assert "Thu, 24 Dec" in r.texts[-1] and "27 Dec" not in r.texts[-1]
    assert r.writes == []


# ---------------- pincodes ----------------
def test_invalid_pincode_then_correction_merges_and_never_sends_the_bad_one():
    ctx = ctx_for(reason_code="ADDRESS_ISSUE")
    turns = [
        "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102",
        "Sorry, 411021 hai",
        "Haan sahi hai",
    ]
    r = run(ctx, turns, MON)
    assert "41102" not in r.pincode_checks
    assert r.pincode_checks == ["411021"]
    assert [w.payload for w in r.writes] == [
        {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM", "city": "Pune", "pincode": "411021"}
    ]
    assert r.conv.collected.rejected_pincodes == ("41102",)


def test_unserviceable_pincode_asks_again_without_writing():
    ctx = ctx_for(reason_code="ADDRESS_ISSUE")
    r = run(
        ctx, ["The address is wrong. It is House 14, near Temple, pincode 999999"], MON, pincode_service=lambda p: False
    )
    assert r.template_ids[-1] == "pincode_unserviceable"
    assert r.writes == []


def test_landmark_asked_once_then_proceeds_without_one():
    ctx = ctx_for(reason_code="ADDRESS_ISSUE")
    r = run(ctx, ["The address is wrong. It is House 14, 2nd Cross, pincode 560038", "no", "yes"], MON)
    assert r.template_ids.count("ask_landmark") == 1
    assert [w.payload["landmark"] for w in r.writes] == [None]


# ---------------- abuse / stop / promise / off-topic ----------------
def test_abuse_one_reply_no_write_then_silence():
    r = run(ctx_for(), ["You people are useless idiots, stop wasting my time", "hello??", "kal shaam"], MON)
    assert r.template_ids == ["opening_not_reachable", "abuse_close"]
    assert r.writes == [] and r.handoffs == ["abuse"]
    assert r.conv.state == S.CLOSED_ABUSE
    assert "Dellivery NDR desk" in r.texts[-1]


def test_promise_ask_declines_and_conversation_continues():
    r = run(ctx_for(), ["Discount do toh le lunga", "ok kal shaam", "haan"], MON)
    assert r.template_ids[1] == "no_promise"
    assert [w.action for w in r.writes] == ["reattempt"]


def test_off_topic_three_times_hands_off():
    r = run(ctx_for(), ["Aaj match kaun jeeta?", "What is the cricket score today?", "recommend a phone?"], MON)
    assert r.template_ids[1:] == ["redirect", "redirect", "handoff_no_reply"]
    assert r.handoffs == ["off_topic"] and r.writes == []


def test_redirect_re_asks_the_current_question():
    r = run(ctx_for(), ["Aaj match kaun jeeta?"], MON)
    assert "subah, dopahar ya shaam" in r.texts[-1]  # re-asked, in the customer's Hinglish


def test_confirm_no_then_correction():
    r = run(ctx_for(), ["tomorrow evening", "no", "make it morning", "yes"], MON)
    assert r.template_ids[2] == "ask_what_to_change"
    assert [w.payload["slot"] for w in r.writes] == ["morning"]


def test_no_with_correction_reconfirms_directly():
    r = run(ctx_for(), ["tomorrow evening", "no, make it morning", "yes"], MON)
    assert r.template_ids[1:3] == ["confirm_reattempt", "confirm_reattempt"]
    assert [w.payload["slot"] for w in r.writes] == ["morning"]


# ---------------- reminders, human mode, write failures ----------------
def test_one_reminder_then_handoff_and_silence():
    r = run(ctx_for(), [ReminderDue(), ReminderDue(), ReminderDue()], MON)
    assert r.template_ids == ["opening_not_reachable", "reminder"]
    assert r.handoffs == ["no_reply"] and r.writes == []
    assert r.conv.state == S.NO_RESPONSE


def test_human_mode_agent_stays_silent():
    r = run(ctx_for(), [OperatorTakeover(), "kal shaam", "yes"], MON)
    assert r.template_ids == ["opening_not_reachable", "human_takeover_notice"]
    assert r.writes == []


def test_write_failed_hands_off():
    r = run(ctx_for(), ["tomorrow evening", "yes"], MON, write_result="fail")
    assert r.template_ids[-1] == "write_failed_handoff"
    assert r.handoffs == ["write_failed"] and r.conv.state == S.HUMAN


def test_ambiguous_write_stays_writing_silently():
    r = run(ctx_for(), ["tomorrow evening", "yes"], MON, write_result="ambiguous")
    assert r.template_ids[-1] == "confirm_reattempt"
    assert r.conv.state == S.WRITING


# ---------------- after resolution ----------------
def test_one_modification_after_resolved_then_no_more_writes():
    r = run(
        ctx_for(), ["tomorrow evening", "yes", "actually make it morning", "yes", "evening again please", "yes"], MON
    )
    assert [w.payload["slot"] for w in r.writes] == ["evening", "morning"]  # no third write
    assert "already_resolved" in r.template_ids
    assert "modification_limit" in r.handoffs
