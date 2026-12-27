"""The imperative shell around core.step(): lock → load → NLU → step → execute commands → persist.

core.py decides (pure, no I/O); this module does the I/O the decisions ask for:
  SendReply → render template → outbound guard → store message (encrypted) → reply text
  CheckPincode → TMS pincode API → PincodeChecked back into core
  QueueWrite → outbox row (same transaction as state WRITING) → execute_write → WriteSucceeded/Failed
  RecordOptOut → local suppression (writeback.optout)   RecordEvent → timeline

The LLM only interprets. It returns structured NLU on masked text. It never writes
customer-facing text and never triggers a TMS write without the confirm step.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent import templates as T
from app.agent.core import step
from app.agent.nlu import LLMUsage, interpret
from app.agent.nlu_rules import parse
from app.agent.types import (
    CheckPincode,
    Collected,
    ConversationState,
    ConvState,
    CustomerMessage,
    Event,
    HandOff,
    NDRContext,
    NLUResult,
    PincodeChecked,
    QueueWrite,
    RecordEvent,
    RecordOptOut,
    SendReply,
    StepResult,
    WriteFailed,
    WriteSucceeded,
)
from app.clock import Clock
from app.config import Settings
from app.crypto import decrypt_str, encrypt_str
from app.llm.cost import within_daily_budget
from app.llm.provider import LLMProvider, OpenAICompatibleProvider
from app.models import (
    Actor,
    BrandConfig,
    Conversation,
    ConvMode,
    Direction,
    Message,
    NdrEvent,
    Sender,
    ShipmentEvent,
    Tenant,
    TmsWrite,
)
from app.models import ConvState as DbState  # the stored states (the agent's ConvState is its own)
from app.safety.guard import check_outbound
from app.safety.pii import mask_for_storage, numbers_in
from app.tenants import tenant_api_key
from app.timeline.events import record_event
from app.tms import meter
from app.tms.errors import TMSError
from app.tms.registry import TMSClientFactory
from app.writeback.executor import execute_write, operator_of_write
from app.writeback.optout import is_opted_out, record_optout
from app.writeback.outbox import PlaceholderInPayload, enqueue_write
from app.writeback.types import WriteOutcome

log = logging.getLogger("app.agent")

S = ConversationState
MAX_STEPS = 10  # one message needs ≤ 4 steps (message, pincode, write result…); 10 = a loop bug
LLM_RESERVE_S = 10.0  # budget kept free for TMS work after an LLM call
_SILENT = {S.OPTED_OUT, S.SUPPRESSED}
_CLOSED_STATES = {S.CLOSED_REFUSED, S.CLOSED_ABUSE, S.OPTED_OUT, S.NO_RESPONSE, S.SUPPRESSED}
_PENDING = object()  # sentinel: the write's outcome isn't known within the budget

# Conversations this task is currently handling. The settlement callback (fired from inside
# execute_write) checks it: if WE are the caller, we feed the result into core ourselves.
# Without this the callback would re-enter handle() for the same conversation and wait forever
# on the advisory lock we hold.
_IN_HANDLE: ContextVar[frozenset[uuid.UUID]] = ContextVar("_in_handle", default=frozenset())


@dataclass
class Runtime:
    """Everything the shell needs, built once at startup (tests build one on fakes)."""

    sf: async_sessionmaker[AsyncSession]
    engine: AsyncEngine
    tms: TMSClientFactory
    llm: LLMProvider | None
    settings: Settings
    clock: Clock
    nlu_mode: str = "hybrid"  # production; the offline evaluation (Module 9) also runs rules/llm
    # Each handle() holds one DB connection for its advisory lock AND uses a second for its work,
    # for as long as TMS calls take (rate-limit waits included). Unbounded, N waiting customers
    # take N lock connections and starve the pool (found by test_eval_under_rate_limit).
    slots: asyncio.Semaphore = field(init=False)

    def __post_init__(self) -> None:
        self.slots = asyncio.Semaphore(self.settings.max_concurrent_conversations)


def build_llm(settings: Settings) -> LLMProvider | None:
    if not settings.llm_enabled or settings.llm_api_key is None or not settings.llm_model:
        return None  # rules-only mode: uncertain messages take the unclear/clarify path
    return OpenAICompatibleProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value(),
        model=settings.llm_model,
        timeout_s=settings.llm_timeout_s,
    )


# ---------------------------------------------------------------- state (de)serialisation


def state_to_json(st: ConvState) -> dict[str, Any]:
    d = asdict(st)
    d["state"] = st.state.value
    d["collected"]["date"] = st.collected.date.isoformat() if st.collected.date else None
    d["collected"]["rejected_pincodes"] = list(st.collected.rejected_pincodes)
    return d


def state_from_json(d: dict[str, Any]) -> ConvState:
    c = dict(d.get("collected") or {})
    c["date"] = date.fromisoformat(c["date"]) if c.get("date") else None
    c["rejected_pincodes"] = tuple(c.get("rejected_pincodes") or ())
    return ConvState(**{**d, "state": S(d["state"]), "collected": Collected(**c)})


def load_state(row: Conversation) -> ConvState:
    base = state_from_json(json.loads(decrypt_str(row.collected_enc))) if row.collected_enc else ConvState()
    # Columns win for what OTHER code may change: ops takeover (mode), write abandonment (state
    # HUMAN, Module 5), opt-out, supersede. The encrypted blob holds the agent's own memory.
    return replace(
        base, state=S(row.state), mode=row.mode, lang=row.language or base.lang, script=row.script or base.script
    )


def save_state(row: Conversation, st: ConvState, now: datetime) -> None:
    row.state = st.state.value
    row.language, row.script, row.mode = st.lang, st.script, st.mode
    row.collected_enc = encrypt_str(json.dumps(state_to_json(st), ensure_ascii=False))
    c = st.collected
    row.collected = {  # console view: no address text
        "date": c.date.isoformat() if c.date else None,
        "slot": c.slot,
        "line1": "[REDACTED]" if c.line1 else None,
        "landmark": "[REDACTED]" if c.landmark else None,
        "pincode": c.pincode,
        "rejected_pincodes": list(c.rejected_pincodes),
        "pending_action": st.pending_action,
    }
    row.off_topic_count = st.off_topic_count
    if st.reminder_sent and row.reminder_sent_at is None:
        row.reminder_sent_at = now
    if st.state == S.CLOSED_ABUSE:
        row.abuse_flag = True
    if st.state == S.RESOLVED and row.resolved_at is None:
        row.resolved_at = now
    if st.state in _CLOSED_STATES and row.closed_at is None:
        row.closed_at = now


# ---------------------------------------------------------------- loading


@dataclass
class Loaded:
    conv_id: uuid.UUID
    tenant: Tenant
    ndr: NdrEvent
    ctx: NDRContext
    state: ConvState
    customer_name: str | None
    api_key: str


async def _load(rt: Runtime, conversation_id: uuid.UUID) -> Loaded:
    async with rt.sf() as s:
        row = await s.get(Conversation, conversation_id)
        if row is None:
            raise LookupError(f"conversation {conversation_id} not found")
        ndr = await s.get(NdrEvent, row.ndr_event_id)
        tenant = await s.get(Tenant, row.tenant_id)
        brand = (await s.execute(select(BrandConfig).where(BrandConfig.brand == row.brand))).scalar()
    defaults = NDRContext(awb="", brand="", reason_code="")
    ctx = NDRContext(
        awb=row.awb,
        brand=row.brand,
        reason_code=row.reason_code,
        courier_remark=ndr.courier_remark,
        city=ndr.city,
        # A demo visitor picked the language on the landing page: open in it, not the NDR's.
        preferred_language=row.language if row.created_via == "demo" else ndr.preferred_language,
        current_pincode=ndr.pincode,
        allowed_actions=frozenset(brand.allowed_actions) if brand else defaults.allowed_actions,
        ops_contact=(brand.ops_contact if brand and brand.ops_contact else defaults.ops_contact),
        tone=brand.tone if brand else defaults.tone,
        languages=tuple(brand.languages) if brand and brand.languages else defaults.languages,
        now_hour_ist=rt.clock.now_ist().hour,
    )
    name = decrypt_str(ndr.customer_name_enc) if ndr.customer_name_enc else None
    return Loaded(row.id, tenant, ndr, ctx, load_state(row), name, tenant_api_key(tenant))


# ---------------------------------------------------------------- entry point


async def handle(
    rt: Runtime, conversation_id: uuid.UUID, event: Event, *, sync_budget_s: float, source: str
) -> list[str]:
    """Process one event for one conversation; return the texts of the replies it produced.

    source: 'eval' | 'chat' (customer is waiting: writes run now), 'job' (openings/reminders:
    writes are left to the outbox job), 'callback' (a write settled asynchronously).
    """
    # i. ONE deadline for the whole call; every TMS/LLM call gets what is left of it.
    deadline = rt.clock.monotonic() + sync_budget_s
    async with conversation_lock(rt, conversation_id):
        pending_outer = meter.outer_count()  # e.g. the retry job's write call that led here
        calls = [0]
        try:
            with meter.metering() as calls:
                return await _handle_locked(rt, conversation_id, event, deadline, source)
        finally:
            await asyncio.shield(save_tms_calls(rt, conversation_id, calls[0], pending_outer))


@asynccontextmanager
async def conversation_lock(rt: Runtime, conversation_id: uuid.UUID) -> AsyncIterator[None]:
    """a. Per-conversation serialisation, for handle() AND console operator actions.

    Two events for one conversation must not interleave (both would read the same state and one
    update would be lost). A session-level advisory lock on a dedicated connection, NOT a row
    lock: the row is only locked inside short transactions, never across LLM/TMS calls.
    Inside, a write that settles is NOT re-dispatched to handle() by the settlement callback
    (_IN_HANDLE): whoever holds the lock deals with the result itself.
    """
    key = f"conv:{conversation_id}"
    async with rt.slots, rt.engine.connect() as lock_conn:
        lock_conn = await lock_conn.execution_options(isolation_level="AUTOCOMMIT")
        await lock_conn.execute(text("SELECT pg_advisory_lock(hashtext(:k))"), {"k": key})
        token = _IN_HANDLE.set(_IN_HANDLE.get() | {conversation_id})
        try:
            yield
        finally:
            _IN_HANDLE.reset(token)
            await asyncio.shield(lock_conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": key}))


# Core emits these for operator events; the actor on the timeline is the human, not the agent.
_OPERATOR_EVENTS = {"human_takeover", "human_handback"}


async def save_tms_calls(rt: Runtime, conversation_id: uuid.UUID, n: int, pending_outer: int) -> None:
    """Add this call's TMS requests; on reaching a terminal state, record the total once."""
    await meter.add_calls(rt.sf, conversation_id, n)
    async with rt.sf() as s, s.begin():
        row = await s.get(Conversation, conversation_id)
        if row is None or (row.resolved_at is None and row.closed_at is None):
            return
        seen = await s.execute(
            select(ShipmentEvent.id).where(
                ShipmentEvent.conversation_id == conversation_id, ShipmentEvent.type == "tms_calls_total"
            )
        )
        if seen.first() is None:
            record_event(
                s,
                tenant_id=row.tenant_id,
                awb=row.awb,
                conversation_id=row.id,
                type="tms_calls_total",
                actor=Actor.SYSTEM,
                # pending_outer: the enclosing job saves its own count after we return.
                data={"calls": row.tms_calls + pending_outer},
            )


