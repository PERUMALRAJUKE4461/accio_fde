"""Tenant (TMS API key) storage: the raw key is only ever held encrypted; lookups use its hash."""

from __future__ import annotations

import hashlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crypto import decrypt_str, encrypt_str
from app.models import Tenant, TenantKind


def api_key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def tenant_api_key(tenant: Tenant) -> str:
    return decrypt_str(tenant.api_key_enc)


async def get_or_create_tenant(
    session: AsyncSession, *, name: str, api_key: str, kind: TenantKind | None = None
) -> tuple[Tenant, bool]:
    """Return (tenant, created). Kind defaults to PRIMARY for the first tenant, else DEMO.

    poll_enabled is derived from kind: EVAL tenants are never polled (see models.Tenant).
    Commits.
    """
    existing = (await session.execute(select(Tenant).where(Tenant.api_key_hash == api_key_hash(api_key)))).scalar()
    if existing:
        return existing, False
    if kind is None:
        has_primary = (await session.execute(select(Tenant.id).where(Tenant.is_primary))).first() is not None
        kind = TenantKind.DEMO if has_primary else TenantKind.PRIMARY
    tenant = Tenant(
        name=name,
        api_key_hash=api_key_hash(api_key),
        api_key_enc=encrypt_str(api_key),
        kind=kind.value,
        is_primary=kind == TenantKind.PRIMARY,
        poll_enabled=kind != TenantKind.EVAL,
    )
    session.add(tenant)
    await session.commit()
    return tenant, True
