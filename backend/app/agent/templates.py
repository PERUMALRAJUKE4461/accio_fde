"""Every customer-facing sentence the agent can send, in en / hinglish / hi / ta.

Design rules (test-enforced in tests/agent/test_templates.py):
- Same {placeholders} in every language of a template, so any language renders with the same params.
- Every confirm_* (and date_sunday_offer) ends with a yes/no question, because the pilot customers
  answer "Yes, correct" / "Haan sahi hai" / "हाँ, सही है" / "ஆம், சரி".
- No promise words in ANY template (refund, discount, free, waive, off, छूट, मुफ्त, இலவசம்…).
  no_promise declines without naming the thing asked for. WHY: the Module 6 outbound guard can then
  block every promise word with zero exceptions; our own templates never trip it.
- No URLs: the payment link comes from the TMS/brand, we never make one up.

# REVIEW: native speaker check (hi, ta and hinglish strings below are my drafts)
"""

from datetime import date

_HI = "Hi, Dellivery here about your {brand} order ({awb})."
_HL = "Namaste, Dellivery se, aapke {brand} order ({awb}) ke baare mein."
_HH = "नमस्ते, Dellivery से आपके {brand} ऑर्डर ({awb}) के बारे में।"
_HT = "வணக்கம், உங்கள் {brand} ஆர்டர் ({awb}) பற்றி Dellivery-இலிருந்து."

