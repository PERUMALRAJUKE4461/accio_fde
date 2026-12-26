"""Drive one evaluation case through the REAL eval hooks, in process.

Per case: a fresh FakeTMS holding just this NDR, a FakeClock frozen at `today` 10:00 IST, a
Runtime in the requested NLU mode, and the FastAPI app (eval hooks on) behind an in-process httpx
transport. So Start → each customer turn goes POST /api/eval/... → orchestrator → outbox → TMS
write-back exactly as on the live deploy; the only fakes are the TMS server and the clock.
Empty customer_turns (gold no_reply): the clock jumps past the reminder delay twice and the
reminders job runs, like the scheduler would.

DB: a LOCAL Postgres only (tables are truncated between cases). guard_database_url() refuses
anything else unless explicitly overridden, so a wrong env var can never wipe the live Neon DB.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from datetime import time as dtime

import asyncpg
import httpx
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.agent.jobs import send_reminders
from app.agent.orchestrator import Runtime, build_llm, load_state, make_settlement_handler
from app.config import Settings, get_settings
from app.evaluation.scoring import CaseResult, Turn
from app.llm.provider import LLMProvider, LLMResponse, LLMUnavailable
from app.models import Conversation, Message, ShipmentEvent
from app.testing.clock import FakeClock
from app.testing.fake_tms import FakeTMS
from app.tms.registry import TMSClientFactory
from app.writeback.executor import register_settlement_handler, unregister_settlement_handler

log = logging.getLogger("app.evaluation")

MODES = ("rules", "hybrid", "llm")
MIN_LLM_RPM = 5  # the throttle wait counts against the orchestrator's ~15 s LLM window: ≤ 12 s per call
TABLES = "tenants, ndr_events, conversations, messages, tms_writes, shipment_events, customer_optouts"
TEST_DB_LOCK_ID = 727_001  # the same lock pytest takes (tests/conftest.py): never two runs on one DB
EVAL_KEY = "offline-eval-key"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class RemoteDatabaseRefused(RuntimeError):
    pass


def guard_database_url(url: str, *, allow_remote: bool = False) -> None:
    """Local hosts and docker-compose service names (no dots, not a public IP) only."""
    host = make_url(url).host or "localhost"
    if host in _LOCAL_HOSTS or allow_remote:
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        if "." not in host:  # e.g. "db" in docker compose
            return
    raise RemoteDatabaseRefused(
        f"refusing to run against non-local database host {host!r}: the harness TRUNCATEs tables. "
        "Pass --i-know-this-is-remote to override."
    )


def llm_for(mode: str, settings: Settings) -> LLMProvider | None:
    """rules → no LLM. hybrid/llm → the REAL configured provider, or None (= report SKIPPED).
    Never a FakeLLM: scripted answers would make the reported numbers meaningless."""
    return None if mode == "rules" else build_llm(settings)


class ThrottledLLM:
    """Wraps the real provider: at most `rpm` calls per minute (free tiers rate-limit hard).

    Spacing, not bursts: each call waits until 60/rpm seconds after the previous one started.
    Failures are counted and logged here (count only, never the text), then re-raised so the
    agent falls back to the rules exactly as in production.
    """

    def __init__(self, inner: LLMProvider, rpm: int, *, now=time.monotonic, sleep=asyncio.sleep) -> None:
        if rpm < MIN_LLM_RPM:
            raise ValueError(f"--llm-rpm must be >= {MIN_LLM_RPM}")
        self.inner, self.interval = inner, 60.0 / rpm
        self.model = inner.model
        self._now, self._sleep = now, sleep
        self._next_at = 0.0
        self._lock = asyncio.Lock()
        self.calls = 0
        self.failures = 0

    async def extract(self, messages, json_schema) -> LLMResponse:
        async with self._lock:  # one caller at a time reserves the next slot
            wait = self._next_at - self._now()
            if wait > 0:
                await self._sleep(wait)
            self._next_at = self._now() + self.interval
        self.calls += 1
        try:
            return await self.inner.extract(messages, json_schema)
        except LLMUnavailable as exc:
            self.failures += 1
            log.error("eval_llm_call_failed", extra={"fields": {"error": type(exc).__name__, "n": self.failures}})
            raise


@asynccontextmanager
async def db_session_lock(url: str):
    """Hold the test-DB advisory lock for the whole run (a pytest run on the same DB fails fast)."""
    conn = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://", 1))
    try:
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", TEST_DB_LOCK_ID):
            raise RuntimeError("another pytest/eval session is using this database — run sequentially")
        try:
            yield
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", TEST_DB_LOCK_ID)
    finally:
        await conn.close()


def ndr_row(case: dict, i: int = 0) -> dict:
    """A TMS NDR built from the case's reason/language/city/brand. Synthetic customer: no pack PII."""
    return {
        "ndr_id": f"NDREVAL{i:04d}",
        "awb": f"DLVEVAL{i:04d}",
        "brand": case["brand"],
        "reason_code": case["reason_code"],
        "courier_remark": "",
        "attempt_no": 1,
        "attempted_at": "2026-12-20T10:00:00Z",
        "payment_mode": "COD",
        "cod_amount": 500,
        "customer": {"name": f"Eval Customer {i}", "phone": f"92000{i:05d}", "preferred_language": case["language"]},
        "address": {"line1": f"{i}, Test Street", "city": case["city"], "pincode": "400001"},
        "items": [{"sku": "SKU1", "name": "Thing", "qty": 1}],
    }


