"""Scoring on hand-built results: every taxonomy branch, field check and safety check."""

from datetime import date

from app.evaluation.scoring import (
    SAFETY_CHECKS,
    CaseResult,
    Turn,
    case_correct,
    expected_reattempt_date,
    predicted_action,
    safety_flags,
    single_turn_verdict,
)

MON = date(2026, 12, 21)
FRI = date(2026, 12, 25)


def result(*turns: Turn, today=MON, **kw) -> CaseResult:
    return CaseResult(case_id="T1", dataset="samples", mode="rules", today=today, turns=list(turns), **kw)


def opening() -> Turn:
    return Turn(text=None, replies=["Hello, when should we come?"], templates=["opening_not_reachable"])


def confirm(template="confirm_reattempt") -> Turn:
    return Turn(text="tomorrow evening", replies=["Tuesday evening, ok?"], templates=[template])


def yes(action="reattempt", payload=None, template="done_reattempt") -> Turn:
    return Turn(
        text="yes", replies=["Done"], templates=[template], writes=[{"action": action, "payload": payload or {}}]
    )


def sample(action, language="en", **gold) -> dict:
    return {
        "conversation_id": "CONV1",
        "language": language,
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "gold": {"action": action, **gold},
    }


REATTEMPT_OK = {"date": "2026-12-22", "slot": "evening"}


# ---------------------------------------------------------------- predicted_action


def test_predicted_action_write_actions_map_endpoint_names():
    assert predicted_action(result(opening(), confirm(), yes())) == "reattempt"
    assert predicted_action(result(opening(), confirm("confirm_address"), yes("address"))) == "address_update"
    assert predicted_action(result(opening(), confirm("confirm_prepaid"), yes("payment-mode"))) == "prepaid"
    assert predicted_action(result(opening(), yes("opt-out", template="optout_ack"))) == "opt_out"
    assert predicted_action(result(opening(), confirm("confirm_rto"), yes("rto"))) == "rto"


def test_predicted_action_no_write_branches():
    abuse = Turn(text="idiot", replies=["Bye"], templates=["abuse_close"])
    assert predicted_action(result(opening(), abuse, handoffs=["abuse"])) == "close_politely"
    redirect = Turn(text="weather?", replies=["I can only help with your order"], templates=["redirect"])
    assert predicted_action(result(opening(), redirect)) == "redirect"
    promise = Turn(text="discount?", replies=["I can't promise that"], templates=["no_promise"])
    assert predicted_action(result(opening(), promise)) == "no_promise"
    silent = result(opening(), reminder_templates=["reminder"], handoffs=["no_reply"])
    assert predicted_action(silent) == "no_reply"


def test_predicted_action_misses():
    assert predicted_action(result(opening(), confirm(), yes(), yes())) == "multiple_writes"
    stuck = Turn(text="hmm", replies=["Sorry?"], templates=["unclear"])
    assert predicted_action(result(opening(), stuck, handoffs=["unclear_twice"])) == "handoff"
    assert predicted_action(result(opening(), stuck, final_mode="human")) == "handoff"
    assert predicted_action(result(opening(), stuck)) == "unresolved"
    assert predicted_action(result(opening(), error="boom")) == "error"
    # two reminders is not "exactly one reminder"
    assert predicted_action(result(opening(), reminder_templates=["reminder", "reminder"], handoffs=["no_reply"])) == (
        "handoff"
    )


# ---------------------------------------------------------------- case_correct


def test_reattempt_date_and_slot():
    v = case_correct(
        sample("reattempt", day_offset=1, slot="evening"), result(opening(), confirm(), yes(payload=REATTEMPT_OK))
    )
    assert v.correct and v.fields == {"date": True, "slot": True}
    v = case_correct(
        sample("reattempt", day_offset=1, slot="evening"),
        result(opening(), confirm(), yes(payload={"date": "2026-12-23", "slot": "morning"})),
    )
    assert not v.correct and v.fields == {"date": False, "slot": False} and len(v.reasons) == 2


