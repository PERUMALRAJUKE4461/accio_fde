"""Customer web chat API (/api/chat/{chat_token}): the backend of the WhatsApp-style page (UI: M6).

The chat token IS the credential: unguessable (secrets.token_urlsafe(16)), one per conversation.
A wrong token is a plain 404 with no hint whether anything exists.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.agent.orchestrator import Runtime, handle
from app.agent.types import CustomerMessage
from app.api.deps import get_runtime
from app.api.ratelimit import KeyedRateLimiter
from app.crypto import decrypt_str
from app.models import Conversation, Message

router = APIRouter(prefix="/api/chat", tags=["chat"])
_limiter: KeyedRateLimiter | None = None


class PostMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)


async def _conversation(rt: Runtime, token: str) -> Conversation:
    async with rt.sf() as s:
        conv = (await s.execute(select(Conversation).where(Conversation.chat_token == token))).scalar()
    if conv is None:
        raise HTTPException(404, "not found")
    return conv


async def _messages(rt: Runtime, conv: Conversation, after: int | None = None) -> list[dict]:
    stmt = select(Message).where(Message.conversation_id == conv.id).order_by(Message.seq)
    if after is not None:
        stmt = stmt.where(Message.seq > after)
    async with rt.sf() as s:
        rows = (await s.execute(stmt)).scalars().all()
    return [
        {"id": m.seq, "sender": m.sender, "text": decrypt_str(m.text_enc), "created_at": m.created_at.isoformat()}
        for m in rows
    ]


@router.get("/{chat_token}")
async def get_chat(chat_token: str, rt: Runtime = Depends(get_runtime)) -> dict:
    conv = await _conversation(rt, chat_token)
    return {
        "brand": conv.brand,
        "awb_masked": f"••••{conv.awb[-4:]}",
        "language": conv.language,
        "state": conv.state,
        "with_team": conv.mode == "human",
        "messages": await _messages(rt, conv),
    }


@router.get("/{chat_token}/messages")
async def poll_messages(chat_token: str, after: int | None = None, rt: Runtime = Depends(get_runtime)) -> dict:
    conv = await _conversation(rt, chat_token)
    # state rides along so the page can show opted-out / closed banners without a second poll.
    # with_team: a person owns the chat and the agent stays silent, so the page says who will reply.
    return {"state": conv.state, "with_team": conv.mode == "human", "messages": await _messages(rt, conv, after)}


@router.post("/{chat_token}/messages")
async def post_message(chat_token: str, body: PostMessage, rt: Runtime = Depends(get_runtime)) -> dict:
    global _limiter
    if _limiter is None or _limiter.per_minute != rt.settings.chat_rate_limit_per_min:
        _limiter = KeyedRateLimiter(rt.settings.chat_rate_limit_per_min)
    _limiter.check(chat_token)  # per token: one noisy chat can't starve the others
    conv = await _conversation(rt, chat_token)
    texts = await handle(rt, conv.id, CustomerMessage(body.text), sync_budget_s=25.0, source="chat")
    return {"messages": [{"sender": "agent", "text": t} for t in texts]}
