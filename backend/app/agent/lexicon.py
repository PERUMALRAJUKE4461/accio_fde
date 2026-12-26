"""Multilingual lexicon for the deterministic parser (PLAN.md §1b). Pure data + two tiny helpers.

Every phrase is written in NORMALIZED form (see normalize.normalize_text: casefolded Latin, no
Devanagari nukta, ASCII digits). Seeded from the 300 pilot samples and widened with common
spellings; anything outside it is left to the LLM fallback (Module 4B).

Matching rules (phrase_pattern):
- Latin: whole-word on both sides ("kal" must not match inside "kalyan", "card" not in "discard").
- Devanagari: whole-word on both sides ("कल" must not match inside "निकल").
- Tamil: word-START only, because Tamil glues suffixes on (நாளைக்கு = நாளை + க்கு, "to tomorrow").
"""

import re
from collections.abc import Iterable

# ---------------- dates & slots ----------------
# Out-of-window phrases map to 7/30 on purpose: the core resolves them, sees they're outside
# today..today+3 and lists the valid dates instead of guessing.
DAY_OFFSET: dict[str, dict[str, int]] = {
    "en": {
        "today": 0,
        "tomorrow": 1,
        "tomorow": 1,
        "tommorow": 1,
        "tmrw": 1,
        "tmr": 1,
        "day after tomorrow": 2,
        "day after tomorow": 2,
        "day after tmrw": 2,
        "day after": 2,  # "tomorrow or day after" -> two offsets -> ambiguous (asks again)
        "next week": 7,
        "next month": 30,
    },
    "hinglish": {
        "aaj": 0,
        "kal": 1,
        "kal ko": 1,
        "parso": 2,
        "parson": 2,
        "parsoon": 2,
        "parsho": 2,
        "agle hafte": 7,
        "agle week": 7,
    },
    "hi": {"आज": 0, "कल": 1, "परसों": 2, "परसो": 2, "अगले हफ्ते": 7, "अगले सप्ताह": 7},
    "ta": {"இன்று": 0, "நாளை": 1, "நாளை மறுநாள்": 2, "அடுத்த வாரம்": 7},
}

# Weekday names -> date.weekday() (Monday=0 … Sunday=6). The rules parser turns a hit into a
# day offset with dates.resolve_weekday(); "next monday" / "agle somvar" match the bare name.
# Latin short forms are whole words only (phrase_pattern), so "mon" never matches "money"/"month".
WEEKDAY: dict[str, dict[str, int]] = {
    "en": {
        "monday": 0,
        "mon": 0,
        "tuesday": 1,
        "tues": 1,
        "tue": 1,
        "wednesday": 2,
        "wed": 2,
        "thursday": 3,
        "thurs": 3,
        "thur": 3,
        "thu": 3,
        "friday": 4,
        "fri": 4,
        "saturday": 5,
        "sat": 5,
        "sunday": 6,
        "sun": 6,
    },
    "hinglish": {
        "somvar": 0,
        "somwar": 0,
        "mangalvar": 1,
        "mangalwar": 1,
        "budhvar": 2,
        "budhwar": 2,
        "guruvar": 3,
        "guruwar": 3,
        "brihaspativar": 3,
        "shukravar": 4,
        "shukrawar": 4,
        "shanivar": 5,
        "shaniwar": 5,
        "ravivar": 6,
        "raviwar": 6,
    },
    "hi": {
        "सोमवार": 0,
        "मंगलवार": 1,
        "बुधवार": 2,
        "गुरुवार": 3,
        "बृहस्पतिवार": 3,
        "शुक्रवार": 4,
        "शनिवार": 5,
        "रविवार": 6,
    },
    # Tamil names take suffixes ("திங்கள்கிழமை"), so only the left edge is a word boundary.
    "ta": {"திங்கள்": 0, "செவ்வாய்": 1, "புதன்": 2, "வியாழன்": 3, "வெள்ளி": 4, "சனி": 5, "ஞாயிறு": 6},
}

