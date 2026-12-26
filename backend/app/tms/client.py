"""Per-API-key async TMS client: paced, retrying, idempotent, budget-bounded.

One instance per API key (see registry.py). It holds no global state, so the graders'
keys and our own key never share a rate limit or a cache entry by accident.
"""

from __future__ import annotations

import logging
import random
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx

from app.agent.dates import SLOTS, is_valid_reattempt_date
from app.clock import Clock
from app.tms import meter
from app.tms.errors import (
    TMSAuthError,
    TMSClientError,
    TMSConflict,
    TMSIdempotencyConflict,
    TMSNotFound,
    TMSUnavailable,
    TMSValidationError,
)
from app.tms.models import (
    NDREvent,
    NDRPage,
    PincodeResult,
    Shipment,
    WriteResult,
    parse_ndr_page,
    parse_pincode,
    parse_shipment,
    parse_write,
)
from app.tms.ratelimit import Priority, SlidingWindowLimiter
from app.tms.retry import (
    RetryPolicy,
    full_jitter_backoff,
    is_retryable_exception,
    parse_retry_after,
    request_may_have_been_sent,
)

log = logging.getLogger("app.tms")

PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")
MAX_PER_PAGE = 50
PINCODE_TTL_S = 3600.0
PINCODE_CACHE_MAX = 5000
BODY_EXCERPT = 500
# Per-request socket timeouts; the READ timeout is further capped by the remaining call budget.
CONNECT_TIMEOUT, READ_TIMEOUT, WRITE_TIMEOUT, POOL_TIMEOUT = 5.0, 10.0, 10.0, 5.0


@dataclass
class TMSMetrics:
    requests: int = 0
    retries: int = 0
    http_429: int = 0
    http_5xx: int = 0
    network_errors: int = 0
    budget_exhausted: int = 0
    cache_hits: int = 0

    def snapshot(self) -> dict[str, int]:
        return asdict(self)


def _error_code(resp: httpx.Response) -> tuple[str | None, str | None]:
    """probe: error bodies are {"error": {"code": "BAD_DATE", "message": "..."}}."""
    try:
        err = resp.json().get("error")
    except (ValueError, AttributeError):
        return None, None
    if isinstance(err, dict):
        return err.get("code"), err.get("message")
    return None, None


def _require(name: str, value: str | None) -> str:
    if value is None or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _check_pincode(pincode: str) -> str:
    pincode = pincode.strip()
    if not PINCODE_RE.match(pincode):
        raise ValueError(f"pincode must be 6 digits not starting with 0, got {pincode!r}")
    return pincode


def _check_applied(result: WriteResult, field: str, expected: dict[str, str], idem_key: str, awb: str) -> None:
    """Raise if the TMS state doesn't reflect what we just asked for.

    probe step_11b: re-using a key with a different payload returns 200 + the ORIGINAL state,
    no error. Without this check the agent would confirm "evening" to the customer while the
    courier still has "morning". If the field is absent (shape changed) we can't tell, so pass.
    """
    actual = result.raw.get(field)
    if not isinstance(actual, dict):
        return
    if any(str(actual.get(k, "")).strip() != v for k, v in expected.items()):
        raise TMSIdempotencyConflict(
            "TMS kept an earlier write for this Idempotency-Key (payload differs)",
            status=200,
            method="POST",
            path=f"/v1/shipments/{awb}/…",
            body_excerpt=str(actual)[:BODY_EXCERPT],
            attempts=1,
        )


class TMSClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        http: httpx.AsyncClient,
        limiter: SlidingWindowLimiter,
        policy: RetryPolicy | None = None,
        clock: Clock | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")
        self._api_key = api_key  # private; never logged
        self.base_url = base_url.rstrip("/")
        self._http = http
        self.limiter = limiter
        self.policy = policy or RetryPolicy()
        self.clock = clock or Clock()
        self._rng = rng or random.Random()
        self.metrics = TMSMetrics()
        self._pincode_cache: OrderedDict[str, tuple[float, PincodeResult]] = OrderedDict()

    def __repr__(self) -> str:  # make sure the key can't leak through a repr in a traceback/log
        return f"TMSClient(base_url={self.base_url!r})"

    # ------------------------------------------------------------------ core

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        priority: Priority = "interactive",
        budget_s: float | None = None,
    ) -> httpx.Response:
        """acquire limiter → send → classify → retry per policy → map errors. Returns a 2xx response."""
        is_write = method != "GET"
        deadline = self.clock.monotonic() + (budget_s if budget_s is not None else self.policy.total_budget_s)
        headers = {"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        attempts = 0  # counts 5xx/network attempts only; 429 waits don't use one
        sends = 0
        unknown_outcome = False  # a write left this process and we don't know if it committed
        last = "no attempt"
        ctx = {"method": method, "path": path}

        def unavailable(msg: str, *, budget: bool = False, status: int | None = None, body: str = "") -> TMSUnavailable:
            if budget:
                self.metrics.budget_exhausted += 1
            return TMSUnavailable(
                f"{msg} (last: {last})",
                ambiguous=is_write and unknown_outcome,
                budget_exhausted=budget,
                status=status,
                body_excerpt=body,
                attempts=sends,
                **ctx,
            )

        while True:
            acquired = await self.limiter.acquire(priority, deadline=deadline)
            remaining = deadline - self.clock.monotonic()
            if not acquired or remaining <= 0:
                raise unavailable("time budget exhausted waiting for rate limiter", budget=True)

            sends += 1
            self.metrics.requests += 1
            meter.count_request()
            started = time.perf_counter()
            status: int | None = None
            resp: httpx.Response | None = None
            try:
                resp = await self._http.request(
                    method,
                    self.base_url + path,
                    json=json,
                    params=params,
                    headers=headers,
                    timeout=httpx.Timeout(
                        connect=CONNECT_TIMEOUT,
                        read=min(READ_TIMEOUT, remaining),
                        write=WRITE_TIMEOUT,
                        pool=POOL_TIMEOUT,
                    ),
                )
                status = resp.status_code
                last = f"HTTP {status}"
            except Exception as exc:
                if not is_retryable_exception(exc):
                    raise
                self.metrics.network_errors += 1
                unknown_outcome |= request_may_have_been_sent(exc)
                last = type(exc).__name__
            self._log_attempt(method, path, last, sends, started, idempotency_key, priority, json)

            if resp is not None and 200 <= status < 300:
                return resp

            if status == 429:
                self.metrics.http_429 += 1
                # probe step_17: 429 arrives at request #31 with Retry-After ≈ 59 s, which is longer
                # than the 20 s budget. So in practice a 429 fails the call fast; the limiter
                # (28/min) exists so we never get one.
                wait = parse_retry_after(resp.headers.get("Retry-After"))
                self.limiter.penalize(wait)  # every caller on this key backs off, not just us
                if self.clock.monotonic() + wait > deadline:
                    raise unavailable("rate limited beyond time budget", budget=True, status=429)
                continue  # the limiter's penalty does the waiting on the next acquire()

            if resp is not None and status < 500:
                raise self._client_error(resp, sends, **ctx)

            # 5xx or network error: retryable.
            if status is not None:
                self.metrics.http_5xx += 1
                unknown_outcome = True  # the server may have committed before failing
            attempts += 1
            body = resp.text[:BODY_EXCERPT] if resp is not None else ""
            if attempts >= self.policy.max_attempts:
                raise unavailable(f"gave up after {attempts} attempts", status=status, body=body)
            delay = full_jitter_backoff(attempts - 1, self.policy.base_delay, self.policy.max_delay, self._rng)
            if self.clock.monotonic() + delay >= deadline:
                raise unavailable("time budget exhausted", budget=True, status=status, body=body)
            self.metrics.retries += 1
            await self.clock.sleep(delay)

    def _client_error(self, resp: httpx.Response, attempts: int, **ctx) -> TMSClientError:
        status = resp.status_code
        excerpt = resp.text[:BODY_EXCERPT]
        code, message = _error_code(resp)
        kw = {"status": status, "body_excerpt": excerpt, "attempts": attempts, "code": code, **ctx}
        if status in (401, 403):
            return TMSAuthError(message or "TMS rejected the API key", **kw)
        if status == 404:
            return TMSNotFound(message or "not found", **kw)
        if status == 409:
            return TMSConflict(message or "conflict", **kw)
        if status in (400, 422):
            return TMSValidationError(message or "TMS rejected the request", **kw)
        return TMSClientError(message or f"unexpected client error {status}", **kw)

    def _log_attempt(self, method, path, outcome, attempt, started, idem_key, priority, body) -> None:
        log.info(
            "tms_request",
            extra={
                "fields": {
                    "method": method,
                    "path": path,
                    "outcome": outcome,
                    "attempt": attempt,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "idem_key": idem_key[:12] if idem_key else None,
                    "priority": priority,
                    # Keys only: values can be customer addresses (PII), never log them.
                    "body_keys": sorted(body) if body else None,
                }
            },
        )

    # ------------------------------------------------------------------ reads

    async def list_ndr_page(
        self,
        page: int = 1,
        per_page: int = 50,
        status: str | None = None,
        awb: str | None = None,
        *,
        priority: Priority = "background",
        budget_s: float | None = None,
    ) -> NDRPage:
        # probe step_04: the server caps per_page at 50 (asking for 200 returns 50). Clamp so
        # page-number maths on our side matches what the server actually serves.
        params: dict[str, Any] = {"page": page, "per_page": min(per_page, MAX_PER_PAGE)}
        if status:
            params["status"] = status
        if awb:
            params["awb"] = awb
        resp = await self._request("GET", "/v1/ndr", params=params, priority=priority, budget_s=budget_s)
        return parse_ndr_page(resp.json())

    async def iter_ndrs(
        self,
        per_page: int = 50,
        status: str | None = None,
        max_pages: int | None = None,
    ) -> AsyncIterator[NDREvent]:
        """Yield every NDR across pages until next_page is None, deduped by ndr_id.

        Pagination drift: page-number pagination over a FILTERED list is unstable. If we iterate
        status=open while our own agent closes NDRs, every closed item shifts the remaining ones
        up, so page 2 starts later than it should and some NDRs are never seen. Callers should
        therefore prefer no status filter + an idempotent upsert (UNIQUE ndr_id), and rely on the
        next poll tick to catch anything that moved. Duplicates (an item shifting the other way)
        are removed here.
        """
        seen: set[str] = set()
        page: int | None = 1
        pages = dupes = 0
        while page is not None and (max_pages is None or pages < max_pages):
            result = await self.list_ndr_page(page=page, per_page=per_page, status=status)
            pages += 1
            for ndr in result.items:
                if ndr.ndr_id in seen:
                    dupes += 1
                    continue
                seen.add(ndr.ndr_id)
                yield ndr
            page = result.next_page
        log.info("tms_iter_ndrs", extra={"fields": {"pages": pages, "unique": len(seen), "dupes": dupes}})

    async def get_ndr_by_awb(self, awb: str, *, budget_s: float | None = None) -> NDREvent | None:
        params = {"page": 1, "per_page": MAX_PER_PAGE, "awb": awb}
        resp = await self._request("GET", "/v1/ndr", params=params, priority="interactive", budget_s=budget_s)
        result = parse_ndr_page(resp.json())
        return next((n for n in result.items if n.awb == awb), None)

    async def get_shipment(self, awb: str, *, budget_s: float | None = None) -> Shipment:
        # budget_s: the outbox's read-after-write check (M5) must fit in what's left of its own budget.
        resp = await self._request(
            "GET", f"/v1/shipments/{quote(awb, safe='')}", priority="interactive", budget_s=budget_s
        )
        return parse_shipment(resp.json())

    async def check_pincode(self, pincode: str, *, budget_s: float | None = None) -> PincodeResult:
        """Serviceability, cached 1 h (it changes rarely, and each miss costs 1/30 of a minute of quota)."""
        pincode = _check_pincode(pincode)
        now = self.clock.monotonic()
        cached = self._pincode_cache.get(pincode)
        if cached and now - cached[0] < PINCODE_TTL_S:
            self.metrics.cache_hits += 1
            return cached[1]
        # probe step_08: unserviceable → 200 {"serviceable": false}; no 404 special case needed.
        resp = await self._request("GET", f"/v1/pincodes/{pincode}", priority="interactive", budget_s=budget_s)
        result = parse_pincode(pincode, resp.json())
        self._pincode_cache[pincode] = (now, result)
        self._pincode_cache.move_to_end(pincode)
        while len(self._pincode_cache) > PINCODE_CACHE_MAX:
            self._pincode_cache.popitem(last=False)  # evict oldest
        return result

    # ------------------------------------------------------------------ writes
    # idempotency_key is keyword-only with NO default: forgetting it must be a TypeError,
    # because a write without a key is exactly how double-bookings happen.

    async def _write(
        self,
        awb: str,
        action: str,
        body: dict[str, Any],
        idempotency_key: str,
        *,
        budget_s: float | None = None,
        priority: Priority = "interactive",
    ) -> WriteResult:
        _require("idempotency_key", idempotency_key)
        resp = await self._request(
            "POST",
            f"/v1/shipments/{quote(_require('awb', awb), safe='')}/{action}",
            json=body,
            idempotency_key=idempotency_key,
            priority=priority,
            budget_s=budget_s,
        )
        return parse_write(resp.json() if resp.content else {}, dict(resp.headers))

    # budget_s / priority on every write: the outbox executor (M5) passes what's left of ITS budget.
    async def schedule_reattempt(
        self,
        awb: str,
        *,
        date: date,
        slot: str,
        note: str = "",
        idempotency_key: str,
        budget_s: float | None = None,
        priority: Priority = "interactive",
    ) -> WriteResult:
        # Validate locally first: a request the TMS will reject still costs quota.
        if not is_valid_reattempt_date(date, self.clock.today_ist()):
            raise ValueError(f"{date} is outside today..today+3 (IST) or is a Sunday")
        if slot not in SLOTS:
            raise ValueError(f"slot must be one of {SLOTS}, got {slot!r}")
        result = await self._write(
            awb,
            "reattempt",
            {"date": date.isoformat(), "slot": slot, "note": note.strip()},
            idempotency_key,
            budget_s=budget_s,
            priority=priority,
        )
        _check_applied(result, "next_attempt", {"date": date.isoformat(), "slot": slot}, idempotency_key, awb)
        return result

    async def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str | None,
        city: str,
        pincode: str,
        idempotency_key: str,
        budget_s: float | None = None,
        priority: Priority = "interactive",
    ) -> WriteResult:
        body = {
            "line1": _require("line1", line1),
            "landmark": (landmark or "").strip(),
            "city": _require("city", city),
            "pincode": _check_pincode(pincode),
        }
        result = await self._write(awb, "address", body, idempotency_key, budget_s=budget_s, priority=priority)
        _check_applied(result, "address", {"line1": body["line1"], "pincode": body["pincode"]}, idempotency_key, awb)
        return result

    async def switch_to_prepaid(
        self, awb: str, *, idempotency_key: str, budget_s: float | None = None, priority: Priority = "interactive"
    ) -> WriteResult:
        return await self._write(
            awb, "payment-mode", {"mode": "prepaid"}, idempotency_key, budget_s=budget_s, priority=priority
        )

    async def mark_rto(
        self,
        awb: str,
        *,
        reason: str,
        idempotency_key: str,
        budget_s: float | None = None,
        priority: Priority = "interactive",
    ) -> WriteResult:
        body = {"reason": _require("reason", reason)}
        return await self._write(awb, "rto", body, idempotency_key, budget_s=budget_s, priority=priority)

    async def opt_out(
        self, awb: str, *, idempotency_key: str, budget_s: float | None = None, priority: Priority = "interactive"
    ) -> WriteResult:
        return await self._write(awb, "opt-out", {}, idempotency_key, budget_s=budget_s, priority=priority)

    # ------------------------------------------------------------------ admin / sandbox

    async def register_webhook(self, url: str) -> dict[str, Any]:
        resp = await self._request("POST", "/v1/webhooks", json={"url": _require("url", url)}, priority="background")
        return resp.json()

    async def create_sandbox_ndr(
        self, reason_code: str, language: str, customer_name: str, *, budget_s: float | None = None
    ) -> dict[str, Any]:
        body = {"reason_code": reason_code, "language": language, "customer_name": customer_name}
        resp = await self._request("POST", "/v1/sandbox/ndr", json=body, priority="interactive", budget_s=budget_s)
        return resp.json()

    @staticmethod
    async def create_sandbox_tenant(http: httpx.AsyncClient, base_url: str, name: str) -> dict[str, Any]:
        """No API key exists yet, so this bypasses the per-key machinery. Returns the raw body.

        probe step_01: returns {"tenant_id", "api_key", "ndr_events": 2000} with status 201.
        """
        resp = await http.post(base_url.rstrip("/") + "/v1/sandbox/tenants", json={"name": name})
        resp.raise_for_status()
        return resp.json()