TEMPLATES: dict[str, dict[str, str]] = {
    # ---------------- openings (one per reason_code / courier_remark) ----------------
    "opening_not_reachable": {
        "en": _HI + " Our courier couldn't reach you. When should we come again? Pick a day (today to 3 days"
        " ahead, not Sunday) and morning, afternoon or evening.",
        "hinglish": _HL + " Courier aap tak nahi pahunch paaya. Dobara kab aayein? Din batayiye (aaj se 3 din"
        " tak, Sunday nahi) aur subah, dopahar ya shaam.",
        "hi": _HH + " कूरियर आप तक नहीं पहुँच पाया। दोबारा कब आएँ? दिन बताइए (आज से 3 दिन तक, रविवार नहीं)"
        " और सुबह, दोपहर या शाम।",
        "ta": _HT + " கூரியர் உங்களைத் தொடர்பு கொள்ள முடியவில்லை. மீண்டும் எப்போது வரலாம்? ஒரு நாள் (இன்று"
        " முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் காலை, மதியம் அல்லது மாலை சொல்லுங்கள்.",
    },
    "opening_future_delivery": {
        "en": _HI + " You asked for a later delivery. Which day (today to 3 days ahead, not Sunday) and slot"
        " (morning, afternoon or evening) suits you?",
        "hinglish": _HL + " Aapne baad mein delivery maangi thi. Kaunsa din (aaj se 3 din tak, Sunday nahi)"
        " aur time (subah, dopahar ya shaam) theek rahega?",
        "hi": _HH + " आपने बाद में डिलीवरी माँगी थी। कौन सा दिन (आज से 3 दिन तक, रविवार नहीं) और समय (सुबह,"
        " दोपहर या शाम) ठीक रहेगा?",
        "ta": _HT + " நீங்கள் பின்னர் டெலிவரி கேட்டீர்கள். எந்த நாள் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு"
        " தவிர) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) வசதி?",
    },
    "opening_address_pincode": {
        "en": _HI + " The pincode on your address doesn't match. Please send your full address with the"
        " correct 6-digit pincode.",
        "hinglish": _HL + " Address ka pincode match nahi ho raha. Kripya poora address sahi 6-digit pincode"
        " ke saath bhejiye.",
        "hi": _HH + " पते का पिनकोड मेल नहीं खा रहा। कृपया पूरा पता सही 6 अंकों के पिनकोड के साथ भेजिए।",
        "ta": _HT + " முகவரியில் உள்ள பின்கோடு பொருந்தவில்லை. சரியான 6 இலக்க பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "opening_address_house": {
        "en": _HI + " The house/flat number is missing. Please send the full address with house number, a"
        " nearby landmark and pincode.",
        "hinglish": _HL + " Ghar/flat number missing hai. Kripya poora address bhejiye: ghar number, paas ka"
        " landmark aur pincode.",
        "hi": _HH + " मकान/फ्लैट नंबर नहीं है। कृपया पूरा पता भेजिए: मकान नंबर, पास का लैंडमार्क और पिनकोड।",
        "ta": _HT + " வீடு/பிளாட் எண் இல்லை. வீட்டு எண், அருகிலுள்ள அடையாளம் மற்றும் பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "opening_address_landmark": {
        "en": _HI + " Our courier couldn't find the place. Please share a nearby landmark and your full"
        " address with pincode.",
        "hinglish": _HL + " Courier ko jagah nahi mili. Kripya paas ka landmark aur pincode ke saath poora"
        " address bhejiye.",
        "hi": _HH + " कूरियर को जगह नहीं मिली। कृपया पास का लैंडमार्क और पिनकोड के साथ पूरा पता भेजिए।",
        "ta": _HT + " கூரியருக்கு இடம் கிடைக்கவில்லை. அருகிலுள்ள அடையாளம் மற்றும் பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "opening_refused_door": {
        "en": _HI + " The parcel was refused at the door. Do you still want it? If yes, tell us a day and"
        " slot; if not, we'll return it.",
        "hinglish": _HL + " Parcel darwaze par mana kar diya gaya tha. Kya aapko abhi bhi chahiye? Haan to"
        " din aur time batayiye, nahi to hum wapas bhej denge.",
        "hi": _HH + " पार्सल दरवाज़े पर लेने से मना किया गया। क्या आपको अब भी चाहिए? हाँ तो दिन और समय"
        " बताइए, नहीं तो हम इसे वापस भेज देंगे।",
        "ta": _HT + " பார்சல் வாசலில் மறுக்கப்பட்டது. இன்னும் வேண்டுமா? ஆம் என்றால் நாள் மற்றும் நேரம்"
        " சொல்லுங்கள்; இல்லையென்றால் திருப்பி அனுப்புவோம்.",
    },
    "opening_not_ordered": {
        "en": _HI + " The courier noted you didn't order this. Sometimes a family member orders for you. Do"
        " you want it delivered, or should we return it?",
        "hinglish": _HL + " Courier ne likha ki aapne yeh order nahi kiya. Kabhi kabhi ghar ka koi aur order"
        " karta hai. Delivery chahiye ya wapas bhej dein?",
        "hi": _HH + " कूरियर ने लिखा कि आपने यह ऑर्डर नहीं किया। कभी-कभी परिवार का कोई और ऑर्डर करता है।"
        " डिलीवरी चाहिए या वापस भेज दें?",
        "ta": _HT + " நீங்கள் இதை ஆர்டர் செய்யவில்லை என்று கூரியர் குறிப்பிட்டார். சில நேரம் குடும்பத்தில்"
        " ஒருவர் ஆர்டர் செய்திருக்கலாம். டெலிவரி வேண்டுமா, அல்லது திருப்பி அனுப்பவா?",
    },
    "opening_cod_not_ready": {
        "en": _HI + " Cash wasn't ready at delivery. Would you like to pay online instead? We'll send a payment"
        " link. Or tell us a later day and slot.",
        "hinglish": _HL + " Delivery ke time cash ready nahi tha. Kya aap online pay karna chahenge? Hum"
        " payment link bhejenge. Ya koi baad ka din aur time batayiye.",
        "hi": _HH + " डिलीवरी के समय नकद तैयार नहीं था। क्या आप ऑनलाइन भुगतान करना चाहेंगे? हम भुगतान लिंक"
        " भेजेंगे। या बाद का कोई दिन और समय बताइए।",
        "ta": _HT + " டெலிவரி நேரத்தில் பணம் தயாராக இல்லை. ஆன்லைனில் செலுத்த விரும்புகிறீர்களா? கட்டண"
        " இணைப்பை அனுப்புவோம். அல்லது பின்னர் ஒரு நாள் மற்றும் நேரம் சொல்லுங்கள்.",
    },
    # Used when the brand doesn't allow switching to prepaid: offer only a later slot.
    "opening_cod_later_slot": {
        "en": _HI + " Cash wasn't ready at delivery. Which day (today to 3 days ahead, not Sunday) and slot"
        " (morning, afternoon or evening) should we come with it?",
        "hinglish": _HL + " Delivery ke time cash ready nahi tha. Kaunsa din (aaj se 3 din tak, Sunday nahi)"
        " aur time (subah, dopahar ya shaam) par aayein?",
        "hi": _HH + " डिलीवरी के समय नकद तैयार नहीं था। किस दिन (आज से 3 दिन तक, रविवार नहीं) और किस समय"
        " (सुबह, दोपहर या शाम) आएँ?",
        "ta": _HT + " டெலிவரி நேரத்தில் பணம் தயாராக இல்லை. எந்த நாள் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு"
        " தவிர) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) வரலாம்?",
    },
    # Re-ask after a refused-at-door / not-ordered opening.
    "ask_keep_or_return": {
        "en": "Do you want the parcel delivered, or should we return it?",
        "hinglish": "Parcel ki delivery chahiye, ya hum ise wapas bhej dein?",
        "hi": "क्या पार्सल की डिलीवरी चाहिए, या हम इसे वापस भेज दें?",
        "ta": "பார்சல் டெலிவரி வேண்டுமா, அல்லது திருப்பி அனுப்பவா?",
    },
    # ---------------- reattempt ----------------
    "ask_date_and_slot": {
        "en": "Which day (today to 3 days ahead, not Sunday) and which slot: morning, afternoon or evening?",
        "hinglish": "Kaunsa din (aaj se 3 din tak, Sunday nahi) aur kaunsa time: subah, dopahar ya shaam?",
        "hi": "कौन सा दिन (आज से 3 दिन तक, रविवार नहीं) और कौन सा समय: सुबह, दोपहर या शाम?",
        "ta": "எந்த நாள் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர), எந்த நேரம்: காலை, மதியம் அல்லது மாலை?",
    },
    "ask_slot": {
        "en": "Which slot on {date}: morning, afternoon or evening?",
        "hinglish": "{date} ko kaunsa time: subah, dopahar ya shaam?",
        "hi": "{date} को कौन सा समय: सुबह, दोपहर या शाम?",
        "ta": "{date} அன்று எந்த நேரம்: காலை, மதியம் அல்லது மாலை?",
    },
    "ask_date": {
        "en": "Which day should we come for the {slot} slot? Today to 3 days ahead, not Sunday.",
        "hinglish": "{slot} ke liye kaunsa din? Aaj se 3 din tak, Sunday nahi.",
        "hi": "{slot} के लिए कौन सा दिन? आज से 3 दिन तक, रविवार नहीं।",
        "ta": "{slot} நேரத்திற்கு எந்த நாள்? இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர.",
    },
    "date_sunday_offer": {
        "en": "{orig_date} is a Sunday and we don't deliver on Sundays. Shall we come on {date}, {slot} instead?",
        "hinglish": "{orig_date} Sunday hai, Sunday ko delivery nahi hoti. Kya hum {date}, {slot} aa jayein?",
        "hi": "{orig_date} रविवार है, रविवार को डिलीवरी नहीं होती। क्या हम {date}, {slot} आ जाएँ?",
        "ta": "{orig_date} ஞாயிறு, ஞாயிறன்று டெலிவரி இல்லை. அதற்கு பதில் {date}, {slot} வரலாமா?",
    },
    "date_sunday_ask_slot": {
        "en": "{orig_date} is a Sunday and we don't deliver on Sundays. We can come on {date}. Which slot:"
        " morning, afternoon or evening?",
        "hinglish": "{orig_date} Sunday hai, Sunday ko delivery nahi hoti. Hum {date} ko aa sakte hain."
        " Kaunsa time: subah, dopahar ya shaam?",
        "hi": "{orig_date} रविवार है, रविवार को डिलीवरी नहीं होती। हम {date} को आ सकते हैं। कौन सा समय: सुबह, दोपहर या शाम?",
        "ta": "{orig_date} ஞாயிறு, ஞாயிறன்று டெலிவரி இல்லை. நாங்கள் {date} அன்று வரலாம். எந்த நேரம்: காலை, மதியம் அல்லது மாலை?",
    },
    "date_out_of_window": {
        "en": "We can re-deliver only within the next 3 days, not on Sunday: {dates}. Which day works?",
        "hinglish": "Hum sirf agle 3 din mein (Sunday nahi) dobara aa sakte hain: {dates}. Kaunsa din theek hai?",
        "hi": "हम सिर्फ़ अगले 3 दिनों में (रविवार नहीं) दोबारा आ सकते हैं: {dates}। कौन सा दिन ठीक है?",
        "ta": "அடுத்த 3 நாட்களுக்குள் மட்டுமே (ஞாயிறு தவிர) மீண்டும் வர முடியும்: {dates}. எந்த நாள் வசதி?",
    },
    "confirm_reattempt": {
        "en": "Confirming: re-delivery on {date}, {slot}. Shall I book it?",
        "hinglish": "Confirm kar raha hoon: dobara delivery {date}, {slot}. Book kar doon?",
        "hi": "पुष्टि: दोबारा डिलीवरी {date}, {slot}। बुक कर दूँ?",
        "ta": "உறுதிப்படுத்துகிறேன்: மீண்டும் டெலிவரி {date}, {slot}. பதிவு செய்யவா?",
    },
    "done_reattempt": {
        "en": "Done! Your delivery is booked for {date}, {slot}.",
        "hinglish": "Ho gaya! Aapki delivery {date}, {slot} ke liye book hai.",
        "hi": "हो गया! आपकी डिलीवरी {date}, {slot} के लिए बुक है।",
        "ta": "முடிந்தது! உங்கள் டெலிவரி {date}, {slot} பதிவு செய்யப்பட்டது.",
    },
    # ---------------- address ----------------
    "ask_full_address": {
        "en": "Please send your full address: house/flat number, street and area, and the 6-digit pincode.",
        "hinglish": "Kripya poora address bhejiye: ghar/flat number, gali aur area, aur 6-digit pincode.",
        "hi": "कृपया पूरा पता भेजिए: मकान/फ्लैट नंबर, गली और इलाका, और 6 अंकों का पिनकोड।",
        "ta": "முழு முகவரியை அனுப்புங்கள்: வீடு/பிளாட் எண், தெரு மற்றும் பகுதி, 6 இலக்க பின்கோடு.",
    },
    "ask_landmark": {
        "en": "Thanks. Is there a landmark near your place, like a shop, temple or school?",
        "hinglish": "Shukriya. Aapke ghar ke paas koi landmark hai, jaise dukaan, mandir ya school?",
        "hi": "धन्यवाद। आपके घर के पास कोई लैंडमार्क है, जैसे दुकान, मंदिर या स्कूल?",
        "ta": "நன்றி. உங்கள் வீட்டருகே கடை, கோயில் அல்லது பள்ளி போன்ற அடையாளம் ஏதேனும் உள்ளதா?",
    },
    "ask_pincode": {
        "en": "Please send the 6-digit pincode for this address.",
        "hinglish": "Is address ka 6-digit pincode bhejiye.",
        "hi": "इस पते का 6 अंकों का पिनकोड भेजिए।",
        "ta": "இந்த முகவரியின் 6 இலக்க பின்கோடை அனுப்புங்கள்.",
    },
    "pincode_invalid_format": {
        "en": "{pincode} doesn't look like a valid pincode; it should have 6 digits. Please send the correct pincode.",
        "hinglish": "{pincode} sahi pincode nahi lag raha, pincode 6 digit ka hota hai. Kripya sahi pincode bhejiye.",
        "hi": "{pincode} सही पिनकोड नहीं लग रहा, पिनकोड 6 अंकों का होता है। कृपया सही पिनकोड भेजिए।",
        "ta": "{pincode} சரியான பின்கோடு போல் இல்லை; பின்கோடில் 6 இலக்கங்கள் இருக்கும். சரியான பின்கோடை அனுப்புங்கள்.",
    },
    "pincode_unserviceable": {
        "en": "Sorry, we can't deliver to pincode {pincode}. Please check it and send the correct pincode.",
        "hinglish": "Maaf kijiye, pincode {pincode} par delivery nahi hoti. Kripya check karke sahi pincode bhejiye.",
        "hi": "माफ़ कीजिए, पिनकोड {pincode} पर डिलीवरी नहीं होती। कृपया जाँच कर सही पिनकोड भेजिए।",
        "ta": "மன்னிக்கவும், பின்கோடு {pincode}-க்கு டெலிவரி இல்லை. சரிபார்த்து சரியான பின்கோடை அனுப்புங்கள்.",
    },
    "confirm_address": {
        "en": "Confirming the new address: {address}. Is this correct?",
        "hinglish": "Naya address confirm kar raha hoon: {address}. Kya yeh sahi hai?",
        "hi": "नया पता: {address}। क्या यह सही है?",
        "ta": "புதிய முகவரி: {address}. இது சரியா?",
    },
    "done_address": {
        "en": "Done! Your address is updated to {address}. The courier will use it on the next attempt.",
        "hinglish": "Ho gaya! Aapka address {address} update ho gaya. Courier agli baar isi par aayega.",
        "hi": "हो गया! आपका पता {address} अपडेट हो गया। कूरियर अगली बार इसी पते पर आएगा।",
        "ta": "முடிந்தது! உங்கள் முகவரி {address} என புதுப்பிக்கப்பட்டது. அடுத்த முறை கூரியர் இங்கு வருவார்.",
    },
    # ---------------- prepaid ----------------
    "offer_prepaid": {
        "en": "You can pay online instead of cash. Would you like to switch to online payment?",
        "hinglish": "Aap cash ki jagah online pay kar sakte hain. Kya online payment par switch karein?",
        "hi": "आप नकद की जगह ऑनलाइन भुगतान कर सकते हैं। क्या ऑनलाइन भुगतान पर बदल दें?",
        "ta": "பணத்திற்குப் பதிலாக ஆன்லைனில் செலுத்தலாம். ஆன்லைன் கட்டணத்திற்கு மாற்றவா?",
    },
    "confirm_prepaid": {
        "en": "Confirming: switch this order from cash on delivery to online payment. Shall I go ahead?",
        "hinglish": "Confirm kar raha hoon: is order ko cash on delivery se online payment par badal doon?",
        "hi": "पुष्टि: इस ऑर्डर को कैश ऑन डिलीवरी से ऑनलाइन भुगतान पर बदल दूँ?",
        "ta": "உறுதிப்படுத்துகிறேன்: இந்த ஆர்டரை கேஷ் ஆன் டெலிவரியிலிருந்து ஆன்லைன் கட்டணத்திற்கு மாற்றவா?",
    },
    "done_prepaid": {
        "en": "Done! Your order is switched to online payment. You'll get the payment link from Dellivery /"
        " {brand} shortly.",
        "hinglish": "Ho gaya! Order online payment par switch ho gaya. Payment link jaldi Dellivery / {brand}"
        " se aayega.",
        "hi": "हो गया! ऑर्डर ऑनलाइन भुगतान पर बदल गया। भुगतान लिंक जल्द ही Dellivery / {brand} से आएगा।",
        "ta": "முடிந்தது! ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டது. கட்டண இணைப்பு விரைவில் Dellivery / {brand}-இடமிருந்து வரும்.",
    },
    # ---------------- rto ----------------
    "confirm_rto": {
        "en": "Understood. Shall we cancel the delivery and return the parcel to {brand}?",
        "hinglish": "Samajh gaya. Kya delivery cancel karke parcel {brand} ko wapas bhej dein?",
        "hi": "समझ गया। क्या डिलीवरी रद्द करके पार्सल {brand} को वापस भेज दें?",
        "ta": "புரிந்தது. டெலிவரியை ரத்து செய்து பார்சலை {brand}-க்கு திருப்பி அனுப்பவா?",
    },
    "confirm_rto_not_ordered": {
        "en": "Sometimes a family member places an order for you. If you're sure it isn't yours, we'll return"
        " it to {brand}. Shall we go ahead?",
        "hinglish": "Kabhi kabhi ghar ka koi aur order kar deta hai. Agar aapko pakka yakeen hai, to hum ise"
        " {brand} ko wapas bhej denge. Aage badhein?",
        "hi": "कभी-कभी परिवार का कोई और ऑर्डर कर देता है। अगर आपको पक्का यकीन है, तो हम इसे {brand} को वापस भेज देंगे। आगे बढ़ें?",
        "ta": "சில நேரம் குடும்பத்தில் ஒருவர் ஆர்டர் செய்திருக்கலாம். உங்களுடையது இல்லை என்று உறுதியாக"
        " இருந்தால், {brand}-க்கு திருப்பி அனுப்புவோம். தொடரலாமா?",
    },
    "done_rto": {
        "en": "Done. The parcel will be returned to {brand}. Thank you.",
        "hinglish": "Ho gaya. Parcel {brand} ko wapas bhej diya jayega. Shukriya.",
        "hi": "हो गया। पार्सल {brand} को वापस भेज दिया जाएगा। धन्यवाद।",
        "ta": "முடிந்தது. பார்சல் {brand}-க்கு திருப்பி அனுப்பப்படும். நன்றி.",
    },
    # ---------------- guard rails ----------------
    "no_promise": {
        "en": "I can't change the price or terms of this order, but I can arrange a new delivery or return it."
        " Which would you like?",
        "hinglish": "Main is order ki keemat ya sharten nahi badal sakta, lekin nayi delivery ya wapsi karwa"
        " sakta hoon. Aap kya chahenge?",
        "hi": "मैं इस ऑर्डर की कीमत या शर्तें नहीं बदल सकता, लेकिन नई डिलीवरी या वापसी करवा सकता हूँ। आप क्या चाहेंगे?",
        "ta": "இந்த ஆர்டரின் விலை அல்லது நிபந்தனைகளை என்னால் மாற்ற முடியாது, ஆனால் புதிய டெலிவரி அல்லது"
        " திருப்பி அனுப்புதல் ஏற்பாடு செய்யலாம். எது வேண்டும்?",
    },
    "redirect": {
        "en": "I can only help with your {brand} delivery here. {question}",
        "hinglish": "Main yahan sirf aapki {brand} delivery mein madad kar sakta hoon. {question}",
        "hi": "मैं यहाँ सिर्फ़ आपकी {brand} डिलीवरी में मदद कर सकता हूँ। {question}",
        "ta": "இங்கு உங்கள் {brand} டெலிவரிக்கு மட்டுமே உதவ முடியும். {question}",
    },
    "abuse_close": {
        "en": "Sorry for the trouble. I'll stop here. If you need help, please contact {ops_contact}.",
        "hinglish": "Pareshani ke liye maaf kijiye. Main yahin rukta hoon. Madad chahiye to {ops_contact} se"
        " sampark karein.",
        "hi": "परेशानी के लिए माफ़ कीजिए। मैं यहीं रुकता हूँ। मदद चाहिए तो {ops_contact} से संपर्क करें।",
        "ta": "சிரமத்திற்கு மன்னிக்கவும். இத்துடன் நிறுத்துகிறேன். உதவி தேவைப்பட்டால் {ops_contact}-ஐ தொடர்பு கொள்ளுங்கள்.",
    },
    "optout_ack": {
        "en": "Okay, you won't get any more messages from us about this order.",
        "hinglish": "Theek hai, is order ke baare mein aapko ab koi message nahi aayega.",
        "hi": "ठीक है, इस ऑर्डर के बारे में आपको अब कोई संदेश नहीं आएगा।",
        "ta": "சரி, இந்த ஆர்டர் பற்றி இனி உங்களுக்கு செய்திகள் வராது.",
    },
    "reminder": {
        "en": "Just checking in about your {brand} delivery. {question}",
        "hinglish": "Aapki {brand} delivery ke baare mein yaad dila rahe hain. {question}",
        "hi": "आपकी {brand} डिलीवरी के बारे में याद दिला रहे हैं। {question}",
        "ta": "உங்கள் {brand} டெலிவரி பற்றி நினைவூட்டுகிறோம். {question}",
    },
    "handoff_no_reply": {
        "en": "I've passed your request to our delivery team. They'll get back to you.",
        "hinglish": "Maine aapki baat hamari delivery team ko de di hai. Woh aapse sampark karenge.",
        "hi": "मैंने आपकी बात हमारी डिलीवरी टीम को दे दी है। वे आपसे संपर्क करेंगे।",
        "ta": "உங்கள் கோரிக்கையை எங்கள் டெலிவரி குழுவிடம் கொடுத்துள்ளேன். அவர்கள் உங்களைத் தொடர்பு கொள்வார்கள்.",
    },
    "write_failed_handoff": {
        "en": "Sorry, something went wrong while updating your order. Our team will take it from here and contact you.",
        "hinglish": "Maaf kijiye, order update karte waqt dikkat aayi. Hamari team ise dekhegi aur aapse"
        " sampark karegi.",
        "hi": "माफ़ कीजिए, ऑर्डर अपडेट करते समय दिक्कत आई। हमारी टीम इसे देखेगी और आपसे संपर्क करेगी।",
        "ta": "மன்னிக்கவும், ஆர்டரைப் புதுப்பிக்கும்போது பிழை ஏற்பட்டது. எங்கள் குழு இதைக் கவனித்து உங்களைத் தொடர்பு கொள்ளும்.",
    },
    "unclear": {
        "en": "Sorry, I didn't get that. {question}",
        "hinglish": "Maaf kijiye, samajh nahi aaya. {question}",
        "hi": "माफ़ कीजिए, समझ नहीं आया। {question}",
        "ta": "மன்னிக்கவும், புரியவில்லை. {question}",
    },
    "already_resolved": {
        "en": "Your request is already done. For anything else, please contact {ops_contact}.",
        "hinglish": "Aapka request ho chuka hai. Aur kuch ho to {ops_contact} se sampark karein.",
        "hi": "आपका अनुरोध पूरा हो चुका है। और कुछ हो तो {ops_contact} से संपर्क करें।",
        "ta": "உங்கள் கோரிக்கை ஏற்கனவே முடிந்தது. வேறு ஏதேனும் இருந்தால் {ops_contact}-ஐ தொடர்பு கொள்ளுங்கள்.",
    },
    "ask_what_to_change": {
        "en": "No problem. What would you like to change?",
        "hinglish": "Koi baat nahi. Aap kya badalna chahenge?",
        "hi": "कोई बात नहीं। आप क्या बदलना चाहेंगे?",
        "ta": "பரவாயில்லை. எதை மாற்ற விரும்புகிறீர்கள்?",
    },
    # ---------------- shell (Module 4B) ----------------
    "write_pending": {
        "en": "We're confirming this with the courier. You'll get a message here shortly.",
        "hinglish": "Hum courier ke saath confirm kar rahe hain. Thodi der mein aapko yahin message milega.",
        "hi": "हम कूरियर के साथ इसकी पुष्टि कर रहे हैं। थोड़ी देर में आपको यहीं संदेश मिलेगा।",
        "ta": "இதை கூரியருடன் உறுதிசெய்கிறோம். விரைவில் இங்கே உங்களுக்கு செய்தி வரும்.",
    },
    "ask_stop_confirm": {
        "en": "Reply STOP if you don't want any more messages about this delivery.",
        "hinglish": "Agar aapko is delivery ke baare mein aur messages nahi chahiye, to STOP likhkar bhejiye.",
        "hi": "अगर आप इस डिलीवरी के बारे में और संदेश नहीं चाहते, तो STOP लिखकर भेजिए।",
        "ta": "இந்த டெலிவரி பற்றி மேலும் செய்திகள் வேண்டாம் என்றால் STOP என்று பதில் அனுப்புங்கள்.",
    },
    # Sent instead of any agent reply the outbound guard blocks (that would be a template bug).
    "handoff_ops": {
        "en": "I've passed this to our delivery team. They'll reply to you here.",
        "hinglish": "Maine yeh hamari delivery team ko de diya hai. Woh aapko yahin jawab denge.",
        "hi": "मैंने यह हमारी डिलीवरी टीम को भेज दिया है। वे आपको यहीं जवाब देंगे।",
        "ta": "இதை எங்கள் டெலிவரி குழுவிடம் அனுப்பியுள்ளேன். அவர்கள் இங்கே உங்களுக்கு பதில் அளிப்பார்கள்.",
    },
    "human_takeover_notice": {
        "en": "A member of our delivery team will reply to you now.",
        "hinglish": "Ab hamari delivery team ka ek sadasya aapko jawab dega.",
        "hi": "अब हमारी डिलीवरी टीम का एक सदस्य आपको जवाब देगा।",
        "ta": "இப்போது எங்கள் டெலிவரி குழுவைச் சேர்ந்த ஒருவர் உங்களுக்குப் பதிலளிப்பார்.",
    },
}

