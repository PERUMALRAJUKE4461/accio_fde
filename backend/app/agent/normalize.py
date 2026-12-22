"""Text normalization for MATCHING. Extraction slices the customer's own text (see `light`).

Two views of every message:
- normalize_text(): aggressive (casefold, no nukta) -> used only to decide intent / find phrases.
- light(): NFC + ASCII digits + collapsed spaces, casing kept -> used to slice line1/landmark so
  the address we send to the TMS keeps the customer's own spelling and capitals.
"""

import re
import unicodedata

# Devanagari ०-९ and Tamil ௦-௯ -> 0-9. Same length, so offsets stay aligned.
_DIGITS = {**{0x0966 + i: str(i) for i in range(10)}, **{0x0BE6 + i: str(i) for i in range(10)}}
_NUKTA = "\u093c"
_WS = re.compile(r"\s+")


def light(s: str) -> str:
    """NFC, native digits -> ASCII, collapse whitespace, trim. Keeps case and nukta."""
    s = unicodedata.normalize("NFC", s or "").translate(_DIGITS)
    return _WS.sub(" ", s).strip()


def normalize_text(s: str) -> str:
    """light() + drop the Devanagari nukta + casefold.

    Nukta: customers type both फ़ोन and फोन (keyboard-dependent); NFC already splits फ़ into
    फ + nukta (they're composition exclusions), so dropping U+093C makes both spellings equal.
    casefold() is a no-op for Devanagari/Tamil, so it effectively lower-cases Latin only.
    """
    # Curly apostrophe from phone keyboards: "don’t" must match "don't".
    return light(s).replace(_NUKTA, "").replace("\u2019", "'").casefold()


# Word = run of Latin letters/apostrophe, Devanagari letters+signs (minus danda ।॥ U+0964/5 and
# digits), or Tamil letters+signs (minus digits). Python's \w can't be used: it splits Indic
# words at every vowel sign (हाँ -> ह), because those marks aren't "alphanumeric".
_WORD = re.compile(r"[a-z'\u0900-\u0963\u0970-\u097f\u0b80-\u0be5\u0bf0-\u0bff]+")


def words(norm: str) -> list[str]:
    """Word tokens of an already-normalized string (digits and punctuation dropped)."""
    return [w.strip("'") for w in _WORD.findall(norm) if w.strip("'")]
