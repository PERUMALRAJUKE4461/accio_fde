"""execute_write: claim one outbox row → send it → (verify) → settle it.

Used two ways:
  - interactively by the M4B shell right after the customer's "yes" (budget ≈ 20 s, the eval
    hook is synchronous), and
  - by the retry job (retry_job.py) for anything left pending.

Rules that make this safe (each is explained where it is enforced):
  1. never hold a DB transaction or row lock across an HTTP call (claim, COMMIT, then call);
  2. every send uses the idempotency key stored in the row, never a new one;
  3. at most one write per AWB is in flight, and they go out oldest-first;
  4. a lost response is not a failure: look at the shipment before deciding anything.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clock import Clock
from app.config import get_settings
from app.crypto import decrypt_str
from app.models import Actor, Conversation, ConvState, ShipmentEvent, Tenant, TmsWrite
from app.tenants import tenant_api_key
from app.timeline.events import record_event
from app.tms.client import TMSClient
from app.tms.errors import TMSClientError, TMSConflict, TMSError, TMSIdempotencyConflict, TMSUnavailable
from app.tms.ratelimit import Priority
from app.tms.registry import TMSClientFactory
from app.writeback.outbox import redact
from app.writeback.types import TERMINAL, WriteAction, WriteOutcome, WriteStatus
from app.writeback.verify import verify_write

log = logging.getLogger("app.writeback")

SessionFactory = async_sessionmaker[AsyncSession]

# Retry spacing per attempt number (1st retry after 30 s, …), capped at the last value. Short at
# first (most TMS blips last seconds), then patient: the courier's next run is hours away anyway.
BACKOFF_S = (30, 60, 120, 300, 600, 1200, 1800)
VERIFY_BUDGET_S = 5.0  # one GET (+ the client's own retries); writes deserve most of the budget
MIN_VERIFY_S = 1.0  # less than this left → don't start a verify we can't finish
PREDECESSOR_POLL_S = 0.2  # how often an interactive caller re-checks a busy AWB


def backoff_s(attempts: int) -> int:
    return BACKOFF_S[min(max(attempts, 1), len(BACKOFF_S)) - 1]


# ---------------------------------------------------------------- settlement callback registry
# 4B registers one handler that turns a settled write into WriteSucceeded/WriteFailed for
# core.step() and sends the resulting reply. Kept as a plain list: no framework needed.

SettlementHandler = Callable[[TmsWrite, WriteOutcome], Awaitable[None]]
_handlers: list[SettlementHandler] = []


def register_settlement_handler(handler: SettlementHandler) -> None:
    _handlers.append(handler)


def unregister_settlement_handler(handler: SettlementHandler) -> None:
    if handler in _handlers:
        _handlers.remove(handler)


def clear_settlement_handlers() -> None:
    _handlers.clear()


async def notify_settled(write: TmsWrite, outcome: WriteOutcome) -> None:
    """Called AFTER the terminal status is committed, so a failing handler can't undo it."""
    for handler in list(_handlers):
        try:
            await handler(write, outcome)
        except Exception:  # noqa: BLE001 - a reply failing must never roll back a TMS fact
            log.exception("settlement_handler_failed", extra={"fields": {"write_id": str(write.id)}})


# ---------------------------------------------------------------- helpers


async def operator_of_write(s: AsyncSession, write_id: uuid.UUID) -> str | None:
    """The operator's name if this write was started from the console, else None (the agent).

    Read from the `operator_action` timeline event the console records in the same transaction as
    the outbox row: no extra column, and the timeline already is the audit trail of who did what."""
    found = await s.execute(
        select(ShipmentEvent.data["operator"].astext)
        .where(ShipmentEvent.type == "operator_action", ShipmentEvent.data["write_id"].astext == str(write_id))
        .limit(1)
    )
    row = found.first()
    return row[0] if row else None


def outcome_of(row: TmsWrite, *, budget_exhausted: bool = False) -> WriteOutcome:
    status = WriteStatus(row.status)
    settled = status in TERMINAL
    return WriteOutcome(
        write_id=row.id,
        status=status,
        settled=settled,
        ambiguous_unresolved=not settled and (row.ambiguous or budget_exhausted),
        error=None if status in (WriteStatus.SUCCEEDED, WriteStatus.VERIFIED) else row.last_error,
    )


@dataclass
class SendResult:
    raw: dict[str, Any] | None = None
    error: Exception | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def ambiguous(self) -> bool:
        """The request may have reached the TMS and we never learned the outcome."""
        return isinstance(self.error, TMSUnavailable) and self.error.ambiguous

    def describe(self) -> str:
        if self.error is None:
            return "ok"
        code = getattr(self.error, "code", None)
        return f"{type(self.error).__name__}{f':{code}' if code else ''}"


