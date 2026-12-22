from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.tms.registry import TMSClientFactory


async def test_factory_caches_per_key_and_shares_http():
    f = TMSClientFactory(Settings())
    try:
        a, b = f.get("k1-SECRET"), f.get("k2-SECRET")
        assert f.get("k1-SECRET") is a and a is not b
        assert a._http is b._http is f.http
        assert a.limiter is not b.limiter
        assert a.limiter.limit == 28 and a.limiter.interactive_reserve == 8
        assert all("SECRET" not in k for k in f._clients)
        assert "SECRET" not in repr(a)
    finally:
        await f.aclose()


def test_lifespan_creates_and_closes_factory():
    app = create_app(Settings())
    with TestClient(app):
        factory = app.state.tms_factory
        assert not factory.http.is_closed
    assert factory.http.is_closed
