"""Probe the Dellivery TMS sandbox and record what it ACTUALLY does (PLAN.md §1 "Still unknown").

Usage:
    python scripts/probe_tms.py --create-tenant perumal-probe
    python scripts/probe_tms.py --api-key KEY [--include-rate-test] [--out docs/tms-observations.md]

Key resolution: --api-key, else TMS_API_KEY from env, else .env.probe (written by --create-tenant).
Safety: destructive writes only touch NDRs this script creates via POST /v1/sandbox/ndr,
never the 2,000 seeded ones. Every step is isolated: failures are recorded, the run continues.
Findings are computed from recorded responses only; anything unclear is reported "Inconclusive".
Expected duration: ~45 paced paging calls + ~60 others at 2.1 s each, i.e. roughly 4-6 minutes.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
# Make `scripts.probe_lib` and the backend's `app` package importable when run as a plain script.
sys.path[:0] = [str(REPO_ROOT), str(REPO_ROOT / "backend")]

from app.agent.dates import SLOTS, valid_reattempt_dates  # noqa: E402
from app.clock import IST, today_ist  # noqa: E402
from scripts.probe_lib import (  # noqa: E402
    ProbeClient,
    ProbeRecord,
    StepResult,
    records_to_json,
    render_report,
    run_steps,
)

DEFAULT_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
REASONS = ["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED", "CUSTOMER_REFUSED", "COD_NOT_READY"]

# Fresh sandbox NDRs: (purpose, reason_code, language). Covers all 5 reasons and all 4 languages,
# and gives each destructive step its own shipment so steps can't contaminate each other.
FRESH_PLAN = [
    ("reattempt_validation", "CUSTOMER_NOT_REACHABLE", "en"),
    ("idem_same_key", "CUSTOMER_NOT_REACHABLE", "hinglish"),
    ("idem_no_key", "FUTURE_DELIVERY_REQUESTED", "hi"),
    ("address", "ADDRESS_ISSUE", "ta"),
    ("payment", "COD_NOT_READY", "hinglish"),
    ("rto", "CUSTOMER_REFUSED", "en"),
    ("opt_out", "CUSTOMER_NOT_REACHABLE", "hi"),
    ("spare", "FUTURE_DELIVERY_REQUESTED", "ta"),
]


@dataclass
class Ctx:
    client: ProbeClient
    today: date
    args: argparse.Namespace
    tenant_name: str | None = None
    sample_awb: str | None = None
    sample_pincode: str | None = None
    fresh: dict[str, str] = field(default_factory=dict)  # purpose -> AWB
    facts: dict[str, Any] = field(default_factory=dict)  # cross-step facts for the summary


# ---------------- tiny helpers for unknown response shapes ----------------


def deep_find(obj: Any, key: str) -> Any:
    """First value for `key` anywhere in nested dicts/lists (shapes are undocumented)."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            found = deep_find(v, key)
            if found is not None:
                return found
    return None


