"""The evaluation datasets and their fingerprints.

samples:      reference/sample_conversations.jsonl, the 300 pilot conversations with gold labels.
paraphrases:  data/eval/paraphrases.jsonl, author-written messages NOT in the pilot pack (same
              schema + "kind"/"group"/"state"); also the single source for tests/agent/test_paraphrases.py.
holdout:      data/eval/holdout.jsonl, same schema, written independently of the parser's author and
              frozen before evaluation. samples + paraphrases are DEVELOPMENT sets (the rules were tuned
              while looking at them); holdout is never used for tuning.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASETS: dict[str, Path] = {
    "samples": REPO_ROOT / "reference" / "sample_conversations.jsonl",
    "paraphrases": REPO_ROOT / "data" / "eval" / "paraphrases.jsonl",
    "holdout": REPO_ROOT / "data" / "eval" / "holdout.jsonl",
}


def available(name: str) -> bool:
    return DATASETS[name].is_file()


def load(name: str) -> list[dict]:
    with DATASETS[name].open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    for r in rows:
        # The pilot samples are whole conversations; the field makes both files one schema.
        r.setdefault("kind", "conversation")
    return rows


def sha256(name: str) -> str:
    # Reproducibility: the report names the exact bytes it was computed from.
    return hashlib.sha256(DATASETS[name].read_bytes()).hexdigest()
