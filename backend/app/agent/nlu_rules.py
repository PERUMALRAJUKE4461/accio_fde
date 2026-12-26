"""Deterministic NLU: lexicon + regex -> NLUResult. No I/O, no LLM.

Rule of thumb: rules may say "I don't know" (confidence='uncertain', Module 4B then asks the LLM),
but must never be confidently wrong. Every 'certain' below requires an explicit lexicon hit.
"""

import re
from datetime import date

from app.agent import lexicon as lx
from app.agent.dates import resolve_weekday
from app.agent.language import detect_language
from app.agent.normalize import light, normalize_text, words
from app.agent.types import ConversationState, ConvState, Intent, NDRContext, NLUResult

# ---------------- dates & slots ----------------
_DAY_TABLE: dict[str, int] = {p: off for per_lang in lx.DAY_OFFSET.values() for p, off in per_lang.items()}
_WEEKDAY_TABLE: dict[str, int] = {p: d for per_lang in lx.WEEKDAY.values() for p, d in per_lang.items()}
_SLOT_TABLE: dict[str, str] = {p: s for per_lang in lx.SLOT.values() for p, s in per_lang.items()}


def _find_all(norm: str, table: dict) -> tuple[list, str]:
    """All values whose phrase occurs, longest phrase first; each hit is blanked out so a shorter
    phrase can't re-match inside it ("day after tomorrow" must not also count as "tomorrow")."""
    found = []
    for phrase in lx.longest_first(table):
        pattern = re.compile(lx.phrase_pattern(phrase))
        while m := pattern.search(norm):
            found.append(table[phrase])
            norm = norm[: m.start()] + " " * (m.end() - m.start()) + norm[m.end() :]
    return found, norm


def find_day_offset(norm: str) -> tuple[int | None, bool]:
    """(offset, ambiguous). Two different offsets ("tomorrow or day after") -> (None, True)."""
    found, _ = _find_all(norm, _DAY_TABLE)
    distinct = set(found)
    if len(distinct) == 1:
        return distinct.pop(), False
    return None, len(distinct) > 1


def find_weekday_offset(norm: str, today: date | None) -> tuple[int | None, bool]:
    """(offset, ambiguous) for a named weekday. ambiguous=True when we can't pick ONE date:
    two different weekdays, the weekday is today's (today or next week?), or no `today` given."""
    found, _ = _find_all(norm, _WEEKDAY_TABLE)
    distinct = set(found)
    if not distinct:
        return None, False
    if len(distinct) > 1 or today is None:
        return None, True
    d = resolve_weekday(distinct.pop(), today)
    return (None, True) if d is None else ((d - today).days, False)


def merge_day_offsets(offset: int | None, amb: bool, wd_offset: int | None, wd_amb: bool) -> tuple[int | None, bool]:
    """Combine "kal" with "monday": agreeing -> certain; disagreeing or either unsure -> ambiguous."""
    if amb or wd_amb:
        return None, True
    if offset is not None and wd_offset is not None and offset != wd_offset:
        return None, True
    return (offset if offset is not None else wd_offset), False


def find_slot(norm: str) -> tuple[str | None, bool]:
    """(slot, ambiguous). "morning or evening" -> (None, True)."""
    found, _ = _find_all(norm, _SLOT_TABLE)
    distinct = set(found)
    if len(distinct) == 1:
        return distinct.pop(), False
    return None, len(distinct) > 1


