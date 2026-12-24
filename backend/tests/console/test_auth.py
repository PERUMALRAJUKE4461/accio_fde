"""Console auth: signed session cookie (browser) or HTTP Basic (scripts); CSRF header on cookie writes."""

import pytest

from app.api import auth
from app.api.ratelimit import KeyedRateLimiter
from tests.console.helpers import AUTH, CSRF


@pytest.fixture(autouse=True)
def fresh_login_limiter(monkeypatch):
    monkeypatch.setattr(auth, "_login_limiter", KeyedRateLimiter(10))


async def test_login_sets_httponly_cookie_and_me_works(app_client):
    r = await app_client.post("/api/ops/login", json={"password": "s3cret"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "ops_session=" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")
    assert (await app_client.get("/api/ops/me")).status_code == 200  # the client kept the cookie


async def test_wrong_password_401_and_unauthenticated_401(app_client):
    assert (await app_client.post("/api/ops/login", json={"password": "nope"})).status_code == 401
    assert (await app_client.get("/api/ops/me")).status_code == 401
    assert (await app_client.get("/api/ops/conversations")).status_code == 401


async def test_login_rate_limited(app_client):
    codes = [(await app_client.post("/api/ops/login", json={"password": "x"})).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429


async def test_cookie_post_needs_csrf_header(app_client, runtime, tenant, tms_env):
    from tests.console.helpers import opened

    cid = await opened(runtime, tenant, tms_env, 0)
    await app_client.post("/api/ops/login", json={"password": "s3cret"})
    url = f"/api/ops/conversations/{cid}/takeover"
    assert (await app_client.post(url)).status_code == 403  # cookie but no header: CSRF
    assert (await app_client.post(url, headers=CSRF)).status_code == 200
    assert (await app_client.get("/api/ops/conversations")).status_code == 200  # GET needs no header


async def test_basic_auth_still_works_without_csrf_header(app_client):
    assert (await app_client.get("/api/ops/conversations", auth=AUTH)).status_code == 200
    r = await app_client.post("/api/ops/conversations/00000000-0000-0000-0000-000000000000/takeover", auth=AUTH)
    assert r.status_code == 404  # authenticated (not 401/403), the conversation just doesn't exist


async def test_logout_clears_cookie(app_client):
    await app_client.post("/api/ops/login", json={"password": "s3cret"})
    r = await app_client.post("/api/ops/logout")
    assert r.status_code == 200
    assert "Max-Age=0" in r.headers["set-cookie"] or 'ops_session=""' in r.headers["set-cookie"]
    assert (await app_client.get("/api/ops/me")).status_code == 401
