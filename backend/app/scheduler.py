"""In-process asyncio scheduler for background jobs (poller now; openings/reminders/outbox later).

Each tick takes a Postgres session-level advisory lock named after the job
(pg_try_advisory_lock(hashtext(name))). If another process holds it, this tick is skipped.
That keeps jobs single-run even if Railway runs 2 replicas or uvicorn runs 2 workers, with no
extra infrastructure (no Redis, no Celery).
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.clock import now_utc
from app.tms import meter

log = logging.getLogger("app.scheduler")
TMS_WINDOW_S = 600.0  # tms_calls_per_min is averaged over the last 10 minutes of runs

JobFn = Callable[[], Awaitable[object]]


@dataclass
class JobState:
    name: str
    interval_s: float
    fn: JobFn = field(repr=False)
    jitter_s: float = 0.0
    runs: int = 0
    skipped_locked: int = 0
    last_run_at: datetime | None = None
    last_ok_at: datetime | None = None
    last_error: str | None = None
    last_duration_s: float | None = None
    last_tms_calls: int = 0
    tms_calls_total: int = 0
    # (monotonic time, TMS calls) per run, for a rolling quota view in /api/ops/scheduler.
    _tms_window: deque = field(default_factory=deque, repr=False)

    def tms_calls_per_min(self, now: float) -> float:
        while self._tms_window and now - self._tms_window[0][0] > TMS_WINDOW_S:
            self._tms_window.popleft()
        return round(sum(n for _, n in self._tms_window) / (TMS_WINDOW_S / 60), 2)

    def status(self) -> dict:
        return {
            "name": self.name,
            "interval_s": self.interval_s,
            "runs": self.runs,
            "skipped_locked": self.skipped_locked,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "last_ok_at": self.last_ok_at.isoformat() if self.last_ok_at else None,
            "last_error": self.last_error,
            "last_duration_s": self.last_duration_s,
            "last_tms_calls": self.last_tms_calls,
            "tms_calls_total": self.tms_calls_total,
            # Average over the last 10 minutes; compare with the key's 30 calls/min.
            "tms_calls_per_min": self.tms_calls_per_min(time.monotonic()),
        }


class Scheduler:
    def __init__(self, engine: AsyncEngine, rng: random.Random | None = None) -> None:
        self._engine = engine
        self._rng = rng or random.Random()
        self.jobs: dict[str, JobState] = {}
        self._tasks: list[asyncio.Task] = []

    def register(self, name: str, interval_s: float, fn: JobFn, jitter_s: float = 0.0) -> None:
        if name in self.jobs:
            raise ValueError(f"job {name!r} already registered")
        self.jobs[name] = JobState(name, interval_s, fn, jitter_s)

    def status(self) -> list[dict]:
        return [j.status() for j in self.jobs.values()]

    async def start(self) -> None:
        for job in self.jobs.values():
            self._tasks.append(asyncio.create_task(self._loop(job), name=f"job:{job.name}"))

    async def stop(self) -> None:
        """Cancel every loop and WAIT for it, so no "Task was destroyed but it is pending" warnings."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _loop(self, job: JobState) -> None:
        while True:
            await self.run_once(job.name)
            # Jitter spreads instances' ticks so they don't all contend for the lock at once.
            await asyncio.sleep(job.interval_s + self._rng.uniform(0, job.jitter_s))

    async def run_once(self, name: str) -> bool:
        """Run one tick of a job if we can take its lock. Returns True if the job ran.

        Exceptions are logged and recorded, never raised: a failing job must not kill its loop.
        """
        job = self.jobs[name]
        # AUTOCOMMIT: the lock is session-level, so we don't want an idle open transaction held
        # for the whole job duration.
        async with self._engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            got = (await conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:n))"), {"n": name})).scalar()
            if not got:
                job.skipped_locked += 1
                return False
            started = time.perf_counter()
            job.last_run_at = now_utc()
            job.runs += 1
            try:
                with meter.job_metering() as tms_calls:
                    await job.fn()
                job.last_ok_at = now_utc()
                job.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - see docstring
                job.last_error = f"{type(exc).__name__}: {exc}"[:500]
                log.exception("job_failed", extra={"fields": {"job": name}})
            finally:
                job.last_duration_s = round(time.perf_counter() - started, 3)
                job.last_tms_calls = tms_calls[0]
                job.tms_calls_total += tms_calls[0]
                job._tms_window.append((time.monotonic(), tms_calls[0]))
                # shield: even if we're being cancelled, release the lock before the connection goes.
                await asyncio.shield(conn.execute(text("SELECT pg_advisory_unlock(hashtext(:n))"), {"n": name}))
            return True