# ---------------- clock times -> slot ----------------
# A number is a time ONLY next to a time marker (am/pm, baje, बजे, மணி, o'clock, after/ke baad), so
# "6 items", "order 12", "Flat 302" never become a slot. Hours: 07-11 morning, 12-15 afternoon,
# 16-20 evening; anything else is outside delivery hours -> ambiguous (the agent lists the slots).
_HOUR = r"(\d{1,2})(?::[0-5]\d)?"
_AMPM = r"\s*(a\.?m\.?|p\.?m\.?)(?![a-z])"
_CLOCK_WORD = r"\s*(?:baje|bje|baj|बजे|மணிக்கு|மணி|o'?clock)"
_AFTER_SUFFIX = r"\s*(?:ke\s+baad|ke\s+bad|के\s+बाद|க்கு\s+மேல்|மேல்)"
_TIME_RES = [
    # (regex, is_after). Each regex has groups: hour, then optional am/pm.
    # "after 2 days" / "after 10 min" are durations, not clock times.
    (
        re.compile(
            rf"(?<![a-z0-9])after\s+{_HOUR}(?:{_AMPM})?(?!\d)(?!\s*(?:day|din|hour|hr|ghant|min|week|hafte|month))"
        ),
        True,
    ),
    (re.compile(rf"(?<!\d){_HOUR}(?:{_AMPM})?(?:{_CLOCK_WORD})?{_AFTER_SUFFIX}"), True),
    (re.compile(rf"(?<!\d){_HOUR}{_AMPM}"), False),
    (re.compile(rf"(?<!\d){_HOUR}(){_CLOCK_WORD}"), False),
]


def _hour_to_slot(h24: int) -> str | None:
    if 7 <= h24 <= 11:
        return "morning"
    if 12 <= h24 <= 15:
        return "afternoon"
    if 16 <= h24 <= 20:
        return "evening"
    return None


def _clock_slot(hour: int, ampm: str | None, after: bool) -> str | None:
    """One clock mention -> slot, or None when it can't be pinned (6-11 with no am/pm: morning or
    evening?). Bare 1-5 means afternoon/evening: nobody wants a parcel at 3 am. "after N" means
    the slot containing N; after 1-6 is pm (nobody says "after 6" meaning 6 am delivery)."""
    if hour > 23:
        return None
    if ampm:
        pm = ampm.startswith("p")
        if hour > 12:
            return None  # "15 pm" is nonsense
        return _hour_to_slot(hour % 12 + (12 if pm else 0))
    if hour >= 12:
        return _hour_to_slot(hour)
    if 1 <= hour <= (6 if after else 5):
        return _hour_to_slot(hour + 12)
    return None


def find_time_slot(norm: str) -> tuple[str | None, bool]:
    """(slot, ambiguous) from clock times. No time mention -> (None, False)."""
    slots: list[str | None] = []
    for pattern, after in _TIME_RES:
        while m := pattern.search(norm):
            ampm = m.group(2) if m.lastindex and m.lastindex >= 2 else None
            slots.append(_clock_slot(int(m.group(1)), ampm or None, after))
            norm = norm[: m.start()] + " " * (m.end() - m.start()) + norm[m.end() :]
    distinct = set(slots)
    if not distinct:
        return None, False
    if len(distinct) == 1 and None not in distinct:
        return distinct.pop(), False
    return None, True


def merge_slots(word: str | None, word_amb: bool, clock: str | None, clock_amb: bool) -> tuple[str | None, bool]:
    """A slot WORD wins over a clock time ("subah 10 baje", "shaam 6 baje"); a clock time that
    contradicts it ("subah 6 pm") or any ambiguity makes the slot ambiguous."""
    if word_amb:
        return None, True
    if word is not None:
        return (None, True) if clock is not None and clock != word else (word, False)
    return clock, clock_amb


# ---------------- pincodes ----------------
# Indian mobile numbers (optionally +91/0, optionally split 5+5) are removed before looking for
# pincodes, so "98765 43210" never yields a 5-digit "invalid pincode".
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_PIN_WORD = "|".join(re.escape(w) for w in lx.longest_first(lx.PINCODE_WORDS))
# "pincode 41102", "pin: 411021", "पिनकोड 110016". (?i) only affects Latin.
_PIN_AFTER_WORD = re.compile(rf"(?i)(?<![a-z])(?:{_PIN_WORD})\s*(?:no\.?|number)?\s*[:\-]?\s*(\d{{3,8}})(?!\d)")
# A standalone digit run: not glued to letters, digits or a hyphen ("B-17", "Sector21", "302A").
_STANDALONE = re.compile(r"(?<![A-Za-z0-9-])(\d+)(?![0-9A-Za-z-])")
_VALID_PIN = re.compile(r"^[1-9]\d{5}$")


