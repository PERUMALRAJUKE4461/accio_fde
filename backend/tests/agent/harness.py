"""Tiny shell for driving the pure core in tests, behaving like the real shell (Module 4B) will:
CheckPincode -> feeds PincodeChecked; QueueWrite -> records the write and feeds WriteSucceeded/Failed.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from app.agent import templates as T
from app.agent.core import step
from app.agent.types import (
    CheckPincode,
    ConvState,
    CustomerMessage,
    HandOff,
    NDRContext,
    PincodeChecked,
    QueueWrite,
    RecordEvent,
    RecordOptOut,
    ReminderDue,
    SendReply,
    Start,
    WriteFailed,
    WriteSucceeded,
)

SAMPLES_PATH = Path(__file__).resolve().parents[3] / "reference" / "sample_conversations.jsonl"


def load_samples() -> list[dict]:
    with SAMPLES_PATH.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@dataclass
class Run:
    conv: ConvState
    replies: list[SendReply] = field(default_factory=list)
    writes: list[QueueWrite] = field(default_factory=list)
    pincode_checks: list[str] = field(default_factory=list)
    handoffs: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    optouts: int = 0
    transcript: list[str] = field(default_factory=list)

    @property
    def texts(self) -> list[str]:
        return [T.render(r.template_id, r.lang, r.params) for r in self.replies]

    @property
    def template_ids(self) -> list[str]:
        return [r.template_id for r in self.replies]


def ctx_for(**kw) -> NDRContext:
    base = {"awb": "DLVTEST0001", "brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE", "city": "Pune"}
    return NDRContext(**{**base, **kw})


def run(
    ctx: NDRContext,
    turns: list,
    today: date,
    pincode_service: Callable[[str], bool] = lambda p: True,
    write_result: str = "ok",  # "ok" | "fail" | "ambiguous"
    conv: ConvState | None = None,
    start: bool = True,
) -> Run:
    """turns: customer strings, or event objects (ReminderDue(), OperatorTakeover(), ...)."""
    r = Run(conv=conv or ConvState())
    queue: list = ([Start()] if start else []) + [t if not isinstance(t, str) else CustomerMessage(t) for t in turns]

    def feed(event) -> None:
        res = step(ctx, r.conv, event, today)
        r.conv = res.conv
        follow = []
        for cmd in res.commands:
            match cmd:
                case SendReply():
                    r.replies.append(cmd)
                    r.transcript.append(f"  bot[{cmd.template_id}]: {T.render(cmd.template_id, cmd.lang, cmd.params)}")
                case QueueWrite():
                    r.writes.append(cmd)
                    if write_result == "ok":
                        follow.append(WriteSucceeded(cmd.action))
                    elif write_result == "fail":
                        follow.append(WriteFailed(cmd.action, ambiguous=False, reason="BAD_DATE"))
                    else:
                        follow.append(WriteFailed(cmd.action, ambiguous=True, reason="timeout"))
                case CheckPincode():
                    r.pincode_checks.append(cmd.pincode)
                    follow.append(PincodeChecked(cmd.pincode, pincode_service(cmd.pincode)))
                case HandOff():
                    r.handoffs.append(cmd.reason)
                case RecordEvent():
                    r.events.append(cmd.type)
                case RecordOptOut():
                    r.optouts += 1
        for ev in follow:
            feed(ev)

    for ev in queue:
        if isinstance(ev, CustomerMessage):
            r.transcript.append(f"  customer: {ev.text}")
        elif not isinstance(ev, Start):
            r.transcript.append(f"  <{type(ev).__name__}>")
        feed(ev)
    return r


def run_sample(sample: dict, today: date) -> Run:
    lang = sample["language"]
    ctx = ctx_for(
        awb=sample["conversation_id"],
        brand=sample["brand"],
        reason_code=sample["reason_code"],
        city=sample["city"],
        preferred_language=lang,
    )
    turns = sample["customer_turns"] or [ReminderDue(), ReminderDue()]
    return run(ctx, turns, today)
