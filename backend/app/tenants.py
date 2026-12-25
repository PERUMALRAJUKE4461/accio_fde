"""Tenant (TMS API key) storage: the raw key is only ever held encrypted; lookups use its hash."""

from __future__ import annotations

import hashlib

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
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
        # "First tenant becomes primary" is a check-then-act: two concurrent registrations would
        # both see no primary. One global xact lock makes that decision one-at-a-time (rare path).
        await session.execute(select(func.pg_advisory_xact_lock(func.hashtext("tenants:primary"))))
        has_primary = (await session.execute(select(Tenant.id).where(Tenant.is_primary))).first() is not None
        kind = TenantKind.DEMO if has_primary else TenantKind.PRIMARY
    # Atomic insert: concurrent first requests for one key (20 grader conversations at once) both
    # see "missing" above; a plain INSERT would make all but one fail on the unique api_key_hash.
    # ON CONFLICT DO NOTHING lets the losers fall through and read the winner's row.
    inserted = await session.execute(
        insert(Tenant)
        .values(
            name=name,
            api_key_hash=api_key_hash(api_key),
            api_key_enc=encrypt_str(api_key),
            kind=kind.value,
            is_primary=kind == TenantKind.PRIMARY,
            poll_enabled=kind != TenantKind.EVAL,
        )
        .on_conflict_do_nothing(index_elements=[Tenant.api_key_hash])
        .returning(Tenant.id)
    )
    created = inserted.first() is not None
    await session.commit()
    tenant = (await session.execute(select(Tenant).where(Tenant.api_key_hash == api_key_hash(api_key)))).scalar_one()
    return tenant, created
