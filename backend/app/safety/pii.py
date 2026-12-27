"""PII handling for text that leaves the server (LLM) or lands in logs / masked columns.

Two tools built on the SAME detectors:
  tokenize(text, …)  reversible: "Flat 302 … 411021" -> "Flat [NUM_1] … [PIN_1]" + a vault, so the
                     LLM's structured answer ("pincode": "[PIN_1]") can be mapped back exactly.
  mask_text(text)    irreversible fixed placeholders ([PHONE], [EMAIL], [PIN]) for logs/timeline.

Detection order matters (first claim wins, spans never overlap): emails → phones → AWB → name →
6-digit pincodes → any other digit run. A phone contains 6-digit runs, so it must be claimed first.

Known limitation (say it out loud): street names and landmark words ("Shanti Apartments", "near
SBI ATM") are NOT masked: the LLM needs them to extract an address. Mitigations: (1) the rules
parse ~all addresses without any LLM call, so most never leave the server; (2) a zero-retention
provider setting; (3) no phone, email, pincode, house/flat number, name or AWB ever leaves.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.agent.normalize import light

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 10-digit Indian mobile, optional +91/91/0 prefix, single spaces/dashes allowed between digits.
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9](?:[ -]?\d){9}(?!\d)")
_PIN = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_NUM = re.compile(r"\d+")


@dataclass
class PIIVault:
    """token -> original value, for one turn. Equal values share a token ([PIN_1] twice)."""

    tokens: dict[str, str] = field(default_factory=dict)

    def token_for(self, kind: str, value: str) -> str:
        if kind in ("AWB", "NAME"):
            token = f"[{kind}]"
        else:
            for tok, val in self.tokens.items():
                if val == value and tok.startswith(f"[{kind}_"):
                    return tok
            n = 1 + sum(1 for t in self.tokens if t.startswith(f"[{kind}_"))
            token = f"[{kind}_{n}]"
        self.tokens.setdefault(token, value)
        return token


def _name_patterns(customer_name: str | None) -> list[re.Pattern]:
    if not customer_name or not customer_name.strip():
        return []
    full = customer_name.strip()
    names = [full]
    first = full.split()[0]
    if len(first) >= 3 and first.casefold() != full.casefold():
        names.append(first)  # "Hi, this is Ritu" is common; 1-2 letter names would over-mask
    # (?<!\w)/(?!\w): whole words only, so "Ram" doesn't eat "Ramesh" or "program".
    return [re.compile(rf"(?<!\w){re.escape(n)}(?!\w)", re.IGNORECASE) for n in names]


def _spans(
    text: str, *, customer_name: str | None, awb: str | None, generic_numbers: bool
) -> list[tuple[int, int, str]]:
    """Non-overlapping (start, end, kind) spans, claimed in priority order."""
    detectors: list[tuple[str, re.Pattern]] = [("EMAIL", _EMAIL), ("PHONE", _PHONE)]
    if awb:
        detectors.append(("AWB", re.compile(re.escape(awb), re.IGNORECASE)))
    detectors += [("NAME", p) for p in _name_patterns(customer_name)]
    detectors.append(("PIN", _PIN))
    if generic_numbers:
        detectors.append(("NUM", _NUM))
    taken: list[tuple[int, int, str]] = []
    for kind, pattern in detectors:
        for m in pattern.finditer(text):
            if not any(m.start() < end and start < m.end() for start, end, _ in taken):
                taken.append((m.start(), m.end(), kind))
    return sorted(taken)


def tokenize(
    text: str, *, customer_name: str | None = None, awb: str | None = None, phone: str | None = None
) -> tuple[str, PIIVault]:
    """Reversible masking for the LLM. Indic digits are normalised first, so "४११०२१" is caught.

    `phone` is accepted for symmetry with the NDR; any phone-shaped number is masked anyway.
    """
    del phone  # every 10-digit mobile is masked by the detector, the NDR's own included
    text = light(text)
    vault = PIIVault()
    out, pos = [], 0
    for start, end, kind in _spans(text, customer_name=customer_name, awb=awb, generic_numbers=True):
        out += [text[pos:start], vault.token_for(kind, text[start:end])]
        pos = end
    out.append(text[pos:])
    return "".join(out), vault


_TOKEN = re.compile(r"\[(?:EMAIL|PHONE|PIN|NUM)_\d+\]|\[AWB\]|\[NAME\]")


def detokenize(value: Any, vault: PIIVault) -> Any:
    """Put the originals back into an LLM field. Unknown tokens are left as-is (caller validates)."""
    if isinstance(value, str):
        return _TOKEN.sub(lambda m: vault.tokens.get(m.group(0), m.group(0)), value)
    return value


# ANY bracketed upper-case token, numbered or not ("[NUM]", "[PIN_2]", "[ADDRESS]"). Wider than _TOKEN
# on purpose: an LLM can invent placeholders we never issue, and detokenize leaves those in place.
# Lower-case "[num]" is ordinary customer text, not a placeholder.
PLACEHOLDER_RE = re.compile(r"\[[A-Z][A-Z_]*\d*\]")


def has_placeholder(value: object) -> bool:
    """True if a string (or any string inside a dict/list) still contains a placeholder."""
    if isinstance(value, str):
        return bool(PLACEHOLDER_RE.search(value))
    if isinstance(value, dict):
        return any(has_placeholder(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_placeholder(v) for v in value)
    return False


def has_token(value: str) -> bool:
    return bool(_TOKEN.search(value))


def mask_text(text: str) -> str:
    """Irreversible masking for logs, timeline data and *_masked columns."""
    out, pos = [], 0
    for start, end, kind in _spans(text, customer_name=None, awb=None, generic_numbers=False):
        out += [text[pos:start], f"[{kind}]"]
        pos = end
    out.append(text[pos:])
    return "".join(out)


def mask_obj(obj: Any) -> Any:
    """Recursively mask every string inside dicts/lists (keys are left alone)."""
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [mask_obj(v) for v in obj]
    return obj


def mask_for_storage(
    text: str, *, customer_name: str | None, awb: str | None, known_spans: Iterable[str | None] = ()
) -> str:
    """messages.text_masked: irreversible ([NUM], [PIN], [NAME]…). Unlike the LLM path, address
    text we KNOW (the parsed line1/landmark) is replaced too: analytics never needs it."""
    text = light(text)
    for span in sorted((light(x) for x in known_spans if x and len(x.strip()) >= 3), key=len, reverse=True):
        text = text.replace(span, "[ADDRESS]")
    out, pos = [], 0
    for start, end, kind in _spans(text, customer_name=customer_name, awb=awb, generic_numbers=True):
        if text[start:end] == "[ADDRESS]":
            continue
        out += [text[pos:start], f"[{kind}]"]
        pos = end
    out.append(text[pos:])
    return "".join(out)


def numbers_in(texts: Iterable[str]) -> set[str]:
    return {m.group(0) for t in texts for m in _PHONE.finditer(t or "")}
