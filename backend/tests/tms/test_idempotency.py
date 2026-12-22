import re

from app.tms.idempotency import canonical_payload, key_fingerprint, make_idempotency_key

SCOPE = key_fingerprint("sk_live_TENANTKEY")
P = {"date": "2026-12-23", "slot": "evening", "note": None}


def test_same_inputs_same_key_and_order_irrelevant():
    assert make_idempotency_key(SCOPE, "AWB1", "reattempt", P) == make_idempotency_key(
        SCOPE, "AWB1", "reattempt", {"slot": "evening", "date": "2026-12-23"}
    )


def test_whitespace_normalisation():
    a = {"line1": "  Flat 302 ,  Sector 21 "}
    b = {"line1": "Flat 302 , Sector 21"}
    assert canonical_payload(a) == canonical_payload(b)
    assert make_idempotency_key(SCOPE, "A", "address", a) == make_idempotency_key(SCOPE, "A", "address", b)


def test_different_intent_or_scope_different_key():
    k = make_idempotency_key(SCOPE, "AWB1", "reattempt", P)
    assert k != make_idempotency_key(SCOPE, "AWB1", "reattempt", {**P, "slot": "morning"})
    assert k != make_idempotency_key(key_fingerprint("other-key"), "AWB1", "reattempt", P)
    assert k != make_idempotency_key(SCOPE, "AWB2", "reattempt", P)


def test_format_and_no_secret():
    k = make_idempotency_key(SCOPE, "AWB1", "reattempt", P)
    assert re.fullmatch(r"ndr-[0-9a-f]{40}", k)
    assert "TENANTKEY" not in k and "TENANTKEY" not in SCOPE and len(SCOPE) == 12
