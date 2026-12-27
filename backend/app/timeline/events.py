"""Append-only shipment timeline: who did what to which AWB, and when.

record_event() NEVER commits: the caller owns the transaction, so an event and the state change
it describes are committed together or not at all (no "event says RESOLVED, row says NEW").
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Actor, ShipmentEvent
from app.safety.pii import mask_obj
from app.tms.client import TMSClient
from app.tms.errors import TMSError

EVENT_TYPES: frozenset[str] = frozenset(
    {
        "ndr_received",
        "conversation_created",
        "conversation_suppressed",
        "out_of_pilot",
        "opening_sent",
        "message_in",
        "message_out",
        "reminder_sent",
        "outcome_extracted",
        "validation_failed",
        "confirmation_sent",
        "customer_confirmed",
        "tms_write_queued",
        "tms_write_attempt",
        "tms_write_succeeded",
        "tms_write_verified",
        "tms_write_failed",
        "tms_write_requeued",
        "guard_triggered",
        "human_takeover",
        "human_handback",
        "opted_out",
        "closed",
        "handed_to_ops",
        "llm_unavailable",
        "llm_placeholder_leak",
        "write_refused_placeholder",
        "conversation_superseded",
        "tms_calls_total",
        "pii_revealed",
        "operator_action",
        "demo_started",
    }
)


def record_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    awb: str,
    type: str,
    actor: str,
    data: dict[str, Any] | None = None,
    conversation_id: uuid.UUID | None = None,
    ids: dict[str, str] | None = None,
) -> ShipmentEvent:
    """Add one timeline row to the session (no flush/commit). Data is PII-masked first.

    `ids` are identifiers WE generated (write UUIDs, idempotency-key prefixes). They are added
    AFTER masking: they aren't PII, and the pincode mask would mangle any 6-digit run inside a UUID.
    """
    if type not in EVENT_TYPES:
        raise ValueError(f"unknown timeline event type: {type!r}")
    Actor(actor)  # raises ValueError for an unknown actor
    event = ShipmentEvent(
        tenant_id=tenant_id,
        awb=awb,
        type=type,
        actor=actor,
        data={**mask_obj(data or {}), **(ids or {})},
        conversation_id=conversation_id,
    )
    session.add(event)
    return event


def _sort_key(item: dict[str, Any]) -> datetime:
    """Parse timestamps (TMS uses "...Z", we use "+00:00"); string sorting would mix formats."""
    try:
        parsed = datetime.fromisoformat(str(item.get("at")))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def get_timeline(
    session: AsyncSession, tms_client: TMSClient | None, tenant_id: uuid.UUID, awb: str
) -> dict[str, Any]:
    """Local events + the TMS's own timeline for the AWB, merged by time.

    The TMS part is best-effort: if it's down (any TMSError) we return local events with
    tms_timeline_available=False. Showing ops our own audit trail must never depend on the TMS.
    """
    rows = (
        (
            await session.execute(
                select(ShipmentEvent)
                .where(ShipmentEvent.tenant_id == tenant_id, ShipmentEvent.awb == awb)
                .order_by(ShipmentEvent.created_at)
            )
        )
        .scalars()
        .all()
    )
    local = [
        {
            "at": r.created_at.isoformat(),
            "source": "local",
            "type": r.type,
            "actor": r.actor,
            "data": r.data,
            "conversation_id": str(r.conversation_id) if r.conversation_id else None,
        }
        for r in rows
    ]
    tms: list[dict[str, Any]] = []
    available = False
    if tms_client is not None:
        try:
            shipment = await tms_client.get_shipment(awb)
            tms = [
                {
                    "at": e.get("at"),
                    "source": "tms",
                    "type": e.get("event"),
                    "actor": "tms",
                    "data": mask_obj({"detail": e.get("detail")}),
                }
                for e in shipment.timeline
            ]
            available = True
        except TMSError:
            available = False
    return {
        "awb": awb,
        "events": local,
        "tms_timeline": sorted(tms, key=_sort_key),
        "tms_timeline_available": available,
        "merged": sorted(local + tms, key=_sort_key),
    }
