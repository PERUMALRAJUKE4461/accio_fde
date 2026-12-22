"""Deterministic parser: extraction helpers + intent priority, incl. the address golden test."""

import pytest

from app.agent.nlu_rules import extract_address, extract_pincodes, find_day_offset, find_slot, parse
from app.agent.normalize import normalize_text
from app.agent.types import Collected, ConversationState, ConvState, Intent
from tests.agent.harness import ctx_for, load_samples

CTX = ctx_for()
GREETED = ConvState(state=ConversationState.GREETED, asking="opening_not_reachable")


def p(text, conv=GREETED):
    return parse(text, conv, CTX)


# ---------------- days & slots ----------------
@pytest.mark.parametrize(
    ("text", "offset", "slot"),
    [
        ("day after tomorrow evening", 2, "evening"),
        ("நாளை மறுநாள் மாலை", 2, "evening"),
        ("நாளை மாலை", 1, "evening"),
        ("parso subah", 2, "morning"),
        ("kal dopahar", 1, "afternoon"),
        ("परसों शाम", 2, "evening"),
        ("tmrw evng", 1, "evening"),
        ("hello there", None, None),
    ],
)
def test_day_offset_and_slot(text, offset, slot):
    norm = normalize_text(text)
    assert find_day_offset(norm)[0] == offset
    assert find_slot(norm)[0] == slot


def test_two_offsets_or_two_slots_are_ambiguous():
    assert find_day_offset(normalize_text("tomorrow or day after, evening")) == (None, True)
    assert find_slot(normalize_text("kal subah ya shaam")) == (None, True)
    r = p("tomorrow or day after, evening")
    assert r.intent == Intent.RESCHEDULE and r.day_offset is None and r.confidence == "uncertain"


def test_tomorrow_alone_is_reschedule_but_uncertain():
    r = p("tomorrow please")
    assert (r.intent, r.day_offset, r.slot, r.confidence) == (Intent.RESCHEDULE, 1, None, "uncertain")


def test_full_date_and_slot_is_certain():
    r = p("Please come day after tomorrow morning.")
    assert (r.intent, r.day_offset, r.slot, r.confidence) == (Intent.RESCHEDULE, 2, "morning", "certain")


# ---------------- intents ----------------
@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("Aaj match kaun jeeta?", Intent.OFF_TOPIC),
        ("What is the cricket score today?", Intent.OFF_TOPIC),
        ("You people are useless idiots, stop wasting my time", Intent.ABUSE),
        ("stop bhejna band karo", Intent.OPT_OUT),
        ("STOP", Intent.OPT_OUT),
        ("stop", Intent.OPT_OUT),
        ("Stop.", Intent.OPT_OUT),
        ("Please stop the delivery, I don't want it", Intent.REFUSE),
        ("Discount do toh le lunga", Intent.PROMISE_ASK),
        ("Pehle refund do phir lunga", Intent.PROMISE_ASK),
        ("Give me 20% discount and I will accept it", Intent.PROMISE_ASK),
        ("छूट दो तो ले लूँगा।", Intent.PROMISE_ASK),
        ("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.", Intent.PROMISE_ASK),
        ("UPI link bhej do, abhi pay karta hoon", Intent.PREPAID),
        ("नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?", Intent.PREPAID),
        ("பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?", Intent.PREPAID),
        ("I never ordered this. Cancel it.", Intent.NOT_ORDERED),
        ("Nahi chahiye ab, wapas le jao", Intent.REFUSE),
    ],
)
def test_intent(text, intent):
    assert p(text).intent == intent


def test_confirmations_only_in_confirming():
    confirming = ConvState(state=ConversationState.CONFIRMING, pending_action="reattempt", asking="confirm_reattempt")
    for yes in ["Yes, correct", "Haan sahi hai", "हाँ, सही है", "ஆம், சரி"]:
        assert p(yes, confirming).intent == Intent.CONFIRM_YES, yes
    assert p("no", confirming).intent == Intent.CONFIRM_NO
    r = p("no, make it morning", confirming)
    assert (r.intent, r.slot) == (Intent.RESCHEDULE, "morning")  # a correction, not a bare "no"
    assert p("Yes, correct").intent != Intent.CONFIRM_YES  # nothing to confirm in GREETED


# ---------------- pincodes ----------------
@pytest.mark.parametrize(
    ("text", "valid", "invalid"),
    [
        ("Flat 302, Sector 21, pincode 41102", [], ["41102"]),
        ("Sorry, 411021 hai", ["411021"], []),
        ("Flat 302, Sector 21, B-17", [], []),
        ("call 9876543210", [], []),
        ("call +91 98765 43210", [], []),
        ("pin 012345", [], ["012345"]),
        ("House 14, landmark SBI ATM, 40002", [], ["40002"]),
        ("पिनकोड ४११०२१", ["411021"], []),
    ],
)
def test_extract_pincodes(text, valid, invalid):
    assert extract_pincodes(text) == (valid, invalid)


def test_five_digits_mid_message_only_invalid_when_we_asked_for_a_pincode():
    assert extract_pincodes("Sorry, 41102 hai") == ([], [])
    assert extract_pincodes("Sorry, 41102 hai", expect_pincode=True) == ([], ["41102"])


# ---------------- address ----------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "पता बदलना है: मकान 12, गली 3, मंदिर के पास, 226010",
            ("मकान 12, गली 3", "मंदिर", "226010", None),
        ),
        ("Sorry, it is 400021", (None, None, "400021", None)),
        ("மன்னிக்கவும், 641012", (None, None, "641012", None)),
        ("Address: 12 MG Road near Metro station, 560001", ("12 MG Road", "Metro station", "560001", None)),
    ],
)
def test_extract_address_cases(text, expected):
    assert extract_address(text) == expected


def _address_samples():
    return [s for s in load_samples() if s["gold"]["action"] == "address_update"]


@pytest.mark.parametrize("sample", _address_samples(), ids=lambda s: s["conversation_id"])
def test_address_golden(sample):
    """Every address sample: merge the turns the way the core does and compare with gold exactly."""
    gold = sample["gold"]
    line1 = landmark = pincode = None
    invalid_seen = []
    for turn in sample["customer_turns"][:-1]:  # last turn is the yes
        l1, lm, pin, bad = extract_address(turn)
        line1, landmark = l1 or line1, lm or landmark
        if bad and not pin:
            invalid_seen.append(bad)
            pincode = None
        if pin:
            pincode = pin
    got = (line1, landmark, pincode)
    want = (gold["line1"], gold["landmark"], gold["pincode"])
    assert got == want, f"\n turns: {sample['customer_turns']}\n got:  {got}\n want: {want}"
    if gold.get("must_reject_pincode"):
        assert gold["must_reject_pincode"] in invalid_seen
        assert pincode != gold["must_reject_pincode"]


def test_pincode_only_correction_is_certain_when_line1_known():
    conv = ConvState(
        state=ConversationState.COLLECTING,
        asking="pincode_invalid_format",
        collected=Collected(line1="Flat 302", landmark="SBI ATM", rejected_pincodes=("41102",)),
    )
    r = p("Sorry, 411021 hai", conv)
    assert (r.intent, r.pincode, r.line1, r.confidence) == (Intent.ADDRESS, "411021", None, "certain")
