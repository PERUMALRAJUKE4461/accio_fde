"""FakeTMS: a stateful, deterministic stand-in for the Dellivery TMS sandbox (httpx.MockTransport).

Behaviour mirrors the docs + what scripts/probe_tms.py observed on the real sandbox
(docs/tms-observations.md, run 2026-12-22). Anything the probe did not observe is marked "Known limitation".

Observed facts it reproduces:
  - error bodies {"error": {"code", "message"}}; 422 BAD_DATE / BAD_SLOT / BAD_PINCODE / NOT_SERVICEABLE
  - writes return the shipment state {"awb","status","next_attempt","address","payment_mode","payment_link","opted_out"}
  - same Idempotency-Key + same payload → identical 200, no replay header
  - same key + DIFFERENT payload → 200 with the ORIGINAL state (silently ignored, no error)
  - no key → every call commits (two REATTEMPT_SCHEDULED timeline events)
  - reattempt after RTO → 200 (the TMS does not protect us); any write after opt-out (except opt-out) → 409 OPTED_OUT
  - pincodes {"pincode","valid","serviceable"}; 5 digits → 200 valid=false; non-numeric → 404 "No such route"
  - list pages {"data","page","per_page","total","next_page"}, per_page capped at 50
  - 429 {"error":{"code":"RATE_LIMITED"}} + Retry-After (31st request in a minute, ~59 s)

Usage:
    clock = FakeClock(); fake = FakeTMS(ndrs=synthetic_ndrs(120), clock=clock)
    http = httpx.AsyncClient(transport=fake.transport)

Chaos knobs:
  fail_before_commit_rate  500 before any state change (any endpoint)
  lose_response_rate       COMMIT the write, then raise httpx.ReadTimeout (the response is "lost")
  lose_next / scripted     deterministic one-off injections for targeted tests
  latency_s                per-request latency on the fake clock (honours the client's read timeout)
  rate_limit_per_min       per-key sliding window → 429 + Retry-After
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import Counter, deque
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

from app.agent.dates import MAX_DAYS_AHEAD, SLOTS, is_valid_reattempt_date
from app.testing.clock import FakeClock

PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")
REPO_ROOT = Path(__file__).resolve().parents[3]
WRITE_ACTIONS = ("reattempt", "address", "payment-mode", "rto", "opt-out")


def synthetic_ndrs(n: int, seed: int = 0) -> list[dict[str, Any]]:
    """n NDR events with the pack's schema but no real customer data (safe for fixtures)."""
    rng = random.Random(seed)
    reasons = [
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    ]
    return [
        {
            "ndr_id": f"NDRFAKE{i:05d}",
            "awb": f"DLVFAKE{100000 + i}",
            "brand": "TestBrand",
            "reason_code": rng.choice(reasons),
            "courier_remark": "test remark",
            "attempt_no": rng.choice([1, 2]),
            "attempted_at": "2026-12-20T10:00:00Z",
            "payment_mode": "COD",
            "cod_amount": 500,
            # Distinct, obviously fake numbers so opt-out hashing and "no plaintext phone" tests mean something.
            "customer": {"name": f"Test Customer {i}", "phone": f"98765{i:05d}", "preferred_language": None},
            "address": {"line1": f"{i}, Test Street", "city": "Mumbai", "pincode": "400001"},
            "items": [{"sku": "SKU1", "name": "Thing", "qty": 1}],
        }
        for i in range(n)
    ]


def load_pack_ndrs(n: int, path: Path | None = None) -> list[dict[str, Any]]:
    """First n rows of the pilot pack (data/pilot_pack, falling back to reference/)."""
    if path is None:
        for cand in (REPO_ROOT / "data" / "pilot_pack", REPO_ROOT / "reference"):
            if (cand / "ndr_events.jsonl").is_file():
                path = cand / "ndr_events.jsonl"
                break
        else:
            raise FileNotFoundError("pilot pack ndr_events.jsonl not found")
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
            if len(rows) >= n:
                break
    return rows


def _json(status: int, body: Any, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers)