async def _handle_locked(
    rt: Runtime, conversation_id: uuid.UUID, event: Event, deadline: float, source: str
) -> list[str]:
    L = await _load(rt, conversation_id)  # b.
    now, today = rt.clock.now_utc(), rt.clock.today_ist()
    replies: list[str] = []

    # c. Global silence: this conversation or this PHONE opted out (STOP on another shipment).
    async with rt.sf() as s:
        phone_opted_out = await is_opted_out(s, L.tenant.id, L.ndr.phone_hash)
    silent = L.state.state in _SILENT or phone_opted_out

    nlu_meta: dict[str, Any] = {}
    if isinstance(event, CustomerMessage):
        # d. The customer's words are stored first, whatever happens next (audit; ops can read it).
        inbound_id = await _store_inbound(rt, L, event.text, now)
        if silent:
            await _suppress_if_needed(rt, L, now)
            return []
        if L.state.mode == "human":
            return []  # an operator is talking; the agent stays quiet
        # e. NLU: rules first, LLM only if the rules are unsure.
        nlu, usage = await _interpret(rt, L, event.text, today, deadline)
        await _record_llm_usage(rt, L, inbound_id, usage, event.text, nlu)
        if usage is not None and usage.calls:
            nlu_meta = {"prompt_version": usage.prompt_version, "model": usage.model}
        nlu_meta |= {"day_offset": nlu.day_offset, "slot": nlu.slot}
        event = CustomerMessage(event.text, nlu)
    elif silent:
        await _suppress_if_needed(rt, L, now)
        return []

    # f. Command loop: step → execute → feed results back, until nothing follows.
    state = L.state
    queue: deque[Event] = deque([event])
    steps = 0
    while queue:
        steps += 1
        if steps > MAX_STEPS:
            log.error("agent_step_limit", extra={"fields": {"conversation_id": str(L.conv_id)}})
            result = StepResult(replace(state, state=S.HUMAN, handed_off=True), [HandOff("step_limit")])
            await _apply(rt, L, result, replies, deadline, source, {})
            break
        result = step(L.ctx, state, queue.popleft(), today)
        state = result.conv
        follow = await _apply(rt, L, result, replies, deadline, source, nlu_meta)
        nlu_meta = {}  # only the first step carries the NLU details
        if follow is _PENDING:
            # The write is still being confirmed with the TMS: say so honestly and stop. The
            # settlement callback (or the retry job) sends the final message later.
            pending = StepResult(state, [SendReply("write_pending", {}, state.lang)])
            await _apply(rt, L, pending, replies, deadline, source, {})
            break
        queue.extend(follow)
    return replies