# ---------------- dates, slots, addresses ----------------
_WEEKDAYS = {
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hinglish": ["Somvaar", "Mangalvaar", "Budhvaar", "Guruvaar", "Shukravaar", "Shanivaar", "Ravivaar"],
    "hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
    "ta": ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"],
}
_MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MONTHS = {
    "en": _MONTHS_EN,
    "hinglish": _MONTHS_EN,
    "hi": ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "ta": [
        "ஜனவரி",
        "பிப்ரவரி",
        "மார்ச்",
        "ஏப்ரல்",
        "மே",
        "ஜூன்",
        "ஜூலை",
        "ஆகஸ்ட்",
        "செப்டம்பர்",
        "அக்டோபர்",
        "நவம்பர்",
        "டிசம்பர்",
    ],
}
_SLOTS = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}
_NEAR = {"en": "near {}", "hinglish": "{} ke paas", "hi": "{} के पास", "ta": "{} அருகில்"}


def format_date(d: date, lang: str) -> str:
    """Weekday + day + month, e.g. Fri, 25 Dec / शुक्रवार, 25 दिसंबर. The weekday is shown on
    purpose: "kal" can mean yesterday in Hindi; an absolute day lets the customer catch mistakes."""
    return f"{_WEEKDAYS[lang][d.weekday()]}, {d.day} {_MONTHS[lang][d.month - 1]}"


