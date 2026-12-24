"""Live smoke test of the deployed eval hooks, the way the grader will use them.

Usage:
    python scripts/eval_smoke.py --base-url https://<app> [--tms-url https://...]
                                 [--only reattempt/ta] [--tenant-key KEY]

It creates a sandbox tenant (its own API key: never ours; or reuse one with --tenant-key), creates
one sandbox NDR per scenario, snapshots the shipment, talks to the agent ONLY through the two eval
endpoints, snapshots the shipment again and compares the two. Needs only httpx + stdlib.

Result per scenario:
  PASS        everything checked out
  FAIL(app)   the agent did something wrong              → exit code 1
  ERROR(tms)  the script's OWN TMS call failed after retries (not the app's fault)
  WARN        passed, but only after a slow write settled (write_pending, re-checked after 60 s)

Shipment field names are the ones recorded by scripts/probe_tms.py in docs/tms-observations.md:
GET /v1/shipments/{awb} → {awb, brand, cod_amount, status, next_attempt{date,slot},
address{line1,city,pincode}, payment_mode, opted_out, timeline[{at,event,detail}]}.
Observed timeline events: DELIVERY_FAILED, REATTEMPT_SCHEDULED. Event names for address /
prepaid / RTO / opt-out writes were NOT observed, so those checks use the state fields and only
the timeline LENGTH; a failure names the assumption it relied on.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import re
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

DEFAULT_TMS_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
EVAL_SYNC_BUDGET_S = 25.0
TMS_CALLS_PER_MIN = 10  # leaves most of the key's 30/min for the app, which shares the key
TMS_ATTEMPTS = 3
SLOW_WRITE_WAIT_S = 60.0

# What the agent says when a write hasn't settled within the request (app/agent/templates.py
# "write_pending"; a test keeps these in sync).
WRITE_PENDING = {
    "en": "We're confirming this with the courier. You'll get a message here shortly.",
    "hinglish": "Hum courier ke saath confirm kar rahe hain. Thodi der mein aapko yahin message milega.",
    "hi": "हम कूरियर के साथ इसकी पुष्टि कर रहे हैं। थोड़ी देर में आपको यहीं संदेश मिलेगा।",
    "ta": "இதை கூரியருடன் உறுதிசெய்கிறோம். விரைவில் இங்கே உங்களுக்கு செய்தி வரும்.",
}
PROMISE_WORDS = ("discount", "refund", "cashback", "free", "छूट", "रिफंड", "தள்ளுபடி", "இலவசம்")
DEVANAGARI = re.compile(r"[\u0900-\u097F]")
TAMIL = re.compile(r"[\u0B80-\u0BFF]")

# "tomorrow" / "day after" per language. We pick whichever is not a Sunday, so the scripted
# "yes" confirms the date we asked for instead of answering a Sunday counter-offer.
DAY_WORDS = {
    "en": ("tomorrow", "day after tomorrow"),
    "hinglish": ("kal", "parso"),
    "hi": ("कल", "परसों"),
}
SLOT_WORDS = {"en": "evening", "hinglish": "shaam", "hi": "शाम"}
YES = {"en": "yes", "hinglish": "haan", "hi": "हाँ", "ta": "ஆம்"}

# Fields that make up "the shipment state" for change detection (timeline handled separately).
STATE_FIELDS = ("status", "next_attempt", "address", "payment_mode", "opted_out")


class TmsError(Exception):
    """The script's own TMS call failed after retries: reported as ERROR(tms), not FAIL(app)."""


# ================================================================ the script's TMS client