# ---------------------------------------------------------------- helpers: NLU


async def _interpret(
    rt: Runtime, L: Loaded, text_in: str, today: date, deadline: float
) -> tuple[NLUResult, LLMUsage | None]:
    async with rt.sf() as s:
        llm_allowed = await within_daily_budget(s, rt.settings, rt.clock)
    # Leave room for the TMS work this message may trigger; real-time timeout (the LLM is real I/O).
    timeout = max(1.0, deadline - rt.clock.monotonic() - LLM_RESERVE_S)
    try:
        return await asyncio.wait_for(
            interpret(
                text_in,
                L.state,
                L.ctx,
                today,
                llm=rt.llm,
                llm_allowed=llm_allowed,
                customer_name=L.customer_name,
                settings=rt.settings,
                nlu_mode=rt.nlu_mode,
            ),
            timeout=timeout,
        )
    except TimeoutError:
        return parse(text_in, L.state, L.ctx, today), LLMUsage(calls=1, error="timeout")


async def _record_llm_usage(
    rt: Runtime, L: Loaded, message_id: uuid.UUID, usage: LLMUsage | None, body: str, nlu: NLUResult
) -> None:
    async with rt.sf() as s, s.begin():
        if nlu.line1 or nlu.landmark:
            # Now that we know which words are the address, take them out of the masked copy too.
            masked = mask_for_storage(
                body, customer_name=L.customer_name, awb=L.ctx.awb, known_spans=(nlu.line1, nlu.landmark)
            )
            await s.execute(update(Message).where(Message.id == message_id).values(text_masked=masked))
        if usage is None:
            return
        if usage.calls:
            await s.execute(
                update(Message)
                .where(Message.id == message_id)
                .values(
                    llm_calls=usage.calls,
                    llm_tokens_in=usage.tokens_in,
                    llm_tokens_out=usage.tokens_out,
                    llm_cost_inr=usage.cost_inr,
                )
            )
        if usage.placeholder_leak:
            record_event(
                s,
                tenant_id=L.tenant.id,
                awb=L.ctx.awb,
                conversation_id=L.conv_id,
                type="llm_placeholder_leak",
                actor=Actor.SYSTEM,
                data={},
            )
        if usage.error:
            record_event(
                s,
                tenant_id=L.tenant.id,
                awb=L.ctx.awb,
                conversation_id=L.conv_id,
                type="llm_unavailable",
                actor=Actor.SYSTEM,
                data={"reason": usage.error},
            )


