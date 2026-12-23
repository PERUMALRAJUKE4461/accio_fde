"""outbox_retry: the scheduler job (every 30 s) that finishes whatever the interactive path didn't.

Each tick:
  1. crash recovery: in_flight rows whose claim is stale go back to pending;
  2. claim up to `batch` due pending rows (each claim is the same atomic claim() the interactive
     path uses: FOR UPDATE SKIP LOCKED + per-AWB ordering) and run them one by one.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import or_, select, update

from app.clock import Clock
from app.models import Actor, TmsWrite
from app.timeline.events import record_event
from app.tms.meter import add_calls, metering
from app.tms.registry import TMSClientFactory
from app.writeback.executor import SessionFactory, claim, run_claimed
from app.writeback.types import WriteStatus

log = logging.getLogger("app.writeback")

# A claimed row's whole run is bounded by its 20 s budget, so 2 minutes in_flight can only mean
# the process died between claim and settle (deploy, OOM, crash).
STALE_AFTER = timedelta(minutes=2)
JOB_BUDGET_S = 20.0


async def sweep_stale(sf: SessionFactory, now: datetime) -> int:
    """in_flight + stale claim → pending, ambiguous (we can't know whether the send happened).

    This is the crash-recovery path. Resending is safe BECAUSE the key is stored in the row: the
    TMS dedupes the resend. A key generated at send time would book the courier twice here.
    """
    async with sf() as s, s.begin():
        rows = (
            await s.execute(
                update(TmsWrite)
                .where(TmsWrite.status == WriteStatus.IN_FLIGHT, TmsWrite.claimed_at < now - STALE_AFTER)
                .values(
                    status=WriteStatus.PENDING,
                    ambiguous=True,
                    next_attempt_at=now,
                    last_error="recovered: worker died between send and settle",
                )
                .returning(TmsWrite.id, TmsWrite.tenant_id, TmsWrite.awb, TmsWrite.conversation_id)
                .execution_options(synchronize_session=False)
            )
        ).all()
        for r in rows:
            record_event(
                s,
                tenant_id=r.tenant_id,
                awb=r.awb,
                conversation_id=r.conversation_id,
                type="tms_write_requeued",
                actor=Actor.SYSTEM,
                data={"reason": "stale_in_flight"},
                ids={"write_id": str(r.id)},
            )
    if rows:
        log.warning("outbox_stale_recovered", extra={"fields": {"count": len(rows)}})
    return len(rows)


async def run_outbox_retry(
    sf: SessionFactory,
    factory: TMSClientFactory,
    *,
    clock: Clock | None = None,
    batch: int = 10,
    budget_s: float = JOB_BUDGET_S,
    max_attempts: int | None = None,
) -> dict[str, int]:
    clock = clock or factory.clock
    swept = await sweep_stale(sf, clock.now_utc())

    now = clock.now_utc()
    async with sf() as s:
        # Candidates only; the real decision is claim() per row. Fetch extra because some will be
        # taken by a parallel worker or blocked behind an older write for the same AWB.
        candidates = (
            (
                await s.execute(
                    select(TmsWrite.id)
                    .where(
                        TmsWrite.status == WriteStatus.PENDING,
                        or_(TmsWrite.next_attempt_at.is_(None), TmsWrite.next_attempt_at <= now),
                    )
                    .order_by(TmsWrite.next_attempt_at.asc().nulls_first(), TmsWrite.seq)
                    .limit(batch * 5)
                )
            )
            .scalars()
            .all()
        )

    ran = settled = 0
    for write_id in candidates:
        if ran >= batch:
            break
        write, _ = await claim(sf, write_id, clock.now_utc())
        if write is None:
            continue
        ran += 1
        try:
            # priority interactive: writes are rare and ARE the business outcome; they deserve
            # the limiter's reserved quota over background polling.
            with metering() as calls:
                outcome = await run_claimed(
                    sf,
                    factory,
                    write,
                    deadline=clock.monotonic() + budget_s,
                    clock=clock,
                    priority="interactive",
                    max_attempts=max_attempts,
                )
            await add_calls(sf, write.conversation_id, calls[0])
            settled += outcome.settled
        except Exception:  # noqa: BLE001 - one poisoned row must not stop the batch
            # The row stays in_flight; the stale sweep returns it to pending in 2 minutes.
            log.exception("outbox_row_crashed", extra={"fields": {"write_id": str(write_id)}})
    return {"swept": swept, "ran": ran, "settled": settled}
