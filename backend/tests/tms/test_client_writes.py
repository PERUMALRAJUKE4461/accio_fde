import json
from datetime import timedelta

import pytest

from app.agent.dates import valid_reattempt_dates
from app.tms.errors import TMSConflict, TMSIdempotencyConflict, TMSUnavailable, TMSValidationError

AWB = "DLVFAKE100000"


async def test_each_write_sends_key_and_body(client, fake, clock):
    d = valid_reattempt_dates(clock.today_ist())[0]
    await client.schedule_reattempt(AWB, date=d, slot="evening", note=" hi ", idempotency_key="k1")
    await client.update_address(
        "DLVFAKE100001", line1=" Flat 3 ", landmark="SBI ATM", city="Mumbai", pincode="400001", idempotency_key="k2"
    )
    await client.switch_to_prepaid("DLVFAKE100002", idempotency_key="k3")
    await client.mark_rto("DLVFAKE100003", reason="customer refused", idempotency_key="k4")
    await client.opt_out("DLVFAKE100004", idempotency_key="k5")
    seen = [(r.url.path, r.headers.get("Idempotency-Key"), json.loads(r.content or b"{}")) for r in fake.requests]
    assert seen == [
        (f"/v1/shipments/{AWB}/reattempt", "k1", {"date": d.isoformat(), "slot": "evening", "note": "hi"}),
        (
            "/v1/shipments/DLVFAKE100001/address",
            "k2",
            {"line1": "Flat 3", "landmark": "SBI ATM", "city": "Mumbai", "pincode": "400001"},
        ),
        ("/v1/shipments/DLVFAKE100002/payment-mode", "k3", {"mode": "prepaid"}),
        ("/v1/shipments/DLVFAKE100003/rto", "k4", {"reason": "customer refused"}),
        ("/v1/shipments/DLVFAKE100004/opt-out", "k5", {}),
    ]


async def test_write_without_key_is_type_error(client, clock):
    with pytest.raises(TypeError):
        await client.switch_to_prepaid(AWB)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "call",
    [
        lambda c, t: c.schedule_reattempt(
            AWB, date=t + timedelta(days=6), slot="morning", idempotency_key="k"
        ),  # Sun 27
        lambda c, t: c.schedule_reattempt(AWB, date=t + timedelta(days=4), slot="morning", idempotency_key="k"),
        lambda c, t: c.schedule_reattempt(AWB, date=t - timedelta(days=1), slot="morning", idempotency_key="k"),
        lambda c, t: c.schedule_reattempt(AWB, date=t, slot="night", idempotency_key="k"),
        lambda c, t: c.update_address(
            AWB, line1="x", landmark=None, city="Mumbai", pincode="41102", idempotency_key="k"
        ),
        lambda c, t: c.update_address(
            AWB, line1="x", landmark=None, city="Mumbai", pincode="012345", idempotency_key="k"
        ),
        lambda c, t: c.update_address(
            AWB, line1="  ", landmark=None, city="Mumbai", pincode="400001", idempotency_key="k"
        ),
        lambda c, t: c.mark_rto(AWB, reason="", idempotency_key="k"),
        lambda c, t: c.opt_out(AWB, idempotency_key=" "),
    ],
)
async def test_local_validation_makes_zero_http_calls(client, fake, clock, call):
    with pytest.raises(ValueError):
        await call(client, clock.today_ist())
    assert fake.calls_total == 0


async def test_server_422_not_retried_and_exposes_code(client, fake):
    with pytest.raises(TMSValidationError) as ei:
        await client.update_address(AWB, line1="x", landmark=None, city="Mumbai", pincode="999999", idempotency_key="k")
    assert ei.value.code == "NOT_SERVICEABLE"  # probe: {"error": {"code", "message"}}
    assert fake.calls_total == 1


async def test_same_key_twice_commits_once_and_replays(client, fake, clock):
    d = valid_reattempt_dates(clock.today_ist())[0]
    r1 = await client.schedule_reattempt(AWB, date=d, slot="morning", idempotency_key="same")
    r2 = await client.schedule_reattempt(AWB, date=d, slot="morning", idempotency_key="same")
    assert fake.reattempt_count(AWB) == 1
    # probe 11a: a replay is an identical 200 with no signal, so `replayed` can't be detected.
    assert r1.raw == r2.raw and r1.raw["next_attempt"] == {"date": d.isoformat(), "slot": "morning"}


async def test_same_key_different_payload_is_detected_by_client(client, fake, clock):
    """probe 11b: the TMS answers 200 with the ORIGINAL schedule. The client spots the mismatch."""
    d = valid_reattempt_dates(clock.today_ist())
    await client.schedule_reattempt(AWB, date=d[0], slot="morning", idempotency_key="same")
    with pytest.raises(TMSIdempotencyConflict):
        await client.schedule_reattempt(AWB, date=d[1], slot="evening", idempotency_key="same")
    assert fake.shipments[AWB]["next_attempt"]["slot"] == "morning"  # the courier still has the old one


async def test_address_same_key_different_payload_is_detected(client):
    await client.update_address(
        AWB, line1="Flat 1", landmark=None, city="Mumbai", pincode="400001", idempotency_key="a"
    )
    with pytest.raises(TMSIdempotencyConflict):
        await client.update_address(
            AWB, line1="Flat 2", landmark=None, city="Mumbai", pincode="400001", idempotency_key="a"
        )


async def test_tms_allows_reattempt_after_rto(client, fake, clock):
    """probe 14: the TMS does NOT block this. The guard must live in the agent's state machine (M4)."""
    await client.mark_rto(AWB, reason="refused", idempotency_key="r1")
    await client.schedule_reattempt(AWB, date=clock.today_ist(), slot="morning", idempotency_key="r2")
    assert fake.shipments[AWB]["status"] == "REATTEMPT_SCHEDULED"


async def test_write_after_opt_out_conflicts(client, clock):
    await client.opt_out(AWB, idempotency_key="o1")
    with pytest.raises(TMSConflict) as ei:
        await client.schedule_reattempt(AWB, date=clock.today_ist(), slot="morning", idempotency_key="o2")
    assert ei.value.code == "OPTED_OUT" and not isinstance(ei.value, TMSIdempotencyConflict)


async def test_lost_response_once_is_retried_with_same_key(client, fake, clock):
    fake.lose_next = 1
    r = await client.schedule_reattempt(AWB, date=clock.today_ist(), slot="morning", idempotency_key="lost1")
    assert r.raw["status"] == "REATTEMPT_SCHEDULED"  # second attempt got the stored original response
    assert fake.reattempt_count(AWB) == 1 and client.metrics.network_errors == 1


async def test_always_lost_is_ambiguous_but_committed_once(client, fake, clock):
    fake.lose_response_rate = 1.0
    with pytest.raises(TMSUnavailable) as ei:
        await client.schedule_reattempt(AWB, date=clock.today_ist(), slot="morning", idempotency_key="lost2")
    assert ei.value.ambiguous is True
    assert fake.reattempt_count(AWB) == 1  # it DID happen: Module 5 must verify, not re-send blindly


async def test_sandbox_and_webhook_helpers(client, fake):
    created = await client.create_sandbox_ndr("COD_NOT_READY", "hinglish", "Probe")
    assert created["awb"] in fake.shipments
    assert (await client.register_webhook("https://x.test/api/webhooks/tms"))["url"].endswith("/tms")