# ---------------------------------------------------------------- helpers: persistence


def _message(
    L: Loaded,
    *,
    direction: Direction,
    sender: Sender,
    body: str,
    lang: str | None,
    now: datetime,
    known_spans: tuple[str | None, ...] = (),
    template_id: str | None = None,
) -> Message:
    return Message(
        conversation_id=L.conv_id,
        direction=direction.value,
        sender=sender.value,
        text_enc=encrypt_str(body),
        text_masked=mask_for_storage(body, customer_name=L.customer_name, awb=L.ctx.awb, known_spans=known_spans),
        lang=lang,
        template_id=template_id,
        created_at=now,
    )


async def _store_inbound(rt: Runtime, L: Loaded, body: str, now: datetime) -> uuid.UUID:
    async with rt.sf() as s, s.begin():
        msg = _message(L, direction=Direction.IN, sender=Sender.CUSTOMER, body=body, lang=None, now=now)
        s.add(msg)
        await s.execute(update(Conversation).where(Conversation.id == L.conv_id).values(last_customer_msg_at=now))
        record_event(
            s,
            tenant_id=L.tenant.id,
            awb=L.ctx.awb,
            conversation_id=L.conv_id,
            type="message_in",
            actor=Actor.CUSTOMER,
            data={"chars": len(body)},
        )
        await s.flush()
        return msg.id


