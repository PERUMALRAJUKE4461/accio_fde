"""Outbound guard: the last check before ANY text reaches a customer (agent or operator).

Blocks: promise words (refund/discount/free/…, 4 languages), URLs, ₹/Rs amounts, and phone
numbers other than the brand's ops contact. Agent templates are written to pass it, so an agent
reply failing is a BUG (logged at ERROR, replaced by a safe hand-off message). For operator
messages (Module 6) the console shows the reasons and refuses to send.

Trade-off: a keyword guard has false positives ("I don't need a refund"). It fails safe.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.agent import lexicon as lx
from app.crypto import normalize_phone
from app.safety.pii import _PHONE, PLACEHOLDER_RE

PROMISE_WORDS: tuple[str, ...] = tuple(
    sorted({*lx.FORBIDDEN_IN_REPLIES, "free delivery", "cashback", "money back", "% off"}, key=len, reverse=True)
)
_URL = re.compile(r"(?i)\bhttps?://|\bwww\.|\b[a-z0-9-]+\.(?:com|in|net|org|io|co|ly|link|app|me|example)\b")
_AMOUNT = re.compile(r"(?i)(?:₹|\brs\b\.?|\binr\b)\s*\d")


@dataclass(frozen=True)
class GuardResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def check_outbound(text: str, *, allowed_numbers: Iterable[str] = (), ignore: Iterable[str] = ()) -> GuardResult:
    """`ignore`: customer-supplied values we echo back (their address). They're removed before the
    promise-word check, so "near Freedom Park" can be confirmed; URL/amount/phone checks still apply."""
    reasons: list[str] = []
    words_text = text
    for value in ignore:
        if value:
            words_text = words_text.replace(value, " ")
    norm = words_text.casefold()
    for word in PROMISE_WORDS:
        if re.search(lx.phrase_pattern(word.casefold()), norm):
            reasons.append(f"promise_word:{word}")
            break
    if PLACEHOLDER_RE.search(text):
        reasons.append("placeholder")  # "[PIN_2]" in a reply = a detokenize bug; never show it
    if _URL.search(text):
        reasons.append("url")
    if _AMOUNT.search(text):
        reasons.append("amount")
    allowed = {normalize_phone(n) for n in allowed_numbers}
    if any(normalize_phone(m.group(0)) not in allowed for m in _PHONE.finditer(text)):
        reasons.append("phone_number")
    return GuardResult(ok=not reasons, reasons=reasons)
