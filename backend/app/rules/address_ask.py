""""What address do you have for me?" answered by code, never by the model (27 Dec).

The model never sees the customer's address (CONV-06), so it can't answer this, and it must not
guess. Code spots the question and replies from a template filled with the address on the NDR; the
model's copy of that reply holds only placeholders ([ADDRESS], [CITY], [PINCODE]). So the address
reaches nobody but the customer, and no model call is made at all.

Narrow on purpose: only a question about the address, in the six languages. A message with three or
more digits in a row (a house number, a pincode), or words of a change ("new", "wrong", "naya",
"near"...), is the customer giving an address, not asking for one: the model handles it as before.
Never fires in the 300 samples (tests/unit/test_address_ask.py).
"""

from __future__ import annotations

import re

_LATIN = [
    r"\bwhat(?:'s| is| was)? (?:is )?(?:my|the) (?:current |delivery |registered |saved )?address\b",
    r"\bwhich address\b",
    r"\bwhat address\b",
    r"\b(?:confirm|check|tell me|show me|share|send me|read) (?:my|the) (?:current |delivery |registered |saved )?address\b",
    r"\baddress (?:on file|you have|do you have|in your system|on record)\b",
    r"\bis (?:my|the) address (?:correct|right|wrong|ok|okay)\b",
    r"\b(?:mera|meri|apna)? ?address (?:kya|kaun ?sa|kon ?sa) (?:hai|he|h)\b",
    r"\b(?:kaun ?sa|kon ?sa|konsa|kaunsa) address\b",
    r"\baddress (?:bata\w*|batao|dikha\w*|confirm kar\w*|check kar\w*)\b",
    r"\bkis address (?:par|pe|pr)\b",
]
_LATIN_RE = [re.compile(p, re.IGNORECASE) for p in _LATIN]
_NATIVE = [
    "मेरा पता क्या", "पता क्या है", "कौन सा पता", "कौनसा पता", "पता बताइए", "पता बताओ", "पता बताएं", "किस पते पर",
    "मेरा एड्रेस क्या", "एड्रेस क्या है", "कौन सा एड्रेस", "एड्रेस बताइए", "एड्रेस बताओ",
    "என் முகவரி என்ன", "முகவரி என்ன", "எந்த முகவரி", "என் அட்ரஸ் என்ன",
    "నా చిరునామా ఏమిటి", "చిరునామా ఏమిటి", "ఏ చిరునామా", "నా అడ్రస్ ఏమిటి", "అడ్రస్ ఏమిటి",
    "ನನ್ನ ವಿಳಾಸ ಏನು", "ವಿಳಾಸ ಏನು", "ಯಾವ ವಿಳಾಸ", "ನನ್ನ ಅಡ್ರೆಸ್ ಏನು", "ಅಡ್ರೆಸ್ ಏನು",
]
_DIGITS = re.compile(r"\d{3,}")
_GIVING = re.compile(r"\b(?:new|change\w*|update\w*|wrong|old|near|naya|nayi|naye|badal\w*|galat|purana|ke paas)\b"
                     r"|नया|नई|बदल|गलत|पुराना|के पास", re.IGNORECASE)
MAX_CHARS = 160  # a question, not a paragraph with an address in it


def asks_for_address(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > MAX_CHARS or _DIGITS.search(t) or _GIVING.search(t):
        return False
    return any(p.search(t) for p in _LATIN_RE) or any(n in t for n in _NATIVE)
