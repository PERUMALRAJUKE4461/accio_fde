"""TMSClientFactory: one shared httpx connection pool + one limiter and client per API key.

The eval hooks bring their OWN tenant key per request: factory.get(their_key). We never fall
back to settings.tms_api_key when a key is supplied; that would read/write the wrong tenant.
"""

from __future__ import annotations

import random

import httpx
from fastapi import Request

from app.clock import Clock
from app.config import Settings
from app.tms.client import CONNECT_TIMEOUT, POOL_TIMEOUT, READ_TIMEOUT, WRITE_TIMEOUT, TMSClient
from app.tms.idempotency import key_fingerprint
from app.tms.ratelimit import LimiterRegistry
from app.tms.retry import RetryPolicy

# Stay 2 under the server's 30/min: our clock and theirs disagree slightly about window edges.
SAFETY_MARGIN = 2
INTERACTIVE_RESERVE = 8


class TMSClientFactory:
    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.base_url = settings.tms_base_url
        self.clock = clock or Clock()
        self.policy = policy or RetryPolicy()
        self._rng = rng
        # One pool for all tenants: connections to the same host are reusable regardless of key.
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT, write=WRITE_TIMEOUT, pool=POOL_TIMEOUT),
            limits=httpx.Limits(max_connections=20),
            transport=transport,
        )
        self.limiters = LimiterRegistry(
            limit=settings.tms_rate_limit_per_min - SAFETY_MARGIN,
            window=60.0,
            interactive_reserve=INTERACTIVE_RESERVE,
            monotonic=self.clock.monotonic,
            sleep=self.clock.sleep,
        )
        self._clients: dict[str, TMSClient] = {}  # keyed by key fingerprint, never the raw key

    def get(self, api_key: str) -> TMSClient:
        if not api_key:
            raise ValueError("api_key is required")
        fp = key_fingerprint(api_key, 16)
        if fp not in self._clients:
            self._clients[fp] = TMSClient(
                api_key,
                self.base_url,
                self.http,
                self.limiters.get(api_key),
                policy=self.policy,
                clock=self.clock,
                rng=self._rng,
            )
        return self._clients[fp]

    async def aclose(self) -> None:
        await self.http.aclose()


def get_tms_factory(request: Request) -> TMSClientFactory:
    """FastAPI dependency: the process-wide factory created in the app lifespan."""
    return request.app.state.tms_factory
