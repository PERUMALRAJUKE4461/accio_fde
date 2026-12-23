"""Ops/admin API (/api/ops, /api/shipments). Minimal for M3; the console UI is Module 8.

All routes require HTTP Basic auth: username "ops", password OPS_PASSWORD.
"""

from __future__ import annotations

import hmac
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.crypto import decrypt_str
from app.db import get_session_factory
from app.ingestion.poller import poll_tenant
from app.models import Actor, Conversation, Message, NdrEvent, ShipmentEvent, Tenant, TmsWrite
from app.tenants import get_or_create_tenant, tenant_api_key
from app.timeline.events import get_timeline, record_event
from app.tms.client import TMSClient
from app.tms.errors import TMSError
from app.tms.registry import TMSClientFactory, get_tms_factory
from app.writeback.types import WriteStatus

_basic = HTTPBasic(auto_error=False)


def require_ops(
    creds: HTTPBasicCredentials | None = Depends(_basic), settings: Settings = Depends(get_settings)
) -> None:
    password = settings.ops_password.get_secret_value() if settings.ops_password else ""
    # No password configured → nobody gets in (fail closed, never "open by default").
    ok = (
        creds is not None
        and bool(password)
        and hmac.compare_digest(creds.username.encode(), b"ops")
        and hmac.compare_digest(creds.password.encode(), password.encode())
    )
    if not ok:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "ops credentials required", headers={"WWW-Authenticate": "Basic"}
        )


router = APIRouter(prefix="/api/ops", tags=["ops"], dependencies=[Depends(require_ops)])
shipments_router = APIRouter(prefix="/api/shipments", tags=["ops"], dependencies=[Depends(require_ops)])


class CreateTenantRequest(BaseModel):
    name: str
    api_key: str | None = None


def _tenant_out(t: Tenant) -> dict:
    return {
        "id": str(t.id),
        "name": t.name,
        "kind": t.kind,
        "poll_enabled": t.poll_enabled,
        "key_suffix": tenant_api_key(t)[-4:],
    }


async def _load_tenant(sf: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID) -> Tenant:
    async with sf() as session:
        tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "tenant not found")
    return tenant


@router.post("/tenants")
async def create_tenant(
    body: CreateTenantRequest,
    sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    factory: TMSClientFactory = Depends(get_tms_factory),
) -> dict:
    api_key = body.api_key
    if not api_key:
        try:
            created = await TMSClient.create_sandbox_tenant(factory.http, factory.base_url, body.name)
        except Exception as exc:  # httpx errors: report, don't 500 with a traceback
            raise HTTPException(502, f"TMS sandbox tenant creation failed: {type(exc).__name__}") from exc
        api_key = created["api_key"]
    async with sf() as session:
        tenant, was_created = await get_or_create_tenant(session, name=body.name, api_key=api_key)
    return {**_tenant_out(tenant), "created": was_created}


@router.post("/tenants/{tenant_id}/register-webhook")
async def register_webhook(
    tenant_id: uuid.UUID,
    sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    factory: TMSClientFactory = Depends(get_tms_factory),
    settings: Settings = Depends(get_settings),
) -> dict:
    tenant = await _load_tenant(sf, tenant_id)
    url = f"{settings.app_base_url.rstrip('/')}/api/webhooks/tms/{tenant.webhook_token}"
    try:
        await factory.get(tenant_api_key(tenant)).register_webhook(url)
    except TMSError as exc:
        raise HTTPException(502, f"TMS rejected webhook registration: {exc.code or exc.status}") from exc
    return {"registered": True, "url": url.rsplit("/", 1)[0] + "/…"}  # don't echo the token


@router.post("/tenants/{tenant_id}/poll-now")
async def poll_now(
    tenant_id: uuid.UUID,
    sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    factory: TMSClientFactory = Depends(get_tms_factory),
) -> dict:
    tenant = await _load_tenant(sf, tenant_id)
    if not tenant.poll_enabled:
        raise HTTPException(409, "polling is disabled for this tenant")
    return (await poll_tenant(sf, factory, tenant)).as_dict()


@router.get("/scheduler")
async def scheduler_status(request: Request) -> dict:
    sched = getattr(request.app.state, "scheduler", None)
    return {"enabled": sched is not None, "jobs": sched.status() if sched else []}


# ---------------------------------------------------------------- outbox (M5)


def _write_out(w: TmsWrite) -> dict:
    # Never payload_enc, never the full key: the masked payload + a key prefix are enough to
    # recognise a write, and the full key would let anyone replay the TMS write.
    return {
        "id": str(w.id),
        "awb": w.awb,
        "action": w.action,
        "status": w.status,
        "payload": w.payload,
        "key_prefix": w.idempotency_key[:12],
        "attempts": w.attempts,
        "ambiguous": w.ambiguous,
        "last_error": w.last_error,
        "next_attempt_at": w.next_attempt_at.isoformat() if w.next_attempt_at else None,
        "created_at": w.created_at.isoformat(),
        "done_at": w.done_at.isoformat() if w.done_at else None,
        "conversation_id": str(w.conversation_id) if w.conversation_id else None,
    }


