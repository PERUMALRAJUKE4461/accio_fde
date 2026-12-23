import logging
import re
from datetime import date

import pytest

from app.agent.normalize import light
from app.llm.prompts import build_messages, context_block
from app.logging import PIIMaskingFilter
from app.safety.pii import detokenize, mask_text, tokenize
from tests.agent.harness import load_samples

SAMPLES = load_samples()
NAME, AWB = "Ritu Sharma", "DLVABB3100000"


def test_tokens_and_order():
    masked, vault = tokenize(
        f"Hi I'm Ritu, call 98765 43210 or ritu@example.com. Flat 302, Sector 21, 411021, 41102, {AWB}",
        customer_name=NAME,
        awb=AWB,
    )
    assert masked == (
        "Hi I'm [NAME], call [PHONE_1] or [EMAIL_1]. Flat [NUM_1], Sector [NUM_2], [PIN_1], [NUM_3], [AWB]"
    )
    assert vault.tokens["[PIN_1]"] == "411021" and vault.tokens["[NUM_3]"] == "41102"


def test_indic_digits_are_normalised_before_masking():
    masked, vault = tokenize("पिनकोड ४११०२१")
    assert masked == "पिनकोड [PIN_1]" and vault.tokens["[PIN_1]"] == "411021"


@pytest.mark.parametrize(
    "s", [s for s in SAMPLES if s["gold"]["action"] == "address_update"][:60], ids=lambda s: s["conversation_id"]
)
def test_round_trip_on_address_turns(s):
    for turn in s["customer_turns"]:
        masked, vault = tokenize(turn)
        assert detokenize(masked, vault) == light(turn)
    masked, vault = tokenize(s["customer_turns"][0])
    if s["gold"]["pincode"] in light(s["customer_turns"][0]):
        assert s["gold"]["pincode"] in vault.tokens.values()
        pin_token = next(t for t, v in vault.tokens.items() if v == s["gold"]["pincode"])
        assert detokenize(pin_token, vault) == s["gold"]["pincode"]  # copied back exactly


def test_no_pii_reaches_the_provider_for_any_sample_turn():
    """Build the real LLM prompt for every customer turn of all 300 samples."""
    context = context_block(
        reason_code="ADDRESS_ISSUE",
        courier_remark="x",
        state="COLLECTING",
        waiting_for="ask_full_address",
        collected={},
        today=date(2026, 12, 21),
        language="en",
    )
    checked = 0
    for s in SAMPLES:
        for turn in s["customer_turns"]:
            masked, _ = tokenize(f"{turn} (I am {NAME}, AWB {AWB}, 9876543210)", customer_name=NAME, awb=AWB)
            for message in build_messages(masked, context):
                body = message["content"]
                assert not re.search(r"\d{5,}", body), body  # no phone, pincode, 5-digit pincode
                assert NAME.split()[0].casefold() not in body.casefold() and AWB not in body
            checked += 1
    assert checked > 450


def test_name_matching():
    assert tokenize("ritu SHARMA here", customer_name=NAME)[0] == "[NAME] here"
    assert tokenize("this is Ritu", customer_name=NAME)[0] == "this is [NAME]"
    assert tokenize("Rituals at home", customer_name=NAME)[0] == "Rituals at home"  # whole words only
    # A 2-letter first name is not masked alone (would eat "Al" in other words/addresses).
    assert tokenize("Al Noor street, Al here", customer_name="Al Khan")[0] == "Al Noor street, Al here"
    assert tokenize("Al Khan here", customer_name="Al Khan")[0] == "[NAME] here"


def test_mask_text_for_logs():
    assert mask_text("call +91 98765-43210, pin 411021, flat 302") == "call [PHONE], pin [PIN], flat 302"


def test_logging_filter_masks_records():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "phone %s pin %s", ("9876543210", "560038"), None)
    record.fields = {"note": "reach me at 9876543210"}
    assert PIIMaskingFilter().filter(record)
    assert record.getMessage() == "phone [PHONE] pin [PIN]"
    assert record.fields == {"note": "reach me at [PHONE]"}
