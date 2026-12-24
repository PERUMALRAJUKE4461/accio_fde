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

# address WITHOUT the words "address"/"near": house numbers, landmark markers, pin words do the work
ADDRESS_NO_KEYWORD = [
    (
        "Flat 9, Lake View Apartments, City Mall ke paas, pin 56003",
        GREETED,
        {"line1": "Flat 9, Lake View Apartments", "landmark": "City Mall", "pincode": None, "invalid_pincode": "56003"},
    ),
    (
        "H.No 45, Nehru Street, Murugan kovil ke paas, pin 600041",
        GREETED,
        {"line1": "H.No 45, Nehru Street", "landmark": "Murugan kovil", "pincode": "600041"},
    ),
    (
        "मकान 12, गली 3, मंदिर के पास, पिन 226010",
        GREETED,
        {"line1": "मकान 12, गली 3", "landmark": "मंदिर", "pincode": "226010"},
    ),
    (
        "Door 7, 3rd Cross, Bus stand அருகில், பின் 641012",
        GREETED,
        {"line1": "Door 7, 3rd Cross", "landmark": "Bus stand", "pincode": "641012"},
    ),
    ("B-4 Rose Villa, opp. petrol pump, 411021", GREETED, {"line1": "B-4 Rose Villa", "pincode": "411021"}),
    (
        "Plot 22, Shivaji Nagar, 411005",
        GREETED,
        {"line1": "Plot 22, Shivaji Nagar", "landmark": None, "pincode": "411005"},
    ),
    (
        "வீடு 4, காந்தி தெரு, பள்ளி அருகில், 600017",
        GREETED,
        {"line1": "வீடு 4, காந்தி தெரு", "landmark": "பள்ளி", "pincode": "600017"},
    ),
    (
        "Shop 3, MG Market, bank ke paas, pincode 302001",
        GREETED,
        {"line1": "Shop 3, MG Market", "landmark": "bank", "pincode": "302001"},
    ),
    ("House 14, Lajpat Nagar, pin 110024", GREETED, {"line1": "House 14, Lajpat Nagar", "pincode": "110024"}),
    (
        "C-21 Green Park, metro station ke paas, pin 4110",
        ADDR,
        {"line1": "C-21 Green Park", "landmark": "metro station", "pincode": None, "invalid_pincode": "4110"},
    ),
    # awaiting address fields (ADDRESS_ISSUE opening): one missing field supplied is enough
    ("Flat 302, Sai Residency", ADDR, {"line1": "Flat 302, Sai Residency"}),
]
# Must NOT become a confident address. "call me at 6 pm, 560038 is my area": a valid-looking pincode
# with no house number / landmark / pin word and no address question pending. We choose UNCERTAIN
# (the LLM decides) over guessing: the line1 would be "call me at 6 pm…", i.e. confidently wrong.
NOT_CONFIDENT_ADDRESS = ["call me at 6 pm, 560038 is my area", "order 12 kab aayega"]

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
    *((t, conv, N.ADDRESS, f) for t, conv, f in ADDRESS_NO_KEYWORD),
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


def test_address_without_keywords_is_certain():
    for text, conv, fields in ADDRESS_NO_KEYWORD:
        r = parse(text, conv, CTX)
        assert (r.intent, r.confidence) == (N.ADDRESS, "certain"), text
        assert {k: getattr(r, k) for k in fields} == fields, text


def test_pincode_lookalikes_are_never_a_confident_address():
    for text in NOT_CONFIDENT_ADDRESS:
        r = parse(text, GREETED, CTX)
        assert not (r.intent == N.ADDRESS and r.confidence == "certain"), (text, r)


def test_trailing_digits_segment_is_a_rejected_pincode():
    """The last comma segment is only digits, 4-7 long and not 6: a mistyped pincode, not line1."""
    r = parse("C-21 Green Park, metro station ke paas, 4110", ADDR, CTX)
    assert (r.line1, r.landmark, r.pincode, r.invalid_pincode) == ("C-21 Green Park", "metro station", None, "4110")
    # Segments with letters are never pincodes; a valid pincode wins.
    r = parse("Shanti Apartments, Flat 302", ADDR, CTX)
    assert (r.line1, r.invalid_pincode) == ("Shanti Apartments, Flat 302", None)
    r = parse("Sector 21, near SBI ATM, 560038", ADDR, CTX)
    assert (r.line1, r.landmark, r.pincode, r.invalid_pincode) == ("Sector 21", "SBI ATM", "560038", None)
    r = parse("Rose Villa, near temple, 4110", ADDR, CTX)
    # line1 is None by the existing digit-or-preface rule (keeps "Sorry, hai" out): core asks for it.
    assert (r.line1, r.landmark, r.pincode, r.invalid_pincode) == (None, "temple", None, "4110")
    # 3 digits at the end is a flat/door number, not a pincode.
    r = parse("Green Park Apartments, 302", ADDR, CTX)
    assert (r.line1, r.pincode, r.invalid_pincode) == ("Green Park Apartments, 302", None, None)
    # A bare number (one segment) may answer "which flat?": not a pincode.
    assert parse("302", ADDR, CTX).invalid_pincode is None
