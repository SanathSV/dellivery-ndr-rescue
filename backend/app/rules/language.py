"""Language choice (CONV-03).

Languages: en, hi (Devanagari), hinglish (Hindi in Roman script), ta (Tamil script).
- Start: the NDR's preferred_language, else the city map. Hindi starts in Roman
  script (Hinglish) unless the hindi_opener_script setting says devanagari.
- After the customer writes: mirror their language and script. Short replies
  that carry no signal ("ok", "yes", "STOP") keep the current language.
- Never infer language from a person's name.
"""

from __future__ import annotations

import re

LANGUAGES = ("en", "hi", "hinglish", "ta")
SCRIPT_OF = {"en": "latin", "hinglish": "latin", "hi": "devanagari", "ta": "tamil"}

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
    if len(_TAMIL.findall(text)) >= 2:
        return "ta"
    if len(_DEVANAGARI.findall(text)) >= 2:
        return "hi"
    words = [w.lower() for w in _LATIN_WORD.findall(text)]
    if not words:
        return None
    if any(w in _HINGLISH for w in words):
        return "hinglish"
    if len(words) >= 2:
        return "en"
    return None


def mirror(current: str, text: str) -> str:
    """The language to reply in after the customer wrote `text`."""
    found = detect(text)
    return found if found else current