def _is_suspect(num: str) -> bool:
    """Looks like a mistyped pincode: 5 or 7 digits, or 6 digits starting with 0."""
    return len(num) in (5, 7) or (len(num) == 6 and num[0] == "0")


def extract_pincodes(text: str, expect_pincode: bool = False) -> tuple[list[str], list[str]]:
    """(valid, invalid). valid = 6 digits not starting with 0, standalone.

    invalid = a suspect number right after a pincode word, or ending the message, or anywhere when
    we just asked for a pincode (expect_pincode). Short numbers like "Flat 302", "Sector 21",
    "House 14" are never pincodes, valid or invalid.
    """
    t = _PHONE.sub(" ", light(text))
    valid: list[str] = []
    invalid: list[str] = []
    for m in _PIN_AFTER_WORD.finditer(t):
        (valid if _VALID_PIN.match(m.group(1)) else invalid).append(m.group(1))
    standalone = [m.group(1) for m in _STANDALONE.finditer(t)]
    for num in standalone:
        if _VALID_PIN.match(num) and num not in valid:
            valid.append(num)
    last = re.search(r"(\d+)\W*$", t)
    for num in standalone:
        if num in invalid or num in valid or not _is_suspect(num):
            continue
        ends_message = last is not None and last.group(1) == num
        if ends_message or expect_pincode:
            invalid.append(num)
    # "C-21 Green Park, metro station ke paas, 4110": a final comma-separated segment that is ONLY
    # digits sits where a pincode goes. 4-7 digits (not 6) → a mistyped pincode, rejected and kept
    # out of line1. Not 3: "Green Park Apartments, 302" is far more likely a flat/door number.
    # Needs ≥ 2 segments: a bare "4110" may answer another question. Segments with letters
    # ("Flat 302", "Sector 21", "B-17") never match.
    segments = [seg.strip(" .;:-") for seg in t.split(",")]
    if not valid and len(segments) >= 2 and re.fullmatch(r"\d{4,7}", segments[-1]) and len(segments[-1]) != 6:
        if segments[-1] not in invalid:
            invalid.append(segments[-1])
    return valid, invalid


# ---------------- address ----------------
# House-number patterns: "Flat 9", "H.No 45", "Door 7", "मकान 12", "வீடு 4", "B-17". These make a
# line1 look like an address rather than any clause ("call me at 6 pm"). No \b before Indic words:
# their vowel signs are not \w, so \b misfires; a plain alternation is enough there.
_HOUSE_NO = re.compile(
    r"(?i)(?:(?<![a-z])(?:flat|house|plot|h\.?\s?no|door|shop|block)\.?|मकान|घर|வீடு|கதவு)"
    r"\s*(?:no\.?|number|#)?\s*[:\-]?\s*\d+"
    r"|(?<![\w-])[a-z]-\d{1,4}(?![\w-])"
)
_LM_PREFIX = re.compile(
    r"(?i)(?:^|\s)(?:" + "|".join(re.escape(m) for m in lx.longest_first(lx.LANDMARK_PREFIX)) + r")\.?\s+(.+)$"
)
_LM_SUFFIX = re.compile(
    r"(?i)^(.+?)\s+(?:" + "|".join(re.escape(m) for m in lx.longest_first(lx.LANDMARK_SUFFIX)) + r")$"
)
# Unknown preface: a leading clause with no digits that talks about the address, ending in . : or ।
_GENERIC_PREFACE = re.compile(r"^([^\d,]{2,60}?)[.:।]\s+")
_GENERIC_PREFACE_CUE = re.compile(r"(?i)address|pata|पता|முகவரி|ghar|house|मकान")
_TRIM = " ,.;:-।"


