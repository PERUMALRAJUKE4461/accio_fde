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
TABLES = (
    "tenants, ndr_events, conversations, messages, tms_writes, shipment_events, customer_optouts, brand_config_changes"
)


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


# ---------------------------------------------------------------- agent runtime (M4B)

from app.testing.fake_llm import FakeLLM  # noqa: E402


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def rt_settings() -> Settings:
    # High limits: tests drive hundreds of requests from one "IP"; the limiter has its own test.
    return Settings(
        enable_eval_hooks=True,
        ops_password="s3cret",
        app_secret_key="test-session-secret",
        eval_rate_limit_per_min=100_000,
        chat_rate_limit_per_min=10_000,
        tms_rate_limit_per_min=100_000,
    )


@pytest.fixture
async def runtime(engine, session_factory, tms_env, fake_llm, rt_settings):
    from app.agent.orchestrator import Runtime, make_settlement_handler
    from app.writeback.executor import register_settlement_handler, unregister_settlement_handler

    rt = Runtime(
        sf=session_factory, engine=engine, tms=tms_env.factory, llm=fake_llm, settings=rt_settings, clock=tms_env.clock
    )
    handler = make_settlement_handler(rt)
    register_settlement_handler(handler)
    yield rt
    unregister_settlement_handler(handler)


@pytest.fixture
async def app_client(runtime, session_factory, tms_env, rt_settings):
    """httpx client against an app with eval hooks ON, wired to the test runtime."""
    import httpx

    from app.api.deps import get_runtime
    from app.db import get_session_factory
    from app.tms.registry import get_tms_factory

    app = create_app(rt_settings)
    app.dependency_overrides[get_runtime] = lambda: runtime
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_tms_factory] = lambda: tms_env.factory
    from app.config import get_settings

    app.dependency_overrides[get_settings] = lambda: rt_settings
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as c:
        yield c


# ---------------------------------------------------------------- one pytest session per test DB
# Tests TRUNCATE shared tables, so two sessions on one database corrupt each other (deadlocks,
# "conversation not found"). A session-level advisory lock on a dedicated connection, held for the
# whole run, makes a second session fail fast instead of producing bogus failures.

import asyncio as _asyncio  # noqa: E402

import asyncpg as _asyncpg  # noqa: E402

_TEST_DB_LOCK_ID = 727_001  # arbitrary, fixed: only pytest sessions take it
_lock_state: dict = {}


def pytest_sessionstart(session):
    url = os.getenv("TEST_DATABASE_URL")
    if os.getenv("RUN_DB_TESTS") != "1" or not url:
        return
    loop = _asyncio.new_event_loop()  # its own loop: the lock connection must outlive every test's loop
    conn = loop.run_until_complete(_asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://", 1)))
    if not loop.run_until_complete(conn.fetchval("SELECT pg_try_advisory_lock($1)", _TEST_DB_LOCK_ID)):
        loop.run_until_complete(conn.close())
        loop.close()
        raise pytest.UsageError(
            "Another pytest session is using TEST_DATABASE_URL — run sequentially or use a different database."
        )
    _lock_state.update(loop=loop, conn=conn)


def pytest_sessionfinish(session, exitstatus):
    if conn := _lock_state.pop("conn", None):
        loop = _lock_state.pop("loop")
        loop.run_until_complete(conn.execute("SELECT pg_advisory_unlock($1)", _TEST_DB_LOCK_ID))
        loop.run_until_complete(conn.close())
        loop.close()
