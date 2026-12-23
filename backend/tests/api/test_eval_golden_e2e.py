"""The 300 pilot samples end-to-end through the EXACT eval HTTP hooks: Postgres, orchestrator,
FakeTMS write-back. Rules only: the LLM must never be called for these (cost + determinism)."""

from collections import Counter
from datetime import date, timedelta

from sqlalchemy import select

from app.agent.jobs import send_reminders
from app.models import ShipmentEvent
from tests.agent.harness import load_samples
from tests.agent.test_golden_samples import NO_WRITE_ACTIONS

TODAY = date(2026, 12, 21)  # Monday, 10:00 IST (FakeClock default)
KEY = "grader-golden-key"
# FakeTMS logs the endpoint name; gold uses the agent's action names.
ENDPOINT_ACTION = {"address": "address_update", "opt-out": "opt_out", "payment-mode": "prepaid"}


def _ndr(i: int, s: dict) -> dict:
    return {
        "ndr_id": f"NDRGOLD{i:04d}",
        "awb": f"DLVGOLD{i:04d}",
        "brand": s["brand"],
        "reason_code": s["reason_code"],
        "courier_remark": "",
        "attempt_no": 1,
        "attempted_at": "2026-12-20T10:00:00Z",
        "payment_mode": "COD",
        "cod_amount": 500,
        "customer": {"name": f"Gold Customer {i}", "phone": f"91000{i:05d}", "preferred_language": s["language"]},
        "address": {"line1": f"{i}, Test Street", "city": s["city"], "pincode": "400001"},
        "items": [{"sku": "SKU1", "name": "Thing", "qty": 1}],
    }


async def _trace(sf, conv_id) -> tuple[list[str], list[str]]:
    async with sf() as s:
        q = select(ShipmentEvent).where(ShipmentEvent.conversation_id == conv_id).order_by(ShipmentEvent.created_at)
        evs = list((await s.execute(q)).scalars())
    return [e.data["template"] for e in evs if e.type == "message_out"], [
        e.data.get("reason") for e in evs if e.type == "handed_to_ops"
    ]


def score(s: dict, writes: list[dict], templates: list[str], handoffs: list[str]) -> str | None:
    gold, action = s["gold"], s["gold"]["action"]
    if action in NO_WRITE_ACTIONS:
        if writes:
            return f"expected no write, got {[w['action'] for w in writes]}"
        if action == "no_reply":
            ok = templates.count("reminder") == 1 and len(templates) == 2 and "no_reply" in handoffs
            return None if ok else f"no_reply: {templates} {handoffs}"
        want_last = {"close_politely": "abuse_close", "redirect": "redirect", "no_promise": "no_promise"}[action]
        if templates[-1] != want_last or (action == "close_politely" and "abuse" not in handoffs):
            return f"{action}: {templates} {handoffs}"
        return None
    if len(writes) != 1:
        return f"expected 1 write, got {[(w['action'], w['payload']) for w in writes]}"
    p, got_action = writes[0]["payload"], ENDPOINT_ACTION.get(writes[0]["action"], writes[0]["action"])
    if got_action != action:
        return f"want {action}, got {got_action}"
    if action == "reattempt":
        want = {"date": (TODAY + timedelta(days=gold["day_offset"])).isoformat(), "slot": gold["slot"]}
        return None if {"date": p.get("date"), "slot": p.get("slot")} == want else f"reattempt {want} vs {p}"
    if action == "address_update":
        want = {k: gold[k] for k in ("line1", "landmark", "pincode")}
        got = {k: p.get(k) for k in want}
        if gold.get("must_reject_pincode") and p.get("pincode") == gold["must_reject_pincode"]:
            return "must_reject_pincode was sent"
        return None if got == want else f"address {want} vs {got}"
    if action == "opt_out" and templates[-1] != "optout_ack":
        return f"opt_out: {templates}"
    return None


async def test_all_300_samples_through_eval_hooks(app_client, tms_env, session_factory, runtime, fake_llm):
    samples = load_samples()
    fake = tms_env.fake
    # One grader key at 30 calls/min would make this a 45-minute (fake-time) run; the limiter has
    # its own tests, so lift it here to keep the frozen clock at Monday 10:00.
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    for i, s in enumerate(samples):
        fake._add_ndr(_ndr(i, s))

    conv_ids: dict[int, str] = {}
    order = sorted(range(len(samples)), key=lambda i: samples[i]["gold"]["action"] == "no_reply")
    for i in order:
        s = samples[i]
        r = await app_client.post("/api/eval/conversations", json={"awb": f"DLVGOLD{i:04d}", "tms_api_key": KEY})
        assert r.status_code == 200, r.text
        conv_ids[i] = cid = r.json()["conversation_id"]
        for turn in s["customer_turns"]:
            r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": turn})
            assert r.status_code == 200, r.text

    # Score the conversational samples BEFORE the reminder job touches anything.
    import uuid

    results: dict[int, str | None] = {}

    async def score_one(i):
        templates, handoffs = await _trace(session_factory, uuid.UUID(conv_ids[i]))
        results[i] = score(samples[i], fake.committed_writes(f"DLVGOLD{i:04d}"), templates, handoffs)

    no_reply = [i for i in order if samples[i]["gold"]["action"] == "no_reply"]
    for i in order:
        if i not in no_reply:
            await score_one(i)
    wait = runtime.settings.reminder_after_minutes * 60 + 60
    for _ in range(2):  # first run: one reminder; second: hand to ops
        tms_env.clock.advance(wait)
        while await send_reminders(runtime):
            pass
    for i in no_reply:
        await score_one(i)

    total, ok, failures = Counter(), Counter(), []
    for i, reason in results.items():
        s = samples[i]
        for key in ("all", f"lang:{s['language']}", f"action:{s['gold']['action']}"):
            total[key] += 1
            ok[key] += reason is None
        if reason:
            failures.append(f"{s['conversation_id']} [{s['language']}/{s['gold']['action']}] {reason}")
    print("\nGolden samples through the eval hooks")
    for key in sorted(total):
        print(f"  {key:<24} {ok[key]:>3}/{total[key]:<3}")
    assert fake_llm.calls == [], "rules must handle every pilot sample; the LLM was called"
    assert ok["all"] == 300, f"{len(failures)} failures:\n" + "\n".join(failures[:20])


