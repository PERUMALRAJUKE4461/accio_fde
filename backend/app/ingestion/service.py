"""ingest_ndr: the ONE path by which an NDR becomes a row + (maybe) a conversation.

Used by the webhook, the poller, the eval hooks (M4) and the demo seeder. It does NOT send
anything: Module 4's opener picks conversations in state NEW and sends the first message.
"""

from __future__ import annotations

import json
import logging
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import now_utc
from app.crypto import encrypt_str, hash_phone
from app.models import (
    Actor,
    BrandConfig,
    Conversation,
    ConvState,
    CustomerOptout,
    NdrEvent,
    ReceivedVia,
    Tenant,
)
from app.timeline.events import record_event
from app.tms.models import NDREvent

log = logging.getLogger("app.ingestion")
_unknown_brands_logged: set[str] = set()


class IngestResult(StrEnum):
    CREATED = "created"
    DUPLICATE = "duplicate"
    SUPPRESSED_OPTED_OUT = "suppressed_opted_out"
    OUT_OF_PILOT = "out_of_pilot"
    IGNORED_CLOSED = "ignored_closed"


async def ingest_ndr(session: AsyncSession, tenant: Tenant, ndr: NDREvent, via: ReceivedVia) -> IngestResult:
    """Insert the NDR and start a conversation, in ONE transaction. Commits (or rolls back).

    Dedupe uses INSERT ... ON CONFLICT DO NOTHING RETURNING id rather than "SELECT, then INSERT
    if missing": the webhook and the poller can deliver the same NDR at the same moment, and
    both SELECTs would see nothing. The unique constraint makes the database the referee.
    """
    try:
        result = await _ingest(session, tenant, ndr, via)
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    log.info("ndr_ingested", extra={"fields": {"tms_ndr_id": ndr.ndr_id, "via": via.value, "result": result.value}})
    return result


async def _ingest(session: AsyncSession, tenant: Tenant, ndr: NDREvent, via: ReceivedVia) -> IngestResult:
    phone_hash = hash_phone(ndr.customer.phone)
    stmt = (
        pg_insert(NdrEvent)
        .values(
            tenant_id=tenant.id,
            tms_ndr_id=ndr.ndr_id,
            awb=ndr.awb,
            brand=ndr.brand,
            reason_code=ndr.reason_code,
            courier_remark=ndr.courier_remark,
            attempt_no=ndr.attempt_no,
            attempted_at=ndr.attempted_at,
            payment_mode=ndr.payment_mode,
            cod_amount=ndr.cod_amount,
            city=ndr.address.city,
            pincode=ndr.address.pincode,
            preferred_language=ndr.customer.preferred_language,
            customer_name_enc=encrypt_str(ndr.customer.name),
            phone_enc=encrypt_str(ndr.customer.phone),
            phone_hash=phone_hash,
            address_line1_enc=encrypt_str(ndr.address.line1),
            raw_enc=encrypt_str(json.dumps(ndr.model_dump(mode="json"), ensure_ascii=False)),
            received_via=via.value,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "tms_ndr_id"])
        .returning(NdrEvent.id)
    )
    ndr_event_id = (await session.execute(stmt)).scalar_one_or_none()
    if ndr_event_id is None:
        return IngestResult.DUPLICATE

    base = {"tenant_id": tenant.id, "awb": ndr.awb}
    record_event(
        session,
        **base,
        type="ndr_received",
        actor=Actor.SYSTEM,
        data={"tms_ndr_id": ndr.ndr_id, "reason_code": ndr.reason_code, "attempt_no": ndr.attempt_no, "via": via.value},
    )

    if (ndr.status or "").lower() == "closed":
        return IngestResult.IGNORED_CLOSED

    brand = (await session.execute(select(BrandConfig).where(BrandConfig.brand == ndr.brand))).scalar()
    if brand is None and ndr.brand not in _unknown_brands_logged:
        # Unknown brand: treat as in pilot with default config, but say so once.
        _unknown_brands_logged.add(ndr.brand)
        log.warning("unknown_brand_defaults", extra={"fields": {"brand": ndr.brand}})
    if brand is not None and not brand.in_pilot:
        record_event(session, **base, type="out_of_pilot", actor=Actor.SYSTEM, data={"brand": ndr.brand})
        return IngestResult.OUT_OF_PILOT

    opted_out = (
        await session.execute(
            select(CustomerOptout.id).where(
                CustomerOptout.tenant_id == tenant.id, CustomerOptout.phone_hash == phone_hash
            )
        )
    ).first() is not None
    now = now_utc()
    conv = Conversation(
        tenant_id=tenant.id,
        ndr_event_id=ndr_event_id,
        awb=ndr.awb,
        brand=ndr.brand,
        reason_code=ndr.reason_code,
        state=ConvState.SUPPRESSED if opted_out else ConvState.NEW,
        language=ndr.customer.preferred_language,
        created_via=via.value,
        started_at=now,
        opted_out=opted_out,
        closed_at=now if opted_out else None,
    )
    session.add(conv)
    await session.flush()  # get conv.id for the event
    if opted_out:
        # STOP is per customer, not per shipment: a new NDR for them is recorded but never messaged.
        record_event(
            session,
            **base,
            type="conversation_suppressed",
            actor=Actor.SYSTEM,
            conversation_id=conv.id,
            data={"reason": "customer_opted_out"},
        )
        return IngestResult.SUPPRESSED_OPTED_OUT
    record_event(
        session,
        **base,
        type="conversation_created",
        actor=Actor.SYSTEM,
        conversation_id=conv.id,
        data={"state": ConvState.NEW.value},
    )
    return IngestResult.CREATED
