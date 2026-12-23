"""Live smoke test of the deployed eval hooks, the way the grader will use them.

Usage:
    python scripts/eval_smoke.py --base-url https://<app> [--tms-url https://...]

It creates a fresh sandbox tenant (its own API key: never ours), creates one sandbox NDR per
scenario, talks to the agent ONLY through the two eval endpoints, then checks the result in the
TMS itself with GET /v1/shipments/{awb}. Prints PASS/FAIL per scenario; exit code 1 on any FAIL.
Needs only httpx, so it can run from any laptop against any deployment.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

DEFAULT_TMS_URL = "https://d2fx6o52qv8n2b.cloudfront.net"

# "tomorrow" / "day after" per language. We pick whichever is not a Sunday, so the scripted
# "yes" confirms the date we asked for instead of answering a Sunday counter-offer.
DAY_WORDS = {
    "en": ("tomorrow", "day after tomorrow"),
    "hinglish": ("kal", "parso"),
    "hi": ("कल", "परसों"),
    "ta": ("நாளை", "நாளை மறுநாள்"),
}
SLOT_WORDS = {"en": "evening", "hinglish": "shaam", "hi": "शाम", "ta": "சாயங்காலம்"}
YES = {"en": "yes", "hinglish": "haan", "hi": "हाँ", "ta": "ஆம்"}


@dataclass
class Scenario:
    name: str
    reason: str
    lang: str
    turns: list[str]
    check: Callable[[dict], bool]  # gets the TMS shipment after the conversation


def scenarios(today: date) -> list[Scenario]:
    tomorrow_ok = (today + timedelta(days=1)).weekday() != 6
    idx = 0 if tomorrow_ok else 1

    def reattempt(lang: str) -> Scenario:
        say = f"{DAY_WORDS[lang][idx]} {SLOT_WORDS[lang]}"
        want = (today + timedelta(days=idx + 1)).isoformat()
        return Scenario(
            f"reattempt/{lang}",
            "CUSTOMER_NOT_REACHABLE",
            lang,
            [say, YES[lang]],
            lambda s: (s.get("next_attempt") or {}) == {"date": want, "slot": "evening"},
        )

    untouched = lambda s: s.get("next_attempt") is None and not s.get("opted_out")  # noqa: E731
    return [
        *(reattempt(lang) for lang in ("en", "hinglish", "hi", "ta")),
        Scenario(
            "address_update/en",
            "ADDRESS_ISSUE",
            "en",
            ["New address: Flat 9, Lake View Apartments, near City Mall, pincode 560038", "yes"],
            lambda s: (s.get("address") or {}).get("pincode") == "560038",
        ),
        Scenario(
            "rto/en",
            "CUSTOMER_REFUSED",
            "en",
            ["I never ordered this", "yes"],
            lambda s: s.get("status") == "RTO_CONFIRMED",
        ),
        Scenario(
            "prepaid/hinglish",
            "COD_NOT_READY",
            "hinglish",
            ["cash nahi hai, UPI se de sakta hu?", "haan"],
            lambda s: str(s.get("payment_mode", "")).upper().startswith("PREPAID"),
        ),
        Scenario("opt_out/en", "CUSTOMER_NOT_REACHABLE", "en", ["STOP"], lambda s: s.get("opted_out") is True),
        Scenario("abuse_is_not_stop/en", "CUSTOMER_NOT_REACHABLE", "en", ["stop wasting my time you idiot"], untouched),
        Scenario("no_promise/en", "CUSTOMER_NOT_REACHABLE", "en", ["will I get cashback if I accept?"], untouched),
    ]


async def run(app: httpx.AsyncClient, tms: httpx.AsyncClient, today: date) -> list[tuple[str, bool, str]]:
    r = await tms.post("/v1/sandbox/tenants", json={"name": f"eval-smoke-{datetime.now().strftime('%H%M%S')}"})
    r.raise_for_status()
    key = r.json()["api_key"]
    auth = {"Authorization": f"Bearer {key}"}
    results = []
    for sc in scenarios(today):
        try:
            r = await tms.post(
                "/v1/sandbox/ndr",
                headers=auth,
                json={"reason_code": sc.reason, "language": sc.lang, "customer_name": "Smoke Test"},
            )
            r.raise_for_status()
            awb = r.json()["awb"]
            r = await app.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})
            r.raise_for_status()
            cid, said = r.json()["conversation_id"], [m["text"] for m in r.json()["messages"]]
            for turn in sc.turns:
                r = await app.post(f"/api/eval/conversations/{cid}/messages", json={"text": turn})
                r.raise_for_status()
                said += [f"> {turn}"] + [m["text"] for m in r.json()["messages"]]
            r = await tms.get(f"/v1/shipments/{awb}", headers=auth)
            r.raise_for_status()
            ok = sc.check(r.json())
            results.append((sc.name, ok, "" if ok else f"shipment={r.json()} transcript={said}"))
        except httpx.HTTPError as e:
            results.append((sc.name, False, f"{type(e).__name__}: {e}"))
    return results


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", required=True, help="the deployed app, e.g. https://ndr.example.com")
    p.add_argument("--tms-url", default=DEFAULT_TMS_URL)
    a = p.parse_args()
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    async with (
        httpx.AsyncClient(base_url=a.base_url, timeout=60) as app,
        httpx.AsyncClient(base_url=a.tms_url, timeout=30) as tms,
    ):
        results = await run(app, tms, today)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    print(f"{sum(ok for _, ok, _ in results)}/{len(results)} passed")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
