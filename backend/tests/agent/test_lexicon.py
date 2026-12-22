"""lexicon.py: longest-first ordering (the substring date trap)."""

import pytest

from app.agent import lexicon as lx


# ---------------- lexicon ----------------
@pytest.mark.parametrize("table", [lx.DAY_OFFSET, lx.SLOT])
def test_longest_first_never_matches_a_contained_phrase_first(table):
    for lang, phrases in table.items():
        ordered = lx.longest_first(phrases)
        for i, p in enumerate(ordered):
            for later in ordered[i + 1 :]:
                assert p not in later, f"{lang}: {p!r} would be tried before {later!r} which contains it"


def test_longest_first_handles_the_two_known_traps():
    days = lx.longest_first(p for t in lx.DAY_OFFSET.values() for p in t)
    assert days.index("day after tomorrow") < days.index("tomorrow")
    assert days.index("நாளை மறுநாள்") < days.index("நாளை")
