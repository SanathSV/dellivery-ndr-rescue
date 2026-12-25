"""Language choice (CONV-03).

Languages: en, hi (Devanagari), hinglish (Hindi in Roman script), ta (Tamil script),
te (Telugu script), kn (Kannada script). Telugu and Kannada were added on 25 Dec (user): only
when the customer writes in them or asks for them; openers stay en / hi / hinglish / ta.
- Start: the NDR's preferred_language, else the city map. Hindi starts in Roman
  script (Hinglish) unless the hindi_opener_script setting says devanagari.
- After the customer writes: mirror their language and script. Short replies
  that carry no signal ("ok", "yes", "STOP") keep the current language.
- Asked by name ("Telugu lo cheppandi", "speak in Kannada", "हिंदी में बात करो"): that
  language, and it sticks while they reply in Roman letters. "I don't know Hindi" is not a
  request for Hindi.
- Never infer language from a person's name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

LANGUAGES = ("en", "hi", "hinglish", "ta", "te", "kn")
SCRIPT_OF = {"en": "latin", "hinglish": "latin", "hi": "devanagari", "ta": "tamil", "te": "telugu",
             "kn": "kannada"}

CITY_LANGUAGE = {
    "chennai": "ta",
    "coimbatore": "ta",
    "bengaluru": "en",
    "bangalore": "en",
    "pune": "en",
    "hyderabad": "en",
    "mumbai": "hi",
    "delhi": "hi",
    "new delhi": "hi",
    "jaipur": "hi",
    "lucknow": "hi",
    "patna": "hi",
}

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")
_TELUGU = re.compile(r"[\u0C00-\u0C7F]")
_KANNADA = re.compile(r"[\u0C80-\u0CFF]")
_SCRIPTS = (("ta", _TAMIL), ("hi", _DEVANAGARI), ("te", _TELUGU), ("kn", _KANNADA))
_LATIN_WORD = re.compile(r"[A-Za-z]+")

# Roman-script Hindi words that are not also common English words.
_HINGLISH = frozenset(
    """
    hai hain h nahi nahin nhi haan haa han ji kal parso parson aaj subah subha shaam sham dopahar
    theek thik tha thi mera meri mere mujhe hum humko aap aapka karo kariye kijiye karna kar
    dena dijiye bhej bhejo bhejna bhejiye aana aao aaiye aaye jao jaao chahiye bhaiya bhai didi
    kya kyun kyon kab kaun kaise accha acha achha sahi galat ghar pe mein ko ka ki ke se toh lunga
    lungi lenge wala wali abhi baad phir pehle paisa paise band nahin batao bataiye raha rahi rahe
    hoga hogi diya liya koi kuch bilkul zaroor jaldi tum tumhe tumko ho bekaar bekar dimaag dimag
    khao yaar pagal bakwas kripya tayyar rakhein rakhiye dhanyavaad dhanyawad shukriya namaste karein
    batayein likhein hamari hamara aapke aapki samay keemat maaf samajh agla wali isliye yahin woh yeh
    gaya
    """.split()
)


def initial_language(
    preferred: str | None, city: str | None, hindi_opener_script: str = "roman"
) -> tuple[str, str]:
    """(language, script) for the opener."""
    lang = (preferred or "").strip().lower() or CITY_LANGUAGE.get((city or "").strip().lower(), "en")
    if lang not in LANGUAGES:
        lang = "en"
    if lang == "hi" and hindi_opener_script == "roman":
        lang = "hinglish"
    return lang, SCRIPT_OF[lang]


def detect(text: str) -> str | None:
    """Best guess at the language of one customer message, or None if there is no signal."""
    count, lang = max(((len(rx.findall(text)), lang) for lang, rx in _SCRIPTS), key=lambda c: c[0])
    if count >= 2:
        return lang
    words = [w.lower() for w in _LATIN_WORD.findall(text)]
    if not words:
        return None
    if any(w in _HINGLISH for w in words):
        return "hinglish"
    if len(words) >= 2:
        return "en"
    return None


# --- Asked for by name ----------------------------------------------------------------------
# Roman and native spellings of the languages we write. "tamil nadu" is a place, not a request.

_NAMES = {
    "en": ("english", "angrezi", "angreji", "inglish", "अंग्रेज़ी", "अंग्रेजी", "इंग्लिश", "ஆங்கிலம்", "இங்கிலீஷ்",
           "ఇంగ్లీష్", "ఇంగ్లిష్", "ఆంగ్లం", "ಇಂಗ್ಲಿಷ್", "ಇಂಗ್ಲೀಷ್", "ಆಂಗ್ಲ"),
    "hi": ("hindi", "हिंदी", "हिन्दी", "இந்தி", "ஹிந்தி", "హిందీ", "ಹಿಂದಿ"),
    "ta": ("tamil", "tamizh", "thamizh", "thamil", "தமிழ்", "तमिल", "తమిళ", "ತಮಿಳು"),
    "te": ("telugu", "telgu", "telegu", "తెలుగు", "तेलुगु", "தெலுங்கு", "ತೆಲುಗು"),
    "kn": ("kannada", "kanada", "kannad", "ಕನ್ನಡ", "कन्नड़", "कन्नड", "கன்னடம்", "కన్నడ"),
}
_PLACES = re.compile(r"tamil\s*nadu|தமிழ்\s*நாடு", re.IGNORECASE)
_CLAUSES = re.compile(r"[,.;!?।\n]+|\b(?:but|par|lekin|magar|kaani|aanaal|aadare)\b", re.IGNORECASE)
_NEGATION = re.compile(
    r"\b(?:not|no|don'?t|dont|do not|can'?t|cant|cannot|nahi|nahin|nhi|mat|illa|illai|ledu|raadu|radu|vaddu|"
    r"baralla|barolla|gottilla|beda|theriyathu|theriyadhu|teriyadu|teliyadu|vendam)\b"
    r"|नहीं|मत|இல்லை|தெரியாது|வேண்டாம்|లేదు|రాదు|తెలియదు|వద్దు|ಇಲ್ಲ|ಬರಲ್ಲ|ಬರುವುದಿಲ್ಲ|ಗೊತ್ತಿಲ್ಲ|ಬೇಡ",
    re.IGNORECASE,
)
# Words that make naming a language a request about the chat (not an address like "Kannada Bhavan").
_VERBS = re.compile(
    r"\b(?:speak|talk|reply|respond|write|chat|language|lang|bhasha|bhaasha|basha|baat|bolo|boliye|bolna|bol|"
    r"likho|likhiye|samajh|understand|know|prefer|cheppandi|cheppu|chepandi|chepu|matladandi|matladu|matlad|"
    r"maatadi|maatanaadi|matadi|pesunga|pesungal|pesu|pesalam|telusu|gottu|theriyum|aati|aata|aate)\b"
    r"|बोल|बात|लिख|समझ|भाषा|பேச|மொழி|புரி|తెలుసు|మాట్లాడ|చెప్ప|భాష|అర్థం|ಮಾತನಾಡ|ಮಾತಾಡ|ಹೇಳಿ|ಭಾಷೆ|ಗೊತ್ತು|ಅರ್ಥ",
    re.IGNORECASE,
)
_AFTER_NAME = r"(?:\s*(?:me|mein|mai|main|lo|la|le|alli|nalli|please|pls|plz|only|lang|language|bhasha|bhaasha|basha)\b" \
    r"|\s*(?:లో|ಲ್ಲಿ|ನಲ್ಲಿ|ಅಲ್ಲಿ|ல்|ல|में|मे|మాత్రమే|ಮಾತ್ರ|மட்டும்))"
_BEFORE_NAME = r"\b(?:in|into|please|pls|plz|only)\s+"


def _named(clause: str) -> set[str]:
    found = set()
    for lang, names in _NAMES.items():
        for n in names:
            if n.isascii():
                if re.search(rf"\b{n}\b", clause, re.IGNORECASE):
                    found.add(lang)
            elif n in clause:
                found.add(lang)
    return found


def _is_request(clause: str, lang: str) -> bool:
    if _VERBS.search(clause):
        return True
    for n in _NAMES[lang]:
        name = rf"\b{n}\b" if n.isascii() else re.escape(n)
        if re.search(name + _AFTER_NAME, clause, re.IGNORECASE) or re.search(_BEFORE_NAME + name, clause, re.IGNORECASE):
            return True
        if re.fullmatch(rf"\W*{name}\W*", clause, re.IGNORECASE):
            return True  # just "Telugu" / "Kannada?"
    return False


def _asked_and_refused(text: str) -> tuple[set[str], set[str]]:
    asked: set[str] = set()
    refused: set[str] = set()
    for clause in _CLAUSES.split(_PLACES.sub(" ", text)):
        if not clause or not clause.strip():
            continue
        named = _named(clause)
        if not named:
            continue
        if _NEGATION.search(clause):
            refused |= named
        else:
            asked |= {lang for lang in named if _is_request(clause, lang)}
    return asked, refused


def requested(text: str) -> str | None:
    """The language the customer asked for by name in this message, or None.

    Hindi asked for in Roman letters is Hinglish; in Devanagari, Hindi."""
    asked, refused = _asked_and_refused(text)
    asked -= refused
    if len(asked) != 1:
        return None
    lang = asked.pop()
    if lang == "hi" and not _DEVANAGARI.search(text):
        return "hinglish"
    return lang


def _family(lang: str) -> str:
    return "hi" if lang == "hinglish" else lang


def mirror(current: str, text: str, earlier: Iterable[str] = ()) -> str:
    """The language to reply in after the customer wrote `text`.

    `earlier`: the customer's earlier messages, oldest first. A language they asked for by name
    sticks while they write in Roman letters ("Telugu please" then "repu morning" stays Telugu)."""
    asked = requested(text)
    if asked:
        return "hi" if asked == "hinglish" and current == "hi" else asked
    found = detect(text)
    _, refused = _asked_and_refused(text)
    if found and _family(found) in refused:  # "Hindi nahi aati": not Hindi
        found = "en" if "en" not in refused else None
    sticky = next((r for r in (requested(t) for t in reversed(list(earlier))) if r), None)
    if sticky and found and SCRIPT_OF[found] == "latin" and not (_family(sticky) == "hi" == _family(found)):
        return "hi" if sticky == "hinglish" and current == "hi" else sticky
    return found if found else current
