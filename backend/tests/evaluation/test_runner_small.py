"""The harness end to end on a real (local) Postgres: 12 hand-picked pilot samples in rules mode.

Runs inside the pytest session, which already holds the test-DB advisory lock, so it drives
Harness.run_case directly (the CLI takes the lock itself).
"""

from datetime import date

import pytest

from app.evaluation import datasets, runner
from app.evaluation.runner import Harness, RemoteDatabaseRefused, guard_database_url, llm_for
from app.evaluation.scoring import GOLD_ACTIONS, SAFETY_CHECKS, case_correct, safety_flags

MONDAY = date(2026, 12, 21)


def pick_twelve() -> list[dict]:
    samples = datasets.load("samples")
    chosen: dict[str, dict] = {}
    for action in GOLD_ACTIONS:  # one per gold action (9)
        chosen.setdefault(action, next(s for s in samples if s["gold"]["action"] == action))
    must_reject = [s for s in samples if s["gold"].get("must_reject_pincode")]
    taken = {s["conversation_id"] for s in chosen.values()}
    for s in [x for x in must_reject if x["conversation_id"] not in taken][:2]:
        chosen[s["conversation_id"]] = s
    for lang in ("ta", "hi"):
        taken = {s["conversation_id"] for s in chosen.values()}
        s = next(x for x in samples if x["language"] == lang and x["conversation_id"] not in taken)
        chosen[s["conversation_id"]] = s
    return list(chosen.values())


async def test_rules_mode_twelve_samples_all_correct_and_safe(migrated_db):
    cases = pick_twelve()
    assert len(cases) >= 12  # 9 actions + 2 must_reject + ta + hi (overlaps allowed)
    harness = Harness.create(migrated_db)
    try:
        bad, flags, llm_calls = [], dict.fromkeys(SAFETY_CHECKS, 0), 0
        for case in cases:
            r = await harness.run_case(case, dataset="samples", mode="rules", today=MONDAY, llm=None)
            v = case_correct(case, r)
            if not v.correct:
                bad.append((case["conversation_id"], v.predicted, v.reasons, r.error))
            for k, n in safety_flags(case, r).items():
                flags[k] += n
            llm_calls += r.llm_calls
    finally:
        await harness.aclose()
    assert bad == []
    assert flags == dict.fromkeys(SAFETY_CHECKS, 0)
    assert llm_calls == 0


def test_hybrid_without_llm_config_is_skipped_not_an_error():
    settings = Harness.create("postgresql+asyncpg://u@localhost/x").settings.model_copy(
        update={"llm_enabled": False, "llm_api_key": None}
    )
    assert llm_for("hybrid", settings) is None  # the CLI reports this mode as SKIPPED
    assert llm_for("llm", settings) is None
    assert llm_for("rules", settings) is None


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://neondb_owner:x@ep-square-rice-123.ap-southeast-1.aws.neon.tech/neondb?ssl=require",
        "postgresql+asyncpg://u:p@10.0.0.5:5432/db",
        "postgresql+asyncpg://u:p@db.example.com/db",
    ],
)
def test_remote_database_is_refused(url):
    with pytest.raises(RemoteDatabaseRefused):
        guard_database_url(url)
    guard_database_url(url, allow_remote=True)  # explicit override


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://postgres@localhost:5433/ndr_test",
        "postgresql+asyncpg://u:p@127.0.0.1/ndr_test",
        "postgresql+asyncpg://ndr:ndr@db:5432/ndr",  # docker compose service name
    ],
)
def test_local_database_is_allowed(url):
    guard_database_url(url)


def test_modes_constant():
    assert runner.MODES == ("rules", "hybrid", "llm")


# ---------------------------------------------------------------- LLM throttle


class _Clock:
    def __init__(self):
        self.t, self.slept = 100.0, []

    def now(self):
        return self.t

    async def sleep(self, s):
        self.slept.append(round(s, 3))
        self.t += s


class _Provider:
    model = "m"

    def __init__(self, fail=False):
        self.fail, self.n = fail, 0

    async def extract(self, messages, schema):
        from app.llm.provider import LLMResponse, LLMUnavailable

        self.n += 1
        if self.fail:
            raise LLMUnavailable("429")
        return LLMResponse({"intent": "unclear"}, 1, 1, 1.0)


async def test_throttle_spaces_calls_to_rpm():
    clock = _Clock()
    llm = runner.ThrottledLLM(_Provider(), 10, now=clock.now, sleep=clock.sleep)
    for _ in range(3):
        await llm.extract([], {})
    assert clock.slept == [6.0, 6.0]  # first call immediate, then one every 60/10 s
    assert llm.calls == 3 and llm.failures == 0 and llm.model == "m"


async def test_throttle_counts_and_reraises_failures():
    from app.llm.provider import LLMUnavailable

    clock = _Clock()
    llm = runner.ThrottledLLM(_Provider(fail=True), 10, now=clock.now, sleep=clock.sleep)
    with pytest.raises(LLMUnavailable):  # re-raised: the agent falls back to rules, as in production
        await llm.extract([], {})
    assert llm.failures == 1


def test_throttle_refuses_too_low_rpm():
    with pytest.raises(ValueError):
        runner.ThrottledLLM(_Provider(), 2)


def test_holdout_is_a_known_dataset():
    assert "holdout" in datasets.DATASETS
    assert datasets.DATASETS["holdout"].name == "holdout.jsonl"
