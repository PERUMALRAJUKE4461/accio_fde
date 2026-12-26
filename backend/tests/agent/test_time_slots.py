"""Clock times -> delivery slot ("6 pm", "5 ke baad", "சாயங்காலம் 6 மணிக்கு"), and same-day slots
that are already over ("aaj subah" at 2 pm). Rules are never confidently wrong: an hour that could
be am or pm ("6 baje") is ambiguous, so the agent asks."""

from datetime import date

import pytest

from app.agent.dates import slot_has_passed
from app.agent.nlu_rules import find_time_slot, merge_slots, parse
from app.agent.types import ConvState, Intent
from tests.agent.harness import ctx_for, run

MON = date(2026, 12, 21)
FRI = date(2026, 12, 25)


@pytest.mark.parametrize(
    "text, slot",
    [
        ("6 pm", "evening"),
        ("6 p.m.", "evening"),
        ("10 am", "morning"),
        ("10:30 am", "morning"),
        ("after 5", "evening"),
        ("after 2", "afternoon"),
        ("after 5 pm", "evening"),
        ("5 ke baad", "evening"),
        ("6 baje ke baad", "evening"),
        ("3 baje", "afternoon"),  # bare 1-5 = pm
        ("12 baje", "afternoon"),
        ("17 baje", "evening"),
        ("6 மணிக்கு மேல்", "evening"),
        ("6 बजे के बाद", "evening"),
    ],
)
def test_clock_time_maps_to_a_slot(text, slot):
    assert find_time_slot(text) == (slot, False)


@pytest.mark.parametrize("text", ["6 baje", "8 बजे", "after 10", "2 am", "22 baje", "11 pm", "15 pm"])
def test_hours_that_could_be_am_or_pm_or_are_off_hours_are_ambiguous(text):
    assert find_time_slot(text) == (None, True)


@pytest.mark.parametrize(
    "text",
    ["6 items", "order 12", "Flat 302", "money", "next month", "after 2 days", "after 10 min", "house 14 sector 21"],
)
def test_numbers_that_are_not_times(text):
    assert find_time_slot(text.lower()) == (None, False)


@pytest.mark.parametrize(
    "word, clock, expected",
    [
        (("morning", False), (None, True), ("morning", False)),  # "subah 10 baje": the slot word wins
        (("evening", False), ("evening", False), ("evening", False)),
        (("morning", False), ("evening", False), (None, True)),  # "subah 6 pm": contradiction -> ask
        ((None, False), ("evening", False), ("evening", False)),
        ((None, True), ("evening", False), (None, True)),
    ],
)
def test_merge_slots(word, clock, expected):
    assert merge_slots(*word, *clock) == expected


@pytest.mark.parametrize(
    "text, today, offset, slot",
    [
        ("kal 6 baje ke baad aana bhai", MON, 1, "evening"),
        ("Kal 6 pm", MON, 1, "evening"),
        ("tomorrow after 5", MON, 1, "evening"),
        ("kal subah 10 baje", MON, 1, "morning"),
        ("parso shaam 6 baje", MON, 2, "evening"),
        ("कल शाम 6 बजे", MON, 1, "evening"),
        ("நாளை சாயங்காலம் 6 மணிக்கு", MON, 1, "evening"),
        ("நாளை 6 மணிக்கு மேல்", MON, 1, "evening"),
        ("monday 10 am", FRI, 3, "morning"),
        ("somvar 5 ke baad", FRI, 3, "evening"),
    ],
)
def test_day_plus_clock_time_is_a_certain_reschedule(text, today, offset, slot):
    r = parse(text, ConvState(), ctx_for(), today)
    assert (r.intent, r.confidence, r.day_offset, r.slot) == (Intent.RESCHEDULE, "certain", offset, slot)


@pytest.mark.parametrize("text", ["kal 6 baje", "tomorrow at 8 baje", "kal subah 6 pm"])
def test_day_plus_unclear_time_is_uncertain(text):
    r = parse(text, ConvState(), ctx_for(), MON)
    assert r.intent == Intent.RESCHEDULE and r.confidence == "uncertain" and r.slot is None


# ---------------- same-day slots that are over (injected clock hour) ----------------
@pytest.mark.parametrize(
    "slot, hour, passed",
    [
        ("morning", 10, False),
        ("morning", 11, True),
        ("afternoon", 14, False),
        ("afternoon", 15, True),
        ("evening", 19, False),
        ("evening", 20, True),
    ],
)
def test_slot_has_passed(slot, hour, passed):
    assert slot_has_passed(MON, slot, MON, hour) is passed
    assert slot_has_passed(date(2026, 12, 22), slot, MON, hour) is False  # only today
    assert slot_has_passed(MON, slot, MON, None) is False  # unknown hour: no check


@pytest.mark.parametrize("text", ["aaj subah", "today morning", "आज सुबह", "இன்று காலை"])
def test_today_morning_after_11_asks_for_another_slot(text):
    r = run(ctx_for(now_hour_ist=14), [text], MON)
    assert r.template_ids[-1] == "ask_slot"
    assert r.conv.collected.date == MON and r.conv.collected.slot is None
    assert "validation_failed" in r.events and not r.writes


@pytest.mark.parametrize("text", ["aaj shaam", "today evening", "आज शाम", "இன்று மாலை"])
def test_today_evening_at_2pm_is_fine(text):
    r = run(ctx_for(now_hour_ist=14), [text, "yes"], MON)
    assert [(w.payload["date"], w.payload["slot"]) for w in r.writes] == [("2026-12-21", "evening")]


def test_today_morning_before_11_is_fine():
    r = run(ctx_for(now_hour_ist=9), ["aaj subah", "haan"], MON)
    assert [(w.payload["date"], w.payload["slot"]) for w in r.writes] == [("2026-12-21", "morning")]