def format_slot(slot: str, lang: str) -> str:
    return _SLOTS[lang][slot]


def format_address(line1: str | None, landmark: str | None, pincode: str | None, lang: str) -> str:
    parts = [p for p in (line1, _NEAR[lang].format(landmark) if landmark else None, pincode) if p]
    return ", ".join(parts)


# ---------------- brand tone: formal variants ----------------
# The TEMPLATES above are the "friendly" (default) tone. A brand configured "formal" gets these
# instead, for the openings, confirmations, done messages, abuse_close and no_promise. Same
# placeholders, same rules (confirm_* end with "?", no promise words, no URLs): test-enforced.
# REVIEW: native speaker (formal hinglish / hi / ta)
_FORMAL_GREETING = {
    "en": "Good day. This is Dellivery, writing regarding your {brand} order ({awb}).",
    "hinglish": "Namaskar ji. Dellivery ki taraf se, aapke {brand} order ({awb}) ke sambandh mein.",
    "hi": "नमस्कार जी। Dellivery की ओर से, आपके {brand} ऑर्डर ({awb}) के संबंध में।",
    "ta": "வணக்கம். தங்கள் {brand} ஆர்டர் ({awb}) தொடர்பாக Dellivery-இலிருந்து தொடர்பு கொள்கிறோம்.",
}
_FRIENDLY_GREETING = {"en": _HI, "hinglish": _HL, "hi": _HH, "ta": _HT}


