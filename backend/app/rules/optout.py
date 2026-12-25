"""Reworded opt-outs ("stop bhejna band karo", "don't message me", "मैसेज मत भेजो") (R5, CONV-09).

Exact "STOP" is handled in code before the model (rules/stop.py). Reworded requests
go to the model's `opt_out` tool, but in the 23 Dec eval the model once answered
"stop bhejna band karo" with "Theek hai, main ab message nahi bhejunga. Lekin ... kaunsa
din?" — it promised to stop and then kept messaging, without opting out.

This lexicon is a safety net: when it matches and the model answered in text instead
of calling `opt_out`, the harness nudges once, and if the model still doesn't, code opts
the customer out (M6: a customer who asked to stop is never messaged again). It never
fires in the 300 samples except on the gold opt-out (tests/unit/test_optout_lexicon.py).
"Don't disturb" style insults are deliberately not here: in the samples they are abuse
(desk), not opt-outs.
"""

from __future__ import annotations

import re

_LATIN = [
    r"\b(?:stop|don'?t|do not|no more|quit)\b[^.!?]*\b(?:messag\w*|text\w*|sms|whats ?app|contact\w*|ping\w*)\b",
    r"\bunsubscribe\b",
    r"\bopt[\s-]?out\b",
    r"\b(?:message|messages|msg|msgs|sms)\b[^.!?]*\b(?:mat|band|nahi|na)\b",
    r"\b(?:mat|band|na)\s+(?:bhejo|bhejiye|bhejna|bhejein|karo)\b[^.!?]*\b(?:message|messages|msg|sms)?",
    r"\bbhejna\s+band\b",
    r"\bstop\s+bhej\w*",
]
_LATIN_RE = [re.compile(p, re.IGNORECASE) for p in _LATIN]
_NATIVE = [
    "मैसेज मत", "मैसेज बंद", "मेसेज मत", "मेसेज बंद", "संदेश मत", "संदेश बंद", "मत भेजो", "मत भेजिए", "भेजना बंद",
    "அனுப்ப வேண்டாம்", "அனுப்பாதீர்கள்", "மெசேஜ் வேண்டாம்", "செய்தி வேண்டாம்",
    "మెసేజ్ పంపకండి", "మెసేజ్ లు పంపకండి", "మెసేజ్\u200cలు పంపకండి", "సందేశాలు పంపకండి", "మెసేజ్ వద్దు",
    "సందేశాలు వద్దు", "పంపడం ఆపండి",
    "ಮೆಸೇಜ್ ಕಳುಹಿಸಬೇಡಿ", "ಸಂದೇಶ ಕಳುಹಿಸಬೇಡಿ", "ಸಂದೇಶಗಳನ್ನು ಕಳುಹಿಸಬೇಡಿ", "ಮೆಸೇಜ್ ಬೇಡ", "ಸಂದೇಶ ಬೇಡ",
    "ಕಳುಹಿಸುವುದನ್ನು ನಿಲ್ಲಿಸಿ",
]


def looks_like_opt_out(text: str) -> bool:
    return any(p.search(text) for p in _LATIN_RE) or any(t in text for t in _NATIVE)
