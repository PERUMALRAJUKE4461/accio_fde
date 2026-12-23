"""scripts/eval_smoke.py, twice: in-process against FakeTMS (always runs, so the script can't rot),
and against a real deployment (markers network+llm; set EVAL_SMOKE_BASE_URL)."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from scripts import eval_smoke


async def test_smoke_script_against_fake_tms(app_client, tms_env):
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    async with httpx.AsyncClient(transport=tms_env.fake.transport, base_url="https://tms.test") as tms:
        results = await eval_smoke.run(app_client, tms, tms_env.clock.today_ist())
    assert [r for r in results if not r[1]] == []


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
    assert [r for r in results if not r[1]] == []