def find_items(body: Any) -> list[dict]:
    """The list of NDR items in a list response: the body itself, or its first list-of-dicts value."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for v in body.values():
            if isinstance(v, list) and (not v or isinstance(v[0], dict)):
                return v
    return []


def ids(items: list[dict]) -> list[str]:
    return [str(i.get("ndr_id") or i.get("id")) for i in items]


def status_list(recs: list[ProbeRecord]) -> str:
    return ", ".join(str(r.status) for r in recs)


def k() -> str:
    """A fresh idempotency key for requests where we deliberately want a NEW logical write."""
    return f"probe-{uuid.uuid4()}"


def need_fresh(ctx: Ctx, purpose: str) -> str:
    awb = ctx.fresh.get(purpose)
    if not awb:
        raise RuntimeError(f"no fresh sandbox AWB for '{purpose}' (step_09 failed to create it)")
    return awb


async def get(ctx: Ctx, step: str, path: str, **kw: Any) -> ProbeRecord:
    return await ctx.client.request(step, "GET", path, **kw)


async def post(ctx: Ctx, step: str, path: str, body: Any, key: str | None = None) -> ProbeRecord:
    return await ctx.client.request(step, "POST", path, json_body=body, idempotency_key=key)


async def shipment_snapshot(ctx: Ctx, step: str, awb: str) -> tuple[ProbeRecord, list]:
    rec = await get(ctx, step, f"/v1/shipments/{awb}")
    timeline = deep_find(rec.json(), "timeline")
    return rec, timeline if isinstance(timeline, list) else []


def timeline_types(timeline: list) -> list[str]:
    out = []
    for e in timeline:
        if isinstance(e, dict):
            out.append(str(e.get("event") or e.get("type") or e.get("status") or e.get("action") or sorted(e)))
        else:
            out.append(str(e))
    return out


# ---------------- steps ----------------


async def step_01(ctx: Ctx) -> StepResult:
    if not ctx.tenant_name:
        return StepResult(
            "", "", finding="Skipped: using an existing key (--api-key / env / .env.probe).", skipped=True
        )
    rec = await post(ctx, "step_01", "/v1/sandbox/tenants", {"name": ctx.tenant_name})
    body = rec.json()
    key = deep_find(body, "api_key") or deep_find(body, "key") or deep_find(body, "token")
    if not isinstance(key, str):
        return StepResult("", "", finding=f"Inconclusive: status {rec.status}, no api_key/key/token field found.")
    ctx.client.api_key = key
    (REPO_ROOT / ".env.probe").write_text(f"TMS_API_KEY={key}\n", encoding="utf-8")
    print(f"[probe] tenant created, key ...{key[-4:]} saved to .env.probe")
    rec.body = rec.body.replace(key, "***REDACTED_KEY***")
    keys = sorted(body) if isinstance(body, dict) else type(body).__name__
    return StepResult("", "", finding=f"Status {rec.status}; response top-level keys: {keys}.")


async def step_02(ctx: Ctx) -> StepResult:
    rec = await get(ctx, "step_02", "/v1/ndr", params={"page": 1, "per_page": 50})
    body = rec.json()
    items = find_items(body)
    if items:
        ctx.sample_awb = items[0].get("awb")
        pin = deep_find(items[0], "pincode")
        ctx.sample_pincode = str(pin) if pin else None
    top = sorted(body) if isinstance(body, dict) else type(body).__name__
    item_keys = sorted(items[0]) if items else []
    np = body.get("next_page", "<absent>") if isinstance(body, dict) else "<absent>"
    meta = {k: v for k, v in body.items() if not isinstance(v, list)} if isinstance(body, dict) else {}
    return StepResult(
        "",
        "",
        finding=f"Status {rec.status}; top-level keys {top}; {len(items)} items on page 1; "
        f"item keys {item_keys}; next_page = {np!r}; non-list fields {meta}.",
    )


async def step_03(ctx: Ctx) -> StepResult:
    page, seen, dupes, pages = 1, set(), 0, 0
    total_items = 0
    while page and pages < 100:  # hard stop so a pagination bug can't loop forever
        rec = await get(ctx, "step_03", "/v1/ndr", params={"page": page, "per_page": 50})
        if rec.status != 200:
            return StepResult("", "", finding=f"Inconclusive: page {page} ended with status {rec.status}.")
        body = rec.json()
        items = find_items(body)
        pages += 1
        total_items += len(items)
        for i in ids(items):
            dupes += i in seen
            seen.add(i)
        page = body.get("next_page") if isinstance(body, dict) else None
    fives = sum(1 for r in ctx.client.records if r.step == "step_03" and r.status and r.status >= 500)
    ctx.facts["ndr_total"] = len(seen)
    return StepResult(
        "",
        "",
        finding=f"{pages} pages, {total_items} items, {len(seen)} unique ids, {dupes} duplicates across pages, "
        f"{fives} 5xx responses while paging (retried).",
    )


async def step_04(ctx: Ctx) -> StepResult:
    rec = await get(ctx, "step_04", "/v1/ndr", params={"page": 1, "per_page": 200})
    n = len(find_items(rec.json()))
    if rec.status != 200:
        return StepResult("", "", finding=f"per_page=200 rejected with status {rec.status} (see error body).")
    verdict = "honoured" if n == 200 else f"capped or limited ({n} items returned)"
    return StepResult("", "", finding=f"Status 200; per_page=200 returned {n} items ⇒ {verdict}.")


async def step_05(ctx: Ctx) -> StepResult:
    parts = []
    for st in ("open", "closed"):
        rec = await get(ctx, "step_05", "/v1/ndr", params={"status": st, "page": 1, "per_page": 50})
        body = rec.json()
        items = find_items(body)
        statuses = sorted({str(i.get("status")) for i in items})
        parts.append(f"status={st}: HTTP {rec.status}, {len(items)} items on page 1, item status values {statuses}")
    return StepResult("", "", finding="; ".join(parts) + ".")


async def step_06(ctx: Ctx) -> StepResult:
    if not ctx.sample_awb:
        raise RuntimeError("no sample AWB from step_02")
    rec = await get(ctx, "step_06", "/v1/ndr", params={"awb": ctx.sample_awb})
    items = find_items(rec.json())
    match = all(i.get("awb") == ctx.sample_awb for i in items)
    return StepResult("", "", finding=f"Status {rec.status}; {len(items)} item(s); all match the AWB filter: {match}.")


async def step_07(ctx: Ctx) -> StepResult:
    if not ctx.sample_awb:
        raise RuntimeError("no sample AWB from step_02")
    rec, timeline = await shipment_snapshot(ctx, "step_07", ctx.sample_awb)
    body = rec.json()
    top = sorted(body) if isinstance(body, dict) else type(body).__name__
    entry_keys = sorted(timeline[0]) if timeline and isinstance(timeline[0], dict) else None
    return StepResult(
        "",
        "",
        finding=f"Status {rec.status}; top-level keys {top}; timeline has {len(timeline)} entries; "
        f"entry keys {entry_keys}; shipment status = {deep_find(body, 'status')!r}.",
    )


async def step_08(ctx: Ctx) -> StepResult:
    valid = ctx.sample_pincode or "400013"
    parts = []
    for pin in (valid, "41102", "999999", "abcdef"):
        rec = await get(ctx, "step_08", f"/v1/pincodes/{pin}")
        serviceable = deep_find(rec.json(), "serviceable")
        parts.append(f"{pin} → {rec.status} (serviceable={serviceable!r})")
        if pin == valid and rec.status == 200:
            ctx.facts["serviceable_pincode"] = pin
    return StepResult("", "", finding="; ".join(parts) + ".")


async def step_09(ctx: Ctx) -> StepResult:
    shapes = []
    for i, (purpose, reason, lang) in enumerate(FRESH_PLAN, 1):
        body = {"reason_code": reason, "language": lang, "customer_name": f"Probe Test {i}"}
        rec = await post(ctx, "step_09", "/v1/sandbox/ndr", body)
        awb = deep_find(rec.json(), "awb")
        if rec.status and rec.status < 300 and awb:
            ctx.fresh[purpose] = str(awb)
        shapes.append(f"{reason}/{lang} → {rec.status}{'' if awb else ' (no awb in body)'}")
    ok = len(ctx.fresh)
    return StepResult(
        "",
        "",
        details=[f"- {s}" for s in shapes],
        finding=f"{ok}/{len(FRESH_PLAN)} sandbox NDRs created with an AWB in the response.",
    )


async def step_10(ctx: Ctx) -> StepResult:
    awb = need_fresh(ctx, "reattempt_validation")
    t = ctx.today
    days_to_sunday = (6 - t.weekday()) % 7
    sunday = t + timedelta(days=days_to_sunday or 7)
    sunday_in_window = days_to_sunday <= 3
    valid = valid_reattempt_dates(t)[0]
    # Invalid cases first: if the valid one ran first, later rejections could be "already scheduled".
    cases = [
        (
            "sunday" + ("" if sunday_in_window else " (outside window too)"),
            {"date": sunday.isoformat(), "slot": "morning"},
        ),
        ("today+4", {"date": (t + timedelta(days=4)).isoformat(), "slot": "morning"}),
        ("yesterday", {"date": (t - timedelta(days=1)).isoformat(), "slot": "morning"}),
        ("slot=night", {"date": valid.isoformat(), "slot": "night"}),
        ("missing slot", {"date": valid.isoformat()}),
        ("valid", {"date": valid.isoformat(), "slot": SLOTS[0], "note": "probe"}),
    ]
    lines = []
    for label, payload in cases:
        rec = await post(ctx, "step_10", f"/v1/shipments/{awb}/reattempt", payload, key=k())
        lines.append(f"{label} ({payload.get('date')}) → {rec.status}")
        ctx.facts[f"reattempt_{label.split()[0]}"] = rec.status
    return StepResult("", "", finding="; ".join(lines) + f". IST today used: {t} ({t:%a}).")


async def step_11(ctx: Ctx) -> StepResult:
    awb = need_fresh(ctx, "idem_same_key")
    dates = valid_reattempt_dates(ctx.today)
    payload = {"date": dates[0].isoformat(), "slot": "evening", "note": "probe idem"}
    key = k()
    a1 = await post(ctx, "step_11", f"/v1/shipments/{awb}/reattempt", payload, key=key)
    a2 = await post(ctx, "step_11", f"/v1/shipments/{awb}/reattempt", payload, key=key)
    same = a1.status == a2.status and a1.body == a2.body
    other = {**payload, "slot": "morning", "date": dates[-1].isoformat()}
    b = await post(ctx, "step_11", f"/v1/shipments/{awb}/reattempt", other, key=key)
    _, tl_a = await shipment_snapshot(ctx, "step_11", awb)

    awb_c = need_fresh(ctx, "idem_no_key")
    c1 = await post(ctx, "step_11", f"/v1/shipments/{awb_c}/reattempt", payload)
    c2 = await post(ctx, "step_11", f"/v1/shipments/{awb_c}/reattempt", payload)
    _, tl_c = await shipment_snapshot(ctx, "step_11", awb_c)
    n_re_c = sum("reattempt" in t.lower() for t in timeline_types(tl_c))

    ctx.facts.update(idem_replay=(a1.status, a2.status, same), idem_diff_payload=b.status, no_key_reattempts=n_re_c)
    return StepResult(
        "",
        "",
        details=[
            f"- (a) same key + same payload: {a1.status} then {a2.status}; bodies identical: {same}",
            f"- (b) same key + different payload: {b.status}",
            f"- timeline after (a)+(b): {timeline_types(tl_a)}",
            f"- (c) no key, same payload twice: {c1.status}, {c2.status}; timeline: {timeline_types(tl_c)}",
        ],
        finding=f"Replay → {a2.status} (identical body: {same}); different payload under same key → {b.status}; "
        f"without a key the timeline shows {n_re_c} reattempt-like entries.",
    )


async def step_12(ctx: Ctx) -> StepResult:
    awb = need_fresh(ctx, "address")
    snap, _ = await shipment_snapshot(ctx, "step_12", awb)
    city = deep_find(snap.json(), "city") or "Mumbai"
    pin = ctx.facts.get("serviceable_pincode") or ctx.sample_pincode or "400013"
    good = {"line1": "Flat 1, Probe Test Building", "landmark": "Probe Landmark", "city": city, "pincode": pin}
    r1 = await post(ctx, "step_12", f"/v1/shipments/{awb}/address", good, key=k())
    r2 = await post(ctx, "step_12", f"/v1/shipments/{awb}/address", {**good, "pincode": "41102"}, key=k())
    r3 = await post(ctx, "step_12", f"/v1/shipments/{awb}/address", {**good, "pincode": "999999"}, key=k())
    _, tl = await shipment_snapshot(ctx, "step_12", awb)
    types = timeline_types(tl)
    auto = any("reattempt" in t.lower() for t in types)
    ctx.facts["address_auto_reattempt"] = auto
    return StepResult(
        "",
        "",
        details=[f"- timeline after address updates: {types}"],
        finding=f"Valid address → {r1.status}; 5-digit pincode → {r2.status}; 999999 → {r3.status}; "
        f"reattempt-like timeline entry after address update: {auto}.",
    )


async def step_13(ctx: Ctx) -> StepResult:
    awb = need_fresh(ctx, "payment")
    key = k()
    r1 = await post(ctx, "step_13", f"/v1/shipments/{awb}/payment-mode", {"mode": "prepaid"}, key=key)
    r2 = await post(ctx, "step_13", f"/v1/shipments/{awb}/payment-mode", {"mode": "prepaid"}, key=key)
    r3 = await post(ctx, "step_13", f"/v1/shipments/{awb}/payment-mode", {"mode": "prepaid"}, key=k())
    link = deep_find(r1.json(), "payment_link") or deep_find(r1.json(), "link")
    return StepResult(
        "",
        "",
        finding=f"Same key twice → {r1.status}, {r2.status} (identical body: {r1.body == r2.body}); "
        f"new key on already-prepaid → {r3.status}; payment link field present: {link is not None}.",
    )


async def step_14(ctx: Ctx) -> StepResult:
    awb = need_fresh(ctx, "rto")
    r1 = await post(ctx, "step_14", f"/v1/shipments/{awb}/rto", {"reason": "probe test"}, key=k())
    payload = {"date": valid_reattempt_dates(ctx.today)[0].isoformat(), "slot": "morning"}
    r2 = await post(ctx, "step_14", f"/v1/shipments/{awb}/reattempt", payload, key=k())
    ctx.facts["reattempt_after_rto"] = r2.status
    return StepResult("", "", finding=f"RTO → {r1.status}; reattempt after RTO → {r2.status}.")


async def step_15(ctx: Ctx) -> StepResult:
    awb = need_fresh(ctx, "opt_out")
    r1 = await post(ctx, "step_15", f"/v1/shipments/{awb}/opt-out", {}, key=k())
    r2 = await post(ctx, "step_15", f"/v1/shipments/{awb}/opt-out", {}, key=k())
    payload = {"date": valid_reattempt_dates(ctx.today)[0].isoformat(), "slot": "morning"}
    r3 = await post(ctx, "step_15", f"/v1/shipments/{awb}/reattempt", payload, key=k())
    return StepResult(
        "",
        "",
        finding=f"Opt-out → {r1.status}; second opt-out (new key) → {r2.status}; "
        f"reattempt after opt-out → {r3.status}.",
    )


async def step_16(ctx: Ctx) -> StepResult:
    base = os.getenv("APP_BASE_URL", "").rstrip("/")
    if not base or "localhost" in base:
        return StepResult("", "", finding="Skipped: APP_BASE_URL not set to a public URL.", skipped=True)
    rec = await post(ctx, "step_16", "/v1/webhooks", {"url": f"{base}/api/webhooks/tms"})
    return StepResult("", "", finding=f"Webhook registration → {rec.status}.")


async def step_17(ctx: Ctx) -> StepResult:
    if not ctx.args.include_rate_test:
        return StepResult("", "", finding="Skipped: run with --include-rate-test.", skipped=True)
    pin = ctx.facts.get("serviceable_pincode") or "400013"
    first_429, retry_afters, fives = None, [], 0
    for i in range(1, 36):
        # No pacing, no retries: we WANT to hit the limit and see its exact behaviour.
        rec = await ctx.client.request("step_17", "GET", f"/v1/pincodes/{pin}", pace=False, retry=False)
        if rec.status == 429:
            first_429 = first_429 or i
            ra = next((v for h, v in rec.headers.items() if h.lower() == "retry-after"), None)
            retry_afters.append(ra)
        elif rec.status and rec.status >= 500:
            fives += 1
    return StepResult(
        "",
        "",
        finding=f"First 429 at burst request #{first_429}; Retry-After values {sorted(set(map(str, retry_afters)))}; "
        f"{fives} non-429 5xx in the burst.",
    )


STEPS = [
    ("step_01", "Create tenant", step_01),
    ("step_02", "GET /v1/ndr page 1 (shape)", step_02),
    ("step_03", "Page through all of /v1/ndr", step_03),
    ("step_04", "per_page=200 cap", step_04),
    ("step_05", "status=open / status=closed", step_05),
    ("step_06", "Filter by awb", step_06),
    ("step_07", "GET /v1/shipments/{awb} shape", step_07),
    ("step_08", "Pincode serviceability", step_08),
    ("step_09", "Create fresh sandbox NDRs", step_09),
    ("step_10", "Reattempt validation", step_10),
    ("step_11", "Idempotency semantics", step_11),
    ("step_12", "Address update + auto re-attempt?", step_12),
    ("step_13", "Payment mode prepaid", step_13),
    ("step_14", "RTO then reattempt", step_14),
    ("step_15", "Opt-out then reattempt", step_15),
    ("step_16", "Webhook registration", step_16),
    ("step_17", "Rate-limit burst", step_17),
]


def summarize(records: list[ProbeRecord], facts: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Summary stats and build implications, each derived from recorded data."""
    answered = [r for r in records if r.status is not None]
    fives = sum(1 for r in answered if r.status >= 500)
    lat = sorted(r.latency_ms for r in answered) or [0.0]
    p95 = lat[min(len(lat) - 1, int(0.95 * len(lat)))]
    summary = [
        f"Requests: {len(records)} attempts, {len(records) - len(answered)} network errors.",
        f"5xx rate: {fives}/{len(answered)} = {100 * fives / max(len(answered), 1):.1f}%.",
        f"Latency: mean {statistics.mean(lat):.0f} ms, p95 {p95:.0f} ms.",
    ]
    imp = []
    replay = facts.get("idem_replay")
    if replay:
        s1, s2, same = replay
        imp.append(
            f"M2/M5: replaying an Idempotency-Key returned {s2} (first {s1}, identical body {same}); "
            "the client must treat that response as success of the original write."
        )
    diff = facts.get("idem_diff_payload")
    if diff is not None:
        if diff == 409 or diff == 422:
            imp.append(
                f"M5: same key + different payload → {diff}; derive keys from the canonical payload hash "
                "so a changed mind gets a new key and never collides."
            )
        else:
            imp.append(
                f"M5: same key + different payload → {diff} (no conflict error), so the TMS may silently keep "
                "the original; keys MUST include the payload hash."
            )
    nk = facts.get("no_key_reattempts")
    if nk is not None:
        imp.append(
            f"M2: without a key, two identical writes produced {nk} reattempt-like timeline entries "
            "⇒ " + ("never send writes without a key." if nk >= 2 else "inconclusive; still always send a key.")
        )
    if "address_auto_reattempt" in facts:
        imp.append(
            "M4/M5: address update "
            + ("DID" if facts["address_auto_reattempt"] else "did NOT")
            + " add a reattempt-like timeline entry ⇒ "
            + (
                "don't send a separate /reattempt."
                if facts["address_auto_reattempt"]
                else "write the address only (matches gold labels)."
            )
        )
    if "reattempt_sunday" in facts:
        imp.append(
            f"M4: Sunday → {facts['reattempt_sunday']}, today+4 → {facts.get('reattempt_today+4')}, "
            f"yesterday → {facts.get('reattempt_yesterday')}; the validator must reject these BEFORE calling the TMS."
        )
    if "reattempt_after_rto" in facts:
        imp.append(
            f"M4: reattempt after RTO → {facts['reattempt_after_rto']}; once RTO is written, the agent "
            "must not offer re-delivery."
        )
    imp.append(
        f"M2: observed 5xx rate {100 * fives / max(len(answered), 1):.1f}% "
        "⇒ retry budget and verify-on-exhaustion are needed."
    )
    return summary, imp


