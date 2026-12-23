"""Background jobs: openings and reminders. Quiet hours, opt-outs and human mode keep them silent."""

import asyncio
from datetime import date, datetime, time

from app.agent.jobs import send_openings, send_reminders
from app.agent.orchestrator import handle
from app.agent.types import OperatorTakeover
from app.clock import IST, in_quiet_hours
from tests.agent.rt_helpers import conv_row, events, messages, new_conv, say, templates_sent

MONDAY = date(2026, 12, 21)


def test_quiet_hours_boundaries():
    at = lambda h, m=0: datetime.combine(MONDAY, time(h, m), tzinfo=IST)  # noqa: E731
    assert in_quiet_hours(at(21, 0)) and in_quiet_hours(at(23, 59)) and in_quiet_hours(at(0, 0))
    assert in_quiet_hours(at(7, 59))
    assert not in_quiet_hours(at(8, 0)) and not in_quiet_hours(at(20, 59))


async def test_exactly_one_opening_with_two_concurrent_workers(runtime, tenant, tms_env):
    ids = [await new_conv(runtime, tenant, tms_env.fake, i) for i in range(5)]
    await asyncio.gather(send_openings(runtime), send_openings(runtime))
    for cid in ids:
        assert await templates_sent(runtime.sf, cid) == [(await templates_sent(runtime.sf, cid))[0]]
        assert (await conv_row(runtime.sf, cid)).state == "GREETED"
    assert await send_openings(runtime) == 0


async def test_quiet_hours_hold_openings_until_8am(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0)
    tms_env.clock.set_today_ist(MONDAY, time(21, 30))
    assert await send_openings(runtime) == 0 and await templates_sent(runtime.sf, cid) == []
    tms_env.clock.set_today_ist(date(2026, 12, 22), time(8, 0))
    assert await send_openings(runtime) == 1 and len(await templates_sent(runtime.sf, cid)) == 1


async def test_opted_out_phone_gets_no_opening(runtime, tenant, tms_env):
    phone = tms_env.fake.ndrs[0]["customer"]["phone"]
    first = await new_conv(runtime, tenant, tms_env.fake, 1, customer={"name": "X", "phone": phone})
    await send_openings(runtime)
    await say(runtime, first, "STOP")  # same phone opted out on another shipment
    cid = await new_conv(runtime, tenant, tms_env.fake, 0)
    await send_openings(runtime)
    assert await templates_sent(runtime.sf, cid) == []
    assert (await conv_row(runtime.sf, cid)).state == "SUPPRESSED"


async def _opened(runtime, tenant, tms_env, i=0):
    cid = await new_conv(runtime, tenant, tms_env.fake, i)
    await send_openings(runtime)
    return cid


def _later(runtime, tms_env):
    tms_env.clock.advance(runtime.settings.reminder_after_minutes * 60 + 60)


async def test_one_reminder_then_handoff(runtime, tenant, tms_env):
    cid = await _opened(runtime, tenant, tms_env)
    assert await send_reminders(runtime) == 0  # not due yet
    _later(runtime, tms_env)
    assert await send_reminders(runtime) == 1
    assert (await templates_sent(runtime.sf, cid))[-1] == "reminder"
    _later(runtime, tms_env)
    await send_reminders(runtime)
    row = await conv_row(runtime.sf, cid)
    assert (await templates_sent(runtime.sf, cid)).count("reminder") == 1 and row.state == "NO_RESPONSE"
    _later(runtime, tms_env)
    assert await send_reminders(runtime) == 0


async def test_human_mode_means_no_reminder(runtime, tenant, tms_env):
    cid = await _opened(runtime, tenant, tms_env)
    await handle(runtime, cid, OperatorTakeover(), sync_budget_s=5, source="ops")
    _later(runtime, tms_env)
    await send_reminders(runtime)
    assert "reminder" not in await templates_sent(runtime.sf, cid)


async def test_silence_mid_conversation_gets_one_reminder_then_handoff(runtime, tenant, tms_env, fake_llm):
    # A bare "kal" is rules-uncertain, so it reaches the LLM; script what a good model answers.
    fake_llm.responses = {"kal": {"intent": "reschedule", "day_offset": 1, "confidence": 0.9}}
    cid = await _opened(runtime, tenant, tms_env)
    await say(runtime, cid, "kal")
    assert (await templates_sent(runtime.sf, cid))[-1] == "ask_slot"
    _later(runtime, tms_env)
    assert await send_reminders(runtime) == 1
    assert (await templates_sent(runtime.sf, cid))[-1] == "reminder"
    n_messages = len(await messages(runtime.sf, cid))
    _later(runtime, tms_env)
    await send_reminders(runtime)
    row = await conv_row(runtime.sf, cid)
    assert row.state == "NO_RESPONSE"
    assert len(await messages(runtime.sf, cid)) == n_messages  # the hand-off sends the customer nothing
    assert "no_reply" in [e.data.get("reason") for e in await events(runtime.sf, cid) if e.type == "handed_to_ops"]


async def test_reply_after_reminder_means_no_further_reminder(runtime, tenant, tms_env):
    cid = await _opened(runtime, tenant, tms_env)
    _later(runtime, tms_env)
    assert await send_reminders(runtime) == 1
    await say(runtime, cid, "kal shaam")  # conversation continues normally
    assert (await templates_sent(runtime.sf, cid))[-1] == "confirm_reattempt"
    await say(runtime, cid, "haan")
    assert (await conv_row(runtime.sf, cid)).state == "RESOLVED"
    for _ in range(3):
        _later(runtime, tms_env)
        assert await send_reminders(runtime) == 0
    assert (await templates_sent(runtime.sf, cid)).count("reminder") == 1


async def test_silence_again_after_reminder_hands_off_without_a_second_reminder(runtime, tenant, tms_env):
    cid = await _opened(runtime, tenant, tms_env)
    _later(runtime, tms_env)
    await send_reminders(runtime)
    await say(runtime, cid, "kal shaam")  # replies, then goes quiet at the confirm step
    n_messages = len(await messages(runtime.sf, cid))
    _later(runtime, tms_env)
    await send_reminders(runtime)
    assert (await conv_row(runtime.sf, cid)).state == "NO_RESPONSE"
    assert len(await messages(runtime.sf, cid)) == n_messages
