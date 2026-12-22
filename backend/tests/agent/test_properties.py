"""Property tests (hypothesis): robustness + the safety invariants hold for ANY input."""

from datetime import date

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.agent import lexicon as lx
from app.agent.core import step
from app.agent.nlu_rules import parse
from app.agent.normalize import normalize_text
from app.agent.templates import render
from app.agent.types import (
    ConversationState as S,
)
from app.agent.types import (
    ConvState,
    CustomerMessage,
    Intent,
    OperatorHandback,
    OperatorTakeover,
    PincodeChecked,
    ReminderDue,
    SendReply,
    Start,
    WriteFailed,
    WriteSucceeded,
)
from tests.agent.harness import ctx_for

CTX = ctx_for()
TODAY = date(2026, 12, 25)
FAST = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# Mix of random unicode and lexicon words so the interesting branches actually get exercised.
VOCAB = [
    "kal",
    "parso",
    "shaam",
    "stop",
    "pincode",
    "41102",
    "411021",
    "near",
    "haan",
    "yes",
    "no",
    "refund",
    "நாளை",
    "மறுநாள்",
    "परसों",
    "के पास",
    "useless",
    "UPI",
    ",",
    ".",
    "?",
    "STOP",
    "Flat 302",
    "B-17",
]
texts = st.one_of(st.text(max_size=80), st.lists(st.sampled_from(VOCAB), max_size=8).map(" ".join))
states = st.sampled_from([ConvState(state=s, asking=a) for s in S for a in (None, "ask_slot", "ask_pincode")])
events = st.one_of(
    texts.map(CustomerMessage),
    st.just(ReminderDue()),
    st.just(OperatorTakeover()),
    st.just(OperatorHandback()),
    st.just(PincodeChecked("411021", True)),
    st.sampled_from(["reattempt", "opt_out", "rto"]).map(WriteSucceeded),
    st.booleans().map(lambda amb: WriteFailed("reattempt", amb, "x")),
)


def _is_explicit_opt_out(text: str) -> bool:
    norm = normalize_text(text)
    return norm.strip(" .!?,") in lx.OPT_OUT_EXACT or lx.contains_any(norm, lx.OPT_OUT_PHRASES) is not None


@FAST
@given(text=texts, conv=states)
def test_parse_never_raises(text, conv):
    parse(text, conv, CTX)


@FAST
@given(text=texts, conv=states)
def test_only_explicit_phrases_opt_out(text, conv):
    if parse(text, conv, CTX).intent == Intent.OPT_OUT:
        assert _is_explicit_opt_out(text)


@FAST
@given(evs=st.lists(events, max_size=8))
def test_step_never_raises_and_replies_never_promise(evs):
    conv = step(CTX, ConvState(), Start(), TODAY).conv
    for ev in evs:
        res = step(CTX, conv, ev, TODAY)
        conv = res.conv
        for cmd in res.commands:
            if isinstance(cmd, SendReply):
                # Only template text is checked: echoed customer input (an address) is theirs.
                tmpl = render(cmd.template_id, cmd.lang, {k: "" for k in cmd.params})
                norm = tmpl.casefold()
                assert not any(lx.compile_any([w.casefold()]).search(norm) for w in lx.FORBIDDEN_IN_REPLIES)


@FAST
@given(evs=st.lists(events, max_size=8))
def test_opted_out_never_replies(evs):
    conv = ConvState(state=S.OPTED_OUT)
    for ev in evs:
        res = step(CTX, conv, ev, TODAY)
        assert res.commands == []
        conv = res.conv