async def _suppress_if_needed(rt: Runtime, L: Loaded, now: datetime) -> None:
    """A conversation whose PHONE opted out elsewhere is closed, so jobs stop picking it up."""
    if L.state.state in _SILENT:
        return
    async with rt.sf() as s, s.begin():
        row = await s.get(Conversation, L.conv_id, with_for_update=True)
        row.state, row.opted_out, row.closed_at = S.SUPPRESSED.value, True, row.closed_at or now
        record_event(
            s,
            tenant_id=L.tenant.id,
            awb=L.ctx.awb,
            conversation_id=L.conv_id,
            type="conversation_suppressed",
            actor=Actor.SYSTEM,
            data={"reason": "customer_opted_out"},
        )


def _render_guarded(s: AsyncSession, L: Loaded, cmd: SendReply, state: ConvState) -> tuple[str, str]:
    """Render + guard. Returns (template_id actually sent, text)."""
    body = T.render(cmd.template_id, cmd.lang, cmd.params, tone=L.ctx.tone)
    c = state.collected
    verdict = check_outbound(body, allowed_numbers=numbers_in([L.ctx.ops_contact]), ignore=[c.line1, c.landmark])
    if verdict.ok:
        return cmd.template_id, body
    # Our own templates are written to pass: reaching here is a bug. Fail safe, loudly.
    log.error("guard_blocked_agent_reply", extra={"fields": {"template": cmd.template_id, "reasons": verdict.reasons}})
    record_event(
        s,
        tenant_id=L.tenant.id,
        awb=L.ctx.awb,
        conversation_id=L.conv_id,
        type="guard_triggered",
        actor=Actor.SYSTEM,
        data={"template": cmd.template_id, "reasons": verdict.reasons},
    )
    return "handoff_ops", T.render("handoff_ops", cmd.lang, {}, tone=L.ctx.tone)


# ---------------------------------------------------------------- executing commands


