"""scripts/eval_smoke.py, twice: in-process against FakeTMS (always runs, so the script can't rot),
and against a real deployment (markers network+llm; set EVAL_SMOKE_BASE_URL)."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.agent.templates import TEMPLATES
from app.llm.provider import LLMUnavailable
from scripts import eval_smoke

TOMORROW_EVENING = {"intent": "reschedule", "confidence": 0.9, "day_offset": 1, "slot": "evening"}


def good_model(masked: str) -> dict:
    """Answers like a competent model for the messages the rules are unsure about; anything else
    behaves like an LLM outage (rules decide), so this test never depends on canned guesses.
    The model only ever sees MASKED text ("kal [NUM_1] baje…", addresses tokenised)."""
    if "சாயங்காலம்" in masked or ("baje" in masked and "kal" in masked):
        return TOMORROW_EVENING  # the two scenarios labelled LLM
    raise LLMUnavailable("not scripted")


async def _no_sleep(_s: float) -> None:
    return None


async def test_address_wrong_then_right_needs_no_llm(app_client, tms_env, fake_llm):
    """House number + landmark marker + pin word make the address self-evident to the rules."""
    async with httpx.AsyncClient(transport=tms_env.fake.transport, base_url="https://tms.test") as tms:
        results = await eval_smoke.run(
            app_client, tms, tms_env.clock.today_ist(), only="address", tms_per_min=0, sleep=_no_sleep
        )
    assert [(r.name, r.status) for r in results] == [
        ("address_update/en", "PASS"),
        ("address_wrong_then_right/hinglish", "PASS"),
    ]
    assert fake_llm.calls == []


def test_write_pending_texts_match_the_templates():
    assert eval_smoke.WRITE_PENDING == TEMPLATES["write_pending"]


async def test_smoke_script_against_fake_tms(app_client, tms_env, fake_llm):
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    fake_llm.responses = good_model
    async with httpx.AsyncClient(transport=tms_env.fake.transport, base_url="https://tms.test") as tms:
        results = await eval_smoke.run(
            app_client, tms, tms_env.clock.today_ist(), tms_per_min=0, slow_write_wait_s=0, sleep=_no_sleep
        )
    print("\n" + eval_smoke.report(results))
    assert len(results) == len(eval_smoke.scenarios(tms_env.clock.today_ist()))
    assert [(r.name, r.status, r.reason) for r in results if r.status != "PASS"] == []


async def test_only_filter_and_tms_error_is_not_an_app_failure(app_client, tms_env):
    tms_env.fake.fail_before_commit_rate = 1.0  # the TMS is down for the script itself
    async with httpx.AsyncClient(transport=tms_env.fake.transport, base_url="https://tms.test") as tms:
        results = await eval_smoke.run(
            app_client, tms, tms_env.clock.today_ist(), only="opt_out", tms_per_min=0, sleep=_no_sleep
        )
    assert [(r.name, r.status) for r in results] == [("opt_out/en", "ERROR(tms)")]


@pytest.mark.network
@pytest.mark.llm
async def test_live_deployment():
    base = os.environ.get("EVAL_SMOKE_BASE_URL")
    if not base:
        pytest.skip("set EVAL_SMOKE_BASE_URL to the deployed app")
    async with (
        httpx.AsyncClient(base_url=base, timeout=60) as app,
        httpx.AsyncClient(base_url=eval_smoke.DEFAULT_TMS_URL, timeout=30) as tms,
    ):
        results = await eval_smoke.run(app, tms, datetime.now(ZoneInfo("Asia/Kolkata")).date())
    print("\n" + eval_smoke.report(results))
    assert [r for r in results if r.status == "FAIL(app)"] == []


async def test_script_tms_calls_retry_5xx_and_honour_retry_after():
    replies = iter(
        [httpx.Response(500), httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json={})]
    )
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)

    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: next(replies)), base_url="https://tms.test")
    tms = eval_smoke.Tms(http, per_min=0, sleep=sleep)
    assert await tms.call("GET", "/v1/shipments/X") == {}
    assert 7.0 in slept  # Retry-After honoured

    always_500 = eval_smoke.Tms(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(503)), base_url="https://t"),
        per_min=0,
        sleep=sleep,
    )
    with pytest.raises(eval_smoke.TmsError, match="after 3 attempts"):
        await always_500.call("GET", "/v1/shipments/X")


async def test_smoke_existing_ndr_mode_all_pass_with_the_primary_key(app_client, tms_env, fake_llm, tenant, tmp_path):
    """--use-existing-ndrs: no sandbox creation; pre-seeded NDRs on OUR (primary) key, driven only
    through the eval hooks. Needs eval ownership by created_via (a primary-tenant key used to 404)."""
    from tests.conftest import PRIMARY_KEY

    tms_env.factory.limiters._kwargs["limit"] = 100_000
    fake_llm.responses = good_model
    today = tms_env.clock.today_ist()
    for i, sc in enumerate(eval_smoke.scenarios(today)):  # one pre-seeded NDR per scenario
        row = dict(tms_env.fake.ndrs[0], ndr_id=f"NDRPRE{i:03d}", awb=f"DLVPRE{i:04d}", reason_code=sc.reason,
                   payment_mode="COD", status="open")  # fmt: skip
        row["customer"] = {**row["customer"], "preferred_language": sc.lang, "phone": f"97000{i:05d}"}
        row["address"] = dict(row["address"])
        tms_env.fake._add_ndr(row)
    used = tmp_path / ".smoke_used_awbs"
    async with httpx.AsyncClient(transport=tms_env.fake.transport, base_url="https://tms.test") as tms:
        results = await eval_smoke.run(
            app_client, tms, today, tenant_key=PRIMARY_KEY, use_existing_ndrs=True, used_file=used,
            tms_per_min=0, slow_write_wait_s=0, sleep=_no_sleep,
        )  # fmt: skip
    print("\n" + eval_smoke.report(results))
    assert [(r.name, r.status, r.reason) for r in results if r.status != "PASS"] == []
    assert len(set(used.read_text().split())) == len(results)  # one fresh AWB per scenario, remembered
    assert tms_env.fake.calls_by_path.get("/v1/sandbox/ndr", 0) == 0  # nothing created