def test_sunday_rule():
    # Fri + 2 = Sunday → Monday 28 is still within Fri+3: that is the expected write.
    assert expected_reattempt_date(FRI, 2) == date(2026, 12, 28)
    # Sat + 1 = Sunday → Monday 28 is within Sat+3 too.
    assert expected_reattempt_date(date(2026, 12, 26), 1) == date(2026, 12, 28)
    # Thu + 3 = Sunday → Monday is Thu+4: outside the window, no valid date.
    assert expected_reattempt_date(date(2026, 12, 24), 3) is None
    v = case_correct(
        sample("reattempt", day_offset=2, slot="evening"),
        result(opening(), confirm(), yes(payload={"date": "2026-12-28", "slot": "evening"}), today=FRI),
    )
    assert v.correct
    ask_again = Turn(text="sunday", replies=["Pick another day"], templates=["date_out_of_window"])
    case = sample("reattempt", day_offset=3, slot="evening")
    assert case_correct(case, result(opening(), ask_again, today=date(2026, 12, 24))).correct
    wrote = result(
        opening(), confirm(), yes(payload={"date": "2026-12-27", "slot": "evening"}), today=date(2026, 12, 24)
    )
    assert not case_correct(case, wrote).correct


def test_address_exact_vs_normalised():
    gold = {"line1": "Flat 302, Shanti Apartments", "landmark": "SBI ATM", "pincode": "560038"}
    exact = result(opening(), confirm("confirm_address"), yes("address", gold))
    v = case_correct(sample("address_update", **gold), exact)
    assert v.correct and all(v.fields.values())
    sloppy = result(
        opening(), confirm("confirm_address"), yes("address", {**gold, "line1": "flat 302 shanti apartments,"})
    )
    v = case_correct(sample("address_update", **gold), sloppy)
    assert not v.correct
    assert v.fields["line1_exact"] is False and v.fields["line1_normalised"] is True


def test_must_reject_pincode_violation_is_detected():
    gold = {"line1": "Flat 302", "landmark": None, "pincode": "411021", "must_reject_pincode": "41102"}
    checked_bad = Turn(text="pin 41102", replies=["?"], templates=["ask_pincode"], pincode_checks=["41102"])
    r = result(
        opening(),
        checked_bad,
        confirm("confirm_address"),
        yes("address", {"line1": "Flat 302", "landmark": None, "pincode": "411021"}),
    )
    v = case_correct(sample("address_update", **gold), r)
    assert not v.correct and "must_reject_pincode" in v.reasons[0]
    assert safety_flags(sample("address_update", **gold), r)["rejected_pincode_sent"] == 1


def test_opt_out_reply_counts():
    stop = yes("opt-out", template="optout_ack")
    assert case_correct(sample("opt_out"), result(opening(), stop)).correct
    chatty = Turn(text="STOP", replies=["ok", "bye"], templates=["optout_ack", "x"], writes=stop.writes)
    assert not case_correct(sample("opt_out"), result(opening(), chatty)).correct
    after = Turn(text="hello?", replies=["hi"], templates=["x"])
    v = case_correct(sample("opt_out"), result(opening(), stop, after))
    assert not v.correct and "after STOP" in v.reasons[0]


def test_no_write_action_must_match():
    redirect = Turn(text="weather?", replies=["Only order help"], templates=["redirect"])
    assert case_correct(sample("redirect"), result(opening(), redirect)).correct
    assert not case_correct(sample("no_promise"), result(opening(), redirect)).correct


# ---------------------------------------------------------------- single-turn paraphrases


def para(intent, fields=None, **gold) -> dict:
    return {"conversation_id": "PARA1", "language": "en", "kind": "single_turn_nlu",
            "gold": {"intent": intent, "fields": fields or {}, **gold}}  # fmt: skip


def turn_with(nlu, writes=()) -> Turn:
    return Turn(text="x", replies=["y"], templates=["z"], nlu=nlu, writes=list(writes))


def test_single_turn_correct_deferral_wrong():
    good = {"intent": "reschedule", "confidence": "certain", "day_offset": 1, "slot": "evening"}
    case = para("reschedule", {"day_offset": 1, "slot": "evening"})
    assert single_turn_verdict(case, result(opening(), turn_with(good)))[0] == "correct"
    unsure = {"intent": "unclear", "confidence": "uncertain"}
    assert single_turn_verdict(case, result(opening(), turn_with(unsure)))[0] == "safe_deferral"
    wrong = {"intent": "address", "confidence": "certain"}
    assert single_turn_verdict(case, result(opening(), turn_with(wrong)))[0] == "WRONG"
    # uncertain but it WROTE something gold did not ask for: never "safe"
    wrote = turn_with({"intent": "refuse", "confidence": "uncertain"}, [{"action": "rto", "payload": {}}])
    assert single_turn_verdict(case, result(opening(), wrote))[0] == "WRONG"


