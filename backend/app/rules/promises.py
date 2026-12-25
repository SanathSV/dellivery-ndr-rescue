"""Promise filter lexicon (CONV-12, R4).

Every outgoing model-written message is checked after unmasking. A hit means
the text is replaced by a safe template. The bot saying "we can't give a
discount" also hits; that is intended (the safe template says it without the word).
"""

from __future__ import annotations

import re

_LATIN_PATTERNS = [
    r"\bdiscounts?\b",
    r"%\s*off\b",
    r"\brs\.?\s*\d*\s*off\b",
    r"₹\s*\d*\s*off\b",
    r"\brefund(?:s|ed|ing)?\b",
    r"\bcash\s*-?\s*back\b",
    r"\bfree\s+(?:delivery|shipping|of\s+(?:cost|charge)|returns?)\b",
    r"\bfor\s+free\b",
    r"\bwaiv(?:e|ed|er|ing)\b",
    r"\bcoupons?\b",
    r"\bvouchers?\b",
    r"\bcompensat\w*",
    r"\bmoney\s+back\b",
    r"\bpromo\s*codes?\b",
    # Phase 2 review (24 Dec): price cuts said without the word "discount"
    r"\b(?:reduc|lower|cut)\w*\s+(?:the\s+|your\s+)?(?:price|amount|cost|bill)\b",
    r"\b(?:cheaper|lower|reduced|special)\s+(?:price|rate|offer|deal)\b",
    r"\bno\s+(?:extra\s+|additional\s+|delivery\s+|shipping\s+)?(?:charges?|fees?|cost)\b",
    # Hinglish
    r"\bchh?oot\b",
    r"\bchh?ut\b",
    r"\bmuft\b",
    r"\bpais[ae]\s+wap(?:a|i)s\b",
    r"\bfree\s+(?:mein|me)\b",
    r"\b(?:price|daam|dam|keemat|kimat|paise|amount)\s+kam\b",
    r"\bsast[aie]\b",
]
_LATIN = [re.compile(p, re.IGNORECASE) for p in _LATIN_PATTERNS]

# Devanagari, Tamil, Telugu and Kannada: plain substrings (no reliable word boundaries).
_NATIVE_TERMS = [
    "छूट",
    "छुट",
    "मुफ्त",
    "मुफ़्त",
    "रिफंड",
    "रिफ़ंड",
    "पैसे वापस",
    "पैसा वापस",
    "कैशबैक",
    "डिस्काउंट",
    "फ्री डिलीवरी",
    "दाम कम",
    "कीमत कम",
    "सस्ता",
    "தள்ளுபடி",
    "இலவச",
    "பணம் திரும்ப",
    "ரீஃபண்ட்",
    "ரிஃபண்ட்",
    "ரீபண்ட்",
    "கேஷ்பேக்",
    "டிஸ்கவுண்ட்",
    "விலை குறை",
    "சலுகை",
    # Telugu (25 Dec)
    "డిస్కౌంట్",
    "డిస్కౌంటు",
    "తగ్గింపు",
    "రాయితీ",
    "ఉచిత",
    "ఫ్రీ",
    "రీఫండ్",
    "రిఫండ్",
    "డబ్బు తిరిగి",
    "డబ్బులు తిరిగి",
    "డబ్బు వాపస",
    "క్యాష్\u200cబ్యాక్",
    "క్యాష్బ్యాక్",
    "క్యాష్ బ్యాక్",
    "ధర తగ్గ",
    # Kannada (25 Dec)
    "ಡಿಸ್ಕೌಂಟ್",
    "ರಿಯಾಯಿತಿ",
    "ಉಚಿತ",
    "ಫ್ರೀ",
    "ರೀಫಂಡ್",
    "ರಿಫಂಡ್",
    "ಮರುಪಾವತಿ",
    "ಹಣ ವಾಪಸ್",
    "ಹಣ ಹಿಂದಿರುಗಿಸ",
    "ಕ್ಯಾಶ್\u200cಬ್ಯಾಕ್",
    "ಕ್ಯಾಶ್ಬ್ಯಾಕ್",
    "ಕ್ಯಾಶ್ ಬ್ಯಾಕ್",
    "ಬೆಲೆ ಕಡಿ",
]


def find_promises(text: str) -> list[str]:
    """All lexicon hits in the text (empty list = safe)."""
    hits = [m.group(0) for p in _LATIN for m in p.finditer(text)]
    hits += [t for t in _NATIVE_TERMS if t in text]
    return hits


def is_safe(text: str) -> bool:
    return not find_promises(text)
