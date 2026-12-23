from datetime import date

import pytest

from app.agent import lexicon as lx
from app.agent import templates as T
from app.agent.types import LANGS
from app.safety.guard import check_outbound

OPS = "Dellivery NDR desk, call 9123456780"
PROMISES = [p for ps in lx.PROMISE_ASK.values() for p in ps] + ["free delivery", "waive", "मुफ्त", "இலவசம்", "20% off"]


@pytest.mark.parametrize("word", PROMISES)
def test_blocks_promise_words(word):
    r = check_outbound(f"Okay, {word} for you", allowed_numbers=[OPS])
    assert not r.ok and r.reasons[0].startswith("promise_word"), word


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Pay at https://pay.example.com/x", "url"),
        ("see www.dellivery.in", "url"),
        ("pay.dellivery.com has details", "url"),
        ("Pay ₹50 at the door", "amount"),
        ("only Rs. 100 extra", "amount"),
        ("call 98765 43210", "phone_number"),
    ],
)
def test_blocks_urls_amounts_unknown_phones(text, reason):
    r = check_outbound(text, allowed_numbers=[OPS])
    assert not r.ok and reason in r.reasons


def test_allows_ops_contact_and_normal_text():
    assert check_outbound("Reach us at 91234 56780 any time", allowed_numbers=[OPS]).ok
    assert check_outbound("We can offer a new slot tomorrow evening.", allowed_numbers=[OPS]).ok


def test_customer_address_echo_is_ignored_for_promise_words():
    text = "Confirm: 12 MG Road, near Free School, 560001?"  # a real landmark name
    assert not check_outbound(text).ok
    assert check_outbound(text, ignore=["Free School"]).ok
    assert check_outbound("near Freedom Park").ok  # whole words only: "Freedom" is not "free"


PARAMS = {
    "brand": "Plum",
    "awb": "DLVTEST0001",
    "date": T.format_date(date(2026, 12, 22), "en"),
    "slot": "evening",
    "dates": "Tue, 22 Dec, Wed, 23 Dec",
    "address": "Flat 302, Sector 21, near SBI ATM, 560038",
    "ops_contact": OPS,
    "orig_date": "Sun, 27 Dec",
    "question": "When should we come?",
    "pincode": "41102",
}


@pytest.mark.parametrize("tid", sorted(T.TEMPLATES))
def test_every_template_in_every_language_passes(tid):
    for lang in LANGS:
        r = check_outbound(T.render(tid, lang, PARAMS), allowed_numbers=[OPS])
        assert r.ok, (tid, lang, r.reasons)
