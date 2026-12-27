"""An LLM that echoes "[NUM]"-style placeholders must never get them written or shown (llm-mode eval incident)."""

from dataclasses import replace
from datetime import date

import pytest

from app.agent.nlu import interpret
from app.agent.types import ConversationState, ConvState
from app.config import Settings
from app.safety.guard import check_outbound
from app.safety.pii import has_placeholder
from app.testing.fake_llm import FakeLLM
from app.writeback.outbox import PlaceholderInPayload
from tests.agent.harness import ctx_for
from tests.conftest import PRIMARY_KEY  # noqa: F401  (fixtures share the module namespace)
from tests.writeback.conftest import conv, enqueue  # noqa: F401

from .rt_helpers import events, new_conv, say, start

TODAY = date(2026, 12, 21)
GREETED = ConvState(state=ConversationState.GREETED, asking="opening_not_reachable")
LEAK = "Flat [NUM], Shanti Apartments, Sector [NUM]"


async def _interpret(line1: str):
    # Customer text has no digits, so no [NUM_n] is ever issued: any the model returns is invented.
    llm = FakeLLM(lambda _: {"intent": "address", "line1": line1, "confidence": 0.95})
    return await interpret(
        "my flat is in shanti apartments", GREETED, ctx_for(), TODAY, llm=llm, llm_allowed=True,
        customer_name=None, settings=Settings(), nlu_mode="llm",
    )  # fmt: skip


@pytest.mark.parametrize("line1", ["[NUM]", "Flat [NUM_1]", "[PIN] road", "[ADDRESS]", LEAK])
async def test_unissued_placeholder_invalidates_llm_result(line1):
    nlu, usage = await _interpret(line1)
    assert usage.error == "invalid_output" and usage.placeholder_leak
    assert nlu.source != "llm" and not has_placeholder(nlu.line1 or "")


async def test_lowercase_brackets_are_customer_text_not_placeholders():
    assert not has_placeholder("Flat [num] 3") and has_placeholder("[NUM]") and has_placeholder("[PIN_2]")
    nlu, usage = await _interpret("Flat 12 [num], MG Road")
    assert usage.error is None and not usage.placeholder_leak


async def test_enqueue_write_refuses_placeholder_payload(session_factory, tenant, conv, tms_env):  # noqa: F811
    payload = {"line1": "Flat [NUM]", "landmark": "", "pincode": "411021", "city": "Pune"}
    with pytest.raises(PlaceholderInPayload):
        await enqueue(session_factory, tenant, conv, "address_update", payload, tms_env.clock)


def test_guard_blocks_reply_with_placeholder():
    r = check_outbound("We will deliver to [PIN_2] tomorrow")
    assert not r.ok and "placeholder" in r.reasons
    assert check_outbound("We will deliver to 411021 tomorrow").ok


async def test_llm_leak_on_address_turn_writes_nothing_and_asks_again(runtime, tenant, tms_env, fake_llm):
    fake_llm.responses = lambda _: {"intent": "address", "line1": LEAK, "pincode": None, "confidence": 0.95}
    rt = replace(runtime, nlu_mode="llm")
    cid = await new_conv(rt, tenant, tms_env.fake, 0, reason="ADDRESS_ISSUE")
    await start(rt, cid)
    replies = await say(rt, cid, "Flat 302, Shanti Apartments, Sector 21")
    replies += await say(rt, cid, "yes")
    assert tms_env.fake.committed_writes() == []
    assert replies and not any(has_placeholder(x) for x in replies)
    assert "llm_placeholder_leak" in [e.type for e in await events(rt.sf, cid)]
