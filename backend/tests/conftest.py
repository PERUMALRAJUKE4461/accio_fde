"""Shared test fixtures. Tests never need a real TMS or LLM; most don't need a real DB."""

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import check_db
from app.main import create_app


@pytest.fixture
def make_client() -> Callable[..., TestClient]:
    """Build a TestClient for an app with given settings overrides and a stubbed DB check."""

    def _make(db_ok: bool = True, **overrides) -> TestClient:
        app: FastAPI = create_app(Settings(**overrides))

        async def fake_check_db() -> bool:
            return db_ok

        app.dependency_overrides[check_db] = fake_check_db
        return TestClient(app)

    return _make
