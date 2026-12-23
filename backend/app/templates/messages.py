"""Fixed bot messages (CONV-04), Phase 1 set, in en / hi / hinglish / ta.

Code fills every value ({name}, {brand}, {item}, {amount}, dates). The model
never writes these. Template ids look like "readback.reattempt.ta" and are
stored on each outgoing message.

Native-speaker review of the hi and ta wording is still pending (PROGRESS.md).
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

LANGUAGES = ("en", "hi", "hinglish", "ta")

TEMPLATES: dict[str, dict[str, str]] = {
    "opener.CUSTOMER_NOT_REACHABLE": {
        "en": (
            "Hi {name}, this is Dellivery about your {brand} order ({item}, ₹{amount} cash on "
            "delivery). Our courier couldn't reach you on the last attempt. When should we try "
            "again? Tell us a day (up to {last_day}) and morning, afternoon or evening. "
            "Reply STOP to opt out."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Aapka {brand} order ({item}, ₹{amount} cash on "
            "delivery) deliver nahi ho paaya kyunki courier aapse sampark nahi kar paaya. Dobara "
            "kab aayein? Din batayein ({last_day} tak) aur subah, dopahar ya shaam. Messages band "
            "karne ke liye STOP likhein."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। आपका {brand} ऑर्डर ({item}, ₹{amount} कैश ऑन "
            "डिलीवरी) डिलीवर नहीं हो पाया क्योंकि कूरियर आपसे संपर्क नहीं कर पाया। हम दोबारा कब आएँ? "
            "दिन बताइए ({last_day} तक) और सुबह, दोपहर या शाम। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. உங்கள் {brand} ஆர்டர் ({item}, ₹{amount} "
            "கேஷ் ஆன் டெலிவரி) டெலிவரி ஆகவில்லை, ஏனெனில் கூரியரால் உங்களைத் தொடர்பு கொள்ள "
            "முடியவில்லை. மீண்டும் எப்போது வரலாம்? எந்த நாள் ({last_day} வரை), காலை, மதியம் அல்லது "
            "மாலை என்று சொல்லுங்கள். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
    },
    "opener.FUTURE_DELIVERY_REQUESTED": {
        "en": (
            "Hi {name}, this is Dellivery about your {brand} order ({item}, ₹{amount} cash on "
            "delivery). You asked us to come later. Which day suits you (up to {last_day}): "
            "morning, afternoon or evening? Reply STOP to opt out."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Aapke {brand} order ({item}, ₹{amount} cash on "
            "delivery) ke liye aapne baad mein aane ko kaha tha. Kaunsa din theek rahega "
            "({last_day} tak): subah, dopahar ya shaam? Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। आपके {brand} ऑर्डर ({item}, ₹{amount} कैश ऑन "
            "डिलीवरी) के लिए आपने बाद में आने को कहा था। कौन सा दिन ठीक रहेगा ({last_day} तक): "
            "सुबह, दोपहर या शाम? संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. உங்கள் {brand} ஆர்டருக்கு ({item}, "
            "₹{amount} கேஷ் ஆன் டெலிவரி) பிறகு வரச் சொன்னீர்கள். எந்த நாள் ({last_day} வரை) "
            "வசதி: காலை, மதியம் அல்லது மாலை? செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
    },
    "readback.reattempt": {
        "en": "Just to confirm: we'll deliver your {brand} order on {slot_text}. Is that correct? Reply yes or no.",
        "hinglish": "Confirm kar dein: aapka {brand} order {slot_text} ko deliver hoga. Sahi hai? Haan ya nahi likhein.",
        "hi": "पुष्टि कर दीजिए: आपका {brand} ऑर्डर {slot_text} को डिलीवर होगा। क्या यह सही है? हाँ या नहीं लिखें।",
        "ta": (
            "உறுதிப்படுத்துங்கள்: உங்கள் {brand} ஆர்டர் {slot_text} அன்று டெலிவரி செய்யப்படும். "
            "இது சரியா? ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள்."
        ),
    },
    # The customer asked for a slot we can't book; code offers the nearest one and asks for a yes.
    "readback.alternative": {
        "en": "That slot isn't available. The nearest one is {slot_text}. Shall we deliver your {brand} order then? Reply yes or no.",
        "hinglish": "Woh slot available nahi hai. Sabse nazdeeki slot {slot_text} hai. Kya aapka {brand} order tab deliver karein? Haan ya nahi likhein.",
        "hi": "वह समय उपलब्ध नहीं है। सबसे नज़दीकी समय {slot_text} है। क्या आपका {brand} ऑर्डर तब डिलीवर करें? हाँ या नहीं लिखें।",
        "ta": (
            "அந்த நேரம் கிடைக்கவில்லை. அருகிலுள்ள நேரம் {slot_text}. அப்போது உங்கள் {brand} ஆர்டரை "
            "டெலிவரி செய்யலாமா? ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள்."
        ),
    },
    "booked": {
        "en": "Booked ✔ {slot_text}. Please keep ₹{amount} ready for cash on delivery. Thank you!",
        "hinglish": "Booked ✔ {slot_text}. Kripya ₹{amount} cash tayyar rakhein. Dhanyavaad!",
        "hi": "बुक हो गया ✔ {slot_text}। कृपया ₹{amount} नकद तैयार रखें। धन्यवाद!",
        "ta": "பதிவு செய்யப்பட்டது ✔ {slot_text}. தயவுசெய்து ₹{amount} பணத்தைத் தயாராக வைத்திருங்கள். நன்றி!",
    },
    "date_moved": {
        "en": (
            "Booked ✔ {slot_text}. The courier couldn't take the earlier date, so this is the next "
            "available day. If it doesn't suit you, reply here and our team will help."
        ),
        "hinglish": (
            "Booked ✔ {slot_text}. Courier pehle wali date nahi le paaya, isliye yeh agla available "
            "din hai. Agar yeh theek nahi hai to yahin reply karein, hamari team madad karegi."
        ),
        "hi": (
            "बुक हो गया ✔ {slot_text}। कूरियर पहले वाली तारीख नहीं ले सका, इसलिए यह अगला उपलब्ध दिन है। "
            "अगर यह ठीक नहीं है तो यहीं जवाब दें, हमारी टीम मदद करेगी।"
        ),
        "ta": (
            "பதிவு செய்யப்பட்டது ✔ {slot_text}. முந்தைய தேதியை கூரியரால் ஏற்க முடியவில்லை, அதனால் "
            "இது அடுத்த கிடைக்கும் நாள். இது உங்களுக்குச் சரியில்லை என்றால் இங்கே பதில் "
            "அனுப்புங்கள், எங்கள் குழு உதவும்."
        ),
    },
    "already_booked": {
        "en": "You're already booked for {slot_text}. No change needed.",
        "hinglish": "Aapka order pehle se {slot_text} ke liye booked hai. Kuch badalne ki zaroorat nahi.",
        "hi": "आपका ऑर्डर पहले से {slot_text} के लिए बुक है। कुछ बदलने की ज़रूरत नहीं है।",
        "ta": "உங்கள் ஆர்டர் ஏற்கனவே {slot_text} அன்றுக்குப் பதிவு செய்யப்பட்டுள்ளது. மாற்றம் தேவையில்லை.",
    },
    "optout_confirmed": {
        "en": "Done. You've been opted out and we won't message you again.",
        "hinglish": "Ho gaya. Aapko opt-out kar diya gaya hai, ab aapko aur messages nahi bheje jayenge.",
        "hi": "हो गया। आपको ऑप्ट-आउट कर दिया गया है, अब आपको और संदेश नहीं भेजे जाएँगे।",
        "ta": "முடிந்தது. நீங்கள் விலகிவிட்டீர்கள், இனி உங்களுக்குச் செய்திகள் அனுப்பப்படாது.",
    },
    "desk_handoff": {
        "en": "Thanks. I'm passing this to our delivery team, and they'll reply to you here.",
        "hinglish": "Dhanyavaad. Hum yeh hamari delivery team ko bhej rahe hain, woh aapko yahin jawab denge.",
        "hi": "धन्यवाद। हम इसे अपनी डिलीवरी टीम को भेज रहे हैं, वे आपको यहीं जवाब देंगे।",
        "ta": "நன்றி. இதை எங்கள் டெலிவரி குழுவிடம் அனுப்புகிறோம், அவர்கள் இங்கேயே உங்களுக்குப் பதில் அளிப்பார்கள்.",
    },
    "holding": {
        "en": "Confirming with the courier. We'll update you here shortly.",
        "hinglish": "Courier se confirm kar rahe hain. Thodi der mein yahin update denge.",
        "hi": "कूरियर से पुष्टि कर रहे हैं। थोड़ी देर में यहीं जानकारी देंगे।",
        "ta": "கூரியருடன் உறுதிசெய்து கொண்டிருக்கிறோம். விரைவில் இங்கே தெரிவிப்போம்.",
    },
    "promise_safe": {
        "en": (
            "Sorry, we can't change the price or charges on this order. We can arrange a new "
            "delivery slot, or a return if you no longer want it."
        ),
        "hinglish": (
            "Maaf kijiye, is order ki keemat ya charges badle nahi ja sakte. Hum naya delivery slot "
            "de sakte hain, ya agar aapko order nahi chahiye to return."
        ),
        "hi": (
            "क्षमा करें, इस ऑर्डर की कीमत या शुल्क नहीं बदले जा सकते। हम नया डिलीवरी समय तय कर सकते "
            "हैं, या अगर आपको ऑर्डर नहीं चाहिए तो रिटर्न।"
        ),
        "ta": (
            "மன்னிக்கவும், இந்த ஆர்டரின் விலை அல்லது கட்டணத்தை மாற்ற முடியாது. புதிய டெலிவரி "
            "நேரத்தை ஏற்பாடு செய்யலாம், அல்லது ஆர்டர் வேண்டாமென்றால் திருப்பி அனுப்பலாம்."
        ),
    },
    "rephrase_slot": {
        "en": "Sorry, I didn't get that. Which day (up to {last_day}) and time suits you: morning, afternoon or evening?",
        "hinglish": "Maaf kijiye, samajh nahi aaya. Kaunsa din ({last_day} tak) aur samay theek rahega: subah, dopahar ya shaam?",
        "hi": "क्षमा करें, समझ नहीं आया। कौन सा दिन ({last_day} तक) और समय ठीक रहेगा: सुबह, दोपहर या शाम?",
        "ta": "மன்னிக்கவும், புரியவில்லை. எந்த நாள் ({last_day} வரை) மற்றும் நேரம் வசதி: காலை, மதியம் அல்லது மாலை?",
    },
}

# --- Dates and slots in each language ----------------------------------------

_WEEKDAYS = {
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hinglish": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
    "ta": ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"],
}
_MONTHS = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "hinglish": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "hi": ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "ta": ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"],
}
_SLOT_WORDS = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}
_HOUR_UNIT = {"hinglish": "baje", "hi": "बजे", "ta": "மணி"}


def _h12(hour: int) -> int:
    return hour - 12 if hour > 12 else hour


def _en_hour(hour: int) -> str:
    return f"{_h12(hour)} {'AM' if hour < 12 else 'PM'}"


def format_day(d: date, lang: str) -> str:
    return f"{_WEEKDAYS[lang][d.weekday()]} {d.day} {_MONTHS[lang][d.month - 1]}"


def format_slot(d: date, slot: str, lang: str, hours: dict[str, tuple[int, int]]) -> str:
    """'Thu 24 Dec, morning (9 AM–12 PM)' / 'வியாழன் 24 டிசம்பர், காலை (9–12 மணி)'."""
    start, end = hours[slot]
    if lang == "en":
        span = f"{_en_hour(start)}–{_en_hour(end)}"
    else:
        span = f"{_h12(start)}–{_h12(end)} {_HOUR_UNIT[lang]}"
    return f"{format_day(d, lang)}, {_SLOT_WORDS[lang][slot]} ({span})"


def format_amount(amount: Decimal | int | float | None) -> str:
    if amount is None:
        return "0"
    value = Decimal(str(amount))
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"


# --- Rendering ----------------------------------------------------------------


@dataclass(frozen=True)
class Rendered:
    text: str
    template_id: str


def fields_of(message_type: str, lang: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(TEMPLATES[message_type][lang]) if f}


def render(message_type: str, lang: str, **values: object) -> Rendered:
    """Fill a template. Missing values raise KeyError: a message is never sent half-filled."""
    if lang not in LANGUAGES:
        raise ValueError(f"unknown language {lang!r}")
    template = TEMPLATES[message_type][lang]
    missing = fields_of(message_type, lang) - values.keys()
    if missing:
        raise KeyError(f"{message_type}.{lang} needs {sorted(missing)}")
    return Rendered(template.format(**values), f"{message_type}.{lang}")
