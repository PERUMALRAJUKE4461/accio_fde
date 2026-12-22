import importlib.util
from pathlib import Path

from sqlalchemy import func, select

from app.models import NdrEvent

SEED = Path(__file__).resolve().parents[3] / "scripts" / "seed_demo.py"


def load_seed():
    spec = importlib.util.spec_from_file_location("seed_demo", SEED)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def test_seed_twice_is_idempotent(session_factory, tms_env, capsys):
    seed = load_seed().seed
    kw = {
        "api_key": "seed-key",
        "name": "primary",
        "max_new": 25,
        "session_factory": session_factory,
        "factory": tms_env.factory,
        "app_base_url": "http://localhost:8000",
    }
    first = await seed(**kw)
    second = await seed(**kw)
    assert first["created"] == 25 and first["conversations_new"] == 25
    assert second["created"] == 0 and second["conversations_total"] == 25
    async with session_factory() as s:
        n = (await s.execute(select(func.count()).select_from(NdrEvent))).scalar_one()
        distinct = (await s.execute(select(func.count(func.distinct(NdrEvent.tms_ndr_id))))).scalar_one()
    assert n == distinct == 25
    assert "[seed]" in capsys.readouterr().out
