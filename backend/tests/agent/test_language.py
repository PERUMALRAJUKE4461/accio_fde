"""language.py: per-message detection + opening language."""

import pytest

from app.agent.language import detect_language, opening_language
from tests.agent.harness import ctx_for, load_samples


# ---------------- language ----------------
def test_first_turn_language_matches_every_sample():
    """All 279 non-empty first turns. Short/neutral turns ("STOP") are not confident and must
    keep the conversation's language (the opening language = the sample language here)."""
    samples = [s for s in load_samples() if s["customer_turns"]]
    assert len(samples) == 279
    wrong, confident = [], 0
    for s in samples:
        lang, _, ok = detect_language(s["customer_turns"][0], prev=s["language"])
        confident += ok
        if lang != s["language"]:
            wrong.append((s["conversation_id"], s["language"], lang, s["customer_turns"][0]))
        # Independently of prev: a confident detection must be right on its own.
        lang2, _, ok2 = detect_language(s["customer_turns"][0], prev=None)
        if ok2 and lang2 != s["language"]:
            wrong.append((s["conversation_id"], s["language"], lang2, "(prev=None)"))
    print(f"\nlanguage: {len(samples) - len(wrong)}/{len(samples)} correct, {confident} confident")
    assert not wrong


@pytest.mark.parametrize("text", ["Yes, correct", "STOP", "Sorry, 411021 hai", "ஆம், சரி", "411021", "Haan sahi hai"])
def test_neutral_replies_keep_previous_language(text):
    lang, script, ok = detect_language(text, prev="hi")
    assert (lang, script, ok) == ("hi", "devanagari", False)


def test_tamil_with_english_address_is_tamil():
    lang, script, ok = detect_language("முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, பின்கோடு 600020", prev="en")
    assert (lang, script, ok) == ("ta", "tamil", True)


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("Main ghar pe nahi tha, kal dopahar theek hai", "hinglish"),
        ("I was travelling. Deliver tomorrow in the evening please", "en"),
        ("माफ़ कीजिए, फ़ोन बंद था। कल शाम को भेज दीजिए।", "hi"),
    ],
)
def test_detect_basic(text, lang):
    assert detect_language(text, prev=None)[0] == lang


@pytest.mark.parametrize(
    ("preferred", "city", "lang"),
    [
        ("ta", "Pune", "ta"),
        (None, "Coimbatore", "ta"),
        (None, "Patna", "hi"),
        (None, "Pune", "en"),
        ("en", "Chennai", "en"),
    ],
)
def test_opening_language(preferred, city, lang):
    assert opening_language(ctx_for(preferred_language=preferred, city=city)) == lang