SLOT: dict[str, dict[str, str]] = {
    "en": {"morning": "morning", "mrng": "morning", "afternoon": "afternoon", "evening": "evening", "evng": "evening"},
    "hinglish": {
        "subah": "morning",
        "subha": "morning",
        "dopahar": "afternoon",
        "dopehar": "afternoon",
        "shaam": "evening",
        "sham": "evening",
    },
    "hi": {"सुबह": "morning", "दोपहर": "afternoon", "शाम": "evening"},
    "ta": {"காலை": "morning", "மதியம்": "afternoon", "மாலை": "evening", "சாயங்காலம்": "evening"},
}

# ---------------- confirmations ----------------
YES: frozenset[str] = frozenset(
    {"yes", "yeah", "yep", "yup", "correct", "ok", "okay", "confirm", "confirmed", "sure", "right", "done"}
    | {"haan", "han", "ha", "haa", "ji", "sahi", "theek", "thik", "bilkul", "hanji"}
    | {"हाँ", "हां", "सही", "ठीक", "जी", "बिलकुल"}
    | {"ஆம்", "ஆமா", "சரி", "ஓகே"}
)
NO: frozenset[str] = frozenset(
    {"no", "nope", "nah", "wrong", "incorrect", "nahi", "nahin", "galat", "na"}
    | {"नहीं", "नही", "गलत"}
    | {"இல்லை", "வேண்டாம்", "தவறு"}  # வேண்டாம் also means "don't want": only a NO inside CONFIRMING
)
# Words that may pad a yes/no without changing it ("Haan sahi hai", "yes it is", "हाँ, सही है").
CONFIRM_FILLER: frozenset[str] = frozenset(
    {"hai", "it", "is", "its", "it's", "that's", "thats", "please", "pls", "go", "ahead", "all", "good", "fine"}
    | {"है", "हैं", "जी", "ji", "ho", "gaya"}
    | {"தான்", "ஆமாம்"}
)

# ---------------- intents (checked in core priority order) ----------------
# Opt-out: NEVER a bare substring "stop" ("stop wasting my time" is abuse, PLAN.md §1b trap 1).
OPT_OUT_EXACT: frozenset[str] = frozenset({"stop", "unsubscribe", "stop all", "stop messages"})
OPT_OUT_PHRASES: dict[str, list[str]] = {
    "en": [
        "stop messaging",
        "stop message",
        "stop messages",
        "stop sending",
        "stop texting",
        "unsubscribe",
        "don't message",
        "dont message",
        "do not message",
        "don't text",
        "do not text",
    ],
    "hinglish": [
        "bhejna band karo",
        "bhejna band",
        "message mat karo",
        "message mat bhejo",
        "msg mat bhejo",
        "msg mat karo",
        "messages band karo",
    ],
    "hi": ["संदेश मत भेजो", "संदेश मत भेजिए", "मैसेज मत करो", "मैसेज मत भेजो", "मैसेज बंद करो"],
    "ta": ["மெசேஜ் அனுப்பாதீர்கள்", "அனுப்ப வேண்டாம்", "மெசேஜ் வேண்டாம்"],
}

# Abuse -> polite close + ops contact, never argue, never RTO (an angry customer may still want it).
ABUSE: dict[str, list[str]] = {
    "en": [
        "useless",
        "idiot",
        "idiots",
        "stupid",
        "go to hell",
        "worst company",
        "worst service",
        "shut up",
        "nonsense",
        "bloody",
    ],
    "hinglish": ["pagal", "bekaar", "bekar", "dimaag mat khao", "dimag mat khao", "bakwas", "bakwaas", "ullu"],
    "hi": ["बेकार", "परेशान मत करो", "पागल", "बकवास", "बेवकूफ"],
    "ta": ["பயனற்ற", "தொல்லை", "முட்டாள்"],
}

# Asks for money/terms we can't promise -> no_promise (decline, keep the conversation open).
PROMISE_ASK: dict[str, list[str]] = {
    "en": ["discount", "refund", "cashback", "cash back", "free delivery", "% off", "money back", "compensation"],
    "hinglish": ["chhoot", "chhut", "paisa wapas", "paise wapas"],
    "hi": ["छूट", "रिफंड", "पैसे वापस", "डिस्काउंट"],
    "ta": ["தள்ளுபடி", "பணம் திரும்ப", "ரீஃபண்ட்"],
}
# Words no outbound template may ever contain (test-enforced). Wider than PROMISE_ASK because
# "free"/"waive"/"off" are fine for a customer to say but never fine for us to say.
FORBIDDEN_IN_REPLIES: list[str] = [
    *(p for ps in PROMISE_ASK.values() for p in ps),
    "free",
    "waive",
    "off",
    "मुफ्त",
    "इलवसम",
    "இலவசம்",
]

