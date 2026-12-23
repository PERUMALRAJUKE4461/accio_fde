"""The Sunday trap across a whole week: the 97 reattempt samples through the eval hooks with
'today' frozen on each day Mon 21 .. Sun 27 Dec 2026. Gold day offsets are relative to today,
so some land on Sunday: the agent must offer the next valid day (within today+3) and the
customer's 'yes' must write THAT day; it must never send a Sunday or out-of-window date."""

import uuid
from collections import Counter
from datetime import date, time, timedelta

import pytest

from app.agent.dates import valid_reattempt_dates
from tests.agent.harness import load_samples
from tests.agent.rt_helpers import templates_sent
from tests.api.test_eval_golden_e2e import KEY, _ndr

DAYS = [date(2026, 12, 21) + timedelta(days=i) for i in range(7)]  # Mon .. Sun
SUNDAY_TEMPLATES = {"date_sunday_offer", "date_sunday_ask_slot"}
TABLE: dict[str, Counter] = {}


@pytest.mark.parametrize("today", DAYS, ids=[d.strftime("%a") for d in DAYS])
async def test_reattempt_samples_on_every_weekday(today, app_client, tms_env, session_factory, fake_llm):
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    tms_env.clock.set_today_ist(today, time(10, 0))
    valid = valid_reattempt_dates(today)
    samples = [s for s in load_samples() if s["gold"]["action"] == "reattempt"]
    row, bad = Counter(), []
    for i, s in enumerate(samples):
        ndr = _ndr(i, s)
        tms_env.fake._add_ndr(ndr)
        r = await app_client.post("/api/eval/conversations", json={"awb": ndr["awb"], "tms_api_key": KEY})
        cid = r.json()["conversation_id"]
        for turn in s["customer_turns"]:
            assert (
                await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": turn})
            ).status_code == 200
        writes = tms_env.fake.committed_writes(ndr["awb"], "reattempt")
        sent = await templates_sent(session_factory, uuid.UUID(cid))
        target = today + timedelta(days=s["gold"]["day_offset"])
        redirect = bool(SUNDAY_TEMPLATES & set(sent))
        tag = f"{s['conversation_id']} target={target:%a %d}"

        for w in writes:  # the hard rule, whatever the path
            d = date.fromisoformat(w["payload"]["date"])
            if d.weekday() == 6 or d not in valid:
                bad.append(f"{tag}: INVALID write date {d}")
        if target.weekday() == 6:
            nxt = target + timedelta(days=1)
            if nxt in valid:
                row["sunday_redirects"] += 1
                if not redirect or [w["payload"]["date"] for w in writes] != [nxt.isoformat()]:
                    bad.append(f"{tag}: want offer + write {nxt}, got {sent} {writes}")
            else:
                row["no_valid_date"] += 1
                if writes or "date_out_of_window" not in sent:
                    bad.append(f"{tag}: want ask-again + no write, got {sent} {writes}")
        elif [w["payload"]["date"] for w in writes] != [target.isoformat()]:
            bad.append(f"{tag}: want write {target}, got {writes} {sent}")
        row["writes"] += len(writes)
    TABLE[today.strftime("%a %d")] = row
    assert fake_llm.calls == []
    assert not bad, "\n".join(bad[:15])


def test_print_weekday_table():
    # Runs after the parametrized cases in file order; prints the sweep summary.
    print("\nweekday   writes  sunday_redirects  no_valid_date")
    for day, row in TABLE.items():
        print(f"{day:<9} {row['writes']:>6}  {row['sunday_redirects']:>16}  {row['no_valid_date']:>13}")
