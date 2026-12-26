"""Read-after-write verification: did a write whose response we lost actually take effect?

Shapes come from probe step 7 (GET /v1/shipments/{awb}):
  {"awb", "status", "payment_mode", "address": {line1, city, pincode}, "next_attempt": {date, slot} | null,
   "opted_out", "timeline": [{"at", "event", "detail"}]}

WHY verify at all, when resending with the same Idempotency-Key is already safe:
  1. the customer gets the truth NOW ("booked") instead of "maybe, we'll let you know";
  2. the TMS's key retention (TTL) is unknown, so a resend hours later may NOT be deduped;
  3. audit: "verified via the shipment" is evidence that "we assumed" is not.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from app.models import TmsWrite
from app.tms.client import TMSClient
from app.tms.errors import TMSError
from app.tms.models import Shipment
from app.writeback.types import WriteAction

log = logging.getLogger("app.writeback")

# Our clock and the TMS's disagree a little; an entry stamped slightly before our row's
# created_at can still be ours.
CLOCK_SKEW = timedelta(minutes=2)
_WS = re.compile(r"\s+")


def _norm(value: Any) -> str:
    return _WS.sub(" ", str(value or "")).strip().casefold()


def _at(entry: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(entry.get("at")))  # handles "...Z" and "+00:00"
    except ValueError:
        return None


def effect_present(action: str, payload: dict[str, Any], shipment: Shipment, since: datetime) -> bool | None:
    """True = the write's effect is visible, False = it is not, None = can't tell.

    For address/prepaid/rto/opt_out we check the shipment STATE, not a timeline entry: if the
    state already is what we asked for, the customer-visible outcome holds even if an earlier
    identical write produced it.
    """
    action = WriteAction(action)
    if action == WriteAction.REATTEMPT:
        recent = [e for e in shipment.events("REATTEMPT_SCHEDULED") if (t := _at(e)) is not None and t >= since]
        if not recent:
            return False
        # Known limitation: the real "detail" text of REATTEMPT_SCHEDULED was never captured; FakeTMS
        # uses "<date> <slot>: <note>". If it doesn't mention date+slot, fall back to next_attempt.
        if any(payload["date"] in str(e.get("detail")) and payload["slot"] in str(e.get("detail")) for e in recent):
            return True
        nxt = shipment.next_attempt or {}
        if nxt.get("date") == payload["date"] and nxt.get("slot") == payload["slot"]:
            return True
        return None  # a reattempt happened, but we can't tie it to OUR date/slot
    if action == WriteAction.ADDRESS_UPDATE:
        address = getattr(shipment, "address", None)
        if not isinstance(address, dict):
            return None
        return _norm(address.get("line1")) == _norm(payload["line1"]) and str(
            address.get("pincode", "")
        ).strip() == str(payload["pincode"])
    if action == WriteAction.PREPAID:
        mode = getattr(shipment, "payment_mode", None)
        if mode is None:
            return None
        # probe step 13: the state becomes "PREPAID_PENDING" (payment link sent). Known limitation: the
        # value after the customer pays is unobserved; any PREPAID* counts.
        return str(mode).upper().startswith("PREPAID")
    if action == WriteAction.RTO:
        if shipment.status is None:
            return None
        # probe step 14: "RTO_CONFIRMED". Known limitation: other RTO_* states assumed to count too.
        return shipment.status.upper().startswith("RTO")
    return shipment.opted_out is True  # OPT_OUT (probe step 15: "opted_out": true)


async def verify_write(client: TMSClient, write: TmsWrite, payload: dict[str, Any], *, budget_s: float) -> bool | None:
    """Fetch the shipment and check the effect. Any TMS error → None (can't tell, try later)."""
    try:
        shipment = await client.get_shipment(write.awb, budget_s=budget_s)
    except TMSError as exc:
        log.warning("verify_unavailable", extra={"fields": {"write_id": str(write.id), "error": type(exc).__name__}})
        return None
    return effect_present(write.action, payload, shipment, write.created_at - CLOCK_SKEW)
