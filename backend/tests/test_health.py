import os

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def test_healthz_ok(make_client):
    r = make_client(db_ok=True).get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok", "version": "0.1.0", "eval_hooks_enabled": False}
    assert r.headers["x-request-id"]


def test_healthz_db_down_returns_503(make_client):
    r = make_client(db_ok=False).get("/healthz")
    assert r.status_code == 503
    assert r.json()["db"] == "down"


def test_request_id_is_echoed(make_client):
    r = make_client().get("/healthz", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"


def test_unknown_api_path_is_json_404(make_client):
    r = make_client().get("/api/does-not-exist")
    assert r.status_code == 404
    assert r.json() == {"detail": "Not Found"}


def test_spa_fallback_serves_index(make_client, tmp_path):
    (tmp_path / "index.html").write_text("<html>spa</html>")
    client = make_client(frontend_dist_dir=tmp_path)
    for path in ("/", "/console", "/console/42", "/chat/tok"):
        r = client.get(path)
        assert r.status_code == 200 and "spa" in r.text, path


def test_spa_blocks_path_traversal(make_client, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("spa")
    (tmp_path / "secret.txt").write_text("nope")
    r = make_client(frontend_dist_dir=dist).get("/..%2Fsecret.txt")
    assert "nope" not in r.text


# Real-database check: runs in CI (postgres service) or locally with RUN_DB_TESTS=1.
@pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="needs a running Postgres")
def test_healthz_against_real_db():
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 200 and r.json()["db"] == "ok"
