"""The pure reducer: step(ctx, conv, event, today) -> StepResult(conv', commands).

No I/O, no clock, no randomness: `today` (IST business date) is passed in. The shell (Module 4B)
executes the commands and feeds results back as events (PincodeChecked, WriteSucceeded, ...).

Behaviour table
| event / intent            | commands                                              | next state            |
|---------------------------|-------------------------------------------------------|-----------------------|
| Start                     | opening by reason_code + courier_remark               | GREETED               |
| any, state OPTED_OUT/SUPP | nothing, ever                                         | same                  |
| message, mode human       | RecordEvent(message_in) only                          | same                  |
| message, CLOSED_ABUSE/... | RecordEvent + HandOff once, no reply                  | same                  |
| opt_out                   | QueueWrite(opt_out), RecordOptOut, optout_ack         | OPTED_OUT             |
| abuse                     | abuse_close(ops_contact), HandOff(abuse); NO write    | CLOSED_ABUSE          |
| confirm_optout_needed     | ask_stop_confirm (LLM-only opt-out: ask for STOP)     | same                  |
| promise_ask               | no_promise                                            | COLLECTING (or same)  |
| off_topic                 | redirect (x2), then HandOff                           | same / HUMAN          |
| not_ordered / refuse      | confirm_rto(_not_ordered)                             | CONFIRMING            |
| prepaid                   | confirm_prepaid (or ask for a date if not allowed)    | CONFIRMING            |
| reschedule                | ask_slot/ask_date/date_sunday_offer/out_of_window/confirm | COLLECTING/CONFIRMING |
| address                   | pincode_invalid_format/CheckPincode/ask_*/confirm  | COLLECTING/CONFIRMING |
| confirm_yes (CONFIRMING)  | QueueWrite(pending), NO reply yet                     | WRITING               |
| confirm_no                | ask_what_to_change (or apply the correction)          | COLLECTING            |
| unclear                   | unclear (x1), then HandOff                            | same / HUMAN          |
| PincodeChecked            | continue address flow / pincode_unserviceable         | COLLECTING/CONFIRMING |
| WriteSucceeded            | done_* (rto -> CLOSED_REFUSED)                        | RESOLVED              |
| WriteFailed               | ambiguous: nothing; else write_failed_handoff+HandOff | WRITING / HUMAN       |
| ReminderDue               | 1st: reminder; 2nd: HandOff(no_reply), no message     | same / NO_RESPONSE    |
| OperatorTakeover/Handback | mode switch + RecordEvent (+ takeover notice once)    | same                  |
"""

from dataclasses import replace
from datetime import date

from app.agent import templates as T
from app.agent.dates import (
    is_valid_reattempt_date,
    nearest_valid_date,
    resolve_day_offset,
    slot_has_passed,
    valid_reattempt_dates,
)
from app.agent.language import brand_language, detect_language, opening_language
from app.agent.nlu_rules import parse
from app.agent.types import (
    SCRIPT_OF,
    CheckPincode,
    Collected,
    Command,
    ConvState,
    CustomerMessage,
    Event,
    HandOff,
    Intent,
    NDRContext,
    NLUResult,
    OperatorHandback,
    OperatorTakeover,
    PincodeChecked,
    QueueWrite,
    RecordEvent,
    RecordOptOut,
    ReminderDue,
    SendReply,
    Start,
    StepResult,
    WriteFailed,
    WriteSucceeded,
)
from app.agent.types import (
    ConversationState as S,
)

MAX_OFF_TOPIC = 3  # third off-topic message goes to a human
MAX_UNCLEAR = 2  # second unclear message goes to a human
MAX_MODIFICATIONS = 1  # changes allowed after a successful write (protects couriers from churn)

_SILENT = {S.OPTED_OUT, S.SUPPRESSED}  # never send anything again
# Humans own these now: record + hand off once, never reply (an opt-out is still recorded).
_CLOSED = {S.CLOSED_ABUSE, S.NO_RESPONSE, S.HUMAN, S.CLOSED_REFUSED}
_ACTIVE = {S.GREETED, S.COLLECTING, S.CONFIRMING}


