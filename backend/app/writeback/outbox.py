"""enqueue_write: record the INTENT to write to the TMS (the transactional outbox).

Nothing is sent here. The caller (M4B shell) calls this inside the same transaction in which it
moves the conversation to WRITING, then commits, then calls executor.execute_write().
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dates import SLOTS
from app.clock import Clock, get_clock
from app.crypto import encrypt_str
from app.models import Actor, Conversation, Tenant, TmsWrite
from app.safety.pii import has_placeholder
from app.timeline.events import record_event
from app.tms.idempotency import make_idempotency_key
from app.writeback.types import WriteAction, WriteStatus

# Fixed text on purpose: the note is part of the payload, and the payload is part of the
# idempotency key. Anything variable here (a timestamp, the customer's wording) would give the
# same intent a different key on a retry, which is exactly how double-bookings happen.
REATTEMPT_NOTE = "Rescheduled by customer via Dellivery NDR assistant"
PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")
_WS = re.compile(r"\s+")
_REDACT_KEYS = frozenset({"line1", "landmark"})


def _clean(text: Any) -> str:
    """Trim, collapse spaces, drop trailing commas ("Flat 302 ,  Sector 21 ," -> "Flat 302 , Sector 21")."""
    return _WS.sub(" ", str(text or "")).strip().rstrip(",").strip()


def build_payload(action: WriteAction, fields: dict[str, Any]) -> dict[str, Any]:
    """Keep ONLY the fields the TMS endpoint takes, in a fixed shape.

    Whitelisting (rather than passing the caller's dict through) is what makes the payload, and
    so the idempotency key, deterministic: an extra "requested_at" from a caller can't leak in.
    Raises ValueError on anything we must never send (a bad slot, a 5-digit pincode…).
    """
    if action == WriteAction.REATTEMPT:
        raw = fields["date"]
        day = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        if fields.get("slot") not in SLOTS:
            raise ValueError(f"slot must be one of {SLOTS}")
        return {"date": day.isoformat(), "slot": fields["slot"], "note": REATTEMPT_NOTE}
    if action == WriteAction.ADDRESS_UPDATE:
        pincode = str(fields.get("pincode") or "").strip()
        if not PINCODE_RE.match(pincode):
            # PLAN §1b trap 4: an invalid pincode must never reach the TMS.
            raise ValueError("pincode must be 6 digits not starting with 0")
        line1, city = _clean(fields.get("line1")), _clean(fields.get("city"))
        if not line1 or not city:
            raise ValueError("line1 and city are required")
        return {"line1": line1, "landmark": _clean(fields.get("landmark")), "city": city, "pincode": pincode}
    if action == WriteAction.PREPAID:
        return {"mode": "prepaid"}
    if action == WriteAction.RTO:
        reason = _clean(fields.get("reason"))
        if not reason:
            raise ValueError("rto needs a reason")
        return {"reason": reason}
    return {}  # OPT_OUT: the endpoint takes an empty body


def redact(obj: Any) -> Any:
    """Copy with address free text (line1/landmark) replaced, at any depth. Pincode/city/date stay:
    the console needs them and they don't identify a person on their own."""
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if k in _REDACT_KEYS and v else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


class PlaceholderInPayload(ValueError):
    """A write payload still holds a "[NUM]"-style placeholder: it must never reach the TMS."""


async def enqueue_write(
    session: AsyncSession,
    *,
    tenant: Tenant,
    conversation: Conversation,
    action: WriteAction | str,
    payload: dict[str, Any],
    clock: Clock | None = None,
) -> TmsWrite:
    """Insert one outbox row (or return the existing one for the same intent). NEVER commits.

    WHY inside the caller's transaction: "conversation is WRITING" and "a write is owed" must be
    atomic. Crash after commit → the row exists and the retry job will send it. Crash before
    commit → neither happened, and the customer's "yes" simply gets processed again.
    """
    action = WriteAction(action)
    clean = build_payload(action, payload)
    if has_placeholder(clean):
        # Last line before the TMS. Callers catch this and hand the case to ops.
        raise PlaceholderInPayload(f"{action.value} payload contains a placeholder; refusing to write")
    # Computed ONCE, here, and stored: every resend (retry job, crash recovery, ops retry) reuses
    # it. tenant.api_key_hash[:12] == key_fingerprint(api_key): the scope separates tenants
    # without decrypting the key.
    key = make_idempotency_key(tenant.api_key_hash[:12], conversation.awb, action.value, clean)
    now = (clock or get_clock()).now_utc()

    stmt = (
        pg_insert(TmsWrite)
        .values(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            awb=conversation.awb,
            action=action.value,
            payload=redact(clean),
            payload_enc=encrypt_str(json.dumps(clean, ensure_ascii=False)),
            idempotency_key=key,
            status=WriteStatus.PENDING.value,
            # Set from our clock, not the DB's now(): verification compares it with TMS timeline times.
            created_at=now,
        )
        # A duplicate "yes" or a retried HTTP request is the same intent: same key → no second row.
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(TmsWrite.id)
    )
    new_id = (await session.execute(stmt)).scalar_one_or_none()
    if new_id is None:
        return (await session.execute(select(TmsWrite).where(TmsWrite.idempotency_key == key))).scalar_one()

    record_event(
        session,
        tenant_id=tenant.id,
        awb=conversation.awb,
        conversation_id=conversation.id,
        type="tms_write_queued",
        actor=Actor.SYSTEM,
        data={"action": action.value},
        ids={"write_id": str(new_id), "key_prefix": key[:12]},
    )
    return await session.get(TmsWrite, new_id)
