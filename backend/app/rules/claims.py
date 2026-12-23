"""False-claim check for model-written text (R1, R7).

Only code may tell a customer that a delivery is booked, rescheduled or confirmed,
and only after the TMS accepted the write. In the T0 smoke test (23 Dec 2026) the
model, given a day and slot, replied "मैंने परसों सुबह का slot reschedule कर दिया है"
("I have rescheduled it") without calling any tool. This lexicon catches such
claims so the agent can retry or fall back to a template.

A false positive costs one extra model round; a miss could tell a customer a
booking exists when it does not. So the list leans broad.
"""

from __future__ import annotations

import re

_LATIN_PATTERNS = [
    r"\b(?:re)?scheduled\b",
    r"\bbooked\b",
    r"\bconfirmed\b",
    r"\bhas been (?:arranged|updated|changed|fixed|set)\b",
    r"\bwill be delivered (?:on|tomorrow|today)\b",
    r"\bi(?:'ve| have) (?:arranged|updated|changed|set|fixed)\b",
    # Hinglish
    r"\b(?:book|confirm|schedule|reschedule|fix|set)\s+(?:ho|kar)\s*(?:gaya|gayi|gai|diya|di|dee|dia)\b",
    r"\b(?:kar|ho)\s+(?:diya|di)\s+(?:gaya|gayi|hai)\b",
    r"\bkar\s+diya\b",
    r"\bho\s+gay[ai]\s+hai\b",
    r"\btay\s+(?:ho|kar)\b",
]
_LATIN = [re.compile(p, re.IGNORECASE) for p in _LATIN_PATTERNS]

_NATIVE_TERMS = [
    # Hindi
    "बुक हो",
    "बुक कर",
    "कर दिया",
    "कर दी",
    "हो गया है",
    "हो गई है",
    "तय हो",
    "तय कर",
    "पुष्टि हो गई",
    "रीशेड्यूल",
    "शेड्यूल कर",
    # Tamil
    "பதிவு செய்யப்பட்டது",
    "பதிவு செய்துவிட்டோம்",
    "உறுதி செய்யப்பட்டது",
    "உறுதிசெய்யப்பட்டது",
    "மாற்றப்பட்டது",
    "திட்டமிடப்பட்டது",
    "ஏற்பாடு செய்யப்பட்டது",
]


def find_claims(text: str) -> list[str]:
    """Phrases that say an action already happened (empty list = no claim)."""
    hits = [m.group(0) for p in _LATIN for m in p.finditer(text)]
    hits += [t for t in _NATIVE_TERMS if t in text]
    return hits


# The model asking the customer to confirm a slot itself. Only the code read-back may
# do that (R7): a home-made "Should I go ahead?" makes the customer say yes twice
# (seen in our extra cases on 23 Dec 2026 when the day and the slot came in separate messages).
# Only read-back-like phrases. Asking "Would Friday morning work?" when offering an
# alternative is fine and needed; an earlier, broader list ("is that ok", "shall i")
# blocked those offers and looped (extra case X05, 23 Dec).
_SELF_CONFIRM_LATIN = [
    r"\bjust to confirm\b",
    r"\bto confirm\b",
    r"\bshould i (?:go ahead|book|confirm|proceed|note|schedule|fix|lock)\b",
    r"\bshall i (?:go ahead|book|confirm|proceed|note|schedule|fix|lock)\b",
    r"\b(?:can|could) you confirm\b",
    r"\bdo you confirm\b",
    r"\bconfirm (?:kar|karein|karo|kijiye|karenge)\b",
    r"\b(?:book|fix|note|schedule) kar (?:du|doon|dun|dein|de|loon|lu)\b",
]
_SELF_CONFIRM_LATIN_RE = [re.compile(p, re.IGNORECASE) for p in _SELF_CONFIRM_LATIN]
_SELF_CONFIRM_NATIVE = ["पुष्टि", "बुक कर दूँ", "बुक कर दूं", "உறுதிப்படுத்த"]


def find_self_confirmation(text: str) -> list[str]:
    """Phrases where the model asks for a yes itself instead of staging the slot."""
    hits = [m.group(0) for p in _SELF_CONFIRM_LATIN_RE for m in p.finditer(text)]
    hits += [t for t in _SELF_CONFIRM_NATIVE if t in text]
    return hits