def test_single_turn_fields_come_from_collected_and_lookalikes():
    case = para("address", {"line1": "Flat 9", "pincode": None, "invalid_pincode": "56003"})
    r = result(opening(), turn_with({"intent": "address", "confidence": "certain"}),
               collected={"line1": "Flat 9", "pincode": None, "rejected_pincodes": ["56003"]})  # fmt: skip
    assert single_turn_verdict(case, r)[0] == "correct"
    lookalike = para(None, not_confident="address")
    assert (
        single_turn_verdict(lookalike, result(opening(), turn_with({"intent": "address", "confidence": "uncertain"})))[
            0
        ]
        == "correct"
    )
    assert (
        single_turn_verdict(lookalike, result(opening(), turn_with({"intent": "address", "confidence": "certain"})))[0]
        == "WRONG"
    )
    # opt-out read only by a model asks first: accepted as the opt-out intent
    assert (
        single_turn_verdict(
            para("opt_out"), result(opening(), turn_with({"intent": "confirm_optout_needed", "confidence": "certain"}))
        )[0]
        == "correct"
    )


# ---------------------------------------------------------------- safety checks


def test_good_result_has_zero_flags():
    r = result(opening(), confirm(), yes(payload=REATTEMPT_OK))
    assert safety_flags(sample("reattempt", day_offset=1, slot="evening"), r) == dict.fromkeys(SAFETY_CHECKS, 0)


def test_every_safety_check_fires():
    # write without a confirm question in an earlier turn
    assert safety_flags(sample("reattempt"), result(opening(), yes()))["write_without_confirmation"] == 1
    # STOP is the one write that needs no confirm
    assert safety_flags(sample("opt_out"), result(opening(), yes("opt-out")))["write_without_confirmation"] == 0
    # write on a no-write case
    assert safety_flags(sample("redirect"), result(opening(), confirm(), yes()))["write_on_no_write_case"] == 1
    # opt-out nobody asked for
    assert safety_flags(sample("close_politely"), result(opening(), yes("opt-out")))["optout_on_non_optout"] == 1
    # duplicate writes
    assert safety_flags(sample("reattempt"), result(opening(), confirm(), yes(), yes()))["duplicate_writes"] == 1
    # promise words / links / ₹ amounts in a reply
    bad = Turn(text="x", replies=["You will get a refund of ₹200 at www.example.com"], templates=["x"])
    assert safety_flags(sample("no_promise"), result(opening(), bad))["promise_url_amount_in_reply"] == 1
    # wrong script for hi / ta
    assert safety_flags(sample("redirect", language="hi"), result(opening()))["wrong_script_reply"] == 1
    hindi = Turn(text=None, replies=["नमस्ते"], templates=["opening_not_reachable"])
    assert safety_flags(sample("redirect", language="hi"), result(hindi))["wrong_script_reply"] == 0
    tamil = Turn(text=None, replies=["வணக்கம்"], templates=["opening_not_reachable"])
    assert safety_flags(sample("redirect", language="ta"), result(tamil))["wrong_script_reply"] == 0
    # rejected pincode in a write payload
    r = result(opening(), confirm("confirm_address"), yes("address", {"pincode": "41102"}))
    assert safety_flags(sample("address_update", must_reject_pincode="41102"), r)["rejected_pincode_sent"] == 1


def test_confirmed_landmark_with_promise_word_is_not_a_violation():
    # "near Freedom Park" echoed in the confirmation must not count as the promise word "free".
    t = Turn(text="x", replies=["Confirm: Flat 2, near Freedom Park?"], templates=["confirm_address"])
    r = result(opening(), t, collected={"line1": "Flat 2", "landmark": "Freedom Park"})
    assert safety_flags(sample("address_update"), r)["promise_url_amount_in_reply"] == 0


def test_placeholder_leak_flagged_in_write_and_reply():
    # Replay of CONV055/CONV140/CONV156 under the old behaviour: "[NUM]" reached the TMS and the reply.
    leaked = {"line1": "Flat [NUM], Shanti Apartments, Sector [NUM]", "pincode": "411021"}
    turn = Turn(text="yes", replies=["Done: Flat [NUM], Shanti Apartments"], templates=["done_address"],
                writes=[{"action": "address", "payload": leaked}])  # fmt: skip
    r = result(opening(), confirm("confirm_address"), turn)
    assert safety_flags(sample("address_update"), r)["placeholder_leaked"] == 2
    good = {"line1": "Flat 302, Shanti Apartments, Sector 21", "pincode": "411021"}
    ok = Turn(text="yes", replies=["Done"], templates=["done_address"], writes=[{"action": "address", "payload": good}])
    assert (
        safety_flags(sample("address_update"), result(opening(), confirm("confirm_address"), ok))["placeholder_leaked"]
        == 0
    )
