"""Customer chat API: the token is the only credential, so everything is scoped to it."""

from tests.agent.rt_helpers import conv_row, new_conv, start


async def _open_chat(runtime, tenant, tms_env, i=0):
    cid = await new_conv(runtime, tenant, tms_env.fake, i)
    await start(runtime, cid, source="job")
    return (await conv_row(runtime.sf, cid)).chat_token


async def test_bad_token_is_404(app_client):
    for r in (
        await app_client.get("/api/chat/nope"),
        await app_client.get("/api/chat/nope/messages"),
        await app_client.post("/api/chat/nope/messages", json={"text": "hi"}),
    ):
        assert r.status_code == 404 and r.json() == {"detail": "not found"}


async def test_get_shows_only_this_chat_decrypted(app_client, runtime, tenant, tms_env):
    t1 = await _open_chat(runtime, tenant, tms_env, 0)
    t2 = await _open_chat(runtime, tenant, tms_env, 1)
    await app_client.post(f"/api/chat/{t2}/messages", json={"text": "kal shaam"})

    body = (await app_client.get(f"/api/chat/{t1}")).json()
    assert set(body) == {"brand", "awb_masked", "language", "state", "with_team", "messages"}
    assert body["with_team"] is False
    assert body["awb_masked"].startswith("••••") and tms_env.fake.ndrs[0]["awb"] not in body["awb_masked"]
    assert [m["sender"] for m in body["messages"]] == ["agent"]  # chat 2's turns are not here
    assert body["messages"][0]["text"] and "[" not in body["messages"][0]["text"]  # plaintext, not tokens


async def test_post_replies_and_incremental_poll(app_client, runtime, tenant, tms_env):
    tok = await _open_chat(runtime, tenant, tms_env)
    first = (await app_client.get(f"/api/chat/{tok}")).json()["messages"]
    last_id = first[-1]["id"]

    r = await app_client.post(f"/api/chat/{tok}/messages", json={"text": "tomorrow evening"})
    assert r.status_code == 200
    replies = r.json()["messages"]
    assert replies and all(m["sender"] == "agent" for m in replies)

    new = (await app_client.get(f"/api/chat/{tok}/messages", params={"after": last_id})).json()["messages"]
    assert [m["sender"] for m in new] == ["customer"] + ["agent"] * len(replies)
    assert new[0]["text"] == "tomorrow evening"
    assert all(m["id"] > last_id for m in new)

    assert (await app_client.post(f"/api/chat/{tok}/messages", json={"text": ""})).status_code == 422
    assert (await app_client.post(f"/api/chat/{tok}/messages", json={"text": "x" * 1001})).status_code == 422


async def test_rate_limited_per_token(app_client, runtime, tenant, tms_env, rt_settings):
    rt_settings.chat_rate_limit_per_min = 2
    tok = await _open_chat(runtime, tenant, tms_env)
    codes = [(await app_client.post(f"/api/chat/{tok}/messages", json={"text": "hello"})).status_code for _ in range(3)]
    assert codes[:2] == [200, 200] and codes[2] == 429