def _clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = re.sub(r"\s+", " ", s).strip(_TRIM)
    return s or None


def _strip_one_known(t: str) -> tuple[str, bool]:
    """Strip one known preface from the start of t. Compared in normalized form (case/nukta
    insensitive), sliced from the original so the rest keeps the customer's spelling."""
    for p in lx.longest_first(lx.ADDRESS_PREFACES):
        # normalize_text may drop a nukta, so the original prefix can be a few chars longer.
        for k in range(len(p), min(len(t), len(p) + 3) + 1):
            whole_word = k == len(t) or not (p[-1].isalnum() and t[k].isalnum())
            if whole_word and normalize_text(t[:k]) == p:
                return t[k:].strip(), True
    return t, False


def _strip_prefaces(t: str) -> tuple[str, bool]:
    """Remove known prefaces (they can stack: "The address is wrong." + "It is"), else one generic
    address clause ("पता बदलना है: ..."). Returns (rest, matched_a_known_preface)."""
    known = False
    for _ in range(3):
        t, hit = _strip_one_known(t)
        if not hit:
            break
        known = True
    if not known and (m := _GENERIC_PREFACE.match(t)) and _GENERIC_PREFACE_CUE.search(m.group(1)):
        t = t[m.end() :]
    return t, known


def extract_address(original: str) -> tuple[str | None, str | None, str | None, str | None]:
    """(line1, landmark, pincode, invalid_pincode) sliced from the customer's own text.

    Steps: strip preface -> cut the pincode out -> split on commas -> the segment with a landmark
    marker becomes the landmark -> the remaining segments are line1. line1 is only returned if it
    contains a digit or followed a known preface, so "Sorry, it is 400021" yields pincode only
    (the PLAN.md §1b trap 5 correction turn) and the core keeps line1/landmark from turn 1.
    """
    t = _PHONE.sub(" ", light(original))
    t, known_preface = _strip_prefaces(t)

    pincode = invalid = None
    if m := _PIN_AFTER_WORD.search(t):
        num = m.group(1)
        pincode, invalid = (num, None) if _VALID_PIN.match(num) else (None, num)
        t = t[: m.start()] + "," + t[m.end() :]
    else:
        valid, bad = extract_pincodes(t)
        if valid:
            pincode = valid[-1]
        elif bad:
            invalid = bad[-1]
        target = pincode or invalid
        if target:
            idx = t.rfind(target)
            t = t[:idx] + "," + t[idx + len(target) :]

    segments = [s.strip(_TRIM) for s in re.split(r"[,\n]", t)]
    segments = [s for s in segments if s]
    landmark = None
    rest: list[str] = []
    for seg in segments:
        if landmark is None and (m := _LM_SUFFIX.match(seg)):
            landmark = m.group(1)
            continue
        if landmark is None and (m := _LM_PREFIX.search(seg)):
            landmark = m.group(1)
            before = seg[: m.start()].strip(_TRIM)
            if before:
                rest.append(before)
            continue
        rest.append(seg)

    line1 = _clean(", ".join(rest))
    if line1 and not (known_preface or re.search(r"\d", line1)):
        line1 = None  # "Sorry", "hai", "it is": conversation filler, not an address
    return line1, _clean(landmark), pincode, invalid


# ---------------- intent ----------------
_COLLECTING_DATE = {
    "opening_not_reachable",
    "opening_future_delivery",
    "opening_refused_door",
    "opening_cod_not_ready",
    "ask_date_and_slot",
    "ask_slot",
    "ask_date",
    "date_out_of_window",
    "date_sunday_offer",
    "date_sunday_ask_slot",
    "ask_what_to_change",
    "confirm_reattempt",
}
_COLLECTING_ADDRESS = {
    "opening_address_pincode",
    "opening_address_house",
    "opening_address_landmark",
    "ask_full_address",
    "ask_landmark",
    "ask_pincode",
    "pincode_invalid_format",
    "pincode_unserviceable",
    "confirm_address",
}
_NONE_WORDS = {"no", "none", "nahi", "nahin", "koi nahi", "नहीं", "कोई नहीं", "இல்லை", "no landmark", "nothing"}