# ============================== entry point ==============================
def step(ctx: NDRContext, conv: ConvState, event: Event, today: date) -> StepResult:
    if conv.state in _SILENT:
        # Opt-out is permanent: not even a write result may produce a message. A failed opt-out
        # write is retried by the Module 5 outbox with the same key; nothing for the customer here.
        return StepResult(conv, [])
    match event:
        case Start():
            return _start(ctx, conv)
        case CustomerMessage():
            return _message(ctx, conv, event, today)
        case PincodeChecked():
            return _pincode_checked(ctx, conv, event, today)
        case WriteSucceeded():
            return _write_succeeded(ctx, conv, event)
        case WriteFailed():
            return _write_failed(ctx, conv, event)
        case ReminderDue():
            return _reminder(ctx, conv, today)
        case OperatorTakeover():
            if conv.mode == "human":
                return StepResult(conv, [])
            return StepResult(
                replace(conv, mode="human"),
                [
                    RecordEvent("human_takeover", {"operator": event.operator}),
                    _reply(conv, "human_takeover_notice", {}),
                ],
            )
        case OperatorHandback():
            if conv.mode == "agent":
                return StepResult(conv, [])
            state = S.COLLECTING if conv.state == S.HUMAN else conv.state
            new = replace(conv, mode="agent", state=state, handed_off=False, off_topic_count=0, unclear_count=0)
            return StepResult(new, [RecordEvent("human_handback", {"operator": event.operator})])
    raise TypeError(f"unknown event {event!r}")


# ============================== helpers ==============================
def _reply(conv: ConvState, template_id: str, params: dict) -> SendReply:
    return SendReply(template_id, params, conv.lang)


def _handoff(reason: str) -> list[Command]:
    return [HandOff(reason), RecordEvent("handed_to_ops", {"reason": reason})]


def _base(ctx: NDRContext) -> dict:
    return {"brand": ctx.brand, "awb": ctx.awb, "ops_contact": ctx.ops_contact}


def _ask(conv: ConvState, ctx: NDRContext, template_id: str, params: dict, **changes) -> StepResult:
    """Send a question and remember it (so redirect/unclear/reminder can re-ask it)."""
    state = changes.pop("state", S.COLLECTING)
    new = replace(conv, state=state, asking=template_id, **changes)
    return StepResult(new, [_reply(new, template_id, {**_base(ctx), **params})])


def _date_params(c: Collected, lang: str) -> dict:
    p = {}
    if c.date:
        p["date"] = T.format_date(c.date, lang)
    if c.slot:
        p["slot"] = T.format_slot(c.slot, lang)
    return p


def _address_text(c: Collected, lang: str) -> str:
    return T.format_address(c.line1, c.landmark, c.pincode, lang)


_OPENING_REASK = {
    "opening_not_reachable": "ask_date_and_slot",
    "opening_future_delivery": "ask_date_and_slot",
    "opening_cod_later_slot": "ask_date_and_slot",
    "opening_cod_not_ready": "offer_prepaid",
    "opening_address_pincode": "ask_full_address",
    "opening_address_house": "ask_full_address",
    "opening_address_landmark": "ask_full_address",
    "opening_refused_door": "ask_keep_or_return",
    "opening_not_ordered": "ask_keep_or_return",
}


def _question_text(conv: ConvState, ctx: NDRContext, today: date) -> str:
    """The question we're waiting on, rendered, for embedding in redirect/unclear/reminder.

    Re-asks the *underlying* question: after an opening that's the generic ask; after a Sunday
    offer or a rejected pincode it's the confirm / pincode ask, rebuilt from what's collected.
    """
    c, lang = conv.collected, conv.lang
    tid = _OPENING_REASK.get(conv.asking or "", conv.asking or "ask_date_and_slot")
    if tid in ("date_sunday_offer", "date_sunday_ask_slot", "confirm_reattempt", "ask_slot", "ask_date"):
        tid = (
            "confirm_reattempt"
            if c.date and c.slot
            else "ask_slot"
            if c.date
            else "ask_date"
            if c.slot
            else ("ask_date_and_slot")
        )
    if tid in ("pincode_invalid_format", "pincode_unserviceable"):
        tid = "ask_pincode"
    params = {**_base(ctx), **_date_params(c, lang), "address": _address_text(c, lang)}
    if tid == "date_out_of_window":
        params["dates"] = ", ".join(T.format_date(d, lang) for d in valid_reattempt_dates(today))
    return T.render(tid, lang, params, tone=ctx.tone)


