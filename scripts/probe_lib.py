"""Small, self-contained helpers for scripts/probe_tms.py.

Deliberately NOT the real TMS client (that's Module 2): this one records every attempt
verbatim so we can learn what the sandbox actually does. Behaviour we care about:
  - pacing >= 2.1 s between requests: 30 req/min is one request per 2.0 s; the extra 0.1 s
    absorbs clock jitter so a sliding-window limiter on their side never sees 31 in a minute.
  - retry 5xx / network errors with fixed 1 s, 2 s, 4 s waits (max 3 retries). Fixed, not
    jittered: the probe is a single client, and predictable timings make the log readable.
  - 429: wait Retry-After seconds and retry (max 3 times), never retry other 4xx.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

MAX_BODY_CHARS = 2048
RETRY_DELAYS = (1.0, 2.0, 4.0)
MAX_429_RETRIES = 3
INTERESTING_HEADERS = ("retry-after", "content-type", "x-request-id", "idempotency-key")

# 10-digit mobile (optionally prefixed by 91 / +91) not glued to other digits.
# AWBs/NDR ids have letters, pincodes are 6 digits, dates have dashes, so they don't match.
_PHONE = re.compile(r"(?<!\d)(?:\+?91)?(\d{8})(\d{2})(?!\d)")


def redact(text: str, api_key: str | None) -> str:
    """Remove the API key and mask phone numbers (keep last 2 digits) in any recorded string."""
    if api_key:
        text = text.replace(api_key, "***REDACTED_KEY***")
    return _PHONE.sub(lambda m: "********" + m.group(2), text)


@dataclass
class ProbeRecord:
    """One HTTP attempt (retries produce several records for the same logical request)."""

    step: str
    method: str
    path: str
    request_body: Any = None
    idempotency_key: str | None = None
    status: int | None = None  # None = network error / no response
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""  # redacted, truncated to MAX_BODY_CHARS
    latency_ms: float = 0.0
    attempt: int = 1
    error: str | None = None
    # The FULL parsed body, kept in memory only for findings. `body` above is truncated for the
    # report, and parsing a truncated body fails - that bug hid the /v1/ndr shape in run 1.
    parsed: Any = field(default=None, repr=False)

    def json(self) -> Any:
        """Full parsed body if available, else try the (possibly truncated) recorded text."""
        if self.parsed is not None:
            return self.parsed
        try:
            return json.loads(self.body)
        except (ValueError, TypeError):
            return None


class ProbeClient:
    """Paced, retrying, recording async HTTP wrapper. `sleep`/`monotonic` are injectable for tests."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        min_interval: float = 2.1,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        timeout: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.min_interval = min_interval
        self.records: list[ProbeRecord] = []
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_sent: float | None = None
        self._http = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=timeout)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _pace(self) -> None:
        """Sleep so consecutive requests are >= min_interval apart (global, across all steps)."""
        if self._last_sent is not None:
            wait = self.min_interval - (self._monotonic() - self._last_sent)
            if wait > 0:
                await self._sleep(wait)
        self._last_sent = self._monotonic()

    def _headers(self, idempotency_key: str | None) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        if idempotency_key:
            h["Idempotency-Key"] = idempotency_key
        return h

    async def request(
        self,
        step: str,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        pace: bool = True,
        retry: bool = True,
    ) -> ProbeRecord:
        """Send one logical request; returns the LAST attempt's record (all are in self.records)."""
        shown_path = path + ("?" + str(httpx.QueryParams(params)) if params else "")
        retries_5xx = 0
        retries_429 = 0
        attempt = 0
        while True:
            attempt += 1
            if pace:
                await self._pace()
            rec = ProbeRecord(
                step=step,
                method=method,
                path=redact(shown_path, self.api_key),
                request_body=json.loads(redact(json.dumps(json_body), self.api_key)) if json_body else None,
                idempotency_key=idempotency_key,
                attempt=attempt,
            )
            start = time.perf_counter()
            try:
                resp = await self._http.request(
                    method, path, json=json_body, params=params, headers=self._headers(idempotency_key)
                )
                rec.status = resp.status_code
                rec.headers = {
                    k: v
                    for k, v in resp.headers.items()
                    if k.lower() in INTERESTING_HEADERS or "ratelimit" in k.lower() or "rate-limit" in k.lower()
                }
                rec.body = redact(resp.text, self.api_key)[:MAX_BODY_CHARS]
                try:
                    rec.parsed = resp.json()
                except ValueError:
                    rec.parsed = None
            except httpx.HTTPError as exc:  # timeouts, connection resets, DNS…
                rec.error = f"{type(exc).__name__}: {exc}"
            rec.latency_ms = round((time.perf_counter() - start) * 1000, 1)
            self.records.append(rec)

            if not retry:
                return rec
            if rec.status == 429 and retries_429 < MAX_429_RETRIES:
                retries_429 += 1
                await self._sleep(_retry_after_seconds(rec.headers))
                continue
            transient = rec.status is None or rec.status >= 500
            if transient and retries_5xx < len(RETRY_DELAYS):
                await self._sleep(RETRY_DELAYS[retries_5xx])
                retries_5xx += 1
                continue
            return rec  # success, non-retryable 4xx, or retries exhausted


