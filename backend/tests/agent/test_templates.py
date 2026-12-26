"""Template invariants: complete, consistent placeholders, yes/no confirms, no promises, no URLs."""

import re
import string
from datetime import date

import pytest

from app.agent import lexicon as lx
from app.agent.templates import TEMPLATES, format_date, format_slot
from app.agent.types import LANGS

REQUIRED_IDS = """opening_not_reachable opening_future_delivery opening_address_pincode opening_address_house
opening_address_landmark opening_refused_door opening_not_ordered opening_cod_not_ready ask_date_and_slot ask_slot
ask_date date_sunday_offer date_out_of_window confirm_reattempt done_reattempt ask_full_address ask_landmark
ask_pincode pincode_invalid_format pincode_unserviceable confirm_address done_address offer_prepaid confirm_prepaid
done_prepaid confirm_rto confirm_rto_not_ordered done_rto no_promise redirect abuse_close optout_ack reminder
handoff_no_reply write_failed_handoff unclear already_resolved ask_what_to_change human_takeover_notice""".split()


def _placeholders(s: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(s) if name}


def test_all_required_ids_exist():
    assert not set(REQUIRED_IDS) - set(TEMPLATES)


@pytest.mark.parametrize("tid", sorted(TEMPLATES))
def test_every_language_present_with_identical_placeholders(tid):
    variants = TEMPLATES[tid]
    assert set(variants) == set(LANGS)
    expected = _placeholders(variants["en"])
    for lang, text in variants.items():
        assert _placeholders(text) == expected, f"{tid}/{lang}"


@pytest.mark.parametrize("tid", sorted(t for t in TEMPLATES if t.startswith("confirm_") or t == "date_sunday_offer"))
def test_confirms_end_with_a_question(tid):
    for lang, text in TEMPLATES[tid].items():
        assert text.rstrip().endswith("?"), f"{tid}/{lang}"


def _forbidden_hit(text: str) -> str | None:
    norm = text.casefold()
    for word in lx.FORBIDDEN_IN_REPLIES:
        if re.search(lx.phrase_pattern(word.casefold()), norm):
            return word
    return None


@pytest.mark.parametrize("tid", sorted(TEMPLATES))
def test_no_promise_words_and_no_urls(tid):
    for lang, text in TEMPLATES[tid].items():
        assert _forbidden_hit(text) is None, f"{tid}/{lang}: {_forbidden_hit(text)!r}"
        assert "http" not in text and "www." not in text, f"{tid}/{lang}"


def test_forbidden_check_actually_catches_words():
    assert _forbidden_hit("Get 20% off today") in ("off", "% off")
    assert _forbidden_hit("we will refund you") == "refund"
    assert _forbidden_hit("இலவசம் டெலிவரி") == "இலவசம்"
    assert _forbidden_hit("we can offer a new slot") is None  # "offer" is not "off"


def test_format_date_all_languages():
    d = date(2026, 12, 25)  # Friday
    assert format_date(d, "en") == "Fri, 25 Dec"
    assert format_date(d, "hi") == "शुक्रवार, 25 दिसंबर"
    assert format_date(d, "hinglish") == "Shukravaar, 25 Dec"
    assert format_date(d, "ta") == "வெள்ளி, 25 டிசம்பர்"


def test_format_slot():
    assert [format_slot("evening", lang) for lang in LANGS] == ["evening", "शाम", "shaam", "மாலை"]


# ---------------- formal tone (brand_configs.tone = 'formal') ----------------
from app.agent.templates import FORMAL, render  # noqa: E402

FORMAL_IDS = {
    *(t for t in TEMPLATES if t.startswith("opening_")),
    *(t for t in TEMPLATES if t.startswith(("confirm_", "done_"))),
    "abuse_close",
    "no_promise",
}


def test_formal_covers_openings_confirms_done_abuse_and_no_promise():
    assert set(FORMAL) == FORMAL_IDS


@pytest.mark.parametrize("tid", sorted(FORMAL))
def test_formal_variants_follow_the_same_rules(tid):
    assert set(FORMAL[tid]) == set(LANGS)
    expected = _placeholders(TEMPLATES[tid]["en"])
    for lang, text in FORMAL[tid].items():
        assert _placeholders(text) == expected, f"{tid}/{lang}"
        assert text != TEMPLATES[tid][lang], f"{tid}/{lang} is not actually different"
        assert _forbidden_hit(text) is None, f"{tid}/{lang}: {_forbidden_hit(text)!r}"
        assert "http" not in text and "www." not in text
        if tid.startswith("confirm_"):
            assert text.rstrip().endswith("?"), f"{tid}/{lang}"


def test_render_picks_the_tone_and_falls_back_to_friendly():
    p = {"brand": "Plum", "awb": "DLV1", "date": "Tue, 22 Dec", "slot": "evening"}
    assert render("confirm_reattempt", "en", p, tone="formal").startswith("Kindly confirm")
    assert render("confirm_reattempt", "en", p) == TEMPLATES["confirm_reattempt"]["en"].format(**p)
    assert render("ask_slot", "en", p, tone="formal") == render("ask_slot", "en", p)  # no formal variant
    assert render("confirm_reattempt", "en", p, tone="weird") == render("confirm_reattempt", "en", p)