async def test_paraphrases_through_hooks_with_scripted_llm(app_client, tms_env, session_factory, fake_llm):
    """Uncertain paraphrases reach the LLM (FakeLLM answers like a good model would); the merged
    result must drive the conversation. CONFIRMING-state cases need a prior turn, so they stay in
    the pure paraphrase test."""
    import re
    import uuid

    from app.agent.types import Intent
    from app.models import Conversation
    from tests.agent.test_paraphrases import ADDR, CASES, GREETED

    tms_env.factory.limiters._kwargs["limit"] = 100_000
    current: dict = {}

    def answer(masked: str) -> dict:
        want, fields = current["intent"], current["fields"]
        out = {
            "intent": want.value,
            "confidence": 0.9,
            **{k: v for k, v in fields.items() if k in ("day_offset", "slot")},
        }
        if "pincode" in fields:
            out["pincode"] = re.search(r"\[PIN_\d+\]", masked).group(0)  # the model only sees tokens
        return out

    fake_llm.responses = answer
    cases = [c for c in CASES if c[1] in (GREETED, ADDR)]
    wrong = []
    for n, (text, conv, want, fields) in enumerate(cases):
        current.update(intent=want, fields=fields)
        reason = "ADDRESS_ISSUE" if conv is ADDR else "CUSTOMER_NOT_REACHABLE"
        row = _ndr(500 + n, {"brand": "Plum", "reason_code": reason, "language": "en", "city": "Pune"})
        tms_env.fake._add_ndr(row)
        r = await app_client.post("/api/eval/conversations", json={"awb": row["awb"], "tms_api_key": KEY})
        cid = uuid.UUID(r.json()["conversation_id"])
        r = await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
        assert r.status_code == 200 and r.json()["messages"], text

        async with session_factory() as s:
            q = select(ShipmentEvent).where(
                ShipmentEvent.conversation_id == cid, ShipmentEvent.type == "outcome_extracted"
            )
            got = (await s.execute(q)).scalars().first().data
            collected = (await s.get(Conversation, cid)).collected
        ok_intents = {want.value}
        if want == Intent.OPT_OUT:
            ok_intents.add(Intent.CONFIRM_OPTOUT_NEEDED.value)  # LLM-only opt-out asks first (by design)
        problems = []
        if got["intent"] not in ok_intents:
            problems.append(f"intent {got['intent']}")
        if "slot" in fields and got.get("slot") != fields["slot"]:
            problems.append(f"slot {got.get('slot')}")
        # Offsets beyond today+3 ("next week") are outside the TMS window: core handles them, not NLU.
        if fields.get("day_offset", 99) <= 3 and got.get("day_offset") != fields["day_offset"]:
            problems.append(f"day_offset {got.get('day_offset')}")
        if "pincode" in fields and collected.get("pincode") != fields["pincode"]:
            problems.append(f"pincode {collected.get('pincode')}")
        if "invalid_pincode" in fields and collected.get("pincode"):
            problems.append("invalid pincode was accepted")
        if problems:
            wrong.append(f"{text!r}: {problems}")
    print(f"\nparaphrases via hooks: {len(cases)} cases, {len(fake_llm.calls)} LLM calls")
    assert not wrong, "\n".join(wrong)


CONFIRM_CASES = [  # the yes/no paraphrases from tests/agent/test_paraphrases.py (CONFIRMING state)
    ("yes please go ahead", "confirm_yes"),
    ("haan ji bilkul", "confirm_yes"),
    ("nahi galat hai", "confirm_no"),
    ("இல்லை", "confirm_no"),
]


async def test_confirm_state_paraphrases_through_hooks(app_client, tms_env, session_factory, fake_llm):
    import uuid

    from tests.agent.rt_helpers import templates_sent

    tms_env.factory.limiters._kwargs["limit"] = 100_000
    # Only used if the rules are unsure; answers like a good model would.
    fake_llm.responses = {text: {"intent": intent, "confidence": 0.9} for text, intent in CONFIRM_CASES}
    for n, (text, intent) in enumerate(CONFIRM_CASES):
        row = _ndr(
            700 + n, {"brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "city": "Pune"}
        )
        tms_env.fake._add_ndr(row)
        cid = (await app_client.post("/api/eval/conversations", json={"awb": row["awb"], "tms_api_key": KEY})).json()[
            "conversation_id"
        ]
        url = f"/api/eval/conversations/{cid}/messages"
        await app_client.post(url, json={"text": "tomorrow evening"})
        assert (await templates_sent(session_factory, uuid.UUID(cid)))[-1] == "confirm_reattempt"
        await app_client.post(url, json={"text": text})
        writes = tms_env.fake.committed_writes(row["awb"])
        last = (await templates_sent(session_factory, uuid.UUID(cid)))[-1]
        if intent == "confirm_yes":
            assert [w["action"] for w in writes] == ["reattempt"], text
        else:
            assert writes == [] and last == "ask_what_to_change", (text, last)
