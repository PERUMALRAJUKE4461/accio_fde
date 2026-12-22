"""normalize.py: nukta, native digits, whitespace, original casing kept."""

from app.agent.normalize import light, normalize_text, words


# ---------------- normalize ----------------
def test_nukta_variants_normalize_equal():
    # precomposed फ़ (U+095E) vs फ + nukta vs plain फ
    assert normalize_text("\u095eोन") == normalize_text("फ\u093cोन") == normalize_text("फोन")


def test_native_digits_to_ascii():
    assert normalize_text("पिनकोड ४११०२१") == "पिनकोड 411021"
    assert normalize_text("பின்கோடு ௬௪௧௦௧௨") == "பின்கோடு 641012"


def test_whitespace_and_case():
    assert normalize_text("  Kal   SHAAM\n please ") == "kal shaam please"


def test_light_keeps_original_case_and_nukta():
    assert light("  Flat 302,  Shanti  ") == "Flat 302, Shanti"
    assert "\u093c" in light("माफ़")


def test_words_keep_indic_words_whole():
    assert words(normalize_text("हाँ, सही है।")) == ["हाँ", "सही", "है"]
    assert words("ஆம், சரி") == ["ஆம்", "சரி"]
