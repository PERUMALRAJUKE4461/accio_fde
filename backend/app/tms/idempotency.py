"""Idempotency keys derived from the business INTENT, not from the HTTP attempt.

Why: the TMS dedupes writes on the Idempotency-Key header (fact: kick-off call) and sometimes
loses the response to a write that succeeded. If every retry carried a fresh uuid, a lost
response + retry = two re-attempts booked (the vendor bug Karan described). So the key is:

  - computed ONCE from (tenant scope, awb, action, canonical payload),
  - persisted with the outbox row (Module 5) and reused across all retries AND process restarts,
  - deterministic: the same intent always yields the same key, even if computed twice.

A genuinely new intent (customer changes the slot after confirming) produces a NEW key because
the payload differs. Whether that second write should be sent at all is an orchestrator policy
decision (Module 4), not the client's.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_WS = re.compile(r"\s+")


def key_fingerprint(api_key: str, length: int = 12) -> str:
    """Short sha256 of an API key: safe to use as a dict key / scope / log field (never the raw key)."""
    return hashlib.sha256(api_key.encode()).hexdigest()[:length]


def _normalise(value: Any) -> Any:
    if isinstance(value, str):
        # "  Flat 302 ,  Sector 21 " and "Flat 302 , Sector 21" are the same intent.
        return _WS.sub(" ", value.strip())
    if isinstance(value, dict):
        return {k: _normalise(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_normalise(v) for v in value]
    return value


def canonical_payload(payload: dict[str, Any]) -> str:
    """JSON with sorted keys, no spaces, strings stripped + whitespace-collapsed, None dropped."""
    return json.dumps(_normalise(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def make_idempotency_key(scope: str, awb: str, action: str, payload: dict[str, Any]) -> str:
    """ "ndr-" + sha256(scope|awb|action|canonical)[:40]. `scope` = key_fingerprint(api_key)
    so keys never contain secrets and two tenants' identical intents never collide."""
    material = "|".join((scope, awb, action, canonical_payload(payload)))
    return "ndr-" + hashlib.sha256(material.encode()).hexdigest()[:40]