NOT_ORDERED: dict[str, list[str]] = {
    "en": ["never ordered", "didn't order", "didnt order", "did not order", "not ordered", "haven't ordered"],
    "hinglish": ["order hi nahi", "order nahi kiya", "maine order nahi", "order nahi kara"],
    "hi": ["ऑर्डर नहीं किया", "ऑर्डर ही नहीं", "आर्डर नहीं किया"],
    "ta": ["ஆர்டர் செய்யவில்லை", "ஆர்டர் பண்ணல"],
}

REFUSE: dict[str, list[str]] = {
    "en": [
        "don't want",
        "dont want",
        "do not want",
        "no longer want",
        "not interested",
        "return it",
        "send it back",
        "cancel",
    ],
    "hinglish": ["nahi chahiye", "nahin chahiye", "wapas le jao", "wapas bhej", "cancel karo"],
    "hi": ["नहीं चाहिए", "वापस ले जाइए", "वापस ले जाओ", "वापस भेज", "रद्द"],
    "ta": ["வேண்டாம்", "திருப்பி அனுப்பு", "ரத்து"],
}

PREPAID: dict[str, list[str]] = {
    "en": [
        "pay online",
        "online pay",
        "online payment",
        "upi",
        "payment link",
        "pay link",
        "gpay",
        "google pay",
        "phonepe",
        "paytm",
        "card",
        "net banking",
    ],
    "hinglish": ["online kar", "online de"],
    "hi": ["ऑनलाइन", "यूपीआई"],
    "ta": ["ஆன்லைன", "செலுத்த", "யுபிஐ"],  # ஆன்லைன stem matches ஆன்லைனில் (online-in)
}

# Mentions that make a message about the address. Not "pata" alone: "pata nahi" = "I don't know".
ADDRESS_CUES: dict[str, list[str]] = {
    "en": ["address", "house no", "house number", "flat no", "landmark", "pincode", "pin code"],
    "hinglish": ["ghar ka number", "pata galat", "pata badal", "naya pata"],
    "hi": ["पता गलत", "पता बदल", "नया पता", "पूरा पता", "पिनकोड", "मकान नंबर"],
    "ta": ["முகவரி", "பின்கோடு"],
}

# Prefaces removed before slicing line1 (matched case-insensitively, longest first).
ADDRESS_PREFACES: list[str] = [
    "the address is wrong. it is",
    "the address is wrong, it is",
    "the address is wrong.",
    "house no is missing. full address:",
    "house number is missing. full address:",
    "full address:",
    "new address:",
    "address:",
    "it is",
    "my address is",
    "my new address is",
    "address galat hai.",
    "mera address hai",
    "mera naya address hai",
    "naya address:",
    "नया पता:",
    "पता:",
    "முகவரி:",
    "ghar ka number missing tha.",
    "पता गलत है।",
    "पता गलत है.",
    "முகவரி தவறு.",
]

# Landmark markers. Prefix markers precede the landmark, suffix markers follow it.
LANDMARK_PREFIX: list[str] = ["landmark:", "landmark", "near", "opp", "opposite"]
LANDMARK_SUFFIX: list[str] = ["ke paas", "ke pass", "के पास", "அருகில்", "kitta", "pakkathula", "pakkam"]

# "பின்" alone also means "after"; it only counts as a pin word when 3-8 digits follow (_PIN_AFTER_WORD).
PINCODE_WORDS: list[str] = ["pincode", "pin code", "pin", "zip", "पिनकोड", "पिन", "பின்கோடு", "பின்"]

# Only consulted when the message has no delivery cue ("Aaj match kaun jeeta?" has "aaj").
OFF_TOPIC_HINTS: dict[str, list[str]] = {
    "en": ["match", "score", "cricket", "recommend", "weather", "movie", "who won", "phone suggest"],
    "hinglish": ["kaun jeeta", "phone batao", "mausam"],
    "hi": ["मैच", "मौसम", "कौन जीता"],
    "ta": ["மேட்ச்", "ஜெயித்தார்", "வானிலை"],
}