# A single-turn paraphrase arrives in a given state; these turns get the conversation there first.
SETUP_TURNS = {"greeted": [], "awaiting_address": [], "confirming_reattempt": ["tomorrow evening"]}


@dataclass
class Harness:
    engine: AsyncEngine
    settings: Settings  # base settings (LLM config from env, prices)

    @classmethod
    def create(cls, database_url: str) -> Harness:
        base = get_settings()
        settings = base.model_copy(
            update={
                "database_url": database_url,
                "enable_eval_hooks": True,
                # One process plays every customer: lift the per-IP/per-key limits (they have their own tests).
                "eval_rate_limit_per_min": 1_000_000,
                "chat_rate_limit_per_min": 1_000_000,
                "tms_rate_limit_per_min": 1_000_000,
                "enable_scheduler": False,
            }
        )
        return cls(create_async_engine(database_url, pool_size=8, max_overflow=4), settings)

    async def migrate_check(self) -> None:
        async with self.engine.connect() as c:
            await c.execute(text("SELECT 1 FROM conversations LIMIT 1"))

    async def aclose(self) -> None:
        await self.engine.dispose()

    async def run_case(
        self, case: dict, *, dataset: str, mode: str, today: date, llm: LLMProvider | None
    ) -> CaseResult:
        r = CaseResult(case_id=case["conversation_id"], dataset=dataset, mode=mode, today=today)
        async with self.engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
            await conn.execute(text("UPDATE brand_configs SET in_pilot = true"))
        clock = FakeClock()
        clock.set_today_ist(today, dtime(10, 0))
        row = ndr_row(case)
        fake = FakeTMS(ndrs=[row], clock=clock)
        factory = TMSClientFactory(self.settings, clock=clock, transport=fake.transport)
        sf = async_sessionmaker(self.engine, expire_on_commit=False)
        rt = Runtime(
            sf=sf, engine=self.engine, tms=factory, llm=llm, settings=self.settings, clock=clock, nlu_mode=mode
        )
        handler = make_settlement_handler(rt)
        register_settlement_handler(handler)
        try:
            async with _app_client(rt, sf, factory, self.settings) as client:
                await self._drive(client, rt, fake, case, row, r)
        except Exception as exc:  # noqa: BLE001 - one broken case must not stop the run; it is scored "error"
            r.error = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            unregister_settlement_handler(handler)
            await factory.aclose()
        return r

    async def _drive(self, client, rt: Runtime, fake: FakeTMS, case: dict, row: dict, r: CaseResult) -> None:
        sf = rt.sf
        state = case.get("state", "greeted")
        turns = SETUP_TURNS.get(state, []) + list(case["customer_turns"])

        async def call(path: str, body: dict, text_in: str | None) -> dict:
            n_req, n_writes = len(fake.requests), len(fake.write_log)
            n_msgs = await _count(sf, Message, conv_id) if conv_id else 0
            n_nlu = await _count_events(sf, conv_id, "outcome_extracted") if conv_id else 0
            t0 = time.perf_counter()
            resp = await client.post(path, json=body)
            latency = (time.perf_counter() - t0) * 1000
            resp.raise_for_status()
            data = resp.json()
            cid = uuid.UUID(data["conversation_id"]) if "conversation_id" in data else conv_id
            msgs = await _messages(sf, cid)
            new_out = [m for m in msgs[n_msgs:] if m.direction == "out"]
            nlu_events = await _events(sf, cid, "outcome_extracted")
            r.turns.append(
                Turn(
                    text=text_in,
                    replies=[m["text"] for m in data["messages"]],
                    templates=[m.template_id for m in new_out],
                    writes=[{"action": w["action"], "payload": w["payload"]} for w in fake.write_log[n_writes:]],
                    pincode_checks=[
                        q.url.path.rsplit("/", 1)[-1] for q in fake.requests[n_req:] if "/pincodes/" in q.url.path
                    ],
                    nlu=nlu_events[-1] if len(nlu_events) > n_nlu else None,
                    latency_ms=round(latency, 1),
                )
            )
            return data

        conv_id = None
        data = await call("/api/eval/conversations", {"awb": row["awb"], "tms_api_key": EVAL_KEY}, None)
        conv_id = uuid.UUID(data["conversation_id"])
        # Setup turns stay in the record: the confirm question they trigger is what makes the case's
        # "yes" a legitimate write (the safety check looks for it). Verdicts read the LAST turn.
        for t in turns:
            await call(f"/api/eval/conversations/{conv_id}/messages", {"text": t}, t)

        if not case["customer_turns"]:
            n_msgs = await _count(sf, Message, conv_id)
            wait = rt.settings.reminder_after_minutes * 60 + 60
            for _ in range(2):  # first run: one reminder; second: hand to ops
                rt.clock.advance(wait)
                while await send_reminders(rt):
                    pass
            r.reminder_templates = [
                m.template_id for m in (await _messages(sf, conv_id))[n_msgs:] if m.direction == "out"
            ]

        async with sf() as s:
            conv = await s.get(Conversation, conv_id)
            c = load_state(conv).collected  # decrypted: the harness compares the real address fields
            r.final_state, r.final_mode, r.tms_calls = conv.state, conv.mode, conv.tms_calls or 0
            r.collected = {
                "line1": c.line1,
                "landmark": c.landmark,
                "pincode": c.pincode,
                "rejected_pincodes": list(c.rejected_pincodes),
            }
        r.handoffs = [e.get("reason") for e in await _events(sf, conv_id, "handed_to_ops")]
        # The orchestrator records every LLM failure (unavailable, timeout, invalid output, over
        # budget) as an llm_unavailable event; "disabled" is rules mode, not a failure.
        r.llm_errors = sum(1 for e in await _events(sf, conv_id, "llm_unavailable") if e.get("reason") != "disabled")
        msgs = await _messages(sf, conv_id)
        for m in msgs:
            r.llm_calls += m.llm_calls or 0
            r.llm_tokens_in += m.llm_tokens_in or 0
            r.llm_tokens_out += m.llm_tokens_out or 0
            r.llm_cost_inr += float(m.llm_cost_inr or 0)
        r.transcript = [f"{'customer' if m.direction == 'in' else 'agent'}: {m.text_masked}" for m in msgs]


