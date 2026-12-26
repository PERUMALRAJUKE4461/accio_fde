"""LLMProvider protocol + an OpenAI-compatible implementation (OpenAI, Groq, Gemini's OpenAI
endpoint, Together, vLLM…).

Structured output: we ask for response_format json_schema (strict). Some providers reject it
(Gemini/Groq models without strict-schema support answer 4xx naming response_format/schema): we
then retry ONCE with {"type": "json_object"} + the schema in the system prompt, and validate the
answer with Pydantic ourselves. The mode that worked is cached per process (per base_url+model).

One retry on 5xx / timeout / invalid JSON; a 429 is retried once only if its Retry-After fits in
the timeout budget. Otherwise LLMUnavailable: the caller (agent/nlu.py) falls back to the
rules-only path. The LLM is an optional helper, never a dependency.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from app.llm.prompts import NluPayload

log = logging.getLogger("app.llm")


class LLMUnavailable(Exception):
    """The provider failed (network, 5xx, bad JSON, 4xx) or is not configured."""


@dataclass(frozen=True)
class LLMResponse:
    data: dict[str, Any]
    tokens_in: int
    tokens_out: int
    latency_ms: float


class LLMProvider(Protocol):
    model: str

    async def extract(self, messages: list[dict[str, str]], json_schema: dict[str, Any]) -> LLMResponse: ...


JSON_SCHEMA_MODE, JSON_OBJECT_MODE = "json_schema", "json_object"
# (chat URL, model) -> the response_format mode that works. Per process: a restart re-probes.
_MODE_CACHE: dict[tuple[str, str], str] = {}


def _rejects_schema(resp: httpx.Response) -> bool:
    """A 4xx about the structured-output request itself (not auth, not our messages)."""
    text = resp.text.lower()
    return resp.status_code in (400, 404, 422) and any(w in text for w in ("response_format", "json_schema", "schema"))


def _with_schema_prompt(messages: list[dict[str, str]], json_schema: dict[str, Any]) -> list[dict[str, str]]:
    """json_object mode: the provider only guarantees *some* JSON, so the schema goes in the prompt."""
    note = "Reply with ONE JSON object and nothing else. It must match this JSON schema:\n" + json.dumps(json_schema)
    if messages and messages[0]["role"] == "system":
        return [{"role": "system", "content": messages[0]["content"] + "\n\n" + note}, *messages[1:]]
    return [{"role": "system", "content": note}, *messages]


def _retry_after_s(resp: httpx.Response) -> float | None:
    try:
        return max(0.0, float(resp.headers.get("retry-after", "")))
    except ValueError:
        return None


class OpenAICompatibleProvider:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key or not model:
            raise ValueError("LLM api_key and model are required")
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key  # never logged
        self.model = model
        self._timeout = timeout_s
        self._http = http or httpx.AsyncClient()
        self._sleep = sleep
        self._cache_key = (self._url, model)

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(model={self.model!r})"

    @property
    def mode(self) -> str:
        """The response_format mode in use: json_schema until the provider rejects it."""
        return _MODE_CACHE.get(self._cache_key, JSON_SCHEMA_MODE)

    def _body(self, messages: list[dict[str, str]], json_schema: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "temperature": 0}  # extraction: same input -> same answer
        if self.mode == JSON_SCHEMA_MODE:
            # strict JSON schema: the model can only answer in our shape.
            body["messages"] = messages
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "nlu", "strict": True, "schema": json_schema},
            }
        else:
            body["messages"] = _with_schema_prompt(messages, json_schema)
            body["response_format"] = {"type": "json_object"}
        return body

    async def extract(self, messages: list[dict[str, str]], json_schema: dict[str, Any]) -> LLMResponse:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        deadline = time.perf_counter() + self._timeout
        last = "no attempt"
        attempts, waited_429 = 0, False
        while attempts < 2:
            attempts += 1
            started = time.perf_counter()
            mode = self.mode
            try:
                resp = await self._http.post(
                    self._url, json=self._body(messages, json_schema), headers=headers, timeout=self._timeout
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = type(exc).__name__
                continue
            if resp.status_code == 429:
                retry_after = _retry_after_s(resp)
                if waited_429 or retry_after is None or time.perf_counter() + retry_after >= deadline:
                    raise LLMUnavailable("LLM rate limited (HTTP 429)")
                waited_429, attempts = True, attempts - 1  # waiting out a 429 is not a failed answer
                await self._sleep(retry_after)
                continue
            if resp.status_code >= 500:
                last = f"HTTP {resp.status_code}"
                continue
            if resp.status_code >= 400:
                if mode == JSON_SCHEMA_MODE and _rejects_schema(resp):
                    log.info("llm_json_schema_rejected", extra={"fields": {"model": self.model}})
                    _MODE_CACHE[self._cache_key] = JSON_OBJECT_MODE
                    attempts -= 1  # a provider capability, not a failed answer: retry once in json_object
                    continue
                raise LLMUnavailable(f"LLM rejected the request: HTTP {resp.status_code}")  # retry can't help
            try:
                payload = resp.json()
                data = json.loads(payload["choices"][0]["message"]["content"])
                if not isinstance(data, dict):
                    raise ValueError("not an object")
                if mode == JSON_OBJECT_MODE:
                    # Nobody enforced the schema on the provider side: we do it here.
                    data = NluPayload.model_validate(data).model_dump()
            except (ValueError, KeyError, IndexError, TypeError, ValidationError):
                last = "invalid JSON"
                continue
            usage = payload.get("usage") or {}
            latency = round((time.perf_counter() - started) * 1000, 1)
            log.info(
                "llm_call",
                extra={"fields": {"attempt": attempts, "latency_ms": latency, "model": self.model, "mode": mode}},
            )
            return LLMResponse(
                data, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)), latency
            )
        raise LLMUnavailable(f"LLM failed after 2 attempts (last: {last})")