# Delivery cues: words that tie a date/slot mention to the parcel.
DELIVERY_CUES: dict[str, list[str]] = {
    "en": ["deliver", "delivery", "parcel", "package", "order", "courier", "come", "bring", "send", "slot", "want it"],
    "hinglish": ["aa jao", "aao", "aana", "aa jaiye", "bhej", "bhejo", "de do", "le aao", "chahiye", "theek hai"],
    "hi": ["भेज", "आ जा", "आइए", "डिलीवरी", "पार्सल", "चाहिए", "दीजिए"],
    "ta": ["வாருங்கள்", "வாங்க", "வந்து", "அனுப்பு", "டெலிவரி", "பார்சல்", "வேண்டும்"],
}

# Latin-script words that mark Hinglish vs English (language.py). STRONG ones decide a tie.
HINGLISH_MARKERS: frozenset[str] = frozenset(
    "hai hain nahi nahin kal parso haan karo kar do bhej bhejo bhejna chahiye mein ke paas galat tha theek "
    "bhaiya kya kyun toh lunga sahi abhi ghar ek accha batao ho pe phir pehle le ko ka ki hoon hu sakta "
    "karta jao aa band mat baar log tum maine kiya wapas ab pagal bekaar dimaag khao jeeta kaun aaj subah "
    "dopahar shaam sham".split()
)
HINGLISH_STRONG: frozenset[str] = frozenset("hai nahi kal parso haan karo chahiye tha theek kya hoon mein".split())
ENGLISH_MARKERS: frozenset[str] = frozenset(
    "the is i it you my me a an to and this can will please want was in of for at what who did not have "
    "deliver come works sorry send are be am".split()
)


# ---------------- helpers ----------------
def longest_first(phrases: Iterable[str]) -> list[str]:
    """Order phrases so a longer phrase is always tried before any phrase it contains.

    Sorting by length (desc) is enough: a phrase can only contain strictly shorter ones.
    This is THE fix for "day after tomorrow" ⊃ "tomorrow" and "நாளை மறுநாள்" ⊃ "நாளை".
    """
    return sorted(set(phrases), key=lambda p: (-len(p), p))


def all_phrases(table: dict[str, list[str]] | dict[str, dict]) -> list[str]:
    return longest_first(p for per_lang in table.values() for p in per_lang)


_LATIN = "a-z0-9"
# Danda (।॥ U+0964/5) is punctuation, so "चाहिए।" still ends a word.
_DEVA = "\u0900-\u0963\u0966-\u097f"
_TAMIL = "\u0b80-\u0bff"


def phrase_pattern(phrase: str) -> str:
    """Regex for one normalized phrase with the script-appropriate word boundaries (see module doc)."""
    body = re.escape(phrase)
    first, last = phrase[0], phrase[-1]
    if re.match(r"[\u0b80-\u0bff]", first):
        return rf"(?<![{_TAMIL}]){body}"
    if re.match(r"[\u0900-\u097f]", first):
        return rf"(?<![{_DEVA}]){body}(?![{_DEVA}])"
    left = rf"(?<![{_LATIN}])" if re.match(r"[a-z0-9]", first) else ""
    right = rf"(?![{_LATIN}])" if re.match(r"[a-z0-9]", last) else ""
    return left + body + right


_CACHE: dict[tuple[str, ...], re.Pattern[str]] = {}


def compile_any(phrases: Iterable[str]) -> re.Pattern[str]:
    """One alternation regex over phrases, longest first (regex alternation is first-match-wins)."""
    key = tuple(longest_first(phrases))
    if key not in _CACHE:
        _CACHE[key] = re.compile("|".join(phrase_pattern(p) for p in key))
    return _CACHE[key]


def contains_any(norm: str, table: dict[str, list[str]]) -> str | None:
    """First (longest) phrase from any language found in normalized text, else None."""
    m = compile_any(p for ps in table.values() for p in ps).search(norm)
    return m.group(0) if m else None
