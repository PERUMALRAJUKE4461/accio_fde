"""LLMProvider protocol + an OpenAI-compatible implementation (OpenAI, Groq, Together, vLLM…).

One retry on 5xx / timeout / invalid JSON, then LLMUnavailable. The caller (agent/nlu.py) then
falls back to the rules-only path: the LLM is an optional helper, never a dependency.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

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


class OpenAICompatibleProvider:
    def __init__(
        self, *, base_url: str, api_key: str, model: str, timeout_s: float, http: httpx.AsyncClient | None = None
    ) -> None:
        if not api_key or not model:
            raise ValueError("LLM api_key and model are required")
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key  # never logged
        self.model = model
        self._timeout = timeout_s
        self._http = http or httpx.AsyncClient()

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(model={self.model!r})"

    async def extract(self, messages: list[dict[str, str]], json_schema: dict[str, Any]) -> LLMResponse:
        body = {
            "model": self.model,
            "temperature": 0,  # extraction, not creativity: same input → same answer
            "messages": messages,
            # strict JSON schema: the model can only answer in our shape (where the provider supports it).
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "nlu", "strict": True, "schema": json_schema},
            },
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        last = "no attempt"
        for attempt in (1, 2):
            started = time.perf_counter()
            try:
                resp = await self._http.post(self._url, json=body, headers=headers, timeout=self._timeout)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = type(exc).__name__
                continue
            if resp.status_code >= 500:
                last = f"HTTP {resp.status_code}"
                continue
            if resp.status_code >= 400:
                raise LLMUnavailable(f"LLM rejected the request: HTTP {resp.status_code}")  # retry can't help
            try:
                payload = resp.json()
                data = json.loads(payload["choices"][0]["message"]["content"])
                if not isinstance(data, dict):
                    raise ValueError("not an object")
            except (ValueError, KeyError, IndexError, TypeError):
                last = "invalid JSON"
                continue
            usage = payload.get("usage") or {}
            latency = round((time.perf_counter() - started) * 1000, 1)
            log.info("llm_call", extra={"fields": {"attempt": attempt, "latency_ms": latency, "model": self.model}})
            return LLMResponse(
                data, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)), latency
            )
        raise LLMUnavailable(f"LLM failed after 2 attempts (last: {last})")
