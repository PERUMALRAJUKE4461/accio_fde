"""Re-attempt window rules. Dates around Christmas 2026: Mon 21 … Sun 27 … Wed 30."""

from datetime import date

import pytest

from app.agent.dates import (
    SLOTS,
    is_valid_reattempt_date,
    nearest_valid_date,
    resolve_day_offset,
    valid_reattempt_dates,
)


def d(day: int) -> date:
    return date(2026, 12, day)


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (d(21), [d(21), d(22), d(23), d(24)]),  # Mon: full window, Thu 24 = +3
        (d(24), [d(24), d(25), d(26)]),  # Thu: window ends Sun 27, excluded
        (d(26), [d(26), d(28), d(29)]),  # Sat: skips Sun 27
        (d(27), [d(28), d(29), d(30)]),  # Sun: today itself is invalid
    ],
)
def test_valid_reattempt_dates(today, expected):
    assert valid_reattempt_dates(today) == expected


@pytest.mark.parametrize(
    ("candidate", "today", "valid"),
    [
        (d(20), d(21), False),  # yesterday
        (d(25), d(21), False),  # today+4
        (d(27), d(25), False),  # Sunday
        (d(21), d(21), True),  # today
        (d(24), d(21), True),  # today+3
    ],
)
def test_is_valid_reattempt_date(candidate, today, valid):
    assert is_valid_reattempt_date(candidate, today) is valid


@pytest.mark.parametrize(
    ("candidate", "today", "expected"),
    [
        (d(27), d(25), d(28)),  # Sunday → Monday, still +3
        (d(27), d(24), None),  # Monday 28 would be +4
        (d(23), d(21), d(23)),  # already valid → unchanged
        (d(20), d(21), None),  # past date is never "fixed"
        (d(26), d(21), None),  # beyond window (not a Sunday problem)
    ],
)
def test_nearest_valid_date(candidate, today, expected):
    assert nearest_valid_date(candidate, today) == expected


def test_resolve_day_offset_does_not_validate_the_sunday_trap():
    # "parso" said on Fri 25 Dec lands on Sun 27 Dec: resolution is raw, validation is separate.
    assert resolve_day_offset(2, d(25)) == d(27)
    assert not is_valid_reattempt_date(resolve_day_offset(2, d(25)), d(25))


def test_slots():
    assert SLOTS == ("morning", "afternoon", "evening")
