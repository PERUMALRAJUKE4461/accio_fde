"""FakeLLM: a scripted LLMProvider for tests. Records every call so tests can assert exactly
what text left the server (it must be masked)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.llm.provider import LLMResponse, LLMUnavailable

_CUSTOMER = re.compile(r"<customer_message>\n(.*)\n</customer_message>\s*$", re.S)


class FakeLLM:
    model = "fake-llm"

    def __init__(
        self,
        responses: dict[str, dict[str, Any]] | Callable[[str], dict[str, Any] | None] | None = None,
        *,
        fail: bool = False,
        tokens: tuple[int, int] = (900, 60),
    ) -> None:
        self.responses = responses or {}
        self.fail = fail
        self.tokens = tokens
        self.calls: list[list[dict[str, str]]] = []

    @staticmethod
    def customer_text(messages: list[dict[str, str]]) -> str:
        m = _CUSTOMER.search(messages[-1]["content"])
        return m.group(1) if m else ""

    @property
    def sent_texts(self) -> list[str]:
        return [self.customer_text(c) for c in self.calls]

    async def extract(self, messages: list[dict[str, str]], json_schema: dict[str, Any]) -> LLMResponse:
        self.calls.append(messages)
        if self.fail:
            raise LLMUnavailable("FakeLLM scripted failure")
        masked = self.customer_text(messages)
        data = self.responses(masked) if callable(self.responses) else self.responses.get(masked)
        if data is None:
            data = {"intent": "unclear", "confidence": 0.2}
        return LLMResponse(dict(data), self.tokens[0], self.tokens[1], 5.0)
