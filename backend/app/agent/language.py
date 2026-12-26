"""Per-message language + script detection, and the opening-message language.

Deterministic: Unicode blocks decide Hindi vs Tamil; for Latin script a marker-word score
decides Hinglish vs English. The conversation language is only changed on a CONFIDENT
detection (see detect_language), so short replies never flip it.
"""

import re

from app.agent import lexicon
from app.agent.normalize import normalize_text, words
from app.agent.types import NDRContext

_TAMIL = re.compile(r"[\u0b80-\u0bff]")
_DEVA = re.compile(r"[\u0900-\u097f]")
_LATIN = re.compile(r"[a-zA-Z]")
MIN_INDIC_LETTERS = 3

# 31% of pilot NDRs have preferred_language = null (PLAN.md §1b), so the city decides the opening.
CITY_DEFAULT: dict[str, str] = {
    "chennai": "ta",
    "coimbatore": "ta",
    "delhi": "hi",
    "new delhi": "hi",
    "lucknow": "hi",
    "patna": "hi",
    "jaipur": "hi",
}


def detect_language(text: str, prev: str | None) -> tuple[str, str, bool]:
    """Return (lang, script, confident). When not confident, lang/script are prev's.

    Not confident for: <= 2 words, only digits/punctuation, only yes/no(+filler) words, or STOP.
    WHY: "Sorry, 411021 hai", "Yes, correct", "STOP" and "ஆம், சரி" are written the same way by
    everyone; letting them flip a Hindi conversation to English would answer in the wrong language.
    """
    fallback = prev or "en"
    norm = normalize_text(text)
    toks = words(norm)
    tamil, deva, latin = len(_TAMIL.findall(norm)), len(_DEVA.findall(norm)), len(_LATIN.findall(norm))

    trivial = (
        len(toks) <= 2
        or all(t in lexicon.YES | lexicon.NO | lexicon.CONFIRM_FILLER for t in toks)
        or norm.strip(" .!") in lexicon.OPT_OUT_EXACT
    )
    if trivial:
        return fallback, _script(fallback), False

    # Mixed script ("முகவரி தவறு. Plot 9, Lane 4, …"): the Indic script wins if it has ≥3 letters,
    # because Indian customers write addresses in English letters even mid-Tamil/Hindi sentence.
    if max(tamil, deva) >= MIN_INDIC_LETTERS:
        lang = "ta" if tamil >= deva else "hi"
        return lang, _script(lang), True
    if latin == 0:
        return fallback, _script(fallback), False

    hin = sum(t in lexicon.HINGLISH_MARKERS for t in toks)
    eng = sum(t in lexicon.ENGLISH_MARKERS for t in toks)
    strong = any(t in lexicon.HINGLISH_STRONG for t in toks)
    lang = "hinglish" if hin > eng or (hin and hin == eng and strong) else "en"
    return lang, "latin", True


def _script(lang: str) -> str:
    return {"hi": "devanagari", "ta": "tamil"}.get(lang, "latin")


def opening_language(ctx: NDRContext) -> str:
    """Language of the very first message: the NDR preference if set, else a city default."""
    if ctx.preferred_language in ("en", "hi", "ta", "hinglish"):
        return ctx.preferred_language
    return CITY_DEFAULT.get((ctx.city or "").strip().casefold(), "en")


def brand_language(ctx: NDRContext, lang: str) -> str:
    """lang if the brand allows it, else English if allowed, else the brand's first language."""
    if lang in ctx.languages or not ctx.languages:
        return lang
    return "en" if "en" in ctx.languages else ctx.languages[0]