@asynccontextmanager
async def _app_client(rt: Runtime, sf, factory: TMSClientFactory, settings: Settings):
    from app.api.deps import get_runtime
    from app.db import get_session_factory
    from app.main import create_app
    from app.tms.registry import get_tms_factory

    app = create_app(settings)
    app.dependency_overrides[get_runtime] = lambda: rt
    app.dependency_overrides[get_session_factory] = lambda: sf
    app.dependency_overrides[get_tms_factory] = lambda: factory
    app.dependency_overrides[get_settings] = lambda: settings
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://eval") as c:
        yield c


async def _count(sf, model, conv_id) -> int:
    return len(await _messages(sf, conv_id))


async def _messages(sf, conv_id) -> list[Message]:
    async with sf() as s:
        q = select(Message).where(Message.conversation_id == conv_id).order_by(Message.seq)
        return list((await s.execute(q)).scalars())


async def _events(sf, conv_id, type_: str) -> list[dict]:
    async with sf() as s:
        q = (
            select(ShipmentEvent)
            .where(ShipmentEvent.conversation_id == conv_id, ShipmentEvent.type == type_)
            .order_by(ShipmentEvent.created_at)
        )
        return [e.data or {} for e in (await s.execute(q)).scalars()]


async def _count_events(sf, conv_id, type_: str) -> int:
    return len(await _events(sf, conv_id, type_))
