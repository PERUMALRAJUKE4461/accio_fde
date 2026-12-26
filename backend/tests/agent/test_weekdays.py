"""Weekday names in the rules NLU: "monday evening", "somvar shaam", "सोमवार सुबह", "திங்கள் மாலை".

A weekday resolves to the nearest date strictly AFTER today; the existing validator then
applies the today..today+3 window and the Sunday rule. Today is always frozen.
"""

from datetime import date

import pytest

from app.agent.dates import resolve_weekday
from app.agent.nlu_rules import find_weekday_offset, merge_day_offsets, parse
from app.agent.types import ConvState, Intent
from tests.agent.harness import ctx_for, run

MON = date(2026, 12, 21)
FRI = date(2026, 12, 25)


@pytest.mark.parametrize(
    "weekday, today, expected",
    [
        (0, FRI, date(2026, 12, 28)),  # Monday on Friday -> next Monday
        (2, MON, date(2026, 12, 23)),
        (5, MON, date(2026, 12, 26)),  # +5: beyond the window, the validator rejects it
        (6, FRI, date(2026, 12, 27)),  # Sunday: returned as-is, the Sunday rule handles it
        (0, MON, None),  # same weekday: today or next week? -> ask
    ],
)
def test_resolve_weekday(weekday, today, expected):
    assert resolve_weekday(weekday, today) == expected


@pytest.mark.parametrize(
    "text, today, offset",
    [
        ("monday evening", FRI, 3),
        ("next monday evening", FRI, 3),
        ("wednesday morning", MON, 2),
        ("Wed morning", MON, 2),
        ("somvar shaam", FRI, 3),
        ("agle somvar shaam", FRI, 3),
        ("सोमवार सुबह", FRI, 3),
        ("திங்கள் மாலை", FRI, 3),
        ("திங்கள்கிழமை மாலை", FRI, 3),
        ("kal tuesday shaam", MON, 1),  # kal and tuesday agree
    ],
)
def test_weekday_plus_slot_is_a_certain_reschedule(text, today, offset):
    r = parse(text, ConvState(), ctx_for(), today)
    assert (r.intent, r.confidence, r.day_offset) == (Intent.RESCHEDULE, "certain", offset)


@pytest.mark.parametrize(
    "text, today",
    [
        ("mon evening", MON),  # same weekday as today
        ("kal monday shaam", MON),  # kal = Tue, monday = next Mon: they disagree
        ("monday or tuesday evening", FRI),  # two weekdays
    ],
)
def test_ambiguous_weekday_is_uncertain_without_a_date(text, today):
    r = parse(text, ConvState(), ctx_for(), today)
    assert r.confidence == "uncertain" and r.day_offset is None


def test_weekday_without_today_is_never_guessed():
    assert find_weekday_offset("monday", None) == (None, True)


@pytest.mark.parametrize("text", ["money is not ready", "next month", "I sent money monthly", "sunlight", "satisfied"])
def test_words_containing_weekday_abbreviations_do_not_match(text):
    assert find_weekday_offset(text, MON) == (None, False)


def test_merge_day_offsets():
    assert merge_day_offsets(1, False, None, False) == (1, False)
    assert merge_day_offsets(None, False, 3, False) == (3, False)
    assert merge_day_offsets(1, False, 1, False) == (1, False)
    assert merge_day_offsets(1, False, 3, False) == (None, True)
    assert merge_day_offsets(None, False, None, True) == (None, True)


# ---------------- through the agent core ----------------
def test_monday_evening_on_friday_books_monday_28():
    r = run(ctx_for(), ["monday evening", "yes"], FRI)
    assert "confirm_reattempt" in r.template_ids
    assert [(w.payload["date"], w.payload["slot"]) for w in r.writes] == [("2026-12-28", "evening")]


def test_wednesday_morning_on_monday_books_wednesday_23():
    r = run(ctx_for(), ["wednesday morning", "yes"], MON)
    assert [(w.payload["date"], w.payload["slot"]) for w in r.writes] == [("2026-12-23", "morning")]


def test_weekday_alone_asks_for_the_slot():
    r = run(ctx_for(), ["wednesday please"], MON)
    assert r.conv.collected.date == date(2026, 12, 23) and r.conv.collected.slot is None
    assert r.template_ids[-1] == "ask_slot"
    assert not r.writes


def test_same_weekday_as_today_asks_instead_of_guessing():
    r = run(ctx_for(), ["mon evening"], MON)
    assert r.conv.collected.date is None
    assert r.template_ids[-1] in {"ask_date", "ask_date_and_slot"}
    assert not r.writes


def test_saturday_on_monday_is_out_of_window_and_lists_valid_dates():
    r = run(ctx_for(), ["saturday evening"], MON)
    assert r.template_ids[-1] == "date_out_of_window"
    assert not r.writes


@pytest.mark.parametrize("text", ["sunday evening", "ravivar shaam", "ஞாயிறு மாலை"])
def test_sunday_offers_monday_and_never_writes_a_sunday(text):
    r = run(ctx_for(), [text, "yes"], FRI)
    assert "date_sunday_offer" in r.template_ids
    assert [w.payload["date"] for w in r.writes] == ["2026-12-28"]