async def _client_for(sf: SessionFactory, factory: TMSClientFactory, tenant_id: uuid.UUID) -> TMSClient:
    async with sf() as s:
        tenant = await s.get(Tenant, tenant_id)
    return factory.get(tenant_api_key(tenant))


# ---------------------------------------------------------------- a. CLAIM


async def claim(sf: SessionFactory, write_id: uuid.UUID, now: datetime) -> tuple[TmsWrite | None, str]:
    """Move one due pending row to in_flight in a SHORT transaction. Returns (row, reason).

    WHY a separate, committed transaction: the HTTP call that follows can take 20 s. Holding a
    row lock (or any open transaction) that long blocks other workers and the ops console, and
    a crashed process would hold it until its connection times out. The in_flight status +
    claimed_at is the lock instead: it survives crashes and the retry job can see it.
    """
    async with sf() as s, s.begin():
        row = await s.get(TmsWrite, write_id)
        if row is None:
            return None, "missing"
        # Serialise claim DECISIONS per AWB (across processes): two different writes for the same
        # shipment must not both pass the "is anything older still open?" check at once.
        await s.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"{row.tenant_id}:{row.awb}"))))
        # SKIP LOCKED: if another worker is claiming THIS row right now, step aside, don't queue.
        row = (
            await s.execute(
                select(TmsWrite)
                .where(TmsWrite.id == write_id)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if row is None:
            return None, "locked"
        if row.status != WriteStatus.PENDING:
            return None, "not_pending"  # someone else has it, or it's already settled
        if row.next_attempt_at is not None and row.next_attempt_at > now:
            return None, "not_due"
        # One write per AWB at a time, oldest first: an address update must land before the
        # re-attempt that depends on it, and the courier's run must never see two edits racing.
        older_open = (
            select(TmsWrite.id)
            .where(
                TmsWrite.tenant_id == row.tenant_id,
                TmsWrite.awb == row.awb,
                TmsWrite.id != row.id,
                or_(
                    TmsWrite.status == WriteStatus.IN_FLIGHT,
                    and_(TmsWrite.status == WriteStatus.PENDING, TmsWrite.seq < row.seq),
                ),
            )
            .limit(1)
        )
        if (await s.execute(older_open)).first() is not None:
            return None, "blocked"
        row.status = WriteStatus.IN_FLIGHT
        row.attempts += 1
        row.claimed_at = now
    return row, "claimed"


# ---------------------------------------------------------------- b. SEND


async def _send(
    client: TMSClient, write: TmsWrite, payload: dict[str, Any], *, budget_s: float, priority: Priority
) -> SendResult:
    """One logical call (the client retries 5xx/network inside it). Never raises for TMS errors."""
    key = write.idempotency_key  # THE stored key: a fresh one here would turn a resend into a 2nd booking
    kw = {"idempotency_key": key, "budget_s": budget_s, "priority": priority}
    try:
        action = WriteAction(write.action)
        if action == WriteAction.REATTEMPT:
            result = await client.schedule_reattempt(
                write.awb, date=date.fromisoformat(payload["date"]), slot=payload["slot"], note=payload["note"], **kw
            )
        elif action == WriteAction.ADDRESS_UPDATE:
            result = await client.update_address(
                write.awb,
                line1=payload["line1"],
                landmark=payload.get("landmark"),
                city=payload["city"],
                pincode=payload["pincode"],
                **kw,
            )
        elif action == WriteAction.PREPAID:
            result = await client.switch_to_prepaid(write.awb, **kw)
        elif action == WriteAction.RTO:
            result = await client.mark_rto(write.awb, reason=payload["reason"], **kw)
        else:
            result = await client.opt_out(write.awb, **kw)
    except (TMSError, ValueError) as exc:
        # ValueError = the client's local validation, e.g. the date left the today..+3 window
        # while this write sat in backoff. Retrying can't fix that.
        return SendResult(error=exc)
    return SendResult(raw=result.raw)


# ---------------------------------------------------------------- c. CLASSIFY + d. settle


async def _settle(
    sf: SessionFactory,
    write: TmsWrite,
    sent: SendResult,
    verdict: bool | None,
    *,
    now: datetime,
    max_attempts: int,
) -> tuple[TmsWrite, bool]:
    """Record what happened, in one short transaction. Returns (row, settled_by_us)."""
    async with sf() as s, s.begin():
        row = await s.get(TmsWrite, write.id, with_for_update=True, populate_existing=True)
        if row.status != WriteStatus.IN_FLIGHT or row.claimed_at != write.claimed_at:
            # Our lease was taken away (the retry job decided we were dead). The new owner settles.
            log.warning("lease_lost", extra={"fields": {"write_id": str(row.id)}})
            return row, False

        base = {"tenant_id": row.tenant_id, "awb": row.awb, "conversation_id": row.conversation_id}
        ids = {"write_id": str(row.id)}
        # The outcome of an operator's write belongs to that operator on the timeline.
        actor = Actor.OPERATOR if await operator_of_write(s, row.id) is not None else Actor.SYSTEM
        record_event(
            s,
            **base,
            type="tms_write_attempt",
            actor=Actor.SYSTEM,
            data={"action": row.action, "attempt": row.attempts, "result": sent.describe()},
            ids=ids,
        )
        err = sent.error

        if sent.ok:
            _finish(s, row, WriteStatus.SUCCEEDED, now, base, ids, response=sent.raw, actor=actor)
        elif verdict is True:
            # The response was lost (or this attempt failed) but the shipment shows our change.
            how = "timeline" if row.action == WriteAction.REATTEMPT else "shipment_state"
            _finish(s, row, WriteStatus.VERIFIED, now, base, ids, how=how, actor=actor)
        elif isinstance(err, TMSUnavailable):
            # Not ambiguous: nothing reached the server (429 / connect errors), plain retry later.
            # Ambiguous: verify said "absent" or "can't tell" → resend later with the SAME key.
            row.ambiguous = row.ambiguous or err.ambiguous
            await _requeue_or_abandon(s, row, now, str(err), base, ids, max_attempts, actor)
        elif row.ambiguous and verdict is None:
            # A terminal-looking error now, but an EARLIER attempt may have committed and we
            # couldn't look. Don't declare failure on a maybe-booked courier: retry (→ ops).
            await _requeue_or_abandon(s, row, now, str(err), base, ids, max_attempts, actor)
        elif isinstance(err, TMSIdempotencyConflict):
            # Deterministic keys include the payload, so this cannot happen unless we have a bug.
            log.error(
                "idempotency key reused with different payload — this is a BUG",
                extra={"fields": {"write_id": str(row.id), "key_prefix": row.idempotency_key[:12]}},
            )
            _finish(s, row, WriteStatus.FAILED, now, base, ids, error=str(err), actor=actor)
        elif isinstance(err, TMSConflict) and row.action == WriteAction.OPT_OUT and err.code == "OPTED_OUT":
            # Business-idempotent: the customer is already opted out, which is what we wanted.
            # (probe step 15: a 2nd opt-out actually returns 200; this covers a TMS that 409s.)
            _finish(s, row, WriteStatus.SUCCEEDED, now, base, ids, note="already_opted_out", actor=actor)
        else:
            # TMSValidationError (422/400), TMSConflict (e.g. OPTED_OUT on a reattempt), 404,
            # auth errors, local ValueError: the same request can never succeed. Don't retry.
            # Known limitation: no 409 was observed for writes after RTO (step 14 returned 200), and
            # 401 mid-flight (revoked key) is unprobed; both default to failed.
            _finish(s, row, WriteStatus.FAILED, now, base, ids, error=str(err), actor=actor)
            if not isinstance(err, TMSClientError | ValueError):
                log.error("unexpected_write_error", extra={"fields": {"write_id": str(row.id)}})
    return row, WriteStatus(row.status) in TERMINAL


def _finish(
    s: AsyncSession,
    row: TmsWrite,
    status: WriteStatus,
    now: datetime,
    base: dict,
    ids: dict,
    *,
    response: dict | None = None,
    error: str | None = None,
    how: str | None = None,
    note: str | None = None,
    actor: Actor = Actor.SYSTEM,
) -> None:
    row.status = status
    row.done_at = now
    row.next_attempt_at = None
    row.last_error = error[:500] if error else None
    if response is not None:
        row.response_json = redact(response)  # the TMS echoes the address back: no plaintext line1
    if status in (WriteStatus.SUCCEEDED, WriteStatus.VERIFIED):
        row.ambiguous = False
    event = {
        WriteStatus.SUCCEEDED: "tms_write_succeeded",
        WriteStatus.VERIFIED: "tms_write_verified",
    }.get(status, "tms_write_failed")
    data: dict[str, Any] = {"action": row.action, "attempts": row.attempts}
    if how:
        data["how"] = how
    if note:
        data["note"] = note
    if status in (WriteStatus.FAILED, WriteStatus.ABANDONED):
        data["reason"] = status.value if status == WriteStatus.ABANDONED else (error or "")[:200]
    record_event(s, **base, type=event, actor=actor, data=data, ids=ids)


async def _requeue_or_abandon(
    s: AsyncSession,
    row: TmsWrite,
    now: datetime,
    error: str,
    base: dict,
    ids: dict,
    max_attempts: int,
    actor: Actor = Actor.SYSTEM,
) -> None:
    row.last_error = error[:500]
    if row.attempts < max_attempts:
        row.status = WriteStatus.PENDING
        row.next_attempt_at = now + timedelta(seconds=backoff_s(row.attempts))
        return
    # Out of attempts: a person must look at it. The customer was told something was booked.
    _finish(s, row, WriteStatus.ABANDONED, now, base, ids, error=error, actor=actor)
    if row.conversation_id is not None:
        conv = await s.get(Conversation, row.conversation_id, with_for_update=True)
        # An opted-out customer stays OPTED_OUT: ops still gets the event, but nothing may
        # move the conversation back into a state that could message them.
        if conv is not None and conv.state not in (ConvState.OPTED_OUT, ConvState.SUPPRESSED):
            conv.state = ConvState.HUMAN
        record_event(s, **base, type="handed_to_ops", actor=Actor.SYSTEM, data={"reason": "write_abandoned"}, ids=ids)


# ---------------------------------------------------------------- the run (b → d) + public entry


async def run_claimed(
    sf: SessionFactory,
    factory: TMSClientFactory,
    write: TmsWrite,
    *,
    deadline: float,
    clock: Clock,
    priority: Priority = "interactive",
    max_attempts: int | None = None,
) -> WriteOutcome:
    """Send a row WE claimed, verify if the outcome is unknown, settle, notify."""
    max_attempts = max_attempts or get_settings().write_max_attempts
    client = await _client_for(sf, factory, write.tenant_id)
    payload = json.loads(decrypt_str(write.payload_enc))
    sent = await _send(client, write, payload, budget_s=max(deadline - clock.monotonic(), 0.0), priority=priority)

    # d. VERIFY whenever we're about to NOT record success but some attempt (this one or an
    # earlier one, row.ambiguous) may have committed on the TMS.
    verdict: bool | None = None
    out_of_time = False
    if not sent.ok and (sent.ambiguous or write.ambiguous):
        remaining = deadline - clock.monotonic()
        if remaining >= MIN_VERIFY_S:
            verdict = await verify_write(client, write, payload, budget_s=min(remaining, VERIFY_BUDGET_S))
        else:
            out_of_time = True  # e. leave it pending; the retry job verifies later
    out_of_time |= isinstance(sent.error, TMSUnavailable) and sent.error.budget_exhausted

    row, settled_by_us = await _settle(sf, write, sent, verdict, now=clock.now_utc(), max_attempts=max_attempts)
    outcome = outcome_of(row, budget_exhausted=out_of_time)
    if settled_by_us:
        # f. Exactly one notification per terminal transition: only the lease holder gets here.
        await notify_settled(row, outcome)
    return outcome


async def execute_write(
    session_factory: SessionFactory,
    factory: TMSClientFactory,
    write_id: uuid.UUID,
    *,
    budget_s: float,
    priority: Priority = "interactive",
    clock: Clock | None = None,
    max_attempts: int | None = None,
) -> WriteOutcome:
    """Try to complete one write within budget_s. Never leaves the row in_flight on return
    (only a crash can), and never raises for TMS problems: the outcome says what happened."""
    clock = clock or factory.clock
    deadline = clock.monotonic() + budget_s
    while True:
        write, reason = await claim(session_factory, write_id, clock.now_utc())
        if write is not None:
            return await run_claimed(
                session_factory,
                factory,
                write,
                deadline=deadline,
                clock=clock,
                priority=priority,
                max_attempts=max_attempts,
            )
        # "blocked" = an older write for the same AWB is still open. It will finish soon (or
        # go to backoff), so an interactive caller waits a little rather than giving up at once.
        if reason == "blocked" and clock.monotonic() + PREDECESSOR_POLL_S < deadline:
            await clock.sleep(PREDECESSOR_POLL_S)
            continue
        async with session_factory() as s:
            row = await s.get(TmsWrite, write_id)
        if row is None:
            raise LookupError(f"tms_write {write_id} not found")
        return outcome_of(row, budget_exhausted=reason == "blocked")
