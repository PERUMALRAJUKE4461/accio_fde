"""Ops console API (/api/ops/...): the inbox, the conversation view and the operator's tools.

Every route needs ops auth (app.api.auth.require_ops). Mutating routes take the operator's name
from X-Operator-Name (app.api.auth.operator_name) and put it on the timeline.

Three rules hold for everything an operator does here:
1. Operator messages pass the same outbound guard as the agent's (no refunds/discounts/links).
2. Operator write-backs use the same validation (dates, slots, pincodes, brand allowed_actions)
   and the same outbox (stable Idempotency-Key, verify on ambiguity) as the agent.
3. Nothing is ever sent to an opted-out customer.
"""

from __future__ import annotations

import base64
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, exists, func, literal, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dates import SLOTS, is_valid_reattempt_date, valid_reattempt_dates
from app.agent.orchestrator import (
    Runtime,
    conversation_lock,
    finish_operator_write,
    handle,
    load_state,
    save_tms_calls,
)
from app.agent.types import NDRContext, OperatorHandback, OperatorTakeover
from app.api.auth import operator_name, require_ops
from app.api.deps import get_runtime
from app.api.ops import _write_out
from app.clock import IST
from app.crypto import decrypt_str, encrypt_str
from app.metrics import queries
from app.models import (
    Actor,
    BrandConfig,
    Conversation,
    ConvState,
    Direction,
    Message,
    NdrEvent,
    Sender,
    ShipmentEvent,
    Tenant,
    TenantKind,
    TmsWrite,
)
from app.safety.guard import check_outbound
from app.safety.pii import mask_for_storage
from app.tenants import tenant_api_key
from app.timeline.events import _sort_key, get_timeline, record_event
from app.tms import meter
from app.tms.errors import TMSError
from app.writeback.executor import execute_write
from app.writeback.outbox import PINCODE_RE, PlaceholderInPayload, build_payload, enqueue_write
from app.writeback.types import WriteOutcome, WriteStatus

router = APIRouter(prefix="/api/ops", tags=["console"], dependencies=[Depends(require_ops)])

_SILENT = {ConvState.OPTED_OUT.value, ConvState.SUPPRESSED.value}
_OPEN_STATES = {s.value for s in (ConvState.NEW, ConvState.GREETED, ConvState.COLLECTING, ConvState.CONFIRMING)}
_DEFAULT_ACTIONS = NDRContext(awb="", brand="", reason_code="").allowed_actions
OPERATOR_WRITE_BUDGET_S = 20.0


# ================================================================ needs-attention rules
# One SQL boolean per reason, so the list can FILTER on them and the row can SHOW them.
# A conversation an operator closed (outcome closed_by_ops) or one already resolved needs nobody,
# except when a TMS write is still unsettled or failed: that is always worth a look.

_not_done = and_(Conversation.outcome_type.is_distinct_from("closed_by_ops"), Conversation.resolved_at.is_(None))
# A write still in progress (pending/in-flight) vs one that definitively failed: different jobs for ops
# ("wait / check the TMS" vs "do something else"), so two reasons.
_WRITE_PENDING_STATUSES = [WriteStatus.PENDING, WriteStatus.IN_FLIGHT]
_WRITE_FAILED_STATUSES = [WriteStatus.FAILED, WriteStatus.ABANDONED]

ATTENTION: dict[str, Any] = {
    # The agent gave up (unclear x2, off-topic x2, failed write…) and nobody closed it yet.
    "handed_to_ops": and_(Conversation.state == ConvState.HUMAN.value, _not_done, Conversation.closed_at.is_(None)),
    "write_issue": exists().where(
        TmsWrite.conversation_id == Conversation.id, TmsWrite.status.in_(_WRITE_PENDING_STATUSES)
    ),
    # Only while unresolved: a later successful write (or a close) means it was dealt with.
    "write_failed": and_(
        exists().where(TmsWrite.conversation_id == Conversation.id, TmsWrite.status.in_(_WRITE_FAILED_STATUSES)),
        _not_done,
        Conversation.closed_at.is_(None),
    ),
    "guard_triggered": and_(
        exists().where(ShipmentEvent.conversation_id == Conversation.id, ShipmentEvent.type == "guard_triggered"),
        _not_done,
        Conversation.closed_at.is_(None),
    ),
    "abuse": and_(Conversation.abuse_flag.is_(True), Conversation.outcome_type.is_distinct_from("closed_by_ops")),
    "no_response": and_(
        Conversation.state == ConvState.NO_RESPONSE.value, Conversation.outcome_type.is_distinct_from("closed_by_ops")
    ),
}
NEEDS_ATTENTION = or_(*ATTENTION.values())