# ============================== Start ==============================
def _opening_id(ctx: NDRContext) -> str:
    remark = (ctx.courier_remark or "").casefold()
    match ctx.reason_code:
        case "FUTURE_DELIVERY_REQUESTED":
            return "opening_future_delivery"
        case "ADDRESS_ISSUE":
            if "pincode" in remark:
                return "opening_address_pincode"
            if "landmark" in remark:
                return "opening_address_landmark"
            return "opening_address_house"
        case "CUSTOMER_REFUSED":
            return "opening_not_ordered" if "not ordered" in remark else "opening_refused_door"
        case "COD_NOT_READY":
            # Brand config may not allow prepaid: then offer only a later slot.
            return "opening_cod_not_ready" if "prepaid" in ctx.allowed_actions else "opening_cod_later_slot"
    return "opening_not_reachable"


def _start(ctx: NDRContext, conv: ConvState) -> StepResult:
    if conv.state != S.NEW:
        return StepResult(conv, [])  # idempotent: a re-delivered Start never sends a 2nd opening
    wanted = opening_language(ctx)
    lang = brand_language(ctx, wanted)
    tid = _opening_id(ctx)
    new = replace(conv, state=S.GREETED, lang=lang, script=SCRIPT_OF[lang], asking=tid)
    events = [RecordEvent("opening_sent", {"template": tid}), *_language_fallback(wanted, lang)]
    return StepResult(new, [_reply(new, tid, _base(ctx)), *events])


def _language_fallback(wanted: str, used: str) -> list[Command]:
    return [] if wanted == used else [RecordEvent("language_fallback", {"wanted": wanted, "used": used})]


# ============================== CustomerMessage ==============================
def _message(ctx: NDRContext, conv: ConvState, ev: CustomerMessage, today: date) -> StepResult:
    if conv.mode == "human":
        return StepResult(conv, [RecordEvent("message_in", {"mode": "human"})])

    lang, script, confident = detect_language(ev.text, conv.lang)
    fallback: list[Command] = []
    if confident:
        used = brand_language(ctx, lang)
        if used != lang:  # the brand doesn't serve this language: keep replying in an allowed one
            fallback = _language_fallback(lang, used)
            lang, script = used, SCRIPT_OF[used]
        conv = replace(conv, lang=lang, script=script)
    nlu = ev.nlu if ev.nlu is not None else parse(ev.text, conv, ctx, today)
    record = RecordEvent(
        "outcome_extracted", {"intent": str(nlu.intent), "confidence": nlu.confidence, "source": nlu.source}
    )

    if conv.state in _CLOSED:
        if nlu.intent == Intent.OPT_OUT:  # legal: honour it, but don't message a closed chat
            new = replace(conv, state=S.OPTED_OUT, pending_action=None)
            return StepResult(new, [record, QueueWrite("opt_out", {}), RecordOptOut(), RecordEvent("opted_out")])
        if conv.handed_off:
            return StepResult(conv, [record])
        return StepResult(replace(conv, handed_off=True), [record, *_handoff(f"message_after_{conv.state.lower()}")])

    result = _route(ctx, conv, nlu, today)
    return StepResult(result.conv, [record, *fallback, *result.commands])


