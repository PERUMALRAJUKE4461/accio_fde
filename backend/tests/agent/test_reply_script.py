"""End to end: the agent's replies follow the script the customer writes in (live smoke failure, 27 Dec)."""

import re

from tests.conftest import PRIMARY_KEY  # noqa: F401  (fixtures share the module namespace)

from .rt_helpers import new_conv, say, start

DEVA = re.compile(r"[\u0900-\u097f]")
TAMIL = re.compile(r"[\u0b80-\u0bff]")


async def test_hindi_preference_latin_replies_get_hinglish_and_write(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 0, lang="hi")
    opening = await start(runtime, cid)
    assert all(DEVA.search(x) for x in opening)  # the opening follows the NDR preference
    replies = await say(runtime, cid, "kal shaam") + await say(runtime, cid, "haan")
    assert replies and not any(DEVA.search(x) for x in replies), replies
    writes = tms_env.fake.committed_writes()
    assert [w["action"] for w in writes] == ["reattempt"] and writes[0]["payload"]["slot"] == "evening"


async def test_tamil_preference_short_latin_ok_stays_tamil(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 1, lang="ta")
    await start(runtime, cid)
    replies = await say(runtime, cid, "ok")
    assert replies and all(TAMIL.search(x) for x in replies), replies


async def test_hinglish_preference_devanagari_gets_hindi(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 2, lang="hinglish")
    await start(runtime, cid)
    replies = await say(runtime, cid, "कल शाम")
    assert replies and all(DEVA.search(x) for x in replies), replies


async def test_digits_only_never_flip_language(runtime, tenant, tms_env):
    cid = await new_conv(runtime, tenant, tms_env.fake, 3, reason="ADDRESS_ISSUE", lang="ta")
    await start(runtime, cid)
    replies = await say(runtime, cid, "411021")
    assert replies and all(TAMIL.search(x) for x in replies), replies
