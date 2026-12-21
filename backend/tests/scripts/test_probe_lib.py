"""ProbeClient behaviour against a respx-mocked TMS (no real network)."""

import httpx
import pytest
import respx

from scripts.probe_lib import ProbeClient, ProbeRecord, StepResult, redact, render_report, run_steps

BASE = "https://tms.test"
KEY = "sk_test_SECRET1234"


class FakeTime:
    """Controllable monotonic clock + recording sleep: sleeping advances time instantly."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s


def make_client(ft: FakeTime, **kw) -> ProbeClient:
    return ProbeClient(BASE, KEY, sleep=ft.sleep, monotonic=ft.monotonic, **kw)


def test_redact_key_and_phone():
    text = f'{{"auth": "Bearer {KEY}", "phone": "9876543210", "pin": "560038", "awb": "DLV100000"}}'
    out = redact(text, KEY)
    assert KEY not in out
    assert "********10" in out and "9876543210" not in out
    assert "560038" in out and "DLV100000" in out


@respx.mock
async def test_retries_5xx_then_success():
    route = respx.get(f"{BASE}/v1/ndr").mock(
        side_effect=[httpx.Response(500), httpx.Response(500), httpx.Response(200, json={"items": []})]
    )
    ft = FakeTime()
    c = make_client(ft)
    rec = await c.request("s", "GET", "/v1/ndr")
    assert rec.status == 200 and route.call_count == 3
    assert [r.attempt for r in c.records] == [1, 2, 3]
    assert [r.status for r in c.records] == [500, 500, 200]
    assert 1.0 in ft.sleeps and 2.0 in ft.sleeps  # fixed backoff
    await c.aclose()


@respx.mock
async def test_429_honours_retry_after():
    respx.get(f"{BASE}/v1/pincodes/1").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200, json={})]
    )
    ft = FakeTime()
    c = make_client(ft, min_interval=0)
    rec = await c.request("s", "GET", "/v1/pincodes/1")
    assert rec.status == 200
    assert any(s >= 1 for s in ft.sleeps)
    assert c.records[0].status == 429 and c.records[0].headers["retry-after"] == "1"
    await c.aclose()


@pytest.mark.parametrize("status", [400, 422])
@respx.mock
async def test_does_not_retry_4xx(status):
    route = respx.post(f"{BASE}/v1/x").mock(return_value=httpx.Response(status, json={"error": "bad"}))
    c = make_client(FakeTime())
    rec = await c.request("s", "POST", "/v1/x", json_body={"a": 1})
    assert rec.status == status and route.call_count == 1 and len(c.records) == 1
    await c.aclose()


@respx.mock
async def test_pacing_between_requests():
    respx.get(f"{BASE}/a").mock(return_value=httpx.Response(200))
    ft = FakeTime()
    c = make_client(ft)
    await c.request("s", "GET", "/a")
    ft.now += 0.5  # half a second "elapsed" between calls
    await c.request("s", "GET", "/a")
    assert ft.sleeps == [pytest.approx(1.6)]  # 2.1 - 0.5
    await c.aclose()


async def test_runner_continues_after_failing_step():
    async def boom(ctx):
        raise ValueError("kaboom")

    async def fine(ctx):
        return StepResult("", "", finding="ok")

    results = await run_steps([("step_a", "A", boom), ("step_b", "B", fine)], ctx=None)
    assert results[0].error and "kaboom" in results[0].finding
    assert results[1].finding == "ok" and results[1].name == "step_b"


def test_report_has_headings_findings_and_no_key():
    recs = [
        ProbeRecord("step_01", "POST", "/v1/sandbox/tenants", status=201, body=f'{{"api_key": "{KEY}"}}'),
        ProbeRecord("step_02", "GET", "/v1/ndr", status=200, body='{"items": []}'),
        ProbeRecord("step_02", "GET", "/v1/ndr", status=500, body='{"error": "boom"}', attempt=2),
    ]
    results = [
        StepResult("step_01", "Create tenant", finding="created"),
        StepResult("step_02", "List", finding="Inconclusive: flaky"),
    ]
    md = render_report({"Base URL": BASE}, results, recs, ["s"], ["i"], api_key=KEY)
    assert "## step_01: Create tenant" in md and "## step_02: List" in md
    assert md.count("**Finding:**") == 2
    assert KEY not in md