def _route(ctx: NDRContext, conv: ConvState, nlu: NLUResult, today: date) -> StepResult:
    i = nlu.intent
    # Always honoured, in any state: opt-out and abuse.
    if i == Intent.OPT_OUT:
        new = replace(conv, state=S.OPTED_OUT, pending_action=None, asking=None)
        return StepResult(
            new,
            [
                QueueWrite("opt_out", {}),
                RecordOptOut(),
                _reply(new, "optout_ack", {}),
                RecordEvent("opted_out"),
            ],
        )
    if i == Intent.ABUSE:
        new = replace(conv, state=S.CLOSED_ABUSE, pending_action=None, handed_off=True)
        return StepResult(
            new,
            [
                _reply(new, "abuse_close", _base(ctx)),
                *_handoff("abuse"),
                RecordEvent("closed", {"reason": "abuse"}),
            ],
        )

    if i == Intent.CONFIRM_OPTOUT_NEEDED:
        return StepResult(conv, [_reply(conv, "ask_stop_confirm", {})])

    if conv.state == S.WRITING:
        # A write is in flight; the done_* message will follow its result. Don't start a new flow.
        return StepResult(conv, [])

    if conv.state == S.RESOLVED:
        if i in (Intent.RESCHEDULE, Intent.ADDRESS) and conv.modifications_used < MAX_MODIFICATIONS:
            # One change after a successful write is allowed: it re-confirms and produces a NEW payload
            # (=> new idempotency key => a deliberate second write). Capped at one to protect couriers.
            conv = replace(conv, state=S.COLLECTING, modifications_used=conv.modifications_used + 1)
        else:
            cmds: list[Command] = [_reply(conv, "already_resolved", _base(ctx))]
            if i in (Intent.RESCHEDULE, Intent.ADDRESS) and not conv.handed_off:
                cmds += _handoff("modification_limit")
                conv = replace(conv, handed_off=True)
            return StepResult(conv, cmds)

    match i:
        case Intent.PROMISE_ASK:
            state = conv.state if conv.state == S.CONFIRMING else S.COLLECTING
            return StepResult(replace(conv, state=state), [_reply(conv, "no_promise", {})])
        case Intent.OFF_TOPIC:
            n = conv.off_topic_count + 1
            if n >= MAX_OFF_TOPIC:
                return _to_human(ctx, replace(conv, off_topic_count=n), "off_topic")
            q = _question_text(conv, ctx, today)
            reply = _reply(conv, "redirect", {**_base(ctx), "question": q})
            return StepResult(replace(conv, off_topic_count=n), [reply])
        case Intent.UNCLEAR | Intent.CONFIRM_YES | Intent.CONFIRM_NO if not _confirmable(conv, i):
            return _unclear(ctx, conv, today)
        case Intent.NOT_ORDERED | Intent.REFUSE:
            if "rto" not in ctx.allowed_actions:
                return _to_human(ctx, conv, "rto_not_allowed")
            reason = "not_ordered" if i == Intent.NOT_ORDERED else "customer_refused"
            tid = "confirm_rto_not_ordered" if i == Intent.NOT_ORDERED else "confirm_rto"
            return _confirm(ctx, conv, "rto", tid, {}, rto_reason=reason)
        case Intent.PREPAID:
            if "prepaid" not in ctx.allowed_actions:
                return _ask(conv, ctx, "ask_date_and_slot", {})
            return _confirm(ctx, conv, "prepaid", "confirm_prepaid", {})
        case Intent.RESCHEDULE:
            return _reschedule(ctx, conv, nlu, today)
        case Intent.ADDRESS:
            return _address(ctx, conv, nlu, today)
        case Intent.CONFIRM_YES:
            return _confirm_yes(ctx, conv, today)
        case Intent.CONFIRM_NO:
            if nlu.day_offset is not None or nlu.slot:
                return _reschedule(ctx, conv, nlu, today)
            if nlu.pincode or nlu.invalid_pincode or nlu.line1 or nlu.landmark:
                return _address(ctx, conv, nlu, today)
            return _ask(conv, ctx, "ask_what_to_change", {}, pending_action=None)
    return _unclear(ctx, conv, today)


def _confirmable(conv: ConvState, intent: Intent) -> bool:
    return intent != Intent.UNCLEAR and conv.state == S.CONFIRMING and conv.pending_action is not None


def _unclear(ctx: NDRContext, conv: ConvState, today: date) -> StepResult:
    n = conv.unclear_count + 1
    if n >= MAX_UNCLEAR:
        return _to_human(ctx, replace(conv, unclear_count=n), "unclear")
    q = _question_text(conv, ctx, today)
    return StepResult(replace(conv, unclear_count=n), [_reply(conv, "unclear", {"question": q})])


def _to_human(ctx: NDRContext, conv: ConvState, reason: str) -> StepResult:
    new = replace(conv, state=S.HUMAN, handed_off=True, pending_action=None)
    return StepResult(new, [_reply(new, "handoff_no_reply", {}), *_handoff(reason)])


def _confirm(ctx: NDRContext, conv: ConvState, action: str, tid: str, params: dict, **changes) -> StepResult:
    """Ask the yes/no confirmation. Nothing is written until the customer says yes."""
    new = replace(conv, state=S.CONFIRMING, pending_action=action, asking=tid, **changes)
    return StepResult(
        new,
        [_reply(new, tid, {**_base(ctx), **params}), RecordEvent("confirmation_sent", {"action": action})],
    )


# ---------------- reschedule ----------------
def _reschedule(ctx: NDRContext, conv: ConvState, nlu: NLUResult, today: date) -> StepResult:
    if "reattempt" not in ctx.allowed_actions:
        return _to_human(ctx, conv, "reattempt_not_allowed")
    c = conv.collected
    if nlu.day_offset is not None:
        c = replace(c, date=resolve_day_offset(nlu.day_offset, today))
    if nlu.slot:
        c = replace(c, slot=nlu.slot)
    conv = replace(conv, collected=c, pending_action=None)
    return _continue_reschedule(ctx, conv, today)


