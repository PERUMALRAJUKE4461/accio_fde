"""One live LLM call to check the configured provider, before trusting it in hybrid mode.

    python scripts/llm_check.py

Reads LLM_* from the environment / .env (same Settings as the app). Sends ONE already-masked
extraction ("kal [NUM_1] baje ke baad aana bhai", state COLLECTING) and prints the model, the
response_format mode that worked (json_schema, or json_object for providers that reject strict
schemas), latency, the parsed result and token usage. The API key is never printed.
Exit 0 = the provider answered with a usable extraction; 1 = it didn't; 2 = not configured.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO_ROOT / "backend")]

from app.agent.orchestrator import build_llm  # noqa: E402
from app.clock import today_ist  # noqa: E402
from app.config import Settings  # noqa: E402
from app.llm.cost import cost_inr  # noqa: E402
from app.llm.prompts import JSON_SCHEMA, build_messages, context_block  # noqa: E402
from app.llm.provider import LLMUnavailable  # noqa: E402

MASKED = "kal [NUM_1] baje ke baad aana bhai"  # what the tokenizer makes of "kal 6 baje ke baad aana bhai"
REQUIRED_ENV = ("LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL")


async def main() -> int:
    settings = Settings()
    llm = build_llm(settings)
    if llm is None:
        print("LLM not configured. Set these (in .env or the environment), then re-run:")
        for name in REQUIRED_ENV:
            print(f"  {name}")
        print("  LLM_ENABLED=true  (default)")
        print("Examples: OpenAI  LLM_BASE_URL=https://api.openai.com/v1  LLM_MODEL=gpt-4o-mini")
        print("          Groq    LLM_BASE_URL=https://api.groq.com/openai/v1")
        print("          Gemini  LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai")
        return 2
    today: date = today_ist()
    context = context_block(
        reason_code="CUSTOMER_NOT_REACHABLE",
        courier_remark=None,
        state="COLLECTING",
        waiting_for="ask_date_and_slot",
        collected={},
        today=today,
        language="hinglish",
    )
    key_state = "set" if settings.llm_api_key else "missing"  # never the value
    print(f"model: {settings.llm_model}  base_url: {settings.llm_base_url}  key: {key_state}")
    try:
        r = await llm.extract(build_messages(MASKED, context), JSON_SCHEMA)
    except LLMUnavailable as e:
        print(f"FAIL: {e}")
        return 1
    print(f"mode: {getattr(llm, 'mode', '?')}")
    print(f"latency: {r.latency_ms:.0f} ms")
    print(f"tokens: in {r.tokens_in}, out {r.tokens_out}  (≈ ₹{cost_inr(r.tokens_in, r.tokens_out, settings)})")
    print("result: " + json.dumps(r.data, ensure_ascii=False))
    if r.data.get("intent") not in ("reschedule", "unclear"):
        print(f"FAIL: unexpected intent {r.data.get('intent')!r}")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