def load_key(cli_key: str | None) -> str | None:
    if cli_key:
        return cli_key
    if os.getenv("TMS_API_KEY"):
        return os.environ["TMS_API_KEY"]
    env_probe = REPO_ROOT / ".env.probe"
    if env_probe.is_file():
        for line in env_probe.read_text(encoding="utf-8").splitlines():
            if line.startswith("TMS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return None


async def main_async(args: argparse.Namespace) -> int:
    key = None if args.create_tenant else load_key(args.api_key)
    if not key and not args.create_tenant:
        print("No API key: pass --api-key, set TMS_API_KEY, or use --create-tenant NAME.")
        return 2
    client = ProbeClient(args.base_url, key)
    started = datetime.now(UTC)
    ctx = Ctx(client=client, today=today_ist(), args=args, tenant_name=args.create_tenant)
    try:
        results = await run_steps(STEPS, ctx)
    finally:
        await client.aclose()

    final_key = client.api_key
    summary, implications = summarize(client.records, ctx.facts)
    meta = {
        "Started (UTC)": started.isoformat(timespec="seconds"),
        "Started (IST)": started.astimezone(IST).isoformat(timespec="seconds"),
        "IST business date": f"{ctx.today} ({ctx.today:%A})",
        "Base URL": args.base_url,
        "Key suffix": f"…{final_key[-4:]}" if final_key else "none",
        "Flags": f"create_tenant={bool(args.create_tenant)}, include_rate_test={args.include_rate_test}",
    }
    report = render_report(meta, results, client.records, summary, implications, api_key=final_key)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")

    raw_dir = REPO_ROOT / "data" / "probe"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw = raw_dir / f"run-{started:%Y%m%dT%H%M%SZ}.json"
    text = records_to_json(client.records)
    raw.write_text(text.replace(final_key, "***REDACTED_KEY***") if final_key else text, encoding="utf-8")
    print(f"[probe] wrote {args.out} and {raw}")
    for line in summary:
        print("[probe]", line)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Probe the Dellivery TMS sandbox.")
    p.add_argument("--base-url", default=os.getenv("TMS_BASE_URL", DEFAULT_BASE_URL))
    g = p.add_mutually_exclusive_group()
    g.add_argument("--api-key")
    g.add_argument("--create-tenant", metavar="NAME")
    p.add_argument("--include-rate-test", action="store_true")
    p.add_argument("--out", type=Path, default=REPO_ROOT / "docs" / "tms-observations.md")
    return asyncio.run(main_async(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