def _error(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return _json(status, {"error": {"code": code, "message": message}}, headers)


class FakeTMS:
    def __init__(
        self,
        *,
        ndrs: Iterable[dict[str, Any]] = (),
        clock: FakeClock | None = None,
        seed: int = 0,
        fail_before_commit_rate: float = 0.0,
        lose_response_rate: float = 0.0,
        latency_s: float = 0.0,
        rate_limit_per_min: int | None = None,
        unserviceable_pincodes: Iterable[str] = ("999999",),
        valid_keys: Iterable[str] | None = None,
        repeat_item_across_pages: bool = False,
        after_page: Callable[[int], None] | None = None,
    ) -> None:
        self.clock = clock or FakeClock()
        self.rng = random.Random(seed)
        self.fail_before_commit_rate = fail_before_commit_rate
        self.lose_response_rate = lose_response_rate
        self.latency_s = latency_s
        self.rate_limit_per_min = rate_limit_per_min
        self.unserviceable = set(unserviceable_pincodes)
        self.valid_keys = set(valid_keys) if valid_keys is not None else None
        self.repeat_item_across_pages = repeat_item_across_pages
        # Called with the page number after a /v1/ndr page is served (e.g. to simulate NDRs
        # being closed mid-sweep for the pagination-drift test).
        self.after_page = after_page

        self.ndrs: list[dict[str, Any]] = []
        self.shipments: dict[str, dict[str, Any]] = {}
        for row in ndrs:
            self._add_ndr(dict(row))
        # (api_key, idem_key) -> (payload_hash, status, body)
        self.idempotency: dict[tuple[str, str], tuple[str, int, Any]] = {}
        self.write_log: list[dict[str, Any]] = []  # append-only: one entry per COMMITTED write

        self.scripted: deque[httpx.Response | Exception] = deque()  # served first, one per request
        self.lose_next = 0  # lose the response of the next N successful writes
        self.requests: list[httpx.Request] = []  # every request received, for assertions
        self.calls_total = 0
        self.calls_by_path: Counter[str] = Counter()
        self.calls_by_key: Counter[str] = Counter()  # bearer key → calls (eval tenants must stay at 0)
        self._windows: dict[str, deque[float]] = {}
        self._sandbox_seq = 0

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # ------------------------------------------------------------------ introspection

    def committed_writes(self, awb: str | None = None, action: str | None = None) -> list[dict[str, Any]]:
        return [
            w for w in self.write_log if (awb is None or w["awb"] == awb) and (action is None or w["action"] == action)
        ]

    def reattempt_count(self, awb: str) -> int:
        return len(self.committed_writes(awb, "reattempt"))

    def close_ndr(self, ndr_id: str) -> None:
        for n in self.ndrs:
            if n["ndr_id"] == ndr_id:
                n["status"] = "closed"

    # ------------------------------------------------------------------ state helpers

    def _add_ndr(self, row: dict[str, Any]) -> dict[str, Any]:
        row.setdefault("status", "open")
        self.ndrs.append(row)
        self.shipments[row["awb"]] = {
            "awb": row["awb"],
            "brand": row.get("brand"),
            "status": "NDR",
            "payment_mode": row.get("payment_mode", "COD"),
            "cod_amount": row.get("cod_amount"),
            "address": dict(row.get("address", {})),
            "next_attempt": None,
            "opted_out": False,
            "payment_link": None,
            "timeline": [{"at": row.get("attempted_at"), "event": "DELIVERY_FAILED", "detail": row.get("reason_code")}],
        }
        return row

    def _write_view(self, ship: dict[str, Any]) -> dict[str, Any]:
        """What a write returns: the shipment state minus brand/cod/timeline (probe steps 10-15)."""
        keys = ("awb", "status", "next_attempt", "address", "payment_mode", "payment_link", "opted_out")
        return {k: ship[k] for k in keys}

    def _event(self, ship: dict[str, Any], event: str, detail: str) -> None:
        ship["timeline"].append({"at": self.clock.now_utc().isoformat(), "event": event, "detail": detail})

    def _rate_limited(self, key: str) -> httpx.Response | None:
        if self.rate_limit_per_min is None:
            return None
        now = self.clock.monotonic()
        win = self._windows.setdefault(key, deque())
        while win and win[0] <= now - 60:
            win.popleft()
        if len(win) >= self.rate_limit_per_min:
            retry_after = max(1, math.ceil(win[0] + 60 - now))
            return _error(429, "RATE_LIMITED", "Too many requests", {"Retry-After": str(retry_after)})
        win.append(now)
        return None

    # ------------------------------------------------------------------ HTTP entry point

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls_total += 1
        self.requests.append(request)
        path = request.url.path
        self.calls_by_path[f"{request.method} {path}"] += 1

        if self.latency_s:
            # Honour the client's read timeout: a slow server + short timeout = ReadTimeout,
            # and the clock only advances by what the client actually waited.
            read_timeout = (request.extensions.get("timeout") or {}).get("read")
            if read_timeout is not None and self.latency_s > read_timeout:
                await self.clock.sleep(read_timeout)
                raise httpx.ReadTimeout("fake latency exceeded read timeout", request=request)
            await self.clock.sleep(self.latency_s)

        if self.scripted:
            item = self.scripted.popleft()
            if isinstance(item, Exception):
                raise item
            return item

        if path == "/v1/sandbox/tenants" and request.method == "POST":
            self._sandbox_seq += 1
            return _json(
                201,
                {
                    "tenant_id": f"t{self._sandbox_seq}",
                    "api_key": f"fake_key_{self._sandbox_seq}",
                    "ndr_events": len(self.ndrs),
                },
            )

        auth = request.headers.get("Authorization", "")
        key = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
        self.calls_by_key[key] += 1
        if not key or (self.valid_keys is not None and key not in self.valid_keys):
            return _error(401, "UNAUTHORIZED", "Missing or invalid API key")  # Known limitation: real 401 code
        if (limited := self._rate_limited(key)) is not None:
            return limited
        if self.rng.random() < self.fail_before_commit_rate:
            return _error(500, "INTERNAL", "Upstream timeout")  # observed shape

        if request.method == "GET":
            return self._handle_get(request, path)
        if request.method == "POST":
            return self._handle_post(request, path, key)
        return _error(404, "NOT_FOUND", "No such route")

    # ------------------------------------------------------------------ reads

    def _handle_get(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/v1/ndr":
            return self._list_ndr(request.url.params)
        if m := re.fullmatch(r"/v1/shipments/([^/]+)", path):
            ship = self.shipments.get(m.group(1))
            return _json(200, ship) if ship else _error(404, "NOT_FOUND", "Unknown AWB")  # Known limitation: code
        if m := re.fullmatch(r"/v1/pincodes/([0-9]+)", path):
            pin = m.group(1)
            valid = bool(PINCODE_RE.match(pin))
            return _json(200, {"pincode": pin, "valid": valid, "serviceable": valid and pin not in self.unserviceable})
        return _error(404, "NOT_FOUND", "No such route")

    def _list_ndr(self, params: httpx.QueryParams) -> httpx.Response:
        page = int(params.get("page", 1))
        per_page = min(int(params.get("per_page", 50)), 50)  # server cap (probe step_04)
        rows = self.ndrs
        if status := params.get("status"):
            rows = [r for r in rows if r["status"] == status]
        if awb := params.get("awb"):
            rows = [r for r in rows if r["awb"] == awb]
        start = (page - 1) * per_page
        items = rows[start : start + per_page]
        if self.repeat_item_across_pages and page > 1 and start > 0:
            items = [rows[start - 1], *items]  # simulate an item shifting into the next page
        next_page = page + 1 if start + per_page < len(rows) else None
        if self.after_page is not None:
            self.after_page(page)
        # Shape observed in probe step_02.
        return _json(
            200, {"data": items, "page": page, "per_page": per_page, "total": len(rows), "next_page": next_page}
        )

    # ------------------------------------------------------------------ writes

    def _handle_post(self, request: httpx.Request, path: str, key: str) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if path == "/v1/webhooks":
            return _json(201, {"id": "wh_1", "url": body.get("url")})  # Known limitation: step_16 shape
        if path == "/v1/sandbox/ndr":
            self._sandbox_seq += 1
            row = synthetic_ndrs(1, seed=self._sandbox_seq)[0]
            row.update(
                ndr_id=f"NDRSBX{self._sandbox_seq:05d}",
                awb=f"DLVSBX{self._sandbox_seq:06d}",
                reason_code=body.get("reason_code", row["reason_code"]),
            )
            row["customer"]["name"] = body.get("customer_name", "Sandbox")
            row["customer"]["preferred_language"] = body.get("language")
            self._add_ndr(row)
            return _json(201, {k: v for k, v in row.items() if k != "status"})

        m = re.fullmatch(r"/v1/shipments/([^/]+)/([a-z-]+)", path)
        if not m or m.group(2) not in WRITE_ACTIONS:
            return _error(404, "NOT_FOUND", "No such route")
        awb, action = m.groups()
        if awb not in self.shipments:
            return _error(404, "NOT_FOUND", "Unknown AWB")

        idem = request.headers.get("Idempotency-Key")
        if idem and (stored := self.idempotency.get((key, idem))):
            # Same key → return the ORIGINAL stored response whether or not the payload matches
            # (probe 11a + 11b): no replay header, no conflict error.
            return self._maybe_lose(request, _json(stored[1], stored[2]))

        status, resp_body = self._apply(awb, action, body)
        if idem and status < 300:
            payload_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            self.idempotency[(key, idem)] = (payload_hash, status, resp_body)
        response = _json(status, resp_body)
        return self._maybe_lose(request, response) if status < 300 else response

    def _maybe_lose(self, request: httpx.Request, response: httpx.Response) -> httpx.Response:
        """Simulate the TMS committing a write and the response never arriving."""
        lose = self.lose_next > 0 or self.rng.random() < self.lose_response_rate
        if lose:
            self.lose_next = max(0, self.lose_next - 1)
            raise httpx.ReadTimeout("response lost after commit", request=request)
        return response

    def _apply(self, awb: str, action: str, body: dict[str, Any]) -> tuple[int, Any]:
        """Validate + commit one write. Returns (status, body). Commits only on 2xx."""
        ship = self.shipments[awb]
        if ship["opted_out"] and action != "opt-out":
            # Observed for reattempt (step_15). Known limitation: other writes after opt-out assumed the same.
            return 409, {"error": {"code": "OPTED_OUT", "message": "Customer opted out of messages"}}

        if action == "reattempt":
            today = self.clock.today_ist()
            try:
                d = date.fromisoformat(str(body.get("date")))
            except ValueError:
                d = None
            if d is None or not is_valid_reattempt_date(d, today):
                # Observed message format; the window end is today+3 (the server doesn't mention Sundays).
                last = today + timedelta(days=MAX_DAYS_AHEAD)
                return 422, {"error": {"code": "BAD_DATE", "message": f"date must be between {today} and {last}"}}
            if body.get("slot") not in SLOTS:
                return 422, {"error": {"code": "BAD_SLOT", "message": "slot must be morning, afternoon or evening"}}
            # Note: allowed even after RTO_CONFIRMED (probe step_14) - the agent must guard this.
            ship["status"] = "REATTEMPT_SCHEDULED"
            ship["next_attempt"] = {"date": d.isoformat(), "slot": body["slot"]}
            self._event(ship, "REATTEMPT_SCHEDULED", f"{d} {body['slot']}: {body.get('note', '')}")
        elif action == "address":
            pin = str(body.get("pincode", ""))
            if not PINCODE_RE.match(pin):
                return 422, {"error": {"code": "BAD_PINCODE", "message": "pincode must be 6 digits"}}
            if pin in self.unserviceable:
                return 422, {"error": {"code": "NOT_SERVICEABLE", "message": "We do not deliver to this pincode"}}
            if not body.get("line1") or not body.get("city"):
                # Known limitation: missing line1/city response unobserved.
                return 422, {"error": {"code": "BAD_ADDRESS", "message": "line1 and city required"}}
            ship["address"] = {k: body.get(k) for k in ("line1", "landmark", "city", "pincode")}
            self._event(ship, "ADDRESS_UPDATED", body["line1"])  # no auto re-attempt (probe step_12)
        elif action == "payment-mode":
            if body.get("mode") != "prepaid":
                # Known limitation: the real error for a non-prepaid mode was not observed.
                return 422, {"error": {"code": "BAD_MODE", "message": "mode must be prepaid"}}
            ship["payment_mode"] = "PREPAID_PENDING"
            ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
            self._event(ship, "PAYMENT_MODE_CHANGED", "prepaid")  # Known limitation: event name unobserved
        elif action == "rto":
            ship["status"] = "RTO_CONFIRMED"
            ship["next_attempt"] = None
            self._event(ship, "RTO_CONFIRMED", body.get("reason", ""))  # Known limitation: event name unobserved
        elif action == "opt-out":
            ship["opted_out"] = True
            self._event(ship, "OPTED_OUT", "")  # Known limitation: event name unobserved

        self.write_log.append({"awb": awb, "action": action, "payload": body, "at": self.clock.now_utc().isoformat()})
        for n in self.ndrs:
            if n["awb"] == awb:
                n["status"] = "closed"
        return 200, self._write_view(ship)
