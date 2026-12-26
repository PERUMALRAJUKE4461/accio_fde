"""Grader eval hooks (/api/eval). Mounted ONLY when ENABLE_EVAL_HOOKS=true.

Contract (exact; do not rename fields):
  POST /api/eval/conversations                      {"awb", "tms_api_key"} → {"conversation_id", "messages": [{"text"}]}
  POST /api/eval/conversations/{id}/messages        {"text"}               → {"messages": [{"text"}]}

The grader brings ITS OWN TMS key: everything for that conversation (NDR lookup, pincode check,
writes) goes through factory.get(their_key) under an EVAL tenant that is never polled. Our own
TMS_API_KEY is never used here. The message endpoint is synchronous through write-back.
Nothing here logs the key or the message text.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.agent.orchestrator import Runtime, handle
from app.agent.types import CustomerMessage, Start
from app.api.deps import get_runtime
from app.api.ratelimit import KeyedRateLimiter
from app.ingestion.service import IngestResult, ingest_ndr
from app.models import Actor, Conversation, ConvState, NdrEvent, ReceivedVia, Tenant, TenantKind
from app.tenants import get_or_create_tenant
from app.timeline.events import record_event
from app.tms.errors import TMSAuthError, TMSError, TMSUnavailable
from app.tms.idempotency import key_fingerprint
from app.tms.meter import metering
from app.writeback.optout import is_opted_out

router = APIRouter(prefix="/api/eval", tags=["eval"])
_limiter: KeyedRateLimiter | None = None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown fields → 422, so contract drift is loud


class StartConversationRequest(_Strict):
    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str = Field(min_length=1, max_length=512)  # the grader's own tenant key; never logged


class SendMessageRequest(_Strict):
    text: str = Field(max_length=4000)


class EvalMessage(BaseModel):
    text: str


class StartConversationResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessage]


class SendMessageResponse(BaseModel):
    messages: list[EvalMessage]


def _rate_limit(request: Request, rt: Runtime = Depends(get_runtime)) -> None:
    global _limiter
    if _limiter is None or _limiter.per_minute != rt.settings.eval_rate_limit_per_min:
        _limiter = KeyedRateLimiter(rt.settings.eval_rate_limit_per_min)
    _limiter.check(request.client.host if request.client else "unknown")


def _new_conversation(tenant: Tenant, ndr: NdrEvent, opted_out: bool, now) -> Conversation:
    return Conversation(
        created_via=ReceivedVia.EVAL.value,
        tenant_id=tenant.id,
        ndr_event_id=ndr.id,
        awb=ndr.awb,
        brand=ndr.brand,
        reason_code=ndr.reason_code,
        state=ConvState.SUPPRESSED if opted_out else ConvState.NEW,
        language=ndr.preferred_language,
        started_at=now,
        opted_out=opted_out,
        closed_at=now if opted_out else None,
    )


@router.post("/conversations", response_model=StartConversationResponse, dependencies=[Depends(_rate_limit)])
async def start_conversation(
    body: StartConversationRequest, rt: Runtime = Depends(get_runtime)
) -> StartConversationResponse:
    async with rt.sf() as s:
        tenant, _ = await get_or_create_tenant(
            s, name=f"eval-{key_fingerprint(body.tms_api_key, 8)}", api_key=body.tms_api_key, kind=TenantKind.EVAL
        )
    client = rt.tms.get(body.tms_api_key)  # the GRADER's key, never settings.tms_api_key
    try:
        with metering() as fetch_calls:
            ndr = await client.get_ndr_by_awb(body.awb.strip(), budget_s=rt.settings.eval_sync_budget_s / 2)
    except TMSAuthError as exc:
        raise HTTPException(401, "TMS rejected tms_api_key") from exc
    except TMSUnavailable as exc:
        raise HTTPException(503, "TMS unavailable, retry shortly", headers={"Retry-After": "5"}) from exc
    except TMSError as exc:
        raise HTTPException(502, f"TMS error: {exc.code or exc.status}") from exc
    if ndr is None:
        raise HTTPException(404, "NDR not found for awb")

    async with rt.sf() as s:
        result = await ingest_ndr(s, tenant, ndr, ReceivedVia.EVAL)
    now = rt.clock.now_utc()
    async with rt.sf() as s, s.begin():
        ndr_row = (
            await s.execute(select(NdrEvent).where(NdrEvent.tenant_id == tenant.id, NdrEvent.tms_ndr_id == ndr.ndr_id))
        ).scalar_one()
        # Serialise "find the open conversation → supersede → create" per NDR. Without it, N
        # concurrent starts for one AWB all close the same row and all INSERT a new one; the partial
        # unique index (one open conversation per NDR) then 500s all but one. Transaction-scoped:
        # released on commit, so it never outlives this block.
        await s.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"eval-start:{ndr_row.id}"))))
        open_conv = (
            await s.execute(
                select(Conversation).where(Conversation.ndr_event_id == ndr_row.id, Conversation.closed_at.is_(None))
            )
        ).scalar()
        newest = (
            (
                await s.execute(
                    select(Conversation)
                    .where(Conversation.ndr_event_id == ndr_row.id)
                    .order_by(Conversation.created_at.desc())
                )
            )
            .scalars()
            .first()
        )
        if result == IngestResult.SUPPRESSED_OPTED_OUT or (
            result == IngestResult.CREATED and open_conv and open_conv.created_via == ReceivedVia.EVAL.value
        ):
            conv = open_conv or newest  # ingest just created it (NEW, or SUPPRESSED for an opted-out phone)
        else:
            # Grader re-test of the same AWB (or an NDR the TMS already closed): start fresh. The old
            # conversation is closed as superseded. Duplicate TMS writes are still impossible for an
            # identical intent: the idempotency key is derived from the intent, not the conversation.
            if open_conv is not None:
                open_conv.closed_at = now
                open_conv.outcome_type = "superseded"
                record_event(
                    s,
                    tenant_id=tenant.id,
                    awb=ndr_row.awb,
                    conversation_id=open_conv.id,
                    type="conversation_superseded",
                    actor=Actor.SYSTEM,
                )
                await s.flush()  # the partial unique index allows one OPEN conversation per NDR
            opted = await is_opted_out(s, tenant.id, ndr_row.phone_hash)
            conv = _new_conversation(tenant, ndr_row, opted, now)
            s.add(conv)
            await s.flush()
            record_event(
                s,
                tenant_id=tenant.id,
                awb=ndr_row.awb,
                conversation_id=conv.id,
                type="conversation_suppressed" if opted else "conversation_created",
                actor=Actor.SYSTEM,
                data={"via": "eval"},
            )
        conv.tms_calls = (conv.tms_calls or 0) + fetch_calls[0]
    if conv.state == ConvState.SUPPRESSED:
        return StartConversationResponse(conversation_id=str(conv.id), messages=[])
    # Quiet hours don't apply: the grader is waiting for the opening right now.
    texts = await handle(rt, conv.id, Start(), sync_budget_s=rt.settings.eval_sync_budget_s, source="eval")
    return StartConversationResponse(conversation_id=str(conv.id), messages=[EvalMessage(text=t) for t in texts])


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=SendMessageResponse,
    dependencies=[Depends(_rate_limit)],
)
async def send_message(
    conversation_id: str, body: SendMessageRequest, rt: Runtime = Depends(get_runtime)
) -> SendMessageResponse:
    try:
        conv_id = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(404, "conversation not found") from exc
    async with rt.sf() as s:
        row = (
            await s.execute(
                select(Conversation.id)
                # Only conversations the eval START hook created: this route is unauthenticated, so
                # it must never drive a polled/demo customer's conversation, even with a leaked id.
                # (Ownership follows created_via, not the tenant: a grader may use our primary key.)
                .where(Conversation.id == conv_id, Conversation.created_via == ReceivedVia.EVAL.value)
            )
        ).first()
    if row is None:
        raise HTTPException(404, "conversation not found")
    texts = await handle(
        rt, conv_id, CustomerMessage(body.text), sync_budget_s=rt.settings.eval_sync_budget_s, source="eval"
    )
    return SendMessageResponse(messages=[EvalMessage(text=t) for t in texts])
