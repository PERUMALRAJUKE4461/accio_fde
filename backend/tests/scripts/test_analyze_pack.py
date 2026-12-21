import json
from pathlib import Path

import pytest

from scripts import analyze_pack as ap


def _write(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _event(reason="CUSTOMER_NOT_REACHABLE", lang="hi", city="Delhi", cod=500, attempt=1):
    # Synthetic rows: no real customer data in fixtures.
    return {
        "ndr_id": "N",
        "awb": "A",
        "brand": "BrandX",
        "reason_code": reason,
        "courier_remark": "remark",
        "attempt_no": attempt,
        "attempted_at": "2026-12-13T10:00:00Z",
        "payment_mode": "COD",
        "cod_amount": cod,
        "customer": {"name": "Test", "phone": "0", "preferred_language": lang},
        "address": {"line1": "x", "city": city, "pincode": "110001"},
    }


def _conv(action="reattempt", lang="en", turns=("a", "b"), must_reject=None):
    gold = {"action": action}
    if action == "address_update":
        gold["must_reject_pincode"] = must_reject
    return {"reason_code": "ADDRESS_ISSUE", "language": lang, "customer_turns": list(turns), "gold": gold}


@pytest.fixture
def tiny_pack(tmp_path):
    events = [
        _event(),
        _event(lang=None, city="Chennai"),
        _event(lang=None, city="Chennai", reason="ADDRESS_ISSUE"),
        _event(lang="ta", city="Chennai", attempt=2, cod=100),
        _event(lang="en", reason="COD_NOT_READY", cod=900),
    ]
    convs = [
        _conv(),
        _conv("address_update", must_reject="41102"),
        _conv("address_update"),
        _conv("no_reply", turns=()),
        _conv("rto", lang="hi"),
        _conv("no_reply", lang="ta", turns=()),
    ]
    return _write(tmp_path / "e.jsonl", events), _write(tmp_path / "c.jsonl", convs)


def test_count_by_and_null_language(tiny_pack):
    ev = ap.analyze_events(ap.load_jsonl(tiny_pack[0]))
    assert ev["total"] == 5
    assert ev["reason"] == {"CUSTOMER_NOT_REACHABLE": 3, "ADDRESS_ISSUE": 1, "COD_NOT_READY": 1}
    assert ev["language"][None] == 2
    assert ev["null_lang_total"] == 2 and ev["null_lang_by_city"] == {"Chennai": 2}
    assert ev["cod"] == {"min": 100, "median": 500, "mean": 500, "max": 900}


def test_conversation_counts(tiny_pack):
    cv = ap.analyze_conversations(ap.load_jsonl(tiny_pack[1]))
    assert cv["must_reject"] == 1
    assert cv["empty_turns"] == 2
    assert cv["action"]["no_reply"] == 2
    assert cv["turns"] == {2: 4, 0: 2}


def test_capacity_model_exact():
    cap = ap.capacity_model(
        daily_ndrs=2000,
        rate_limit_per_min=30,
        page_size=50,
        sweeps_per_day=10,
        address_share=0.25,
        resolved_share=0.5,
        lost_response_rate=0.1,
    )
    # 40 pages x 10 + 500 pincode + 1000 writes + 100 verifies
    assert (cap["list_calls"], cap["pincode_calls"], cap["write_calls"], cap["verify_calls"]) == (400, 500, 1000, 100)
    assert cap["total_calls"] == 2000
    assert cap["quota_minutes"] == pytest.approx(2000 / 30)


def test_capacity_minutes_scale_inversely_with_rate_limit():
    base = ap.capacity_model(rate_limit_per_min=30)["quota_minutes"]
    assert ap.capacity_model(rate_limit_per_min=60)["quota_minutes"] == pytest.approx(base / 2)
    assert ap.capacity_model(rate_limit_per_min=15)["quota_minutes"] == pytest.approx(base * 2)


def test_rupee_model_exact():
    rs = ap.rupee_model(daily_ndrs=2000, baseline_rto=0.31, target_rto=0.24, cost_low=150, cost_high=200)
    assert rs["rtos_avoided"] == 140
    assert rs["saved_low"] == 21000
    assert rs["saved_high"] == 28000
    assert rs["inr_per_pp_low"] == 3000


def test_render_markdown_headings(tiny_pack):
    md = ap.render_markdown(
        ap.analyze_events(ap.load_jsonl(tiny_pack[0])),
        ap.analyze_conversations(ap.load_jsonl(tiny_pack[1])),
        ap.capacity_model(),
        ap.rupee_model(),
    )
    for h in (
        "## 1. NDR events",
        "## 2. Language-default coverage",
        "## 3. Sample conversations",
        "## 4. Capacity maths",
        "## 5. Rupee model",
    ):
        assert h in md


def test_main_on_real_pack_regression(tmp_path):
    if not (ap.default_pack_dir() / "ndr_events.jsonl").is_file():
        pytest.skip("pilot pack not present")
    res = ap.main(["--out", str(tmp_path / "out.md")])
    assert res["events"]["total"] == 2000
    assert res["conversations"]["total"] == 300
    assert dict(res["events"]["reason"]) == {
        "CUSTOMER_NOT_REACHABLE": 757,
        "ADDRESS_ISSUE": 462,
        "FUTURE_DELIVERY_REQUESTED": 270,
        "CUSTOMER_REFUSED": 266,
        "COD_NOT_READY": 245,
    }
    assert res["conversations"]["must_reject"] == 11
    assert res["conversations"]["empty_turns"] == 21
