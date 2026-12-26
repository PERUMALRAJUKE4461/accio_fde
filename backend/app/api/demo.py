"""Public "Try as a customer" entry (POST /api/demo/start), mounted only with ENABLE_DEMO=true.

It creates a fresh sandbox NDR in OUR primary tenant, so the demo conversation shows up in the
ops console like any real one (graders can watch their own test arrive live), then opens the
chat. No auth: it is rate limited per IP and capped per day instead, because each demo costs
a few TMS calls on our key and maybe an LLM call.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.agent.orchestrator import Runtime, handle
from app.agent.types import Start
from app.api.deps import get_runtime
from app.api.ratelimit import KeyedRateLimiter
from app.clock import IST
from app.ingestion.service import IngestResult, ingest_ndr
from app.models import Actor, Conversation, ConvState, NdrEvent, ReceivedVia, ShipmentEvent, Tenant
from app.tenants import tenant_api_key
from app.timeline.events import record_event
from app.tms.errors import TMSError
from app.tms.models import NDREvent

router = APIRouter(prefix="/api/demo", tags=["demo"])
# A visitor is watching a spinner: if the TMS keeps failing (or our key's rate limit is busy with the
# poller), give up and show "try again in a minute" instead of hanging until the browser times out.
DEMO_TMS_BUDGET_S = 15.0
FALLBACK_PAGES = 2  # pages read after the known NDRs (+ page 1 once): ≤ 3 list calls of our 30/min quota
log = logging.getLogger("app.demo")
_limiter: KeyedRateLimiter | None = None

DEMO_REASONS = (
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
)


class DemoStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason_code: Literal[DEMO_REASONS]  # type: ignore[valid-type]
    language: Literal["en", "hi", "hinglish", "ta"]


def _ip_limit(request: Request, rt: Runtime = Depends(get_runtime)) -> None:
    global _limiter
    per_hour = rt.settings.demo_per_ip_per_hour
    if _limiter is None or _limiter.per_minute != per_hour:
        _limiter = KeyedRateLimiter(per_hour, window_s=3600)
    _limiter.check(request.client.host if request.client else "unknown")


@router.post("/start", dependencies=[Depends(_ip_limit)])
async def start_demo(body: DemoStart, rt: Runtime = Depends(get_runtime)) -> dict:
    midnight = datetime.combine(rt.clock.today_ist(), datetime.min.time(), tzinfo=IST)
    async with rt.sf() as s:
        tenant = (await s.execute(select(Tenant).where(Tenant.is_primary))).scalar()
        started_today = (
            await s.execute(
                select(func.count())
                .select_from(ShipmentEvent)
                .where(ShipmentEvent.type == "demo_started", ShipmentEvent.created_at >= midnight)
            )
        ).scalar_one()
    if tenant is None:
        raise HTTPException(503, "The demo isn't set up yet (no primary tenant). Please try again later.")
    if started_today >= rt.settings.demo_max_per_day:
        raise HTTPException(503, "Today's demo limit has been reached. Please try again tomorrow.")

    client = rt.tms.get(tenant_api_key(tenant))
    conv, fallback = None, False
    try:
        raw = await client.create_sandbox_ndr(
            body.reason_code, body.language, "Demo Customer", budget_s=DEMO_TMS_BUDGET_S
        )
        conv = await _ingest_for_demo(rt, tenant, NDREvent.model_validate(raw), body.language)
    except (TMSError, ValueError):
        log.warning("demo_sandbox_create_failed")
    if conv is None:
        # Sandbox creation is down (or its NDR couldn't start a conversation): use a real open
        # NDR of ours with the same reason that nobody has talked to yet.
        fallback = True
        conv = await _fallback_conversation(rt, tenant, client, body)
    if conv is None:
        raise HTTPException(503, "The courier system is busy right now. Please try again in a minute.")
    async with rt.sf() as s, s.begin():
        record_event(
            s, tenant_id=tenant.id, awb=conv.awb, conversation_id=conv.id, type="demo_started", actor=Actor.SYSTEM,
            data={"reason_code": body.reason_code, "language": body.language, "fallback": fallback},
        )  # fmt: skip
    if conv.state == ConvState.NEW.value:
        # The visitor is waiting for the opening now: quiet hours are for unsolicited messages.
        await handle(rt, conv.id, Start(), sync_budget_s=rt.settings.eval_sync_budget_s, source="demo")
    return {"chat_url": f"/chat/{conv.chat_token}", "conversation_id": str(conv.id)}


async def _ingest_for_demo(rt: Runtime, tenant: Tenant, ndr: NDREvent, language: str) -> Conversation | None:
    """Ingest as 'demo' and return its NEW conversation, set to the visitor's language. None if the
    NDR started no usable conversation (outside the pilot brands, opted-out phone, already known)."""
    async with rt.sf() as s:
        result = await ingest_ndr(s, tenant, ndr, ReceivedVia.DEMO)
    if result != IngestResult.CREATED:
        return None
    async with rt.sf() as s, s.begin():
        conv = (
            await s.execute(
                select(Conversation)
                .join(NdrEvent, NdrEvent.id == Conversation.ndr_event_id)
                .where(NdrEvent.tenant_id == tenant.id, NdrEvent.tms_ndr_id == ndr.ndr_id)
                .order_by(Conversation.created_at.desc())
            )
        ).scalar()
        if conv is None or conv.state != ConvState.NEW.value:
            return None
        conv.language = language  # the opening uses it for demo conversations (orchestrator._load)
    return conv


async def _fallback_conversation(rt: Runtime, tenant: Tenant, client, body: DemoStart) -> Conversation | None:
    """Open NDRs (pages 1-2, interactive priority) with the requested reason that we have never
    ingested, so no real customer conversation is ever reused for a demo."""
    # The poller ingests the open list front to back, so the first pages are all known NDRs: start
    # right after the ones we already have (then wrap to page 1 in case the list has shifted).
    async with rt.sf() as s:
        known_total = (
            await s.execute(select(func.count()).select_from(NdrEvent).where(NdrEvent.tenant_id == tenant.id))
        ).scalar_one()
    first = known_total // 50 + 1
    pages = [first + i for i in range(FALLBACK_PAGES)] + ([1] if first > 1 else [])
    for page in pages:
        try:
            result = await client.list_ndr_page(
                page=page, status="open", priority="interactive", budget_s=DEMO_TMS_BUDGET_S
            )
        except TMSError:
            return None
        matching = [n for n in result.items if n.reason_code == body.reason_code]
        async with rt.sf() as s:
            known = set(
                (
                    await s.execute(
                        select(NdrEvent.tms_ndr_id).where(
                            NdrEvent.tenant_id == tenant.id, NdrEvent.tms_ndr_id.in_([n.ndr_id for n in matching])
                        )
                    )
                ).scalars()
            )
        for ndr in (n for n in matching if n.ndr_id not in known):
            conv = await _ingest_for_demo(rt, tenant, ndr, body.language)
            if conv is not None:
                return conv
    return None