def _confirm_word(toks: list[str]) -> str | None:
    """'yes' / 'no' if the message is a bare confirmation, else None."""
    if not toks:
        return None
    vocab = lx.YES | lx.NO | lx.CONFIRM_FILLER
    has_no = any(t in lx.NO for t in toks)
    has_yes = any(t in lx.YES for t in toks)
    if all(t in vocab for t in toks):
        if has_no:
            return "no"
        return "yes" if has_yes else None
    # "yes go ahead with it", "no wait": the first word decides when nothing else contradicts it.
    if toks[0] in lx.YES and not has_no:
        return "yes"
    if toks[0] in lx.NO and not has_yes:
        return "no"
    return None


def parse(text: str, conv: ConvState, ctx: NDRContext, today: date | None = None) -> NLUResult:
    """Classify one customer message. Intent priority (first match wins):

    1 opt_out    "STOP" / "stop bhejna band karo"; never substring "stop" ("stop wasting my time")
    2 abuse      "useless idiots", "Pagal ho kya": close politely, before anything transactional
    3 promise    "Discount do toh le lunga": decline without promising (even if a date is present)
    4 confirm    only in CONFIRMING; a yes/no WITH new data ("no, make it morning") is a correction
    5 not_ordered "I never ordered this. Cancel it." (before refuse: both contain "cancel")
    6 refuse     "Nahi chahiye ab, wapas le jao"
    7 prepaid    "UPI link bhej do"
    8 address    address cue / pincode / we asked for an address or landmark
    9 reschedule date or slot words tied to the delivery ("Aaj match kaun jeeta?" is not)
    10 off_topic hint words or a question with no delivery cue
    11 unclear

    `today` (IST business date) is only needed to turn a weekday name into a day offset; without
    it a weekday makes the date ambiguous, so the agent asks rather than guesses.
    """
    norm = normalize_text(text)
    toks = words(norm)
    lang, _, lang_ok = detect_language(text, conv.lang)
    base = {"lang": lang if lang_ok else None, "source": "rules"}

    def result(intent: Intent, certain: bool, **kw) -> NLUResult:
        return NLUResult(intent=intent, confidence="certain" if certain else "uncertain", **base, **kw)

    # 1. opt-out (strict)
    bare = norm.strip(" .!?,")
    if bare in lx.OPT_OUT_EXACT or (hit := lx.contains_any(norm, lx.OPT_OUT_PHRASES)):
        return result(Intent.OPT_OUT, True, spans={"phrase": bare if bare in lx.OPT_OUT_EXACT else hit})
    # 2-3
    if hit := lx.contains_any(norm, lx.ABUSE):
        return result(Intent.ABUSE, True, spans={"phrase": hit})
    if hit := lx.contains_any(norm, lx.PROMISE_ASK):
        return result(Intent.PROMISE_ASK, True, spans={"phrase": hit})

    asking = conv.asking or ""
    expect_pin = asking in {"ask_pincode", "pincode_invalid_format", "pincode_unserviceable"}
    valid_pins, bad_pins = extract_pincodes(text, expect_pincode=expect_pin)
    offset, offset_amb = merge_day_offsets(*find_day_offset(norm), *find_weekday_offset(norm, today))
    slot, slot_amb = merge_slots(*find_slot(norm), *find_time_slot(norm))
    has_date_data = offset is not None or slot is not None or offset_amb or slot_amb
    landmark_marked = bool(_LM_SUFFIX.search(light(text)) or re.search(r"(?i)\b(?:near|landmark)\s", text))
    has_new_data = has_date_data or bool(valid_pins or bad_pins) or landmark_marked

    # 4. confirmation (only meaningful when we asked a yes/no question)
    if conv.state == ConversationState.CONFIRMING and not has_new_data:
        word = _confirm_word(toks)
        if word == "yes" and not lx.contains_any(norm, lx.REFUSE):
            return result(Intent.CONFIRM_YES, True)
        if word == "no":
            return result(Intent.CONFIRM_NO, True)

    # 5-7
    if hit := lx.contains_any(norm, lx.NOT_ORDERED):
        return result(Intent.NOT_ORDERED, True, spans={"phrase": hit})
    if hit := lx.contains_any(norm, lx.REFUSE):
        return result(Intent.REFUSE, True, spans={"phrase": hit})
    if hit := lx.contains_any(norm, lx.PREPAID):
        return result(Intent.PREPAID, True, spans={"phrase": hit})

    # 8. address
    address_cue = lx.contains_any(norm, lx.ADDRESS_CUES)
    asked_address = asking in _COLLECTING_ADDRESS
    if address_cue or valid_pins or bad_pins or landmark_marked or (asked_address and not has_date_data):
        line1, landmark, pincode, invalid = extract_address(text)
        if invalid is None and bad_pins:
            invalid = bad_pins[-1]
        if pincode is None and valid_pins:
            pincode = valid_pins[-1]
        if asking == "ask_landmark" and landmark is None and line1 is None and pincode is None:
            # Answer to "any landmark nearby?": the whole message is the landmark unless it's a "no".
            cleaned = _clean(light(text))
            if cleaned and normalize_text(cleaned) not in _NONE_WORDS:
                landmark = cleaned
        _, known = _strip_prefaces(light(text))
        # Certain when the message carries its own evidence of being an address: a line1 plus a
        # pincode (valid, or invalid-and-to-be-rejected) plus at least one address cue. The cue is
        # what keeps "call me at 6 pm, 560038 is my area" uncertain: a number alone proves nothing.
        cue = bool(
            known
            or address_cue
            or landmark_marked
            or landmark
            or _HOUSE_NO.search(text)
            or _PIN_AFTER_WORD.search(light(text))
        )
        self_evident = bool(line1 and (pincode or invalid) and cue)
        # Or we asked for address fields and the message fills one we were missing, with no date
        # talk muddying it. The free-text "whole message is the landmark" guess above stays uncertain.
        c = conv.collected
        fills_missing = (
            (line1 and not c.line1)
            or (landmark and not c.landmark and asking != "ask_landmark")
            or ((pincode or invalid) and not c.pincode)
            or (asking == "ask_landmark" and landmark and _LM_SUFFIX.search(light(text)))
        )
        awaited = asked_address and not has_date_data and bool(fills_missing)
        pin_only = line1 is None and landmark is None and (pincode or invalid) and c.line1
        certain = bool(self_evident or awaited or pin_only)
        if line1 or landmark or pincode or invalid or asked_address:
            return result(
                Intent.ADDRESS,
                certain,
                line1=line1,
                landmark=landmark,
                pincode=pincode,
                invalid_pincode=invalid,
            )

    # 9-10. date/slot vs off-topic. Off-topic hints win only when nothing ties the message to the
    # delivery: "Aaj match kaun jeeta?" has "aaj" (today) but no slot and no delivery verb.
    delivery_cue = lx.contains_any(norm, lx.DELIVERY_CUES)
    off_hint = lx.contains_any(norm, lx.OFF_TOPIC_HINTS)
    if off_hint and not delivery_cue and slot is None:
        return result(Intent.OFF_TOPIC, True, spans={"phrase": off_hint})

    collecting_date = asking in _COLLECTING_DATE or conv.pending_action == "reattempt"
    if has_date_data and (slot is not None or slot_amb or delivery_cue or collecting_date):
        have_date = offset is not None or conv.collected.date is not None
        have_slot = slot is not None or conv.collected.slot is not None
        certain = not offset_amb and not slot_amb and have_date and have_slot
        return result(Intent.RESCHEDULE, certain, day_offset=offset, slot=slot)

    if "?" in text and not delivery_cue:
        return result(Intent.OFF_TOPIC, False)
    return result(Intent.UNCLEAR, False)
