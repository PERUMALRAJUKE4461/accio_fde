"""PII masking for anything we persist in clear (timeline data) or log.

Minimal version for M3: regex masking of phone numbers and 6-digit pincodes in free text.
TODO(M6 Safety): full tokenizer ([PHONE_1], [PIN_1], address spans) with reversible mapping
for LLM calls, plus the logging filter in app/logging.py.
"""

from __future__ import annotations

import re
from typing import Any

# 10-digit Indian mobile, optionally +91 / 91 / 0 prefixed, with spaces or dashes inside.
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
# 6-digit pincode (not starting with 0), not part of a longer number.
_PIN = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")


def mask_text(text: str) -> str:
    # Phones first: a phone contains 6-digit runs that the pincode rule would otherwise grab.
    return _PIN.sub("[PIN]", _PHONE.sub("[PHONE]", text))


def mask_obj(obj: Any) -> Any:
    """Recursively mask every string inside dicts/lists (keys are left alone)."""
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [mask_obj(v) for v in obj]
    return obj