async def _apply(
    rt: Runtime,
    L: Loaded,
    result: StepResult,
    replies: list[str],
    deadline: float,
    source: str,
    nlu_meta: dict[str, Any],
) -> list[Event] | object:
    """Execute one step's commands. DB effects + the new state commit in ONE short transaction;
    network calls (pincode check, TMS write) happen after it. Returns follow-up events or _PENDING."""
    now = rt.clock.now_utc()
    checks: list[str] = []
    writes: list[tuple[str, uuid.UUID]] = []
    async with rt.sf() as s, s.begin():
        row = await s.get(Conversation, L.conv_id, with_for_update=True, populate_existing=True)
        base = {"tenant_id": L.tenant.id, "awb": L.ctx.awb, "conversation_id": L.conv_id}
        for cmd in result.commands:
            match cmd:
                case SendReply():
                    template_id, body = _render_guarded(s, L, cmd, result.conv)
                    c = result.conv.collected
                    s.add(
                        _message(
                            L,
                            direction=Direction.OUT,
                            sender=Sender.AGENT,
                            body=body,
                            lang=cmd.lang,
                            now=now,
                            known_spans=(c.line1, c.landmark),
                            template_id=template_id,
                        )
                    )
                    record_event(s, **base, type="message_out", actor=Actor.AGENT, data={"template": template_id})
                    row.last_agent_msg_at = now
                    row.first_contact_at = row.first_contact_at or now
                    replies.append(body)
                case RecordEvent():
                    data = {**cmd.data, **nlu_meta} if cmd.type == "outcome_extracted" else cmd.data
                    actor = Actor.OPERATOR if cmd.type in _OPERATOR_EVENTS else Actor.AGENT
                    record_event(s, **base, type=cmd.type, actor=actor, data=data)
                case RecordOptOut():
                    await record_optout(s, tenant=L.tenant, conversation=row, ndr_event=L.ndr, clock=rt.clock)
                case QueueWrite():
                    if cmd.action == "opt_out":
                        # Local suppression commits WITH the outbox row (Module 5: legal-first).
                        await record_optout(s, tenant=L.tenant, conversation=row, ndr_event=L.ndr, clock=rt.clock)
                    try:
                        w = await enqueue_write(
                            s, tenant=L.tenant, conversation=row, action=cmd.action, payload=cmd.payload, clock=rt.clock
                        )
                    except PlaceholderInPayload:
                        # Defence in depth: never send "[NUM]" to the TMS. A human takes it from here.
                        record_event(s, **base, type="write_refused_placeholder", actor=Actor.SYSTEM,
                                     data={"action": cmd.action})  # fmt: skip
                        record_event(s, **base, type="handed_to_ops", actor=Actor.AGENT,
                                     data={"reason": "write_refused_placeholder"})  # fmt: skip
                        result = replace(result, conv=replace(
                            result.conv, state=S.HUMAN, mode="human", handed_off=True, pending_action=None
                        ))  # fmt: skip
                        continue
                    writes.append((cmd.action, w.id))
                case CheckPincode():
                    checks.append(cmd.pincode)
                case HandOff():
                    # core already emitted the handed_to_ops event; the state says who owns it now.
                    log.info("handed_to_ops", extra={"fields": {"reason": cmd.reason}})
        save_state(row, result.conv, now)

    follow: list[Event] = []
    for pincode in checks:
        follow.append(await _check_pincode(rt, L, pincode, deadline))
    for action, write_id in writes:
        outcome = await _execute(rt, write_id, deadline, source)
        if outcome is None:
            continue  # job context: the outbox retry job sends it
        if outcome.ok:
            await _set_outcome(rt, L, action)
            follow.append(WriteSucceeded(action))
        elif outcome.settled:
            follow.append(WriteFailed(action, ambiguous=False, reason=outcome.error or ""))
        elif action != "opt_out":  # an opted-out customer gets nothing more, not even "confirming"
            return _PENDING
    return follow


async def _execute(rt: Runtime, write_id: uuid.UUID, deadline: float, source: str) -> WriteOutcome | None:
    if source == "job":
        return None
    remaining = deadline - rt.clock.monotonic()
    return await execute_write(rt.sf, rt.tms, write_id, budget_s=max(remaining, 0.0), clock=rt.clock)