def _continue_reschedule(ctx: NDRContext, conv: ConvState, today: date) -> StepResult:
    c, lang = conv.collected, conv.lang
    if c.date is not None and not is_valid_reattempt_date(c.date, today):
        nearest = nearest_valid_date(c.date, today)
        failed = RecordEvent("validation_failed", {"field": "date"})
        if nearest is not None:  # only a Sunday inside the window gets moved (to Monday)
            orig = T.format_date(c.date, lang)
            c = replace(c, date=nearest)
            conv = replace(conv, collected=c)
            params = {"orig_date": orig, **_date_params(c, lang)}
            if c.slot:
                res = _confirm(ctx, conv, "reattempt", "date_sunday_offer", params)
            else:
                res = _ask(conv, ctx, "date_sunday_ask_slot", params)
            return StepResult(res.conv, [failed, *res.commands])
        dates = ", ".join(T.format_date(d, lang) for d in valid_reattempt_dates(today))
        res = _ask(replace(conv, collected=replace(c, date=None)), ctx, "date_out_of_window", {"dates": dates})
        return StepResult(res.conv, [failed, *res.commands])
    if c.date is not None and c.slot and slot_has_passed(c.date, c.slot, today, ctx.now_hour_ist):
        # "aaj subah" at 2 pm: keep the day, drop the slot that is over, ask again.
        conv = replace(conv, collected=replace(c, slot=None))
        c = conv.collected
        res = _ask(conv, ctx, "ask_slot", _date_params(c, lang))
        return StepResult(res.conv, [RecordEvent("validation_failed", {"field": "slot"}), *res.commands])
    if c.date is None and c.slot is None:
        return _ask(conv, ctx, "ask_date_and_slot", {})
    if c.slot is None:
        return _ask(conv, ctx, "ask_slot", _date_params(c, lang))
    if c.date is None:
        return _ask(conv, ctx, "ask_date", _date_params(c, lang))
    return _confirm(ctx, conv, "reattempt", "confirm_reattempt", _date_params(c, lang))


# ---------------- address ----------------
def _address(ctx: NDRContext, conv: ConvState, nlu: NLUResult, today: date) -> StepResult:
    if "address_update" not in ctx.allowed_actions:
        return _to_human(ctx, conv, "address_not_allowed")
    c = conv.collected
    # Merge: keep earlier values the new message lacks ("Sorry, 411021 hai" carries only a pincode).
    c = replace(c, line1=nlu.line1 or c.line1, landmark=nlu.landmark or c.landmark)
    if conv.asking == "ask_landmark":
        c = replace(c, landmark_asked=True)
    conv = replace(conv, pending_action=None)

    if nlu.invalid_pincode and not nlu.pincode:
        # Never CheckPincode / write a malformed pincode (PLAN.md §1b trap 4).
        c = replace(
            c,
            pincode=None,
            pincode_ok=False,
            rejected_pincodes=(*c.rejected_pincodes, nlu.invalid_pincode),
        )
        res = _ask(replace(conv, collected=c), ctx, "pincode_invalid_format", {"pincode": nlu.invalid_pincode})
        return StepResult(res.conv, [RecordEvent("validation_failed", {"field": "pincode"}), *res.commands])
    if nlu.pincode and nlu.pincode != c.pincode:
        if nlu.pincode in c.rejected_pincodes:
            res = _ask(replace(conv, collected=c), ctx, "pincode_unserviceable", {"pincode": nlu.pincode})
            return StepResult(res.conv, [RecordEvent("validation_failed", {"field": "pincode"}), *res.commands])
        c = replace(c, pincode=nlu.pincode, pincode_ok=False)
    return _continue_address(ctx, replace(conv, collected=c))


def _continue_address(ctx: NDRContext, conv: ConvState) -> StepResult:
    c = conv.collected
    if c.line1 is None:
        return _ask(conv, ctx, "ask_full_address", {})
    if c.pincode is None:
        return _ask(conv, ctx, "ask_pincode", {})
    if not c.pincode_ok:
        # Ask the TMS before confirming; the shell answers with PincodeChecked. No reply meanwhile.
        return StepResult(replace(conv, state=S.COLLECTING), [CheckPincode(c.pincode)])
    if c.landmark is None and not c.landmark_asked:
        return _ask(conv, ctx, "ask_landmark", {}, collected=replace(c, landmark_asked=True))
    return _confirm(ctx, conv, "address_update", "confirm_address", {"address": _address_text(c, conv.lang)})