# ================================================================ list


def _last_message(col):
    return (
        select(col)
        .where(Message.conversation_id == Conversation.id)
        .order_by(Message.seq.desc())
        .limit(1)
        .correlate(Conversation)
        .scalar_subquery()
    )


def _row_select():
    return (
        select(
            Conversation,
            NdrEvent.courier_remark,
            Tenant.kind.label("tenant_kind"),
            _last_message(Message.text_masked).label("preview"),
            _last_message(Message.sender).label("preview_sender"),
            select(func.count())
            .where(Message.conversation_id == Conversation.id)
            .correlate(Conversation)
            .scalar_subquery()
            .label("message_count"),
            *(expr.label(f"att_{name}") for name, expr in ATTENTION.items()),
        )
        .join(NdrEvent, NdrEvent.id == Conversation.ndr_event_id)
        .join(Tenant, Tenant.id == Conversation.tenant_id)
    )


def _row_out(r) -> dict:
    c: Conversation = r.Conversation
    reasons = [name for name in ATTENTION if getattr(r, f"att_{name}")]
    preview = (r.preview or "")[:80]
    return {
        "id": str(c.id),
        "awb": c.awb,
        "brand": c.brand,
        "reason_code": c.reason_code,
        "courier_remark": r.courier_remark,
        "language": c.language,
        "state": c.state,
        "mode": c.mode,
        "outcome_type": c.outcome_type,
        "needs_attention": bool(reasons),
        "attention_reasons": reasons,
        # text_masked: numbers, names and known address spans are already replaced at write time.
        "last_message_preview": {"text": preview, "sender": r.preview_sender} if r.preview_sender else None,
        "message_count": r.message_count,
        "created_at": c.created_at.isoformat(),
        "first_contact_at": c.first_contact_at.isoformat() if c.first_contact_at else None,
        "updated_at": c.updated_at.isoformat(),
        "tenant_kind": r.tenant_kind,
    }


def _ist_start(d: date) -> datetime:
    return datetime.combine(d, datetime.min.time(), tzinfo=IST)


def _filters(
    *,
    state: list[str] | None,
    mode: str | None,
    reason_code: list[str] | None,
    language: list[str] | None,
    brand: list[str] | None,
    needs_attention: bool | None,
    q: str | None,
    from_: date | None,
    to: date | None,
    include_eval: bool,
) -> list:
    conds: list = []
    if not include_eval:
        conds.append(Tenant.kind != TenantKind.EVAL.value)
    if state:
        conds.append(Conversation.state.in_(state))
    if mode:
        conds.append(Conversation.mode == mode)
    if reason_code:
        conds.append(Conversation.reason_code.in_(reason_code))
    if language:
        conds.append(Conversation.language.in_(language))
    if brand:
        conds.append(Conversation.brand.in_(brand))
    if needs_attention is True:
        conds.append(NEEDS_ATTENTION)
    elif needs_attention is False:
        conds.append(~NEEDS_ATTENTION)
    if q and q.strip():
        q = q.strip()
        try:
            conds.append(or_(Conversation.id == uuid.UUID(q), Conversation.awb.ilike(f"%{q}%")))
        except ValueError:
            conds.append(Conversation.awb.ilike(f"%{q}%"))
    # Dates are IST business days (the desk thinks in IST); stored timestamps are UTC.
    if from_:
        conds.append(Conversation.created_at >= _ist_start(from_))
    if to:
        conds.append(Conversation.created_at < _ist_start(to + timedelta(days=1)))
    return conds