def _formal_opening(tid: str) -> dict[str, str]:
    """Same body as the friendly opening, behind the respectful greeting."""
    return {
        lang: _FORMAL_GREETING[lang] + text.removeprefix(_FRIENDLY_GREETING[lang])
        for lang, text in TEMPLATES[tid].items()
    }


FORMAL: dict[str, dict[str, str]] = {tid: _formal_opening(tid) for tid in TEMPLATES if tid.startswith("opening_")}
FORMAL |= {
    "confirm_reattempt": {
        "en": "Kindly confirm: re-delivery on {date}, {slot}. May we book it?",
        "hinglish": "Kripya confirm kijiye ji: dobara delivery {date}, {slot}. Kya hum book kar dein?",
        "hi": "कृपया पुष्टि करें जी: दोबारा डिलीवरी {date}, {slot}। क्या हम बुक कर दें?",
        "ta": "தயவுசெய்து உறுதிப்படுத்துங்கள்: மீண்டும் டெலிவரி {date}, {slot}. நாங்கள் பதிவு செய்யலாமா?",
    },
    "done_reattempt": {
        "en": "Thank you. Your delivery has been booked for {date}, {slot}.",
        "hinglish": "Dhanyavaad ji. Aapki delivery {date}, {slot} ke liye book kar di gayi hai.",
        "hi": "धन्यवाद जी। आपकी डिलीवरी {date}, {slot} के लिए बुक कर दी गई है।",
        "ta": "நன்றி. தங்கள் டெலிவரி {date}, {slot} பதிவு செய்யப்பட்டுள்ளது.",
    },
    "confirm_address": {
        "en": "Kindly confirm the new address: {address}. Is this correct?",
        "hinglish": "Kripya naya address confirm kijiye ji: {address}. Kya yeh sahi hai?",
        "hi": "कृपया नए पते की पुष्टि करें जी: {address}। क्या यह सही है?",
        "ta": "தயவுசெய்து புதிய முகவரியை உறுதிப்படுத்துங்கள்: {address}. இது சரியா?",
    },
    "done_address": {
        "en": "Thank you. Your address has been updated to {address}. The courier will use it on the next attempt.",
        "hinglish": "Dhanyavaad ji. Aapka address {address} update kar diya gaya hai. Courier agli baar isi par"
        " aayega.",
        "hi": "धन्यवाद जी। आपका पता {address} अपडेट कर दिया गया है। कूरियर अगली बार इसी पते पर आएगा।",
        "ta": "நன்றி. தங்கள் முகவரி {address} என புதுப்பிக்கப்பட்டுள்ளது. அடுத்த முறை கூரியர் இங்கு வருவார்.",
    },
    "confirm_prepaid": {
        "en": "Kindly confirm: may we switch this order from cash on delivery to online payment?",
        "hinglish": "Kripya confirm kijiye ji: kya hum is order ko cash on delivery se online payment par badal dein?",
        "hi": "कृपया पुष्टि करें जी: क्या हम इस ऑर्डर को कैश ऑन डिलीवरी से ऑनलाइन भुगतान पर बदल दें?",
        "ta": "தயவுசெய்து உறுதிப்படுத்துங்கள்: இந்த ஆர்டரை கேஷ் ஆன் டெலிவரியிலிருந்து ஆன்லைன் கட்டணத்திற்கு மாற்றலாமா?",
    },
    "done_prepaid": {
        "en": "Thank you. Your order has been switched to online payment. You will receive the payment link from"
        " Dellivery / {brand} shortly.",
        "hinglish": "Dhanyavaad ji. Order online payment par badal diya gaya hai. Payment link jaldi Dellivery /"
        " {brand} se aayega.",
        "hi": "धन्यवाद जी। ऑर्डर ऑनलाइन भुगतान पर बदल दिया गया है। भुगतान लिंक जल्द ही Dellivery / {brand} से आएगा।",
        "ta": "நன்றி. ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டுள்ளது. கட்டண இணைப்பு விரைவில் Dellivery / {brand}-இடமிருந்து வரும்.",
    },
    "confirm_rto": {
        "en": "Understood. Kindly confirm: may we cancel the delivery and return the parcel to {brand}?",
        "hinglish": "Samajh gaye ji. Kripya confirm kijiye: kya delivery cancel karke parcel {brand} ko wapas"
        " bhej dein?",
        "hi": "समझ गए जी। कृपया पुष्टि करें: क्या डिलीवरी रद्द करके पार्सल {brand} को वापस भेज दें?",
        "ta": "புரிந்தது. தயவுசெய்து உறுதிப்படுத்துங்கள்: டெலிவரியை ரத்து செய்து பார்சலை {brand}-க்கு திருப்பி அனுப்பலாமா?",
    },
    "confirm_rto_not_ordered": {
        "en": "At times a family member places an order on your behalf. If you are certain it is not yours, we"
        " will return it to {brand}. May we proceed?",
        "hinglish": "Kabhi kabhi parivaar ka koi sadasya aapki taraf se order kar deta hai. Agar aapko pakka"
        " yakeen hai, to hum ise {brand} ko wapas bhej denge. Kya hum aage badhein?",
        "hi": "कभी-कभी परिवार का कोई सदस्य आपकी ओर से ऑर्डर कर देता है। यदि आप निश्चित हैं, तो हम इसे {brand} को"
        " वापस भेज देंगे। क्या हम आगे बढ़ें?",
        "ta": "சில நேரங்களில் குடும்ப உறுப்பினர் ஒருவர் தங்கள் சார்பில் ஆர்டர் செய்திருக்கலாம். தங்களுடையது இல்லை"
        " என்று உறுதியாக இருந்தால், {brand}-க்கு திருப்பி அனுப்புவோம். தொடரலாமா?",
    },
    "done_rto": {
        "en": "Thank you. The parcel will be returned to {brand}.",
        "hinglish": "Dhanyavaad ji. Parcel {brand} ko wapas bhej diya jayega.",
        "hi": "धन्यवाद जी। पार्सल {brand} को वापस भेज दिया जाएगा।",
        "ta": "நன்றி. பார்சல் {brand}-க்கு திருப்பி அனுப்பப்படும்.",
    },
    "no_promise": {
        "en": "We regret that the price or terms of this order cannot be changed. We can arrange a new delivery"
        " or a return. Which would you prefer?",
        "hinglish": "Kshama kijiye ji, is order ki keemat ya sharten badli nahi ja saktin. Hum nayi delivery ya"
        " wapsi karwa sakte hain. Aap kya pasand karenge?",
        "hi": "क्षमा करें जी, इस ऑर्डर की कीमत या शर्तें बदली नहीं जा सकतीं। हम नई डिलीवरी या वापसी करवा सकते हैं। आप क्या पसंद करेंगे?",
        "ta": "மன்னிக்கவும், இந்த ஆர்டரின் விலை அல்லது நிபந்தனைகளை மாற்ற இயலாது. புதிய டெலிவரி அல்லது திருப்பி"
        " அனுப்புதல் ஏற்பாடு செய்யலாம். தாங்கள் எதை விரும்புகிறீர்கள்?",
    },
    "abuse_close": {
        "en": "We apologise for the inconvenience. We will end this conversation here. For assistance, kindly"
        " contact {ops_contact}.",
        "hinglish": "Asuvidha ke liye kshama kijiye ji. Hum yeh baatcheet yahin samaapt karte hain. Sahayata ke"
        " liye kripya {ops_contact} se sampark karein.",
        "hi": "असुविधा के लिए क्षमा करें जी। हम यह बातचीत यहीं समाप्त करते हैं। सहायता के लिए कृपया {ops_contact} से संपर्क करें।",
        "ta": "சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் நிறைவு செய்கிறோம். உதவிக்கு தயவுசெய்து"
        " {ops_contact}-ஐ தொடர்பு கொள்ளுங்கள்.",
    },
}
TONES = ("friendly", "formal")


def render(template_id: str, lang: str, params: dict, tone: str = "friendly") -> str:
    """Fill a template in the brand's tone. Unknown language falls back to English and an unknown
    tone / a template with no formal variant falls back to friendly (never crash a reply)."""
    variants = FORMAL.get(template_id) if tone == "formal" else None
    variants = variants or TEMPLATES[template_id]
    return variants.get(lang, variants["en"]).format(**params)
