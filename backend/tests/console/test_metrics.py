"""Metrics against a hand-built fixture: 12 conversations with known outcomes and timestamps.

  #   contacted ftc(min) replied  writes (in order)            state        ttr(min) brand lang
  1   yes       10       yes      reattempt ok                 RESOLVED     20       B1    en
  2   yes       20       yes      address_update verified      RESOLVED     40       B1    en
  3   yes       25       yes      prepaid ok                   RESOLVED     60       B1    en
  4   yes       40       yes      reattempt ok                 RESOLVED     80       B2    en
  5   yes       50       yes      reattempt ok                 RESOLVED     100      B2    en
  6   yes       15       yes      reattempt ok, then rto ok    CLOSED_REFUSED  -     B1    hi
  7   yes       5        yes      opt_out ok                   OPTED_OUT    -        B1    hi
  8   yes       35       yes      reattempt FAILED; handed     HUMAN        -        B1    hi
  9   yes       45       no       handed (no reply)            NO_RESPONSE  -        B1    hi
  10  yes       60       no       -                            GREETED      -        B1    hi
  11  no        -        no       -                            NEW          -        B1    hi
  12  EVAL tenant: contacted, rescued (reattempt ok), LLM ₹10  RESOLVED                B2    en

Expected (default scope, eval excluded): contacted 10, responded 8, rescued 5 (1-5; #6's last
successful write is the RTO, which cancels the rescue), rescued_pct 50.0, rto 1, opted_out 1, handed 2, no_response 1.
first-contact minutes sorted 5,10,15,20,25,35,40,45,50,60 → median 30.0, p90 51.0, within 30 min 50.0%.
resolve minutes 20,40,60,80,100 → median 60.0, p90 92.0.
LLM ₹1.5 (#1) + ₹2.5 (#2) = ₹4.0 → ₹0.8 per rescue; 2 LLM calls / 8 customer messages = 25.0%.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.crypto import encrypt_str
from app.models import Conversation, Message, NdrEvent, ShipmentEvent, TenantKind, TmsWrite
from app.tenants import get_or_create_tenant
from tests.console.helpers import ops_get

T0 = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)  # 09:30 IST on the frozen Monday
ROWS = [
    # (ftc, replied, writes[(action, status)], state, ttr, brand, lang, llm_cost, handed)
    (10, True, [("reattempt", "succeeded")], "RESOLVED", 20, "B1", "en", 1.5, False),
    (20, True, [("address_update", "verified")], "RESOLVED", 40, "B1", "en", 2.5, False),
    (25, True, [("prepaid", "succeeded")], "RESOLVED", 60, "B1", "en", 0, False),
    (40, True, [("reattempt", "succeeded")], "RESOLVED", 80, "B2", "en", 0, False),
    (50, True, [("reattempt", "succeeded")], "RESOLVED", 100, "B2", "en", 0, False),
    (15, True, [("reattempt", "succeeded"), ("rto", "succeeded")], "CLOSED_REFUSED", None, "B1", "hi", 0, False),
    (5, True, [("opt_out", "succeeded")], "OPTED_OUT", None, "B1", "hi", 0, False),
    (35, True, [("reattempt", "failed")], "HUMAN", None, "B1", "hi", 0, True),
    (45, False, [], "NO_RESPONSE", None, "B1", "hi", 0, True),
    (60, False, [], "GREETED", None, "B1", "hi", 0, False),
    (None, False, [], "NEW", None, "B1", "hi", 0, False),
]
OUTCOME = {"RESOLVED": None, "CLOSED_REFUSED": "rto", "OPTED_OUT": "opt_out"}


async def _add(s, tenant, i, ftc, replied, writes, state, ttr, brand, lang, cost, handed):
    ndr = NdrEvent(
        tenant_id=tenant.id, tms_ndr_id=f"NDRM{i}", awb=f"AWBM{i}", brand=brand, reason_code="CUSTOMER_NOT_REACHABLE",
        attempted_at=T0, received_via="seed", first_seen_at=T0,
    )  # fmt: skip
    s.add(ndr)
    await s.flush()
    first = T0 + timedelta(minutes=ftc) if ftc is not None else None
    outcome = writes[-1][0] if state == "RESOLVED" else OUTCOME.get(state)
    conv = Conversation(
        tenant_id=tenant.id, ndr_event_id=ndr.id, awb=ndr.awb, brand=brand, reason_code=ndr.reason_code,
        state=state, language=lang, created_at=T0, first_contact_at=first, outcome_type=outcome,
        resolved_at=first + timedelta(minutes=ttr) if ttr else None, opted_out=state == "OPTED_OUT",
    )  # fmt: skip
    s.add(conv)
    await s.flush()
    if first:
        s.add(
            Message(
                conversation_id=conv.id, direction="out", sender="agent", text_enc=encrypt_str("hi"), created_at=first
            )
        )
    if replied:
        s.add(
            Message(
                conversation_id=conv.id, direction="in", sender="customer", text_enc=encrypt_str("ok"),
                llm_calls=1 if cost else 0, llm_cost_inr=Decimal(str(cost)), created_at=first,
            )
        )  # fmt: skip
    for n, (action, status) in enumerate(writes):
        s.add(
            TmsWrite(
                tenant_id=tenant.id, conversation_id=conv.id, awb=ndr.awb, action=action, payload={},
                idempotency_key=f"k{i}-{n}", status=status,
            )
        )  # fmt: skip
        await s.flush()  # seq follows insertion order: the LAST write is the one that counts
    if handed:
        s.add(
            ShipmentEvent(
                tenant_id=tenant.id, awb=ndr.awb, conversation_id=conv.id, type="handed_to_ops", actor="agent"
            )
        )


@pytest.fixture
async def metrics_fixture(session_factory, tenant):
    async with session_factory() as s:
        evalt, _ = await get_or_create_tenant(s, name="eval-x", api_key="grader-key-x", kind=TenantKind.EVAL)
    async with session_factory() as s, s.begin():
        for i, row in enumerate(ROWS, start=1):
            await _add(s, tenant, i, *row)
        await _add(s, evalt, 12, 10, True, [("reattempt", "succeeded")], "RESOLVED", 30, "B2", "en", 10, False)


async def test_exact_values(app_client, metrics_fixture):
    m = (await ops_get(app_client, "/api/ops/metrics")).json()
    assert m["range"] == {"from": "2026-12-21", "to": "2026-12-21"}
    assert (m["ndrs_ingested"], m["contacted"], m["responded"], m["resolved"]) == (11, 10, 8, 7)
    assert (m["rescued"], m["rescued_pct"], m["rto_confirmed"]) == (5, 50.0, 1)
    assert (m["opted_out"], m["handed_to_ops"], m["no_response"]) == (1, 2, 1)
    assert m["time_to_first_contact"] == {"median_min": 30.0, "p90_min": 51.0, "pct_within_sla": 50.0, "sla_min": 30}
    assert m["time_to_resolve"] == {"median_min": 60.0, "p90_min": 92.0, "target_min": 120}
    assert m["llm"]["cost_inr"] == 4.0 and m["llm"]["cost_per_rescue_inr"] == 0.8
    assert m["llm"]["deferral_rate"] == 25.0 and m["llm"]["ceiling_per_rescue_inr"] == 10.0
    assert m["tms"]["writes_by_status"] == {"succeeded": 7, "verified": 1, "failed": 1}
    assert m["tms"]["verified_share"] == 12.5
    assert m["est_rto_cost_avoided_inr"] == {"low": 750, "high": 1000, "upper_bound": True}
    assert [f["count"] for f in m["funnel"]] == [11, 10, 8, 7, 5]
    by_lang = {r["key"]: r for r in m["by_language"]}
    assert by_lang["en"] == {"key": "en", "contacted": 5, "rescued": 5, "rescued_pct": 100.0}
    assert by_lang["hi"]["rescued"] == 0 and by_lang["hi"]["contacted"] == 5
    assert sum(h["contacted"] for h in m["hourly"]) == 10
    assert {h["hour_ist"] for h in m["hourly"]} >= {"2026-12-21T09:00", "2026-12-21T10:00"}


async def test_include_eval_and_brand_filter(app_client, metrics_fixture):
    m = (await ops_get(app_client, "/api/ops/metrics", params={"include_eval": "true"})).json()
    assert (m["contacted"], m["rescued"], m["ndrs_ingested"]) == (11, 6, 12)
    assert m["llm"]["cost_inr"] == 14.0
    b1 = (await ops_get(app_client, "/api/ops/metrics", params={"brand": "B1"})).json()
    assert (b1["contacted"], b1["rescued"]) == (8, 3)
    other_day = (
        await ops_get(app_client, "/api/ops/metrics", params={"from": "2026-12-22", "to": "2026-12-22"})
    ).json()
    assert other_day["contacted"] == 0 and other_day["rescued_pct"] is None


async def test_definitions_cover_every_metric(app_client, metrics_fixture):
    m = (await ops_get(app_client, "/api/ops/metrics")).json()
    d = m["definitions"]
    for key in (
        "ndrs_ingested", "contacted", "responded", "resolved", "rescued", "rescued_pct", "rto_confirmed",
        "opted_out", "handed_to_ops", "no_response", "time_to_first_contact", "time_to_resolve", "llm_cost_inr",
        "cost_per_rescue_inr", "llm_deferral_rate", "writes_by_status", "verified_share", "avg_tms_calls",
        "est_rto_cost_avoided_inr", "funnel",
    ):  # fmt: skip
        assert d.get(key), key
    assert "UPPER-BOUND" in d["est_rto_cost_avoided_inr"] and "delivered" in d["est_rto_cost_avoided_inr"]
    assert (
        await ops_get(app_client, "/api/ops/metrics", params={"from": "2026-12-22", "to": "2026-12-21"})
    ).status_code == 422


# ---------------- funnel invariant over randomised fixtures ----------------
import random  # noqa: E402

from app.metrics import queries  # noqa: E402

DAY2 = T0 + timedelta(days=1)


async def _random_world(session_factory, tenant, seed: int) -> None:
    """Shipments with 0-3 conversations each: superseded re-starts, closed-then-restarted chats,
    conversations created a day after the NDR, eval tenants, two brands, two days."""
    rnd = random.Random(seed)
    async with session_factory() as s:
        evalt, _ = await get_or_create_tenant(s, name=f"eval-r{seed}", api_key=f"grader-r{seed}", kind=TenantKind.EVAL)
    async with session_factory() as s, s.begin():
        for i in range(40):
            owner = evalt if rnd.random() < 0.25 else tenant
            seen = T0 if rnd.random() < 0.6 else DAY2
            brand = rnd.choice(["B1", "B2"])
            ndr = NdrEvent(
                tenant_id=owner.id, tms_ndr_id=f"R{seed}-{i}", awb=f"AWBR{seed}{i}", brand=brand,
                reason_code="CUSTOMER_NOT_REACHABLE", attempted_at=seen, received_via="seed", first_seen_at=seen,
            )  # fmt: skip
            s.add(ndr)
            await s.flush()
            n_conv = rnd.choice([0, 1, 1, 2, 3])
            for k in range(n_conv):
                superseded = k < n_conv - 1 and rnd.random() < 0.5
                created = seen + timedelta(hours=rnd.choice([0, 1, 30]))
                contacted = rnd.random() < 0.8
                first = created + timedelta(minutes=rnd.randint(1, 50)) if contacted else None
                replied = contacted and rnd.random() < 0.7
                writes = []
                if replied and rnd.random() < 0.6:
                    for _ in range(rnd.randint(1, 2)):
                        action = rnd.choice(["reattempt", "address_update", "prepaid", "rto", "opt_out"])
                        writes.append((action, rnd.choice(["succeeded", "verified", "failed", "pending"])))
                ok = [a for a, st in writes if st in ("succeeded", "verified")]
                outcome = "superseded" if superseded else (ok[-1] if ok else rnd.choice([None, None, "closed_by_ops"]))
                conv = Conversation(
                    tenant_id=owner.id, ndr_event_id=ndr.id, awb=ndr.awb, brand=brand, reason_code=ndr.reason_code,
                    state=rnd.choice(["RESOLVED", "GREETED", "NO_RESPONSE", "OPTED_OUT", "HUMAN"]),
                    language=rnd.choice(["en", "hi"]), created_at=created, first_contact_at=first,
                    outcome_type=outcome, resolved_at=(first + timedelta(minutes=5)) if ok and first else None,
                    closed_at=created + timedelta(hours=2) if k < n_conv - 1 or outcome else None,  # one open per NDR
                )  # fmt: skip
                s.add(conv)
                await s.flush()
                if first:
                    s.add(Message(conversation_id=conv.id, direction="out", sender="agent",
                                  text_enc=encrypt_str("hi"), created_at=first))  # fmt: skip
                if replied:
                    s.add(Message(conversation_id=conv.id, direction="in", sender="customer",
                                  text_enc=encrypt_str("ok"), created_at=first))  # fmt: skip
                for n, (action, status) in enumerate(writes):
                    s.add(TmsWrite(tenant_id=owner.id, conversation_id=conv.id, awb=ndr.awb, action=action,
                                   payload={}, idempotency_key=f"r{seed}-{i}-{k}-{n}", status=status))  # fmt: skip
                    await s.flush()


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_funnel_never_widens_for_any_filter(session_factory, tenant, seed):
    await _random_world(session_factory, tenant, seed)
    day1 = datetime(2026, 12, 20, 18, 30, tzinfo=UTC)  # 00:00 IST Mon 21 Dec
    ranges = [(day1, day1 + timedelta(days=1)), (day1 + timedelta(days=1), day1 + timedelta(days=2)),
              (day1, day1 + timedelta(days=2))]  # fmt: skip
    for start, end in ranges:
        for include_eval in (False, True):
            for brand in (None, "B1", "B2"):
                sc = queries.Scope(start, end, include_eval, brand)
                async with session_factory() as s:
                    m = await queries.compute(s, sc)
                chain = [m["ndrs_ingested"], m["contacted"], m["responded"], m["resolved"], m["rescued"]]
                assert chain == sorted(chain, reverse=True), (seed, start, include_eval, brand, chain)
                assert [f["count"] for f in m["funnel"]] == chain
                assert m["no_response"] <= m["contacted"] - m["responded"]
                # final-outcome rule: a shipment is rescued OR rto-confirmed, never both
                assert m["rescued"] + m["rto_confirmed"] <= m["contacted"]
                assert sum(r["contacted"] for r in m["by_brand"]) == m["contacted"]
                assert sum(h["contacted"] for h in m["hourly"]) == m["contacted"]


async def test_one_shipment_with_two_contacted_conversations_counts_once(session_factory, tenant):
    """The live bug: a re-started chat (e.g. demo/eval re-test after the first closed) double counted."""
    async with session_factory() as s, s.begin():
        ndr = NdrEvent(tenant_id=tenant.id, tms_ndr_id="DUP", awb="AWBDUP", brand="B1",
                       reason_code="CUSTOMER_NOT_REACHABLE", attempted_at=T0, received_via="seed",
                       first_seen_at=T0)  # fmt: skip
        s.add(ndr)
        await s.flush()
        for k, outcome in enumerate(["superseded", "closed_by_ops", None]):
            s.add(Conversation(tenant_id=tenant.id, ndr_event_id=ndr.id, awb=ndr.awb, brand="B1",
                               reason_code=ndr.reason_code, state="GREETED", language="en",
                               created_at=T0 + timedelta(minutes=k), first_contact_at=T0 + timedelta(minutes=k + 1),
                               outcome_type=outcome, closed_at=T0 if k < 2 else None))  # fmt: skip
    sc = queries.Scope(
        datetime(2026, 12, 20, 18, 30, tzinfo=UTC), datetime(2026, 12, 21, 18, 30, tzinfo=UTC), False, None
    )
    async with session_factory() as s:
        m = await queries.compute(s, sc)
    assert (m["ndrs_ingested"], m["contacted"]) == (1, 1)
