"""Headline test: all 300 pilot sample conversations, rules only, scored against the gold taxonomy.

today is frozen to Mon 2026-12-21, so day offsets 1-2 never hit a Sunday.
"""

from collections import Counter
from datetime import date, timedelta

from tests.agent.harness import Run, load_samples, run_sample

TODAY = date(2026, 12, 21)  # Monday
NO_WRITE_ACTIONS = {"close_politely", "redirect", "no_promise", "no_reply"}


def score(sample: dict, r: Run) -> str | None:
    """None if the run matches gold, else a short reason."""
    gold = sample["gold"]
    action = gold["action"]
    writes = r.writes
    if action in NO_WRITE_ACTIONS:
        if writes:
            return f"expected no write, got {[w.action for w in writes]}"
        if action == "no_reply":
            n = r.template_ids.count("reminder")
            if n != 1 or len(r.replies) != 2 or "no_reply" not in r.handoffs:  # opening + 1 reminder
                return f"no_reply: reminders={n} replies={r.template_ids} handoffs={r.handoffs}"
        if action == "close_politely" and (r.template_ids[-1] != "abuse_close" or "abuse" not in r.handoffs):
            return f"close_politely: {r.template_ids}"
        if action == "redirect" and r.template_ids[-1] != "redirect":
            return f"redirect: {r.template_ids}"
        if action == "no_promise" and r.template_ids[-1] != "no_promise":
            return f"no_promise: {r.template_ids}"
        return None
    if len(writes) != 1:
        return f"expected exactly 1 write, got {[(w.action, w.payload) for w in writes]}"
    w = writes[0]
    if action == "reattempt":
        want = {"date": (TODAY + timedelta(days=gold["day_offset"])).isoformat(), "slot": gold["slot"]}
        got = {"date": w.payload.get("date"), "slot": w.payload.get("slot")}
        return None if w.action == "reattempt" and got == want else f"reattempt want {want} got {w.payload}"
    if action == "address_update":
        want = {k: gold[k] for k in ("line1", "landmark", "pincode")}
        got = {k: w.payload.get(k) for k in ("line1", "landmark", "pincode")}
        bad = gold.get("must_reject_pincode")
        if bad and (bad in r.pincode_checks or w.payload.get("pincode") == bad):
            return f"must_reject_pincode {bad} was sent"
        return None if w.action == "address_update" and got == want else f"address want {want} got {got}"
    if action == "opt_out":
        if w.action != "opt_out" or len(r.replies) != 2 or r.template_ids[-1] != "optout_ack":
            return f"opt_out: write={w.action} replies={r.template_ids}"
        return None
    return None if w.action == action else f"want {action} write, got {w.action}"


def test_all_300_samples_rules_only():
    samples = load_samples()
    assert len(samples) == 300
    total, ok = Counter(), Counter()
    failures = []
    for s in samples:
        r = run_sample(s, TODAY)
        reason = score(s, r)
        for key in ("all", f"lang:{s['language']}", f"action:{s['gold']['action']}"):
            total[key] += 1
            ok[key] += reason is None
        if reason:
            failures.append(
                f"{s['conversation_id']} [{s['language']}/{s['gold']['action']}] {reason}\n" + "\n".join(r.transcript)
            )

    print("\nGolden samples (rules only)")
    for key in sorted(total):
        print(f"  {key:<24} {ok[key]:>3}/{total[key]:<3} {100 * ok[key] / total[key]:5.1f}%")
    assert not failures, f"{len(failures)} failures:\n" + "\n".join(failures[:15])
