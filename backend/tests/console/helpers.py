"""Shared helpers for console API tests (Postgres + FakeTMS + FakeLLM + FakeClock)."""

from __future__ import annotations

import uuid

from tests.agent.rt_helpers import new_conv, say, start

AUTH = ("ops", "s3cret")
CSRF = {"X-Requested-With": "dellivery-console"}


async def opened(runtime, tenant, tms_env, i: int, **kw) -> uuid.UUID:
    """A primary-tenant conversation that has had its opening message."""
    cid = await new_conv(runtime, tenant, tms_env.fake, i, **kw)
    await start(runtime, cid, source="job")
    return cid


async def ops_get(client, url: str, **kw):
    return await client.get(url, auth=AUTH, **kw)


async def ops_post(client, url: str, json: dict | None = None, operator: str = "Asha", **kw):
    return await client.post(url, json=json, auth=AUTH, headers={"X-Operator-Name": operator}, **kw)


__all__ = ["AUTH", "CSRF", "opened", "ops_get", "ops_post", "say"]