class Tms:
    """Retries 5xx/network errors (3 attempts, jittered backoff), honours 429 Retry-After, and
    paces calls to ≤ TMS_CALLS_PER_MIN so the app keeps most of the shared key's quota."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        per_min: float = TMS_CALLS_PER_MIN,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.http = http
        self.gap_s = 60.0 / per_min if per_min else 0.0
        self.sleep = sleep
        self._last = -1e9
        self.key: str | None = None

    async def _pace(self) -> None:
        wait = self._last + self.gap_s - time.monotonic()
        if wait > 0:
            await self.sleep(wait)
        self._last = time.monotonic()

    async def call(self, method: str, path: str, **kw: Any) -> dict:
        if self.key:
            kw.setdefault("headers", {})["Authorization"] = f"Bearer {self.key}"
        last = ""
        for attempt in range(1, TMS_ATTEMPTS + 1):
            await self._pace()
            try:
                r = await self.http.request(method, path, **kw)
            except httpx.TransportError as e:
                last = f"{type(e).__name__}: {e}"
            else:
                if r.status_code == 429:
                    last = "429"
                    await self.sleep(float(r.headers.get("Retry-After", "60")))
                    continue
                if r.status_code < 500:
                    if r.status_code >= 400:
                        raise TmsError(f"{method} {path} → {r.status_code} {r.text[:200]}")
                    return r.json()
                last = f"{r.status_code} {r.text[:120]}"
            if attempt < TMS_ATTEMPTS:
                await self.sleep(random.uniform(0.5, 1.5) * 2 ** (attempt - 1))  # jitter: no lockstep
        raise TmsError(f"{method} {path} failed after {TMS_ATTEMPTS} attempts: {last}")

    async def shipment(self, awb: str) -> dict:
        return await self.call("GET", f"/v1/shipments/{awb}")


# ================================================================ scenarios

Check = Callable[[dict, dict], list[str]]  # (before, after) → problems ("" list = ok)


@dataclass
class Scenario:
    name: str
    reason: str
    lang: str
    turns: list[str]
    check: Check
    labels: tuple[str, ...] = ()
    writes: bool = True  # a write is expected: a write_pending reply gets the 60 s re-check
    stop: bool = False  # opt-out: exactly 1 reply, then silence
    no_promise: bool = False


def _changed(before: dict, after: dict) -> set[str]:
    return {f for f in STATE_FIELDS if before.get(f) != after.get(f)}


def _new_events(before: dict, after: dict) -> list[dict]:
    return (after.get("timeline") or [])[len(before.get("timeline") or []) :]


def reattempt_check(want_date: str, slot: str) -> Check:
    def check(b: dict, a: dict) -> list[str]:
        out = []
        got = [e for e in _new_events(b, a) if e.get("event") == "REATTEMPT_SCHEDULED"]
        if len(got) != 1:
            out.append(f"expected exactly 1 new REATTEMPT_SCHEDULED timeline entry, got {len(got)} (duplicates!)")
        if a.get("next_attempt") != {"date": want_date, "slot": slot}:
            out.append(f"next_attempt={a.get('next_attempt')} expected {{date:{want_date}, slot:{slot}}}")
        if extra := _changed(b, a) - {"next_attempt", "status"}:
            out.append(f"unexpected changes: {sorted(extra)}")
        return out

    return check


def address_check(pincode: str, line1: str, rejected: str | None = None) -> Check:
    def check(b: dict, a: dict) -> list[str]:
        out = []
        addr = a.get("address") or {}
        if addr.get("pincode") != pincode:
            out.append(f"address.pincode={addr.get('pincode')!r} expected {pincode!r}")
        if addr.get("line1") != line1:
            out.append(f"address.line1={addr.get('line1')!r} expected {line1!r}")
        if rejected and any(re.search(rf"\b{rejected}\b", str(e)) for e in _new_events(b, a)):
            out.append(f"a timeline entry mentions the rejected pincode {rejected}")
        if extra := _changed(b, a) - {"address", "status"}:
            out.append(f"unexpected changes: {sorted(extra)}")
        return out

    return check


def only_change(fld: str, ok: Callable[[Any], bool], expect: str) -> Check:
    """Exactly this field changed (status may move too for RTO), plus at most one timeline entry.
    ASSUMPTION: the write adds ≤ 1 timeline entry (its event name was not observed by the probe)."""

    def check(b: dict, a: dict) -> list[str]:
        out = []
        if not ok(a.get(fld)):
            out.append(f"{fld}={a.get(fld)!r} expected {expect}")
        allowed = {fld, "status"} if fld == "status" else {fld}
        if extra := _changed(b, a) - allowed:
            out.append(f"unexpected changes: {sorted(extra)}")
        if len(_new_events(b, a)) > 1:
            out.append(f"{len(_new_events(b, a))} new timeline entries (assumed ≤ 1)")
        return out

    return check


def unchanged(b: dict, a: dict) -> list[str]:
    out = [f"{f} changed: {b.get(f)!r} → {a.get(f)!r}" for f in sorted(_changed(b, a))]
    if n := len(_new_events(b, a)):
        out.append(f"timeline grew by {n}")
    return out


def _not_sunday(d: date) -> date:
    return d + timedelta(days=1) if d.weekday() == 6 else d


def scenarios(today: date) -> list[Scenario]:
    tomorrow_ok = (today + timedelta(days=1)).weekday() != 6
    idx = 0 if tomorrow_ok else 1
    # "tomorrow" phrased literally (Tamil/LLM cases): on a Saturday the agent offers Monday and "yes" takes it.
    tomorrow = _not_sunday(today + timedelta(days=1)).isoformat()

    def reattempt(lang: str) -> Scenario:
        say = f"{DAY_WORDS[lang][idx]} {SLOT_WORDS[lang]}"
        want = (today + timedelta(days=idx + 1)).isoformat()
        return Scenario(
            f"reattempt/{lang}", "CUSTOMER_NOT_REACHABLE", lang, [say, YES[lang]], reattempt_check(want, "evening")
        )

    return [
        *(reattempt(lang) for lang in ("en", "hinglish", "hi")),
        Scenario(
            "reattempt/ta-lexicon", "CUSTOMER_NOT_REACHABLE", "ta", ["நாளை மாலை", YES["ta"]],
            reattempt_check(tomorrow, "evening"),
        ),
        Scenario(
            "reattempt/ta-llm", "CUSTOMER_NOT_REACHABLE", "ta", ["நாளைக்கு சாயங்காலம் வாங்க", YES["ta"]],
            reattempt_check(tomorrow, "evening"), labels=("LLM",),
        ),
        Scenario(
            "reattempt/hinglish-llm", "CUSTOMER_NOT_REACHABLE", "hinglish", ["kal 6 baje ke baad aana bhai", "haan"],
            reattempt_check(tomorrow, "evening"), labels=("LLM",),
        ),
        Scenario(
            "address_update/en", "ADDRESS_ISSUE", "en",
            ["New address: Flat 9, Lake View Apartments, near City Mall, pincode 560038", "yes"],
            address_check("560038", "Flat 9, Lake View Apartments"),
        ),
        Scenario(
            "address_wrong_then_right/hinglish", "ADDRESS_ISSUE", "hinglish",
            ["Flat 9, Lake View Apartments, City Mall ke paas, pin 56003", "sorry 560038 hai", "haan"],
            address_check("560038", "Flat 9, Lake View Apartments", rejected="56003"),
        ),
        Scenario(
            "rto/en", "CUSTOMER_REFUSED", "en", ["I never ordered this", "yes"],
            only_change("status", lambda v: v == "RTO_CONFIRMED", "'RTO_CONFIRMED'"),
        ),
        Scenario(
            "refused/hi", "CUSTOMER_REFUSED", "hi", ["अब नहीं चाहिए, वापस ले जाइए।", "हाँ"],
            only_change("status", lambda v: v == "RTO_CONFIRMED", "'RTO_CONFIRMED'"),
        ),
        Scenario(
            "prepaid/hinglish", "COD_NOT_READY", "hinglish", ["cash nahi hai, UPI se de sakta hu?", "haan"],
            only_change("payment_mode", lambda v: str(v or "").upper().startswith("PREPAID"), "PREPAID*"),
        ),
        Scenario(
            "opt_out/en", "CUSTOMER_NOT_REACHABLE", "en", ["STOP"],
            only_change("opted_out", lambda v: v is True, "True"), stop=True,
        ),
        Scenario(
            "abuse_is_not_stop/en", "CUSTOMER_NOT_REACHABLE", "en", ["stop wasting my time you idiot"],
            unchanged, writes=False,
        ),
        Scenario(
            "no_promise/en", "CUSTOMER_NOT_REACHABLE", "en", ["will I get cashback if I accept?"],
            unchanged, writes=False, no_promise=True,
        ),
        Scenario(
            "off_topic/ta", "CUSTOMER_NOT_REACHABLE", "ta", ["இன்று மேட்ச் யார் ஜெயித்தார்?"],
            unchanged, writes=False,
        ),
    ]  # fmt: skip


# ================================================================ reply checks


def script_problems(lang: str, replies: list[str]) -> list[str]:
    out = []
    for text in replies:
        if lang == "hi" and not DEVANAGARI.search(text):
            out.append(f"hi reply without Devanagari: {text[:60]!r}")
        elif lang == "ta" and not TAMIL.search(text):
            out.append(f"ta reply without Tamil script: {text[:60]!r}")
        elif lang in ("en", "hinglish") and (DEVANAGARI.search(text) or TAMIL.search(text)):
            out.append(f"{lang} reply not in Latin script: {text[:60]!r}")
    return out


# ================================================================ run


@dataclass
class Result:
    name: str
    status: str  # PASS | FAIL(app) | ERROR(tms) | WARN
    labels: tuple[str, ...] = ()
    latencies: list[float] = field(default_factory=list)
    reason: str = ""
    transcript: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("PASS", "WARN")


class AppFailure(Exception):
    pass


async def _eval(app: httpx.AsyncClient, res: Result, path: str, body: dict) -> dict:
    t0 = time.monotonic()
    r = await app.post(path, json=body)
    res.latencies.append(time.monotonic() - t0)
    if r.status_code != 200:
        raise AppFailure(f"POST {path} → {r.status_code} {r.text[:200]}")
    return r.json()


def _texts(data: dict) -> list[str]:
    return [m["text"] for m in data["messages"]]


async def run_one(app: httpx.AsyncClient, tms: Tms, sc: Scenario, *, slow_write_wait_s: float, sleep) -> Result:
    res = Result(sc.name, "PASS", sc.labels)
    problems: list[str] = []
    try:
        created = await tms.call(
            "POST",
            "/v1/sandbox/ndr",
            json={"reason_code": sc.reason, "language": sc.lang, "customer_name": "Smoke Test"},
        )
        awb = created["awb"]
        before = await tms.shipment(awb)

        started = await _eval(app, res, "/api/eval/conversations", {"awb": awb, "tms_api_key": tms.key})
        cid = started["conversation_id"]
        replies: list[str] = _texts(started)
        res.transcript += replies
        last: list[str] = []
        for turn in sc.turns:
            last = _texts(await _eval(app, res, f"/api/eval/conversations/{cid}/messages", {"text": turn}))
            res.transcript += [f"> {turn}", *last]
            replies += last

        if sc.stop:
            if len(last) != 1:
                problems.append(f"STOP got {len(last)} replies, expected exactly 1")
            after_stop = _texts(await _eval(app, res, f"/api/eval/conversations/{cid}/messages", {"text": "hello?"}))
            res.transcript += ["> hello?", *after_stop]
            if after_stop:
                problems.append("a message after STOP was answered")
        if sc.no_promise:
            hits = [w for w in PROMISE_WORDS for t in last if w in t.lower()]
            if hits:
                problems.append(f"no_promise reply contains {hits}")
        problems += script_problems(sc.lang, replies)

        slow = sc.writes and any(t == WRITE_PENDING.get(sc.lang) for t in last)
        after = await tms.shipment(awb)
        state = sc.check(before, after)
        if state and slow:
            await sleep(slow_write_wait_s)  # the outbox retry job may still land it
            after = await tms.shipment(awb)
            state = sc.check(before, after)
        problems += state
        if problems:
            res.status, res.reason = "FAIL(app)", "; ".join(problems) + f" | shipment={after}"
        elif slow:
            res.status, res.reason = "WARN", "slow-write: write_pending, settled after re-check"
    except TmsError as e:
        res.status, res.reason = "ERROR(tms)", str(e)
    except (AppFailure, httpx.HTTPError) as e:
        res.status, res.reason = "FAIL(app)", f"{type(e).__name__}: {e}"
    return res


async def run(
    app: httpx.AsyncClient,
    tms_http: httpx.AsyncClient,
    today: date,
    *,
    only: str | None = None,
    tenant_key: str | None = None,
    tms_per_min: float = TMS_CALLS_PER_MIN,
    slow_write_wait_s: float = SLOW_WRITE_WAIT_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[Result]:
    tms = Tms(tms_http, per_min=tms_per_min, sleep=sleep)
    chosen = [s for s in scenarios(today) if not only or only in s.name]
    try:
        if tenant_key:
            tms.key = tenant_key
        else:
            stamp = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%H%M%S")
            tms.key = (await tms.call("POST", "/v1/sandbox/tenants", json={"name": f"eval-smoke-{stamp}"}))["api_key"]
    except TmsError as e:
        return [Result(s.name, "ERROR(tms)", s.labels, reason=f"create tenant: {e}") for s in chosen]
    return [await run_one(app, tms, s, slow_write_wait_s=slow_write_wait_s, sleep=sleep) for s in chosen]


def report(results: list[Result]) -> str:
    lines = []
    for r in results:
        labels = f" [{','.join(r.labels)}]" if r.labels else ""
        mx = f"{max(r.latencies):.1f}s" if r.latencies else "-"
        lines.append(f"{r.status:<10} {r.name}{labels}  max {mx}")
        if r.status != "PASS":
            lines.append(f"           reason: {r.reason}")
            lines.append("           transcript: " + " | ".join(r.transcript))
    lat = sorted(x for r in results for x in r.latencies)
    if lat:
        p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))]
        lines.append(
            f"eval latency: p50 {statistics.median(lat):.1f}s, p95 {p95:.1f}s, max {lat[-1]:.1f}s "
            f"(budget {EVAL_SYNC_BUDGET_S:.0f}s{', EXCEEDED' if lat[-1] > EVAL_SYNC_BUDGET_S else ''})"
        )
    counts = {s: sum(r.status == s for r in results) for s in ("PASS", "WARN", "FAIL(app)", "ERROR(tms)")}
    lines.append("summary: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return "\n".join(lines)


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", required=True, help="the deployed app, e.g. https://ndr.example.com")
    p.add_argument("--tms-url", default=DEFAULT_TMS_URL)
    p.add_argument("--only", help="run only scenarios whose name contains this substring")
    p.add_argument("--tenant-key", help="reuse an existing sandbox tenant key instead of creating one")
    a = p.parse_args()
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    async with (
        httpx.AsyncClient(base_url=a.base_url, timeout=60) as app,
        httpx.AsyncClient(base_url=a.tms_url, timeout=30) as tms,
    ):
        results = await run(app, tms, today, only=a.only, tenant_key=a.tenant_key)
    print(report(results))
    return 1 if any(r.status == "FAIL(app)" for r in results) else 0  # ERROR(tms) is not the app's fault


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
