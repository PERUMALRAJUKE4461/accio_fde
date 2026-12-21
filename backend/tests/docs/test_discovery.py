import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[3] / "docs" / "discovery.md"
HEADINGS = [
    "Context & problem",
    "Users & jobs-to-be-done",
    "Today's process",
    "Success metrics",
    "Scope / non-scope",
    "Key findings & contradictions",
    "Risks & mitigations",
    "Open questions",
]


def test_discovery_exists_with_sections_and_numbers():
    text = DOC.read_text(encoding="utf-8")
    for h in HEADINGS:
        assert re.search(rf"^##\s+\d+\.\s+{re.escape(h)}", text, re.M), h
    # HTML comments (probe TODO placeholders) don't count toward the 2-page budget.
    words = len(re.sub(r"<!--.*?-->", "", text, flags=re.S).split())
    assert words <= 1100, words
    for s in ("31%", "₹10", "30"):
        assert s in text
