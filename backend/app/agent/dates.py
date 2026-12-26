"""Re-attempt date rules shared by the probe (now) and the agent validator (M4).

Rule source: TMS sandbox docs (POST /shipments/{awb}/reattempt: "date must be today to
today+3 in IST, not Sunday") and the client brief ("Re-attempts: today to 3 days ahead,
no Sundays, slots morning, afternoon, evening").

Every function takes `today` explicitly instead of reading a clock: `today` MUST be the
Asia/Kolkata business date (app.clock.today_ist()). Keeping these pure makes the Sunday and
midnight edge cases trivially table-testable.

Phrase -> day offset parsing (kal/parso/நாளை…, longest match first) lives in nlu_rules.py.
"""

from datetime import date, timedelta

SLOTS: tuple[str, ...] = ("morning", "afternoon", "evening")
MAX_DAYS_AHEAD = 3
# The last IST hour at which a same-day slot still makes sense to book. "aaj subah" at 11:00 or
# later is re-asked (the courier's morning run has left). Our own rule: the TMS doesn't check it.
SLOT_LAST_HOUR = {"morning": 11, "afternoon": 15, "evening": 20}
SUNDAY = 6  # date.weekday(): Monday=0 … Sunday=6


def is_valid_reattempt_date(d: date, today: date) -> bool:
    """True if today <= d <= today+3 and d is not a Sunday."""
    return today <= d <= today + timedelta(days=MAX_DAYS_AHEAD) and d.weekday() != SUNDAY


def valid_reattempt_dates(today: date) -> list[date]:
    """All valid re-attempt dates in the window, ascending (3 or 4 dates)."""
    window = (today + timedelta(days=i) for i in range(MAX_DAYS_AHEAD + 1))
    return [d for d in window if is_valid_reattempt_date(d, today)]


def resolve_day_offset(offset: int, today: date) -> date:
    """today + offset, with NO validation: "parso" on a Friday is a Sunday. Validate separately."""
    return today + timedelta(days=offset)


def slot_has_passed(d: date, slot: str, today: date, now_hour_ist: int | None) -> bool:
    """True if d is today and the slot's booking cut-off hour has been reached."""
    return now_hour_ist is not None and d == today and now_hour_ist >= SLOT_LAST_HOUR[slot]


def resolve_weekday(weekday: int, today: date) -> date | None:
    """The next date with this weekday, strictly after today, with NO window/Sunday validation.

    None when the weekday is today's: "Monday" said on a Monday may mean today or next week, so
    the agent asks instead of guessing. Beyond today+3 or a Sunday is left to the validator.
    """
    ahead = (weekday - today.weekday()) % 7
    return None if ahead == 0 else today + timedelta(days=ahead)


def nearest_valid_date(d: date, today: date) -> date | None:
    """Return d if valid; if d fails ONLY because it's a Sunday, the Monday after if still in window.

    Anything else (past date, beyond today+3) returns None: we never silently move a date the
    customer didn't ask for. The agent must confirm the proposed Monday with the customer.
    """
    if is_valid_reattempt_date(d, today):
        return d
    in_window = today <= d <= today + timedelta(days=MAX_DAYS_AHEAD)
    if in_window and d.weekday() == SUNDAY:
        monday = d + timedelta(days=1)
        return monday if is_valid_reattempt_date(monday, today) else None
    return None
