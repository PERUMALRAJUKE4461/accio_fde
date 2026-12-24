"""Inbox list: filters, multi-select, search, eval isolation, keyset pagination, updated_since, facets."""

import asyncio
import re
import uuid
from datetime import datetime, timedelta

from tests.console.helpers import opened, ops_get, ops_post, say

URL = "/api/ops/conversations"


async def _ids(client, **params) -> set[str]:
    r = await ops_get(client, URL, params=params)
    assert r.status_code == 200, r.text
    return {row["id"] for row in r.json()["items"]}


async def _mixed(runtime, tenant, tms_env) -> dict[str, uuid.UUID]:
    return {
        "en_nr": await opened(runtime, tenant, tms_env, 0, lang="en"),
        "hi_nr": await opened(runtime, tenant, tms_env, 1, lang="hi"),
        "ta_addr": await opened(runtime, tenant, tms_env, 2, lang="ta", reason="ADDRESS_ISSUE"),
        "en_cod": await opened(runtime, tenant, tms_env, 3, lang="en", reason="COD_NOT_READY"),
    }


async def test_filters_narrow_and_multiselect(app_client, runtime, tenant, tms_env):
    c = await _mixed(runtime, tenant, tms_env)
    await say(runtime, c["en_nr"], "stop wasting my time you idiot")  # → CLOSED_ABUSE
    all_ids = {str(v) for v in c.values()}
    assert await _ids(app_client) == all_ids
    assert await _ids(app_client, language="ta") == {str(c["ta_addr"])}
    assert await _ids(app_client, language=["en", "hi"]) == {str(c["en_nr"]), str(c["hi_nr"]), str(c["en_cod"])}
    assert await _ids(app_client, reason_code="ADDRESS_ISSUE") == {str(c["ta_addr"])}
    assert await _ids(app_client, state="CLOSED_ABUSE") == {str(c["en_nr"])}
    assert await _ids(app_client, state=["CLOSED_ABUSE", "GREETED"]) == all_ids
    assert await _ids(app_client, needs_attention="true") == {str(c["en_nr"])}  # abuse needs a human look
    assert await _ids(app_client, brand="NoSuchBrand") == set()
    assert await _ids(app_client, mode="human") == set()
    await ops_post(app_client, f"/api/ops/conversations/{c['hi_nr']}/takeover")
    assert await _ids(app_client, mode="human") == {str(c["hi_nr"])}


async def test_search_by_awb_and_id(app_client, runtime, tenant, tms_env):
    c = await _mixed(runtime, tenant, tms_env)
    awb = tms_env.fake.ndrs[2]["awb"]
    assert await _ids(app_client, q=awb[-5:]) == {str(c["ta_addr"])}
    assert await _ids(app_client, q=str(c["en_cod"])) == {str(c["en_cod"])}


async def test_eval_tenants_hidden_by_default(app_client, runtime, tenant, tms_env):
    mine = await opened(runtime, tenant, tms_env, 0)
    r = await app_client.post(
        "/api/eval/conversations", json={"awb": tms_env.fake.ndrs[5]["awb"], "tms_api_key": "grader-key"}
    )
    graders = r.json()["conversation_id"]
    assert await _ids(app_client) == {str(mine)}
    assert await _ids(app_client, include_eval="true") == {str(mine), graders}
    rows = (await ops_get(app_client, URL, params={"include_eval": "true"})).json()["items"]
    assert {row["tenant_kind"] for row in rows} == {"primary", "eval"}


async def test_keyset_pagination_returns_every_row_once(app_client, runtime, tenant, tms_env):
    ids = {str(await opened(runtime, tenant, tms_env, i)) for i in range(7)}
    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": 3} | ({"cursor": cursor} if cursor else {})
        body = (await ops_get(app_client, URL, params=params)).json()
        seen += [row["id"] for row in body["items"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 7 and set(seen) == ids


async def test_updated_since_returns_only_changed_rows(app_client, runtime, tenant, tms_env):
    a = await opened(runtime, tenant, tms_env, 0)
    await opened(runtime, tenant, tms_env, 1)
    since = (await ops_get(app_client, URL)).json()["server_time"]
    await asyncio.sleep(0.05)  # updated_at is real DB time (now()); make "after" unambiguous
    await say(runtime, a, "kal shaam")
    changed = await _ids(app_client, updated_since=since)
    assert changed == {str(a)}
    later = (datetime.fromisoformat(since) + timedelta(hours=1)).isoformat()
    assert await _ids(app_client, updated_since=later) == set()


async def test_facets_match_filtered_counts(app_client, runtime, tenant, tms_env):
    await _mixed(runtime, tenant, tms_env)
    body = (await ops_get(app_client, URL)).json()
    f = body["facets"]
    assert f["language"] == {"en": 2, "hi": 1, "ta": 1}
    assert f["reason_code"]["CUSTOMER_NOT_REACHABLE"] == 2 and sum(f["state"].values()) == 4
    f2 = (await ops_get(app_client, URL, params={"language": "en"})).json()["facets"]
    assert f2["language"] == {"en": 2} and sum(f2["reason_code"].values()) == 2


async def test_preview_is_masked(app_client, runtime, tenant, tms_env):
    cid = await opened(runtime, tenant, tms_env, 2, reason="ADDRESS_ISSUE")
    await say(runtime, cid, "New address Flat 9 Lake View near City Mall, call 9876543210, pincode 560038")
    row = next(r for r in (await ops_get(app_client, URL)).json()["items"] if r["id"] == str(cid))
    assert row["last_message_preview"] is not None and row["message_count"] >= 2
    for r in (await ops_get(app_client, URL)).json()["items"]:
        text = (r["last_message_preview"] or {}).get("text", "")
        assert not re.search(r"(?<!\d)\d{6}(?!\d)|(?<!\d)\d{10}(?!\d)", text), text