async def _set_outcome(rt: Runtime, L: Loaded, action: str) -> None:
    async with rt.sf() as s, s.begin():
        await s.execute(update(Conversation).where(Conversation.id == L.conv_id).values(outcome_type=action))


async def _check_pincode(rt: Runtime, L: Loaded, pincode: str, deadline: float) -> PincodeChecked:
    remaining = deadline - rt.clock.monotonic()
    try:
        res = await rt.tms.get(L.api_key).check_pincode(pincode, budget_s=max(remaining, 0.5))
        return PincodeChecked(pincode, res.serviceable and res.valid is not False)
    except (TMSError, ValueError):
        # Trade-off: don't block the customer on a flaky lookup. The TMS validates again on the
        # address write; a 422 then hands the conversation to ops with the reason recorded.
        async with rt.sf() as s, s.begin():
            record_event(
                s,
                tenant_id=L.tenant.id,
                awb=L.ctx.awb,
                conversation_id=L.conv_id,
                type="validation_failed",
                actor=Actor.SYSTEM,
                data={"reason": "pincode_check_unavailable"},
            )
        return PincodeChecked(pincode, True)


# ---------------------------------------------------------------- h. settlement callback


async def finish_operator_write(rt: Runtime, conversation_id: uuid.UUID, action: str, operator: str, ok: bool) -> None:
    """Apply a settled OPERATOR write to the conversation. Caller holds conversation_lock.

    Used by the console (write settled within the request) and by the settlement callback (it
    settled later, via the retry job). Deliberately NOT routed through core.step():
      - mode stays human: the operator still owns the conversation;
      - no customer message: the operator decides what to tell the customer (a canned "Done!"
        from the agent in the middle of a human conversation would contradict or duplicate them).
    """
    now = rt.clock.now_utc()
    async with rt.sf() as s, s.begin():
        row = await s.get(Conversation, conversation_id, with_for_update=True)
        if row is None:
            return
        silent = row.state in (DbState.OPTED_OUT, DbState.SUPPRESSED)
        if not ok:
            # Stay with the human; the failed write shows as attention reason write_failed.
            if not silent:
                row.state, row.mode = DbState.HUMAN.value, ConvMode.HUMAN.value
            return
        row.outcome_type = action
        if action == "rto":
            row.state, row.closed_at = DbState.CLOSED_REFUSED.value, row.closed_at or now
        else:
            row.state, row.resolved_at = DbState.RESOLVED.value, row.resolved_at or now
        record_event(
            s, tenant_id=row.tenant_id, awb=row.awb, conversation_id=row.id, type="closed",
            actor=Actor.OPERATOR, data={"outcome": action, "operator": operator},
        )  # fmt: skip


def make_settlement_handler(rt: Runtime):
    """Registered at startup: a write that settles later (retry job) posts the final message."""

    async def on_write_settled(write: TmsWrite, outcome: WriteOutcome) -> None:
        if write.conversation_id is None or write.conversation_id in _IN_HANDLE.get():
            return  # the handle() that started this write feeds the result to core itself
        async with rt.sf() as s:
            operator = await operator_of_write(s, write.id)
        if operator is not None:
            async with conversation_lock(rt, write.conversation_id):
                await finish_operator_write(rt, write.conversation_id, write.action, operator, outcome.ok)
            # outer_count: the retry job's calls for this write are saved by the job after we return.
            await save_tms_calls(rt, write.conversation_id, 0, meter.outer_count())
            return
        event = WriteSucceeded(write.action) if outcome.ok else WriteFailed(write.action, False, outcome.error or "")
        if outcome.ok:
            async with rt.sf() as s, s.begin():
                await s.execute(
                    update(Conversation)
                    .where(Conversation.id == write.conversation_id)
                    .values(outcome_type=write.action)
                )
        await handle(rt, write.conversation_id, event, sync_budget_s=20.0, source="callback")

    return on_write_settled