def _retry_after_seconds(headers: dict[str, str]) -> float:
    """Retry-After in seconds (we only expect the delta-seconds form); default 5 s if absent/odd."""
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
    try:
        return max(float(value), 0.0) if value is not None else 5.0
    except ValueError:
        return 5.0


# ---------------- step runner ----------------


@dataclass
class StepResult:
    name: str
    title: str
    finding: str = ""
    details: list[str] = field(default_factory=list)  # extra markdown lines (facts from data)
    error: str | None = None
    skipped: bool = False


StepFn = Callable[[Any], Awaitable[StepResult]]


async def run_steps(steps: list[tuple[str, str, StepFn]], ctx: Any) -> list[StepResult]:
    """Run (name, title, fn) in order. A failing step is recorded and the run continues."""
    results = []
    for name, title, fn in steps:
        print(f"[probe] {name}: {title}", flush=True)
        try:
            result = await fn(ctx)
            result.name, result.title = name, title
        except Exception as exc:  # deliberately broad: one broken step must not kill the run
            tb = traceback.format_exc(limit=3)
            result = StepResult(name, title, finding=f"Inconclusive: step raised {type(exc).__name__}: {exc}", error=tb)
        results.append(result)
    return results


# ---------------- report ----------------


def _excerpt(body: str, limit: int = 600) -> str:
    try:
        text = json.dumps(json.loads(body), indent=2, ensure_ascii=False)
    except (ValueError, TypeError):
        text = body
    return text if len(text) <= limit else text[:limit] + "\n… (truncated)"


def render_report(
    meta: dict[str, str],
    results: list[StepResult],
    records: list[ProbeRecord],
    summary: list[str],
    implications: list[str],
    api_key: str | None = None,
) -> str:
    """Markdown report: metadata, one section per step (requests, excerpt, Finding), summary."""
    out = [
        "# TMS sandbox observations",
        "",
        "Generated by `scripts/probe_tms.py`. Findings are derived only from the recorded responses below.",
        "",
        "## Run metadata",
        "",
    ]
    out += [f"- **{k}:** {v}" for k, v in meta.items()]
    for res in results:
        out += ["", f"## {res.name}: {res.title}", ""]
        recs = [r for r in records if r.step == res.name]
        if res.skipped:
            out.append("_Skipped._")
        if recs:
            out += ["| # | method | path | idem-key | status | ms | attempt |", "|---|---|---|---|---|---:|---:|"]
            for i, r in enumerate(recs, 1):
                key = (r.idempotency_key or "")[-8:]
                status = r.status if r.status is not None else f"ERR {r.error}"
                out.append(f"| {i} | {r.method} | `{r.path}` | {key} | {status} | {r.latency_ms} | {r.attempt} |")
            first_with_body = next((r for r in recs if r.body), None)
            if first_with_body:
                out += [
                    "",
                    f"Response excerpt ({first_with_body.method} {first_with_body.path}, "
                    f"status {first_with_body.status}):",
                    "",
                    "```json",
                    _excerpt(first_with_body.body),
                    "```",
                ]
            # Show distinct error bodies too: 4xx/5xx shapes are a key unknown.
            seen = {first_with_body.body if first_with_body else None}
            for r in recs:
                if r.status and r.status >= 400 and r.body not in seen:
                    seen.add(r.body)
                    out += [
                        "",
                        f"Error body ({r.method} {r.path}, status {r.status}):",
                        "",
                        "```json",
                        _excerpt(r.body, 400),
                        "```",
                    ]
        out += [""] + res.details
        out += ["", f"**Finding:** {res.finding}"]
        if res.error:
            out += ["", "```", res.error.strip(), "```"]
    out += ["", "## Summary", ""] + [f"- {s}" for s in summary]
    out += ["", "## Implications for the build", ""] + [f"- {s}" for s in implications]
    text = "\n".join(out) + "\n"
    return redact(text, api_key)  # belt and braces: the key must never reach the file


def records_to_json(records: list[ProbeRecord]) -> str:
    # Drop `parsed`: it is untruncated and unredacted (customer phones), so it never leaves memory.
    rows = [{k: v for k, v in asdict(r).items() if k != "parsed"} for r in records]
    return json.dumps(rows, indent=2, ensure_ascii=False)
