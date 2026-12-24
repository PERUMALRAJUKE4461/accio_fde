"""Bring seeded NDRs to life so the ops console has something to show.

Run AFTER scripts/seed_demo.py (which ingests NDRs and greets customers). This script then plays
the customer side through the PUBLIC chat API, using customer_turns from the pilot pack's
sample_conversations.jsonl (matched by reason code), and acts as an operator via the ops API:

    python scripts/seed_conversations.py --base-url http://localhost:8000 [--count 12] [--unanswered 4]

  - `--unanswered` greeted conversations are left alone (they show up as "awaiting customer").
  - the rest get the sample customer turns, so the agent resolves, opts out, or hands to ops.
  - 2 of the remaining greeted ones are taken over by "Seed Ops"; one of them is resolved with a
    re-attempt written through the console action endpoint (same validation + outbox as the agent).

Idempotent-ish: it only picks conversations still in GREETED with exactly one message, so a
re-run touches new ones (or prints "nothing to do"). Needs OPS_PASSWORD (env or --password).
Uses only HTTP: what it does is exactly what a customer and an operator can do.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

PACK = Path(__file__).resolve().parents[1] / "reference" / "sample_conversations.jsonl"


def load_samples() -> dict[str, list[list[str]]]:
    """reason_code -> list of customer_turns (non-empty only)."""
    by_reason: dict[str, list[list[str]]] = {}
    with PACK.open(encoding="utf-8") as f:
        for line in f:
            s = json.loads(line)
            if s["customer_turns"]:
                by_reason.setdefault(s["reason_code"], []).append(s["customer_turns"])
    return by_reason


def greeted(ops: httpx.Client, limit: int) -> list[dict]:
    r = ops.get("/api/ops/conversations", params={"state": "GREETED", "limit": 100})
    r.raise_for_status()
    # Only untouched ones (just the greeting): keeps re-runs from replaying into the same chat.
    return [c for c in r.json()["items"] if c["message_count"] == 1][:limit]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--password", default=os.environ.get("OPS_PASSWORD"))
    ap.add_argument("--count", type=int, default=12, help="greeted conversations to use")
    ap.add_argument("--unanswered", type=int, default=4)
    args = ap.parse_args()
    if not args.password:
        print("OPS_PASSWORD (or --password) is required", file=sys.stderr)
        return 2

    samples = load_samples()
    # Basic auth needs no CSRF header (that's only for the cookie session).
    ops = httpx.Client(
        base_url=args.base_url, auth=("ops", args.password), headers={"X-Operator-Name": "Seed Ops"}, timeout=60
    )
    chat = httpx.Client(base_url=args.base_url, timeout=60)

    convs = greeted(ops, args.count)
    if not convs:
        print("nothing to do: no untouched GREETED conversations (run scripts/seed_demo.py first)")
        return 0

    unanswered = convs[: args.unanswered]
    takeovers = convs[args.unanswered : args.unanswered + 2]
    replying = convs[args.unanswered + 2 :]
    print(f"{len(unanswered)} left unanswered, {len(takeovers)} taken over, {len(replying)} replying")

    for i, c in enumerate(replying):
        pool = samples.get(c["reason_code"]) or next(iter(samples.values()))
        turns = pool[i % len(pool)]
        token = ops.get(f"/api/ops/conversations/{c['id']}").json()["chat_url"].rsplit("/", 1)[-1]
        for text in turns:
            r = chat.post(f"/api/chat/{token}/messages", json={"text": text})
            if r.status_code != 200:
                print(f"  {c['awb']}: chat returned {r.status_code}, stopping this one")
                break
        print(f"  {c['awb']}: sent {len(turns)} turn(s)")

    for j, c in enumerate(takeovers):
        ops.post(f"/api/ops/conversations/{c['id']}/takeover").raise_for_status()
        print(f"  {c['awb']}: taken over")
        if j == 0:
            detail = ops.get(f"/api/ops/conversations/{c['id']}").json()
            if "reattempt" in detail["allowed_actions"] and detail["valid_reattempt_dates"]:
                payload = {"date": detail["valid_reattempt_dates"][-1]["date"], "slot": "morning"}
                r = ops.post(
                    f"/api/ops/conversations/{c['id']}/actions", json={"action": "reattempt", "payload": payload}
                )
                print(f"  {c['awb']}: re-attempt write -> {r.status_code} {r.json().get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
