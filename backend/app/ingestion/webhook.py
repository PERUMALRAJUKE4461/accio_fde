"""POST /api/webhooks/tms/{webhook_token}: TMS `ndr.created` push.

The webhook must be fast and must never lose data. If anything about the payload is incomplete
or the TMS lookup fails, we answer 202 and let the poller (the safety net) pick the NDR up.
Never log the raw body (it contains customer PII): only event type, ndr id and result.
"""

from __future__ import annotations

import hmac
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import get_session_factory
from app.ingestion.service import ingest_ndr
from app.models import ReceivedVia, Tenant
from app.tenants import tenant_api_key
from app.tms.errors import TMSError
from app.tms.models import NDREvent
from app.tms.registry import TMSClientFactory, get_tms_factory

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])
log = logging.getLogger("app.webhook")
WEBHOOK_LOOKUP_BUDGET_S = 8.0  # don't hold the TMS's webhook delivery open for long


async def _tenant_for_token(session: AsyncSession, token: str) -> Tenant | None:
    """Compare the token against EVERY tenant's token in constant time (no early exit), so
    response timing doesn't reveal how much of a guessed token was right. Tenants are few."""
    match = None
    for tenant in (await session.execute(select(Tenant))).scalars():
        if hmac.compare_digest(tenant.webhook_token.encode(), token.encode()):
            match = tenant
    return match


def _extract(body: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Return (event_type, ndr_dict). Accepts {"event", "data": {...}}, a bare NDR, or {"awb"}."""
    if not isinstance(body, dict):
        return None, None
    # Known limitation: step_16 - real webhook payload shape unobserved; all three forms accepted.
    event = body.get("event") or body.get("type")
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    return event, data


@router.post("/tms/{webhook_token}")
async def tms_webhook(
    webhook_token: str,
    request: Request,
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    factory: TMSClientFactory = Depends(get_tms_factory),
) -> JSONResponse:
    async with session_factory() as session:
        tenant = await _tenant_for_token(session, webhook_token)
    if tenant is None:
        return JSONResponse({"detail": "invalid webhook token"}, status_code=401)

    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"detail": "invalid JSON"}, status_code=400)
    event, data = _extract(body)
    if data is None:
        return JSONResponse({"detail": "unrecognised payload"}, status_code=400)
    if event is not None and event != "ndr.created":
        return JSONResponse({"result": "ignored", "event": str(event)[:40]})

    try:
        ndr = NDREvent.model_validate(data)
    except ValidationError:
        ndr = None
    if ndr is None:
        awb = data.get("awb")
        if not isinstance(awb, str) or not awb:
            return JSONResponse({"detail": "payload has neither an NDR nor an awb"}, status_code=400)
        try:
            client = factory.get(tenant_api_key(tenant))
            ndr = await client.get_ndr_by_awb(awb, budget_s=WEBHOOK_LOOKUP_BUDGET_S)
        except TMSError:
            ndr = None
        if ndr is None:
            log.info("webhook_deferred", extra={"fields": {"event": event, "result": "deferred_to_poller"}})
            return JSONResponse({"result": "deferred"}, status_code=202)

    async with session_factory() as session:
        result = await ingest_ndr(session, tenant, ndr, ReceivedVia.WEBHOOK)
    log.info("webhook_ingested", extra={"fields": {"event": event, "tms_ndr_id": ndr.ndr_id, "result": result.value}})
    return JSONResponse({"result": result.value})
