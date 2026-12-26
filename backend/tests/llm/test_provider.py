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


# ---------------- structured-output fallback (Gemini / Groq) and 429 ----------------
from app.llm import provider as provider_mod  # noqa: E402

FULL = {
    "intent": "reschedule",
    "day_offset": 1,
    "weekday": None,
    "slot": "evening",
    "line1": None,
    "landmark": None,
    "pincode": None,
    "invalid_pincode": None,
    "lang": "hinglish",
    "confidence": 0.9,
}


@pytest.fixture(autouse=True)
def _fresh_mode_cache():
    provider_mod._MODE_CACHE.clear()
    yield
    provider_mod._MODE_CACHE.clear()


@respx.mock
async def test_json_schema_mode_is_used_when_the_provider_accepts_it():
    route = respx.post(URL).mock(return_value=_ok(FULL))
    p = _provider()
    r = await p.extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 1 and p.mode == "json_schema" and r.data["slot"] == "evening"


@respx.mock
async def test_schema_rejected_falls_back_to_json_object_once_and_is_cached():
    rejected = httpx.Response(400, json={"error": {"message": "Unknown field response_format.json_schema"}})
    route = respx.post(URL).mock(side_effect=[rejected, _ok(FULL), _ok(FULL)])
    p = _provider()
    r = await p.extract(MSGS, JSON_SCHEMA)
    second = json.loads(route.calls[1].request.content)
    assert second["response_format"] == {"type": "json_object"}
    assert second["messages"][0]["role"] == "system" and '"required"' in second["messages"][0]["content"]
    assert second["messages"][1:] == MSGS  # the masked customer message is untouched
    assert r.data == FULL and p.mode == "json_object"
    await _provider().extract(MSGS, JSON_SCHEMA)  # a new instance in the same process: no re-probe
    assert json.loads(route.calls[2].request.content)["response_format"] == {"type": "json_object"}


@respx.mock
async def test_json_object_answer_failing_pydantic_validation_is_unavailable():
    rejected = httpx.Response(400, text="response_format json_schema is not supported")
    bad = _ok({**FULL, "slot": "midnight"})
    respx.post(URL).mock(side_effect=[rejected, bad, bad])
    with pytest.raises(LLMUnavailable, match="invalid JSON"):
        await _provider().extract(MSGS, JSON_SCHEMA)


@respx.mock
async def test_invalid_json_is_retried_once_then_unavailable():
    garbage = httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
    route = respx.post(URL).mock(return_value=garbage)
    with pytest.raises(LLMUnavailable, match="invalid JSON"):
        await _provider().extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 2


@respx.mock
async def test_429_with_retry_after_inside_the_budget_is_waited_out_once():
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)

    limited = httpx.Response(429, headers={"Retry-After": "1"})
    respx.post(URL).mock(side_effect=[limited, _ok(FULL)])
    p = OpenAICompatibleProvider(base_url="https://llm.test/v1", api_key="k", model="m-1", timeout_s=5, sleep=sleep)
    assert (await p.extract(MSGS, JSON_SCHEMA)).data == FULL
    assert slept == [1.0]


@respx.mock
async def test_429_beyond_the_budget_is_unavailable_without_waiting():
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)

    route = respx.post(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "30"}))
    p = OpenAICompatibleProvider(base_url="https://llm.test/v1", api_key="k", model="m-1", timeout_s=2, sleep=sleep)
    with pytest.raises(LLMUnavailable, match="429"):
        await p.extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 1 and slept == []


@respx.mock
async def test_auth_error_is_not_mistaken_for_a_schema_rejection():
    route = respx.post(URL).mock(return_value=httpx.Response(401, text="invalid api key"))
    with pytest.raises(LLMUnavailable, match="401"):
        await _provider().extract(MSGS, JSON_SCHEMA)
    assert route.call_count == 1 and provider_mod._MODE_CACHE == {}