@router.get("/writes")
async def list_writes(
    status: str | None = None,
    awb: str | None = None,
    sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    stmt = select(TmsWrite).order_by(TmsWrite.created_at.desc()).limit(200)
    if status:
        stmt = stmt.where(TmsWrite.status == status)
    if awb:
        stmt = stmt.where(TmsWrite.awb == awb)
    async with sf() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return {"writes": [_write_out(w) for w in rows]}


@router.get("/writes/stats")
async def write_stats(sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory)) -> dict:
    async with sf() as session:
        counts = dict((await session.execute(select(TmsWrite.status, func.count()).group_by(TmsWrite.status))).all())
        mean_attempts = (await session.execute(select(func.avg(TmsWrite.attempts)))).scalar()
    ok = counts.get(WriteStatus.SUCCEEDED, 0) + counts.get(WriteStatus.VERIFIED, 0)
    return {
        "by_status": {s.value: counts.get(s.value, 0) for s in WriteStatus},
        # Share of successful writes we could only confirm by reading the shipment (lost responses).
        "verified_ratio": round(counts.get(WriteStatus.VERIFIED, 0) / ok, 3) if ok else None,
        "mean_attempts": round(float(mean_attempts), 2) if mean_attempts is not None else None,
    }


@router.get("/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: uuid.UUID, sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory)
) -> dict:
    """The operator sees what the customer actually wrote (decrypted). Behind ops auth only;
    logs and messages.text_masked stay masked. TODO(M6): the console conversation view uses this."""
    async with sf() as session:
        if await session.get(Conversation, conversation_id) is None:
            raise HTTPException(404, "conversation not found")
        rows = (
            await session.execute(
                select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
            )
        ).scalars()
        return {
            "messages": [
                {
                    "id": m.seq,
                    "sender": m.sender,
                    "text": decrypt_str(m.text_enc),
                    "created_at": m.created_at.isoformat(),
                }
                for m in rows
            ]
        }


@router.get("/metrics/tms")
async def tms_metrics(sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory)) -> dict:
    """TMS requests per FINISHED conversation (resolved or closed). One API key allows 30/min,
    so this says how many conversations a key can carry per minute."""
    calls = Conversation.tms_calls
    stmt = select(
        func.count(),
        func.avg(calls),
        func.percentile_cont(0.5).within_group(calls),
        func.percentile_cont(0.95).within_group(calls),
        func.max(calls),
    ).where(or_(Conversation.resolved_at.is_not(None), Conversation.closed_at.is_not(None)))
    async with sf() as session:
        n, avg, p50, p95, top = (await session.execute(stmt)).one()

    def r(x):
        return round(float(x), 2) if x is not None else None

    return {"conversations": n, "avg": r(avg), "p50": r(p50), "p95": r(p95), "max": top}


@router.post("/writes/{write_id}/retry")
async def retry_write(write_id: uuid.UUID, sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory)) -> dict:
    """Human override for the desk: give a failed/abandoned write a fresh set of attempts.

    Only failed/abandoned: a succeeded/verified write is DONE on the TMS, and re-sending a
    pending/in_flight one would race the executor.
    """
    async with sf() as session, session.begin():
        w = await session.get(TmsWrite, write_id, with_for_update=True)
        if w is None:
            raise HTTPException(404, "write not found")
        if w.status not in (WriteStatus.FAILED, WriteStatus.ABANDONED):
            raise HTTPException(409, f"write is {w.status}; only failed/abandoned writes can be retried")
        previous = w.status
        w.status = WriteStatus.PENDING
        w.attempts = 0  # a fresh budget, otherwise the next failure re-abandons it immediately
        w.next_attempt_at = None  # NULL = due now (the retry job's next tick picks it up)
        w.done_at = None
        record_event(
            session,
            tenant_id=w.tenant_id,
            awb=w.awb,
            conversation_id=w.conversation_id,
            type="tms_write_requeued",
            actor=Actor.OPERATOR,
            data={"reason": "manual_retry", "previous_status": previous},
            ids={"write_id": str(w.id)},
        )
    return _write_out(w)


@shipments_router.get("/{awb}/timeline")
async def shipment_timeline(
    awb: str,
    tenant_id: uuid.UUID,
    sf: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    factory: TMSClientFactory = Depends(get_tms_factory),
) -> dict:
    tenant = await _load_tenant(sf, tenant_id)
    async with sf() as session:
        known = (
            await session.execute(select(NdrEvent.id).where(NdrEvent.tenant_id == tenant.id, NdrEvent.awb == awb))
        ).first() or (
            await session.execute(
                select(ShipmentEvent.id).where(ShipmentEvent.tenant_id == tenant.id, ShipmentEvent.awb == awb)
            )
        ).first()
        if not known:
            raise HTTPException(404, "unknown awb")
        return await get_timeline(session, factory.get(tenant_api_key(tenant)), tenant.id, awb)