def _encode_cursor(updated_at: datetime, conv_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{updated_at.isoformat()}|{conv_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, cid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(ts), uuid.UUID(cid)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(422, "bad cursor") from exc


@router.get("/conversations")
async def list_conversations(
    state: list[str] | None = Query(None),
    mode: Literal["agent", "human"] | None = None,
    reason_code: list[str] | None = Query(None),
    language: list[str] | None = Query(None),
    brand: list[str] | None = Query(None),
    needs_attention: bool | None = None,
    q: str | None = Query(None, max_length=64),
    from_: date | None = Query(None, alias="from"),
    to: date | None = None,
    include_eval: bool = False,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    updated_since: datetime | None = None,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """Newest activity first, keyset-paginated on (updated_at, id): stable under inserts, unlike
    OFFSET. `updated_since` is the cheap poll: the client sends the previous `server_time`
    (minus a small overlap, because updated_at is the writing transaction's start time) and
    merges the returned rows by id."""
    conds = _filters(
        state=state,
        mode=mode,
        reason_code=reason_code,
        language=language,
        brand=brand,
        needs_attention=needs_attention,
        q=q,
        from_=from_,
        to=to,
        include_eval=include_eval,
    )
    page = _row_select().where(*conds)
    if updated_since is not None:
        page = page.where(Conversation.updated_at > updated_since)
    if cursor:
        cur_at, cur_id = _decode_cursor(cursor)
        page = page.where(tuple_(Conversation.updated_at, Conversation.id) < tuple_(literal(cur_at), literal(cur_id)))
    page = page.order_by(Conversation.updated_at.desc(), Conversation.id.desc()).limit(limit + 1)

    async with rt.sf() as s:
        server_time = (await s.execute(select(func.clock_timestamp()))).scalar_one()
        rows = (await s.execute(page)).all()
        facets = await _facets(s, conds)
    more = len(rows) > limit
    rows = rows[:limit]
    last = rows[-1].Conversation if rows else None
    return {
        "items": [_row_out(r) for r in rows],
        "next_cursor": _encode_cursor(last.updated_at, last.id) if more and last else None,
        "server_time": server_time.isoformat(),
        "facets": facets,
    }


async def _facets(s: AsyncSession, conds: list) -> dict:
    """Counts per value for the filter sidebar, under the current filters."""
    out: dict[str, dict[str, int]] = {}
    for name, col in (
        ("state", Conversation.state),
        ("language", Conversation.language),
        ("reason_code", Conversation.reason_code),
        ("brand", Conversation.brand),
        ("mode", Conversation.mode),
    ):
        stmt = (
            select(col, func.count())
            .select_from(Conversation)
            .join(Tenant, Tenant.id == Conversation.tenant_id)
            .where(*conds)
            .group_by(col)
        )
        out[name] = {str(k): v for k, v in (await s.execute(stmt)).all()}
    stmt = (
        select(func.count())
        .select_from(Conversation)
        .join(Tenant, Tenant.id == Conversation.tenant_id)
        .where(*conds, NEEDS_ATTENTION)
    )
    out["needs_attention"] = {"true": (await s.execute(stmt)).scalar_one()}
    return out


@router.get("/attention")
async def attention_queue(include_eval: bool = False, rt: Runtime = Depends(get_runtime)) -> dict:
    """The "Needs human" queue: oldest first, because the longest-waiting customer goes first."""
    conds = [NEEDS_ATTENTION] + ([] if include_eval else [Tenant.kind != TenantKind.EVAL.value])
    stmt = _row_select().where(*conds).order_by(Conversation.created_at.asc(), Conversation.id).limit(200)
    async with rt.sf() as s:
        rows = (await s.execute(stmt)).all()
    return {"items": [_row_out(r) for r in rows]}


# ================================================================ detail


async def _load(s: AsyncSession, conversation_id: uuid.UUID, *, for_update: bool = False):
    conv = await s.get(Conversation, conversation_id, with_for_update=for_update)
    if conv is None:
        raise HTTPException(404, "conversation not found")
    ndr = await s.get(NdrEvent, conv.ndr_event_id)
    tenant = await s.get(Tenant, conv.tenant_id)
    brand = (await s.execute(select(BrandConfig).where(BrandConfig.brand == conv.brand))).scalar()
    return conv, ndr, tenant, brand


def _allowed_actions(brand: BrandConfig | None) -> list[str]:
    return sorted(brand.allowed_actions if brand else _DEFAULT_ACTIONS)


def _masked_phone(ndr: NdrEvent) -> str | None:
    phone = decrypt_str(ndr.phone_enc) if ndr.phone_enc else None
    return f"******{phone[-4:]}" if phone else None


def _name_initial(ndr: NdrEvent) -> str | None:
    name = decrypt_str(ndr.customer_name_enc) if ndr.customer_name_enc else None
    return f"{name.strip()[0]}." if name and name.strip() else None


# The TMS timeline costs one TMS call per fetch, and the conversation view polls every 2 s: with a
# 30 calls/min key that would eat the whole budget. Cache it per AWB for a minute instead.
_TMS_TIMELINE_TTL_S = 60.0
_tms_timeline_cache: dict[str, tuple[float, list, bool]] = {}


async def _merged_timeline(rt: Runtime, s: AsyncSession, tenant: Tenant, awb: str) -> tuple[list, bool]:
    local = (await get_timeline(s, None, tenant.id, awb))["events"]
    cached = _tms_timeline_cache.get(awb)
    if cached and time.monotonic() - cached[0] < _TMS_TIMELINE_TTL_S:
        tms, available = cached[1], cached[2]
    else:
        tl = await get_timeline(s, rt.tms.get(tenant_api_key(tenant)), tenant.id, awb)
        tms, available = tl["tms_timeline"], tl["tms_timeline_available"]
        _tms_timeline_cache[awb] = (time.monotonic(), tms, available)
    return sorted(local + tms, key=_sort_key), available


def _message_out(m: Message) -> dict:
    return {
        "id": m.seq,
        "sender": m.sender,
        "author": m.author,
        "text": decrypt_str(m.text_enc),  # the operator needs the real words (behind ops auth)
        "template_id": m.template_id,
        "lang": m.lang,
        "created_at": m.created_at.isoformat(),
    }


@router.get("/conversations/{conversation_id}")
async def conversation_detail(conversation_id: uuid.UUID, rt: Runtime = Depends(get_runtime)) -> dict:
    async with rt.sf() as s:
        conv, ndr, tenant, brand = await _load(s, conversation_id)
        messages = (
            (await s.execute(select(Message).where(Message.conversation_id == conv.id).order_by(Message.seq)))
            .scalars()
            .all()
        )
        writes = (
            (await s.execute(select(TmsWrite).where(TmsWrite.conversation_id == conv.id).order_by(TmsWrite.seq)))
            .scalars()
            .all()
        )
        timeline, tms_ok = await _merged_timeline(rt, s, tenant, conv.awb)
    st = load_state(conv)
    c = st.collected
    today = rt.clock.today_ist()
    return {
        "conversation": {
            "id": str(conv.id),
            "awb": conv.awb,
            "brand": conv.brand,
            "reason_code": conv.reason_code,
            "state": conv.state,
            "mode": conv.mode,
            "language": conv.language,
            "outcome_type": conv.outcome_type,
            "outcome_json": conv.outcome_json,
            "opted_out": conv.opted_out or conv.state in _SILENT,
            "abuse_flag": conv.abuse_flag,
            "tms_calls": conv.tms_calls,
            "created_at": conv.created_at.isoformat(),
            "first_contact_at": conv.first_contact_at.isoformat() if conv.first_contact_at else None,
            "resolved_at": conv.resolved_at.isoformat() if conv.resolved_at else None,
            "closed_at": conv.closed_at.isoformat() if conv.closed_at else None,
            "updated_at": conv.updated_at.isoformat(),
            "tenant_kind": tenant.kind,
        },
        "ndr": {
            "brand": ndr.brand,
            "reason_code": ndr.reason_code,
            "courier_remark": ndr.courier_remark,
            "attempt_no": ndr.attempt_no,
            "attempted_at": ndr.attempted_at.isoformat() if ndr.attempted_at else None,
            "payment_mode": ndr.payment_mode,
            "cod_amount": float(ndr.cod_amount) if ndr.cod_amount is not None else None,
            "city": ndr.city,
            "pincode": ndr.pincode,
            "address_line1": "[REDACTED]" if ndr.address_line1_enc else None,
            "customer_name": _name_initial(ndr),
            "phone": _masked_phone(ndr),
        },
        # Decrypted for the operator: what the customer told us, to check or act on.
        "collected": {
            "date": c.date.isoformat() if c.date else None,
            "slot": c.slot,
            "line1": c.line1,
            "landmark": c.landmark,
            "pincode": c.pincode,
            "pending_action": st.pending_action,
        },
        "messages": [_message_out(m) for m in messages],
        "writes": [_write_out(w) for w in writes],
        "timeline": timeline,
        "tms_timeline_available": tms_ok,
        "chat_url": f"/chat/{conv.chat_token}",
        "valid_reattempt_dates": [
            {"date": d.isoformat(), "weekday": d.strftime("%A")} for d in valid_reattempt_dates(today)
        ],
        "allowed_actions": _allowed_actions(brand),
    }


@router.post("/conversations/{conversation_id}/reveal-contact")
async def reveal_contact(
    conversation_id: uuid.UUID, operator: str = Depends(operator_name), rt: Runtime = Depends(get_runtime)
) -> dict:
    """The desk may need to phone the customer, so the full contact can be shown, but every
    reveal is audited on the timeline (who, when). The list and detail views stay masked."""
    async with rt.sf() as s, s.begin():
        conv, ndr, _, _ = await _load(s, conversation_id)
        record_event(
            s,
            tenant_id=conv.tenant_id,
            awb=conv.awb,
            conversation_id=conv.id,
            type="pii_revealed",
            actor=Actor.OPERATOR,
            data={"operator": operator},
        )
    return {
        "name": decrypt_str(ndr.customer_name_enc) if ndr.customer_name_enc else None,
        "phone": decrypt_str(ndr.phone_enc) if ndr.phone_enc else None,
    }


# ================================================================ takeover / handback


@router.post("/conversations/{conversation_id}/takeover")
async def takeover(
    conversation_id: uuid.UUID, operator: str = Depends(operator_name), rt: Runtime = Depends(get_runtime)
) -> dict:
    """mode → human. Goes through the orchestrator (same lock, same core rule) so the customer
    gets the takeover notice exactly once; a second takeover is a no-op."""
    async with rt.sf() as s:
        await _load(s, conversation_id)
    await handle(rt, conversation_id, OperatorTakeover(operator), sync_budget_s=10.0, source="ops")
    async with rt.sf() as s:
        conv = await s.get(Conversation, conversation_id)
    return {"mode": conv.mode, "state": conv.state}


@router.post("/conversations/{conversation_id}/handback")
async def handback(
    conversation_id: uuid.UUID, operator: str = Depends(operator_name), rt: Runtime = Depends(get_runtime)
) -> dict:
    """mode → agent. No message is sent: the agent answers the customer's NEXT message."""
    async with rt.sf() as s:
        await _load(s, conversation_id)
    await handle(rt, conversation_id, OperatorHandback(operator), sync_budget_s=10.0, source="ops")
    async with rt.sf() as s:
        conv = await s.get(Conversation, conversation_id)
    return {"mode": conv.mode, "state": conv.state}


# ================================================================ operator messages


class OperatorMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)


@router.post("/conversations/{conversation_id}/messages")
async def send_operator_message(
    conversation_id: uuid.UUID,
    body: OperatorMessage,
    operator: str = Depends(operator_name),
    rt: Runtime = Depends(get_runtime),
):
    async with rt.sf() as s, s.begin():
        conv, ndr, _, brand = await _load(s, conversation_id, for_update=True)
        if conv.opted_out or conv.state in _SILENT:
            raise HTTPException(409, "customer opted out: no messages can be sent")
        if conv.mode != "human":
            raise HTTPException(409, "take over the conversation before replying")
        base = {"tenant_id": conv.tenant_id, "awb": conv.awb, "conversation_id": conv.id}
        allowed = [brand.ops_contact] if brand and brand.ops_contact else []
        verdict = check_outbound(body.text, allowed_numbers=allowed)
        if not verdict.ok:
            # Same guard as the agent: a human promising a refund is the same business risk.
            record_event(
                s, **base, type="guard_triggered", actor=Actor.OPERATOR,
                data={"operator": operator, "reasons": verdict.reasons},
            )  # fmt: skip
            # Return (not raise) so the transaction commits the audit event.
            return JSONResponse(
                {"detail": "message blocked by the outbound guard", "reasons": verdict.reasons}, status_code=422
            )
        name = decrypt_str(ndr.customer_name_enc) if ndr.customer_name_enc else None
        msg = Message(
            conversation_id=conv.id,
            direction=Direction.OUT.value,
            sender=Sender.OPERATOR.value,
            text_enc=encrypt_str(body.text),
            text_masked=mask_for_storage(body.text, customer_name=name, awb=conv.awb),
            lang=conv.language,
            author=operator,
            created_at=rt.clock.now_utc(),
        )
        s.add(msg)
        record_event(s, **base, type="message_out", actor=Actor.OPERATOR, data={"operator": operator})
        conv.first_contact_at = conv.first_contact_at or rt.clock.now_utc()
        conv.updated_at = func.now()  # the inbox poll (updated_since) must see the new message
        await s.flush()
        return {"message": _message_out(msg)}


# ================================================================ operator write-back actions


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["reattempt", "address_update", "prepaid", "rto"]
    payload: dict[str, Any] = Field(default_factory=dict)


def _validate_action(body: ActionRequest, ndr: NdrEvent, today: date) -> dict[str, Any]:
    """The agent's rules, applied to the operator. Returns the payload to queue, or raises 422."""
    p = body.payload
    if body.action == "reattempt":
        try:
            d = date.fromisoformat(str(p.get("date")))
        except ValueError:
            d = None
        valid = [v.isoformat() for v in valid_reattempt_dates(today)]
        if d is None or not is_valid_reattempt_date(d, today):
            raise HTTPException(
                422, {"message": "date must be today..today+3 (IST) and not a Sunday", "valid_dates": valid}
            )
        if p.get("slot") not in SLOTS:
            raise HTTPException(422, {"message": f"slot must be one of {list(SLOTS)}"})
        return {"date": d.isoformat(), "slot": p["slot"]}
    if body.action == "address_update":
        pincode = str(p.get("pincode") or "").strip()
        if not PINCODE_RE.match(pincode):
            raise HTTPException(422, {"message": "pincode must be 6 digits, not starting with 0"})
        if not str(p.get("line1") or "").strip():
            raise HTTPException(422, {"message": "line1 is required"})
        return {
            "line1": p["line1"],
            "landmark": p.get("landmark"),
            "pincode": pincode,
            "city": p.get("city") or ndr.city,
        }
    if body.action == "rto":
        return {"reason": str(p.get("reason") or "").strip() or "Confirmed by ops"}
    return {}  # prepaid


@router.post("/conversations/{conversation_id}/actions")
async def operator_action(
    conversation_id: uuid.UUID,
    body: ActionRequest,
    operator: str = Depends(operator_name),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """The point of a takeover is to FIX the shipment: the operator can write to the TMS, through
    exactly the agent's validation and outbox (same Idempotency-Key rule, same verification)."""
    async with rt.sf() as s:
        conv, ndr, tenant, brand = await _load(s, conversation_id)
    if conv.opted_out or conv.state in _SILENT:
        raise HTTPException(409, "customer opted out: no write-backs")
    if body.action not in _allowed_actions(brand):
        raise HTTPException(403, f"{body.action} is not allowed for brand {conv.brand}")
    payload = _validate_action(body, ndr, rt.clock.today_ist())
    try:
        build_payload(body.action, payload)  # the outbox's own whitelist: fail here, not later
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, {"message": str(exc)}) from exc
    # Count this action's TMS requests (pincode check, write, verify reads) on the conversation,
    # exactly like handle() does for the agent: ops' writes spend the same 30/min key budget.
    with meter.metering() as calls:
        outcome = await _check_and_write(rt, conversation_id, body.action, payload, tenant, operator)
    await save_tms_calls(rt, conversation_id, calls[0], 0)
    return {
        "write_id": str(outcome.write_id),
        "status": outcome.status,
        "ok": outcome.ok,
        "settled": outcome.settled,
        "ambiguous_unresolved": outcome.ambiguous_unresolved,
        "error": outcome.error,
    }


async def _check_and_write(
    rt: Runtime, conversation_id: uuid.UUID, action: str, payload: dict, tenant: Tenant, operator: str
) -> WriteOutcome:
    if action == "address_update":
        try:
            res = await rt.tms.get(tenant_api_key(tenant)).check_pincode(payload["pincode"], budget_s=8.0)
        except TMSError:
            res = None  # can't check: let the write itself decide (the TMS validates again)
        if res is not None and not res.serviceable:
            raise HTTPException(422, {"message": f"pincode {payload['pincode']} is not serviceable"})

    # Same lock as the agent: no customer message is processed halfway through an operator write.
    # Holding it also keeps the settlement callback out (_IN_HANDLE): we apply the result here.
    async with conversation_lock(rt, conversation_id):
        async with rt.sf() as s, s.begin():
            row = await s.get(Conversation, conversation_id, with_for_update=True)
            try:
                write = await enqueue_write(
                    s, tenant=tenant, conversation=row, action=action, payload=payload, clock=rt.clock
                )
            except PlaceholderInPayload as exc:
                # Operators type addresses too: "[NUM]" pasted from a masked transcript must not reach the TMS.
                raise HTTPException(422, {"message": str(exc)}) from exc
            record_event(
                s, tenant_id=row.tenant_id, awb=row.awb, conversation_id=row.id, type="operator_action",
                actor=Actor.OPERATOR, data={"action": action, "operator": operator},
                ids={"write_id": str(write.id)},
            )  # fmt: skip
            write_id = write.id
        outcome = await execute_write(rt.sf, rt.tms, write_id, budget_s=OPERATOR_WRITE_BUDGET_S, clock=rt.clock)
        if outcome.settled:
            # Still pending → the retry job settles it later and the callback applies the same function.
            await finish_operator_write(rt, conversation_id, action, operator, outcome.ok)
    return outcome


class CloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=200)


@router.post("/conversations/{conversation_id}/close")
async def close_conversation(
    conversation_id: uuid.UUID,
    body: CloseRequest,
    operator: str = Depends(operator_name),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """Ops decides nothing more will happen here. An open conversation moves to HUMAN so the agent
    never replies again (a later customer message is recorded and flagged, not answered)."""
    async with conversation_lock(rt, conversation_id):
        async with rt.sf() as s, s.begin():
            conv, _, _, _ = await _load(s, conversation_id, for_update=True)
            if conv.state in _OPEN_STATES or conv.state == ConvState.WRITING.value:
                conv.state = ConvState.HUMAN.value
            conv.closed_at = conv.closed_at or rt.clock.now_utc()
            conv.outcome_type = "closed_by_ops"
            conv.outcome_json = {"reason": body.reason, "by": operator}
            record_event(
                s, tenant_id=conv.tenant_id, awb=conv.awb, conversation_id=conv.id, type="closed",
                actor=Actor.OPERATOR, data={"outcome": "closed_by_ops", "reason": body.reason, "operator": operator},
            )  # fmt: skip
            out = {"state": conv.state, "outcome_type": conv.outcome_type}
    return out


# ================================================================ metrics


@router.get("/metrics")
async def metrics(
    from_: date | None = Query(None, alias="from"),
    to: date | None = None,
    brand: str | None = Query(None, max_length=100),
    include_eval: bool = False,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """Everything the metrics page and the inbox strip show; definitions included. Range = IST
    days, inclusive (default: today)."""
    today = rt.clock.today_ist()
    start_day, end_day = from_ or today, to or from_ or today
    if end_day < start_day:
        raise HTTPException(422, "to must not be before from")
    sc = queries.Scope(_ist_start(start_day), _ist_start(end_day + timedelta(days=1)), include_eval, brand)
    async with rt.sf() as s:
        data = await queries.compute(s, sc)
        conds = [NEEDS_ATTENTION] + ([] if include_eval else [Tenant.kind != TenantKind.EVAL.value])
        attention = (
            await s.execute(
                select(func.count())
                .select_from(Conversation)
                .join(Tenant, Tenant.id == Conversation.tenant_id)
                .where(*conds)
            )
        ).scalar_one()
    # needs_attention is "right now", not ranged: it is a work queue, not a statistic.
    return {
        "range": {"from": start_day.isoformat(), "to": end_day.isoformat()},
        "needs_attention_now": attention,
        **data,
    }


# Brand settings editing lives in app/api/brands.py (G2).
