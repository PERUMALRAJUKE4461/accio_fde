"""Value types for the pure agent core: context, conversation state, events in, commands out.

All frozen: `step()` never mutates its input; it returns a new ConvState via dataclasses.replace.
That makes every transition testable as "given (state, event) -> expect (state', commands)".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any, Literal

from app.models import ConvState as ConversationState

Lang = Literal["en", "hi", "hinglish", "ta"]
Script = Literal["latin", "devanagari", "tamil"]
LANGS: tuple[str, ...] = ("en", "hi", "hinglish", "ta")
SCRIPT_OF: dict[str, str] = {"en": "latin", "hinglish": "latin", "hi": "devanagari", "ta": "tamil"}


class Intent(StrEnum):
    OPT_OUT = "opt_out"
    ABUSE = "abuse"
    PROMISE_ASK = "promise_ask"
    NOT_ORDERED = "not_ordered"
    REFUSE = "refuse"
    PREPAID = "prepaid"
    RESCHEDULE = "reschedule"
    ADDRESS = "address"
    CONFIRM_YES = "confirm_yes"
    CONFIRM_NO = "confirm_no"
    OFF_TOPIC = "off_topic"
    UNCLEAR = "unclear"
    # Only produced by the NLU merge (agent/nlu.py): the LLM thinks "stop messaging me" but the
    # strict rules found no explicit STOP. Opt-out has no confirm step, so the LLM alone may not
    # trigger it; we ask the customer to send STOP instead.
    CONFIRM_OPTOUT_NEEDED = "confirm_optout_needed"


@dataclass(frozen=True)
class NDRContext:
    """What the agent knows about the shipment (from the NDR + brand config). Read-only."""

    awb: str
    brand: str
    reason_code: str
    courier_remark: str | None = None
    city: str | None = None
    preferred_language: str | None = None
    current_pincode: str | None = None
    allowed_actions: frozenset[str] = frozenset({"reattempt", "address_update", "prepaid", "rto", "opt_out"})
    ops_contact: str = "Dellivery NDR desk (in-app chat)"
    tone: str = "friendly"
    # Languages the brand allows us to reply in (brand_configs.languages). Anything else falls
    # back to the brand's first configured language, preferring English (language_fallback event).
    languages: tuple[str, ...] = ("en", "hinglish", "hi", "ta")
    # IST hour at this turn (None = unknown, e.g. pure tests): a slot that already ended today
    # ("aaj subah" at 2 pm) is re-asked instead of sent to the TMS. Set by the shell from app.clock.
    now_hour_ist: int | None = None


@dataclass(frozen=True)
class Collected:
    """Slots gathered so far. Kept across turns so a correction can carry just one field."""

    date: date | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    rejected_pincodes: tuple[str, ...] = ()
    landmark_asked: bool = False
    # True once the TMS said this exact pincode is serviceable (PincodeChecked). Not in the
    # original field list: without it we couldn't tell "pincode typed" from "pincode verified".
    pincode_ok: bool = False


@dataclass(frozen=True)
class ConvState:
    state: ConversationState = ConversationState.NEW
    lang: str = "en"
    script: str = "latin"
    collected: Collected = field(default_factory=Collected)
    pending_action: str | None = None  # 'reattempt' | 'address_update' | 'prepaid' | 'rto'
    rto_reason: str | None = None  # 'customer_refused' | 'not_ordered'
    off_topic_count: int = 0
    unclear_count: int = 0
    reminder_sent: bool = False
    modifications_used: int = 0
    mode: str = "agent"  # 'agent' | 'human'
    # The question we're waiting on (a template id like 'ask_slot'). Redirect/unclear replies
    # re-ask it, and short answers ("evening", "411021") are interpreted against it.
    asking: str | None = None
    handed_off: bool = False


# ---- NLU result (rules or LLM; enters the core as plain data) ----
@dataclass(frozen=True)
class NLUResult:
    intent: Intent
    day_offset: int | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    invalid_pincode: str | None = None
    lang: str | None = None
    confidence: Literal["certain", "uncertain"] = "uncertain"
    source: Literal["rules", "llm", "merged"] = "rules"
    spans: dict[str, Any] = field(default_factory=dict)


# ---- Events (inputs) ----
@dataclass(frozen=True)
class Start:
    pass


@dataclass(frozen=True)
class CustomerMessage:
    text: str
    nlu: NLUResult | None = None


@dataclass(frozen=True)
class PincodeChecked:
    pincode: str
    serviceable: bool


@dataclass(frozen=True)
class WriteSucceeded:
    action: str


@dataclass(frozen=True)
class WriteFailed:
    action: str
    ambiguous: bool
    reason: str = ""


@dataclass(frozen=True)
class ReminderDue:
    pass


@dataclass(frozen=True)
class OperatorTakeover:
    operator: str = "ops"  # who took over (console X-Operator-Name): every human action is attributable


@dataclass(frozen=True)
class OperatorHandback:
    operator: str = "ops"


Event = (
    Start
    | CustomerMessage
    | PincodeChecked
    | WriteSucceeded
    | WriteFailed
    | ReminderDue
    | OperatorTakeover
    | OperatorHandback
)


# ---- Commands (outputs; the shell executes them) ----
@dataclass(frozen=True)
class SendReply:
    template_id: str
    params: dict[str, Any]
    lang: str


@dataclass(frozen=True)
class CheckPincode:
    pincode: str


@dataclass(frozen=True)
class QueueWrite:
    action: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class HandOff:
    reason: str


@dataclass(frozen=True)
class RecordEvent:
    type: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RecordOptOut:
    pass


Command = SendReply | CheckPincode | QueueWrite | HandOff | RecordEvent | RecordOptOut


@dataclass(frozen=True)
class StepResult:
    conv: ConvState
    commands: list[Command]
