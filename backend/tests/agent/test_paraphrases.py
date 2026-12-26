"""~50 hand-written paraphrases NOT in the pilot samples.

Each case passes if the rules either get intent + fields right with confidence 'certain', or say
'uncertain' (Module 4B then asks the LLM). A confident WRONG answer fails. The confident/deferred
split printed at the end is the walkthrough number for "how much never reaches the LLM".
"""

import json
from datetime import date
from pathlib import Path

from app.agent.nlu_rules import parse
from app.agent.types import Collected, ConversationState, ConvState, Intent
from tests.agent.harness import ctx_for

CTX = ctx_for()
GREETED = ConvState(state=ConversationState.GREETED, asking="opening_not_reachable")
ADDR = ConvState(state=ConversationState.GREETED, asking="opening_address_house")
CONFIRMING = ConvState(
    state=ConversationState.CONFIRMING,
    asking="confirm_reattempt",
    pending_action="reattempt",
    collected=Collected(slot="evening"),
)
N = Intent  # short alias keeps the case table readable

# The cases live in data/eval/paraphrases.jsonl (single source of truth, shared with the offline
# evaluation, Module 9). Each row: the customer's text, the conversation state it arrives in, and
# gold {intent, fields}. Groups: "general", "address_no_keyword" (house numbers, landmark markers
# and pin words do the work, no "address"/"near"), "not_confident_address" (pincode lookalikes).
PARAPHRASES_PATH = Path(__file__).resolve().parents[3] / "data" / "eval" / "paraphrases.jsonl"
TODAY = date(2026, 12, 21)  # a Monday, the same frozen day as scripts/eval_samples.py
STATES = {"greeted": GREETED, "awaiting_address": ADDR, "confirming_reattempt": CONFIRMING}


def load_paraphrases() -> list[dict]:
    with PARAPHRASES_PATH.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


_ROWS = load_paraphrases()
ADDRESS_NO_KEYWORD = [
    (r["customer_turns"][0], STATES[r["state"]], r["gold"]["fields"])
    for r in _ROWS
    if r["group"] == "address_no_keyword"
]
# Must NOT become a confident address, e.g. "call me at 6 pm, 560038 is my area": a valid-looking
# pincode with no house number / landmark / pin word and no address question pending. We choose
# UNCERTAIN (the LLM decides) over guessing: line1 would be "call me at 6 pm…", i.e. confidently wrong.
NOT_CONFIDENT_ADDRESS = [r["customer_turns"][0] for r in _ROWS if r["group"] == "not_confident_address"]
# (text, conversation, expected intent, expected fields)
CASES = [
    (r["customer_turns"][0], STATES[r["state"]], N(r["gold"]["intent"]), r["gold"]["fields"])
    for r in _ROWS
    if r["group"] in ("general", "address_no_keyword")
]


def test_paraphrases_never_confidently_wrong():
    confident, deferred, wrong = 0, 0, []
    for text, conv, want_intent, want_fields in CASES:
        r = parse(text, conv, CTX, TODAY)
        if r.confidence == "uncertain":
            deferred += 1
            continue
        confident += 1
        got_fields = {k: getattr(r, k) for k in want_fields}
        if r.intent != want_intent or got_fields != want_fields:
            wrong.append(f"{text!r}: got {r.intent} {got_fields}, want {want_intent} {want_fields}")
    total = len(CASES)
    print(
        f"\nparaphrases: {total} cases, {confident} confident ({100 * confident // total}%), {deferred} deferred to LLM"
    )
    assert total >= 50
    assert not wrong, "confidently wrong:\n" + "\n".join(wrong)


def test_address_without_keywords_is_certain():
    for text, conv, fields in ADDRESS_NO_KEYWORD:
        r = parse(text, conv, CTX)
        assert (r.intent, r.confidence) == (N.ADDRESS, "certain"), text
        assert {k: getattr(r, k) for k in fields} == fields, text


def test_pincode_lookalikes_are_never_a_confident_address():
    for text in NOT_CONFIDENT_ADDRESS:
        r = parse(text, GREETED, CTX)
        assert not (r.intent == N.ADDRESS and r.confidence == "certain"), (text, r)


def test_trailing_digits_segment_is_a_rejected_pincode():
    """The last comma segment is only digits, 4-7 long and not 6: a mistyped pincode, not line1."""
    r = parse("C-21 Green Park, metro station ke paas, 4110", ADDR, CTX)
    assert (r.line1, r.landmark, r.pincode, r.invalid_pincode) == ("C-21 Green Park", "metro station", None, "4110")
    # Segments with letters are never pincodes; a valid pincode wins.
    r = parse("Shanti Apartments, Flat 302", ADDR, CTX)
    assert (r.line1, r.invalid_pincode) == ("Shanti Apartments, Flat 302", None)
    r = parse("Sector 21, near SBI ATM, 560038", ADDR, CTX)
    assert (r.line1, r.landmark, r.pincode, r.invalid_pincode) == ("Sector 21", "SBI ATM", "560038", None)
    r = parse("Rose Villa, near temple, 4110", ADDR, CTX)
    # line1 is None by the existing digit-or-preface rule (keeps "Sorry, hai" out): core asks for it.
    assert (r.line1, r.landmark, r.pincode, r.invalid_pincode) == (None, "temple", None, "4110")
    # 3 digits at the end is a flat/door number, not a pincode.
    r = parse("Green Park Apartments, 302", ADDR, CTX)
    assert (r.line1, r.pincode, r.invalid_pincode) == ("Green Park Apartments, 302", None, None)
    # A bare number (one segment) may answer "which flat?": not a pincode.
    assert parse("302", ADDR, CTX).invalid_pincode is None
