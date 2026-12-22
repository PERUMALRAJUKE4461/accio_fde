"""Shared test fixtures.

Env is set BEFORE any app import (settings are cached on first read):
  - ENABLE_SCHEDULER=false so app lifespans in tests don't start background jobs
  - throwaway encryption key + pepper
  - DATABASE_URL=TEST_DATABASE_URL when given (DB tests skip without it)
"""

import os

from cryptography.fernet import Fernet

os.environ.setdefault("ENABLE_SCHEDULER", "false")
os.environ.setdefault("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ.setdefault("PHONE_HASH_PEPPER", "test-pepper")
if os.getenv("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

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


# ---------------------------------------------------------------- Postgres fixtures (M3+)

from pathlib import Path  # noqa: E402

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
TABLES = "tenants, ndr_events, conversations, messages, tms_writes, shipment_events, customer_optouts"


def alembic_config():
    from alembic.config import Config

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    return cfg


@pytest.fixture(scope="session")
def migrated_db() -> str:
    """Run `alembic upgrade head` once per test session against TEST_DATABASE_URL."""
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set (Postgres-specific tests)")
    from alembic import command

    command.upgrade(alembic_config(), "head")
    return Settings(database_url=url).database_url


@pytest.fixture
async def engine(migrated_db):
    """A fresh pooled engine per test (per-test, so no connection crosses event loops; pooled,
    because opening a Postgres connection per ingested NDR made the poller tests ~10x slower).

    Isolation by TRUNCATE, not nested transactions: the race/advisory-lock tests need several
    real connections that see each other's commits (pool_size 12 ≥ the 10-way race).
    """
    eng = create_async_engine(migrated_db, pool_size=12, max_overflow=4)
    async with eng.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
        await conn.execute(text("UPDATE brand_configs SET in_pilot = true"))
    yield eng
    await eng.dispose()


@pytest.fixture
def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


# ---------------------------------------------------------------- FakeTMS-backed factory + tenant

from dataclasses import dataclass  # noqa: E402

from app.testing.clock import FakeClock  # noqa: E402
from app.testing.fake_tms import FakeTMS, synthetic_ndrs  # noqa: E402
from app.tms.registry import TMSClientFactory  # noqa: E402

PRIMARY_KEY = "fake-primary-key-0001"


@dataclass
class TmsEnv:
    fake: FakeTMS
    factory: TMSClientFactory
    clock: FakeClock


@pytest.fixture
async def tms_env():
    clock = FakeClock()
    fake = FakeTMS(ndrs=synthetic_ndrs(120), clock=clock)
    factory = TMSClientFactory(Settings(tms_base_url="https://tms.test"), clock=clock, transport=fake.transport)
    yield TmsEnv(fake, factory, clock)
    await factory.aclose()


@pytest.fixture
async def tenant(session_factory):
    from app.models import TenantKind
    from app.tenants import get_or_create_tenant

    async with session_factory() as s:
        t, _ = await get_or_create_tenant(s, name="primary", api_key=PRIMARY_KEY, kind=TenantKind.PRIMARY)
    return t


def ndr_from(row: dict):
    from app.tms.models import NDREvent

    return NDREvent.model_validate(row)
