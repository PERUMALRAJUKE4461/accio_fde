"""Per-conversation TMS call meter.

Every TMS HTTP request (retries included: each one spends rate-limit quota) bumps the counter of
the innermost `metering()` block. The orchestrator, the eval start hook and the outbox retry job
each open a block and add the count to `conversations.tms_calls`, so ops can see how much of a
key's 30 calls/min one conversation costs. A ContextVar keeps it out of every function signature.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Conversation

_box: ContextVar[list[int] | None] = ContextVar("tms_meter", default=None)
# A second, independent counter for scheduler jobs: it counts EVERY request made inside the job,
# including those inside nested per-conversation metering() blocks (which only see their own).
_job_box: ContextVar[list[int] | None] = ContextVar("tms_job_meter", default=None)


@contextmanager
def metering() -> Iterator[list[int]]:
    box = [0]
    token = _box.set(box)
    try:
        yield box
    finally:
        _box.reset(token)


@contextmanager
def job_metering() -> Iterator[list[int]]:
    box = [0]
    token = _job_box.set(box)
    try:
        yield box
    finally:
        _job_box.reset(token)


def count_request() -> None:
    for var in (_box, _job_box):
        box = var.get()
        if box is not None:
            box[0] += 1


def outer_count() -> int:
    """Calls counted by an enclosing block not yet saved (e.g. the retry job's write call)."""
    box = _box.get()
    return box[0] if box is not None else 0


async def add_calls(sf: async_sessionmaker[AsyncSession], conversation_id: uuid.UUID | None, n: int) -> None:
    if not n or conversation_id is None:
        return
    async with sf() as s, s.begin():
        await s.execute(
            update(Conversation).where(Conversation.id == conversation_id).values(tms_calls=Conversation.tms_calls + n)
        )
