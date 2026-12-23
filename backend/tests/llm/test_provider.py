import json
from decimal import Decimal

import httpx
import pytest
import respx

from app.config import Settings
from app.llm.cost import cost_inr
from app.llm.prompts import JSON_SCHEMA
from app.llm.provider import LLMUnavailable, OpenAICompatibleProvider

URL = "https://llm.test/v1/chat/completions"
MSGS = [{"role": "user", "content": "<customer_message>\nkal [NUM_1] baje\n</customer_message>"}]


def _ok(data: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(data)}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
        },
    )


def _provider() -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(base_url="https://llm.test/v1", api_key="sk-test", model="m-1", timeout_s=2)


@respx.mock
async def test_request_shape_and_parse():
    route = respx.post(URL).mock(return_value=_ok({"intent": "reschedule", "confidence": 0.9}))
    r = await _provider().extract(MSGS, JSON_SCHEMA)
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "m-1" and body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema" and body["response_format"]["json_schema"]["strict"]
    assert body["messages"] == MSGS  # exactly the masked messages, nothing added
    assert route.calls.last.request.headers["Authorization"] == "Bearer sk-test"
    assert r.data["intent"] == "reschedule" and (r.tokens_in, r.tokens_out) == (1000, 50)


@respx.mock
async def test_invalid_json_retried_once_then_unavailable():
    bad = httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
    route = respx.post(URL).mock(side_effect=[bad, bad])
    with pytest.raises(LLMUnavailable):
        await _provider().extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 2


@respx.mock
async def test_invalid_then_valid_succeeds():
    bad = httpx.Response(200, json={"choices": [{"message": {"content": "{oops"}}]})
    respx.post(URL).mock(side_effect=[bad, _ok({"intent": "unclear", "confidence": 0.1})])
    assert (await _provider().extract(MSGS, JSON_SCHEMA)).data["intent"] == "unclear"


@respx.mock
async def test_timeout_and_5xx_retry_then_unavailable():
    route = respx.post(URL).mock(side_effect=[httpx.ReadTimeout("slow"), httpx.Response(503)])
    with pytest.raises(LLMUnavailable):
        await _provider().extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 2


@respx.mock
async def test_4xx_not_retried():
    route = respx.post(URL).mock(return_value=httpx.Response(401))
    with pytest.raises(LLMUnavailable):
        await _provider().extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 1


def test_cost_inr_from_settings():
    s = Settings(llm_price_in_usd_per_mtok=0.15, llm_price_out_usd_per_mtok=0.60, usd_inr=85)
    # (1000 * 0.15 + 50 * 0.60) / 1e6 USD * 85 = 0.0153 INR
    assert cost_inr(1000, 50, s) == Decimal("0.0153")


def test_provider_repr_hides_key():
    assert "sk-test" not in repr(_provider())
