"""Ops/admin API (/api/ops, /api/shipments). Minimal for M3; the console UI is Module 8.

All routes require HTTP Basic auth: username "ops", password OPS_PASSWORD.
"""

from __future__ import annotations

import hmac
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db import get_session_factory
from app.ingestion.poller import poll_tenant
from app.models import NdrEvent, ShipmentEvent, Tenant
from app.tenants import get_or_create_tenant, tenant_api_key
from app.timeline.events import get_timeline
from app.tms.client import TMSClient
from app.tms.errors import TMSError
from app.tms.registry import TMSClientFactory, get_tms_factory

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
