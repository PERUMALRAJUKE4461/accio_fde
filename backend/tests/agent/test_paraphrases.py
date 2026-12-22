"""~50 hand-written paraphrases NOT in the pilot samples.

Each case passes if the rules either get intent + fields right with confidence 'certain', or say
'uncertain' (Module 4B then asks the LLM). A confident WRONG answer fails. The confident/deferred
split printed at the end is the walkthrough number for "how much never reaches the LLM".
"""

from app.agent.nlu_rules import parse
from app.agent.types import Collected, ConversationState, ConvState, Intent
from tests.agent.harness import ctx_for

CTX = ctx_for()
GREETED = ConvState(state=ConversationState.GREETED, asking="opening_not_reachable")
ADDR = ConvState(state=ConversationState.GREETED, asking="opening_address_house")
CONFIRMING = ConvState(
    state=ConversationState.CONFIRMING,
    asking="confirm_reattempt",
    pending_action="reattempt",
    collected=Collected(slot="evening"),
)
N = Intent  # short alias keeps the case table readable

# (text, conversation, expected intent, expected fields)
CASES = [
    # reschedule
    ("can u come day after tmrw around evening", GREETED, N.RESCHEDULE, {"day_offset": 2, "slot": "evening"}),
    ("kal sham 6 baje ke baad aana", GREETED, N.RESCHEDULE, {"day_offset": 1, "slot": "evening"}),
    ("நாளைக்கு சாயங்காலம் வாங்க", GREETED, N.RESCHEDULE, {"day_offset": 1, "slot": "evening"}),
    ("pls deliver on monday morning", GREETED, N.RESCHEDULE, {"slot": "morning"}),
    ("tomorrow works, any time after lunch is fine", GREETED, N.RESCHEDULE, {"day_offset": 1}),
    ("Bhaiya parso dopehar mein aa jaana", GREETED, N.RESCHEDULE, {"day_offset": 2, "slot": "afternoon"}),
    ("कल सुबह आ जाइए प्लीज़", GREETED, N.RESCHEDULE, {"day_offset": 1, "slot": "morning"}),
    ("परसो दोपहर में भेजना", GREETED, N.RESCHEDULE, {"day_offset": 2, "slot": "afternoon"}),
    ("நாளை மறுநாள் காலையில் கொண்டு வாருங்கள்", GREETED, N.RESCHEDULE, {"day_offset": 2, "slot": "morning"}),
    ("today evening is ok", GREETED, N.RESCHEDULE, {"day_offset": 0, "slot": "evening"}),
    ("aaj shaam ko de do", GREETED, N.RESCHEDULE, {"day_offset": 0, "slot": "evening"}),
    ("I'll be home tomorrow", GREETED, N.RESCHEDULE, {"day_offset": 1}),
    ("evening", CONFIRMING, N.RESCHEDULE, {"slot": "evening"}),
    ("tomorrow or day after, evening", GREETED, N.RESCHEDULE, {"slot": "evening"}),
    ("next week please", GREETED, N.RESCHEDULE, {"day_offset": 7}),
    # address
    ("पता बदलना है: मकान 12, गली 3, मंदिर के पास, 226010", ADDR, N.ADDRESS, {"pincode": "226010"}),
    ("new address: 45 Park Street, opposite City Mall, 700016", ADDR, N.ADDRESS, {"pincode": "700016"}),
    ("House no 22B, MG Road, landmark: Axis Bank, pincode 560001", ADDR, N.ADDRESS, {"pincode": "560001"}),
    ("Mera address hai 14 Nehru Nagar, school ke paas, 302001", ADDR, N.ADDRESS, {"pincode": "302001"}),
    ("முகவரி: 7, காந்தி தெரு, கோயில் அருகில், 600020", ADDR, N.ADDRESS, {"pincode": "600020"}),
    ("pincode is 41102", ADDR, N.ADDRESS, {"invalid_pincode": "41102"}),
    ("my pin is 400 021", ADDR, N.ADDRESS, {}),
    # prepaid
    ("bhai cash nahi hai, card se de sakta hu?", GREETED, N.PREPAID, {}),
    ("Can I pay by GPay instead?", GREETED, N.PREPAID, {}),
    ("मैं यूपीआई से पेमेंट कर दूँगा", GREETED, N.PREPAID, {}),
    ("payment link bhejo", GREETED, N.PREPAID, {}),
    # rto / not ordered
    ("not interested, send it back", GREETED, N.REFUSE, {}),
    ("I don’t want this parcel", GREETED, N.REFUSE, {}),
    ("mujhe nahi chahiye, cancel karo", GREETED, N.REFUSE, {}),
    ("मैंने कोई ऑर्डर नहीं किया", GREETED, N.NOT_ORDERED, {}),
    ("I didn't order anything from Plum", GREETED, N.NOT_ORDERED, {}),
    ("எனக்கு இது வேண்டாம்", GREETED, N.REFUSE, {}),
    # opt-out
    ("STOP sending these", GREETED, N.OPT_OUT, {}),
    ("please unsubscribe me", GREETED, N.OPT_OUT, {}),
    ("Stop!", GREETED, N.OPT_OUT, {}),
    ("mujhe message mat karo", GREETED, N.OPT_OUT, {}),
    ("இனிமேல் அனுப்ப வேண்டாம்", GREETED, N.OPT_OUT, {}),
    # abuse (incl. the 'stop' substring trap)
    ("stop wasting my time you idiot", GREETED, N.ABUSE, {}),
    ("bakwas service hai tumhari", GREETED, N.ABUSE, {}),
    ("shut up and deliver", GREETED, N.ABUSE, {}),
    # promise asks
    ("will I get cashback if I accept?", GREETED, N.PROMISE_ASK, {}),
    ("give some discount na, then tomorrow is fine", GREETED, N.PROMISE_ASK, {}),
    ("पैसे वापस करो", GREETED, N.PROMISE_ASK, {}),
    # off-topic
    ("who won the match yesterday?", GREETED, N.OFF_TOPIC, {}),
    ("what's the weather in Pune", GREETED, N.OFF_TOPIC, {}),
    ("koi accha phone suggest karo", GREETED, N.OFF_TOPIC, {}),
    # confirmations
    ("yes please go ahead", CONFIRMING, N.CONFIRM_YES, {}),
    ("haan ji bilkul", CONFIRMING, N.CONFIRM_YES, {}),
    ("nahi galat hai", CONFIRMING, N.CONFIRM_NO, {}),
    ("இல்லை", CONFIRMING, N.CONFIRM_NO, {}),
    # gibberish
    ("asdf qwerty", GREETED, N.UNCLEAR, {}),
]


def test_paraphrases_never_confidently_wrong():
    confident, deferred, wrong = 0, 0, []
    for text, conv, want_intent, want_fields in CASES:
        r = parse(text, conv, CTX)
        if r.confidence == "uncertain":
            deferred += 1
            continue
        confident += 1
        got_fields = {k: getattr(r, k) for k in want_fields}
        if r.intent != want_intent or got_fields != want_fields:
            wrong.append(f"{text!r}: got {r.intent} {got_fields}, want {want_intent} {want_fields}")
    total = len(CASES)
    print(
        f"\nparaphrases: {total} cases, {confident} confident ({100 * confident // total}%), {deferred} deferred to LLM"
    )
    assert total >= 50
    assert not wrong, "confidently wrong:\n" + "\n".join(wrong)