def _pincode_checked(ctx: NDRContext, conv: ConvState, ev: PincodeChecked, today: date) -> StepResult:
    c = conv.collected
    if ev.pincode != c.pincode or conv.state not in _ACTIVE:
        return StepResult(conv, [])  # stale answer for a pincode the customer already replaced
    if ev.serviceable:
        return _continue_address(ctx, replace(conv, collected=replace(c, pincode_ok=True)))
    c = replace(c, pincode=None, pincode_ok=False, rejected_pincodes=(*c.rejected_pincodes, ev.pincode))
    res = _ask(replace(conv, collected=c), ctx, "pincode_unserviceable", {"pincode": ev.pincode})
    return StepResult(res.conv, [RecordEvent("validation_failed", {"field": "pincode"}), *res.commands])


# ---------------- confirmation & write ----------------
def _payload(ctx: NDRContext, conv: ConvState) -> dict:
    c = conv.collected
    match conv.pending_action:
        case "reattempt":
            return {"date": c.date.isoformat(), "slot": c.slot, "note": "Customer confirmed via chat"}
        case "address_update":
            return {"line1": c.line1, "landmark": c.landmark, "city": ctx.city, "pincode": c.pincode}
        case "rto":
            return {"reason": conv.rto_reason or "customer_refused"}
    return {}  # prepaid


def _confirm_yes(ctx: NDRContext, conv: ConvState, today: date) -> StepResult:
    action = conv.pending_action
    if action == "reattempt" and not (conv.collected.date and is_valid_reattempt_date(conv.collected.date, today)):
        # The day rolled over between confirm and yes: re-validate instead of writing a stale date.
        return _continue_reschedule(ctx, conv, today)
    new = replace(conv, state=S.WRITING, asking=None)
    # No reply here: the done_* message is sent only after the TMS write succeeds (the eval hook
    # replies synchronously after write-back, so "yes" -> "Done!" reflects real TMS state).
    return StepResult(
        new,
        [RecordEvent("customer_confirmed", {"action": action}), QueueWrite(action, _payload(ctx, conv))],
    )


def _write_succeeded(ctx: NDRContext, conv: ConvState, ev: WriteSucceeded) -> StepResult:
    if conv.state != S.WRITING or ev.action != conv.pending_action:
        return StepResult(conv, [])
    c, lang = conv.collected, conv.lang
    params = {**_base(ctx), **_date_params(c, lang), "address": _address_text(c, lang)}
    tid = f"done_{'address' if ev.action == 'address_update' else ev.action}"
    state = S.CLOSED_REFUSED if ev.action == "rto" else S.RESOLVED
    new = replace(conv, state=state, pending_action=None, asking=None)
    cmds: list[Command] = [RecordEvent("closed", {"outcome": ev.action})]
    if conv.mode == "agent":  # with an operator in charge, the operator does the talking
        cmds.insert(0, _reply(new, tid, params))
    return StepResult(new, cmds)


def _write_failed(ctx: NDRContext, conv: ConvState, ev: WriteFailed) -> StepResult:
    if conv.state != S.WRITING:
        return StepResult(conv, [])
    if ev.ambiguous:
        # Outcome unknown (timeout / lost response): Module 5 verifies via GET /shipments/{awb} and
        # feeds WriteSucceeded or WriteFailed. Saying "done" or "failed" now could be a lie.
        return StepResult(conv, [])
    new = replace(conv, state=S.HUMAN, handed_off=True)
    cmds: list[Command] = [*_handoff("write_failed")]
    if conv.mode == "agent":
        cmds.insert(0, _reply(new, "write_failed_handoff", {}))
    return StepResult(new, cmds)


# ============================== reminders ==============================
def _reminder(ctx: NDRContext, conv: ConvState, today: date) -> StepResult:
    if conv.mode == "human" or conv.state not in _ACTIVE:
        return StepResult(conv, [])
    if not conv.reminder_sent:
        q = _question_text(conv, ctx, today)
        return StepResult(
            replace(conv, reminder_sent=True),
            [_reply(conv, "reminder", {**_base(ctx), "question": q}), RecordEvent("reminder_sent")],
        )
    # Ritu: one reminder, then her team. No second message to the customer, and no TMS write.
    new = replace(conv, state=S.NO_RESPONSE, handed_off=True)
    return StepResult(new, _handoff("no_reply"))
