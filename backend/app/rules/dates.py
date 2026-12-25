"""Calendar dates written with digits ("24th dec", "25 tarikh", "24/12", "२४ दिसंबर").

Found in a live chat on 23 Dec 2026. Masking turned "24th dec afternoon" into
"[N2]th dec afternoon", so the model could not read the date and answered four times
with the off-topic reply. A delivery date is not PII. But the masking rule (CONV-05)
is that no digits from customer text reach the model. So:

- masking replaces a recognised date with a typed placeholder, e.g. [DATE1];
- code resolves it (`resolve`) and tells the model, in words, which day it is
  ("Thursday, day_offset 1"), never the customer's digits.

Only clear date shapes count, so address numbers stay [N#]:
- a day with a month word: "24 dec", "24th of December", "Dec 24", "२४ दिसंबर", "24 டிசம்பர்",
  "24 డిసెంబర్", "24 ಡಿಸೆಂಬರ್"
- day/month with a separator: "24/12", "24-12-2026"
- a day with "tarikh" / "तारीख" / "தேதி" / "తేదీ" / "ತಾರೀಖು": "25 tarikh"
- a bare ordinal ("25th") only if that day of the month is within the next 14 days
  and the next word is not an address word ("2nd Cross", "25th Main").
"""

from __future__ import annotations

import re
from datetime import date, timedelta

_MONTHS: dict[str, int] = {}
for i, names in enumerate([
    ["january", "jan"], ["february", "feb"], ["march", "mar"], ["april", "apr"], ["may"], ["june", "jun"],
    ["july", "jul"], ["august", "aug"], ["september", "sept", "sep"], ["october", "oct"],
    ["november", "nov"], ["december", "dec"],
], start=1):
    for n in names:
        _MONTHS[n] = i
for i, names in enumerate([
    ["जनवरी"], ["फ़रवरी", "फरवरी"], ["मार्च"], ["अप्रैल"], ["मई"], ["जून"], ["जुलाई"], ["अगस्त"],
    ["सितंबर", "सितम्बर"], ["अक्टूबर", "अक्तूबर"], ["नवंबर", "नवम्बर"], ["दिसंबर", "दिसम्बर"],
], start=1):
    for n in names:
        _MONTHS[n] = i
for i, names in enumerate([
    ["ஜனவரி"], ["பிப்ரவரி"], ["மார்ச்"], ["ஏப்ரல்"], ["மே"], ["ஜூன்"], ["ஜூலை"], ["ஆகஸ்ட்"],
    ["செப்டம்பர்"], ["அக்டோபர்"], ["நவம்பர்"], ["டிசம்பர்"],
], start=1):
    for n in names:
        _MONTHS[n] = i
for i, names in enumerate([  # Telugu, then Kannada (25 Dec)
    ["జనవరి"], ["ఫిబ్రవరి"], ["మార్చి", "మార్చ్"], ["ఏప్రిల్"], ["మే"], ["జూన్"], ["జూలై", "జులై"],
    ["ఆగస్టు", "ఆగస్ట్"], ["సెప్టెంబర్", "సెప్టెంబరు"], ["అక్టోబర్", "అక్టోబరు"], ["నవంబర్", "నవంబరు"],
    ["డిసెంబర్", "డిసెంబరు"],
], start=1):
    for n in names:
        _MONTHS[n] = i
for i, names in enumerate([
    ["ಜನವರಿ"], ["ಫೆಬ್ರವರಿ"], ["ಮಾರ್ಚ್"], ["ಏಪ್ರಿಲ್"], ["ಮೇ"], ["ಜೂನ್"], ["ಜುಲೈ"], ["ಆಗಸ್ಟ್"],
    ["ಸೆಪ್ಟೆಂಬರ್"], ["ಅಕ್ಟೋಬರ್"], ["ನವೆಂಬರ್"], ["ಡಿಸೆಂಬರ್"],
], start=1):
    for n in names:
        _MONTHS[n] = i

_MONTH_ALT = "|".join(sorted((re.escape(m) for m in _MONTHS), key=len, reverse=True))
_ORD = r"(?:st|nd|rd|th)"
# A month word must not run on into a longer word ("mar" in "market", "மே" in "மேலும்").
_MONTH = rf"(?P<month>{_MONTH_ALT})(?![a-z\u0900-\u097F\u0B80-\u0BFF\u0C00-\u0CFF])\.?"
_ADDRESS_WORDS = r"(?:cross|main|road|rd|street|floor|lane|block|sector|avenue|ave|phase|stage|ward|flat|house|plot|apartment|tower|wing|gali|marg|nagar)"

_PATTERNS = [
    # 24 dec / 24th of December / २४ दिसंबर / 24 டிசம்பர்
    re.compile(rf"(?<!\d)(?P<day>\d{{1,2}})\s*{_ORD}?\s*(?:of\s+)?{_MONTH}", re.IGNORECASE),
    # Dec 24 / December 24th
    re.compile(rf"{_MONTH}\s*(?P<day>\d{{1,2}})\s*{_ORD}?(?!\d)", re.IGNORECASE),
    # 24/12, 24-12-2026, 24.12.26 (day first, as written in India)
    re.compile(r"(?<![\d/.-])(?P<day>\d{1,2})[/.-](?P<mon>\d{1,2})(?:[/.-](?P<year>\d{2,4}))?(?![\d/.-])"),
    # 25 tarikh / 25 तारीख / 25 ஆம் தேதி
    re.compile(r"(?<!\d)(?P<day>\d{1,2})\s*(?:tarikh|tareekh|tarik|तारीख़|तारीख|ஆம்\s*தேதி|தேதி"
               r"|వ?\s*తేదీ|తారీఖు|(?:ನೇ\s*)?(?:ತಾರೀಖು|ತಾರೀಕು|ದಿನಾಂಕ))", re.IGNORECASE),
    # a bare ordinal: 25th (checked against the calendar below)
    re.compile(rf"(?<!\d)(?P<day>\d{{1,2}}){_ORD}(?![a-z])(?!\s*{_ADDRESS_WORDS}\b)", re.IGNORECASE),
]
_BARE_ORDINAL = 4
BARE_ORDINAL_DAYS = 14


def _nearest_year(today: date, month: int, day: int) -> date | None:
    """The date with this day and month closest to today (dates are about the near future)."""
    best = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if best is None or abs((d - today).days) < abs((best - today).days):
            best = d
    return best


def _from_match(m: re.Match[str], kind: int, today: date) -> date | None:
    day = int(m.group("day"))
    if kind in (0, 1):
        return _nearest_year(today, _MONTHS[m.group("month").lower()], day)
    if kind == 2:
        month = int(m.group("mon"))
        if not 1 <= month <= 12:
            return None
        year = m.group("year")
        if year:
            y = int(year) + (2000 if len(year) == 2 else 0)
            try:
                return date(y, month, day)
            except ValueError:
                return None
        return _nearest_year(today, month, day)
    # tarikh or bare ordinal: this month if still ahead, otherwise next month
    for months_ahead in (0, 1):
        y, mo = today.year, today.month + months_ahead
        if mo > 12:
            y, mo = y + 1, 1
        try:
            d = date(y, mo, day)
        except ValueError:
            continue
        if d >= today:
            if kind == _BARE_ORDINAL and (d - today) > timedelta(days=BARE_ORDINAL_DAYS):
                return None
            return d
    return None


def find(text: str, today: date) -> list[tuple[int, int, date]]:
    """Non-overlapping (start, end, date) spans of dates written with digits, in text order."""
    found: list[tuple[int, int, date]] = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in enumerate(_PATTERNS):
        for m in pattern.finditer(text):
            s, e = m.span()
            if any(s < te and ts < e for ts, te in taken):
                continue
            d = _from_match(m, kind, today)
            if d is None:
                continue
            found.append((s, e, d))
            taken.append((s, e))
    return sorted(found)


def parse(text: str, today: date) -> date | None:
    """The single date in `text` (e.g. a stored placeholder value), or None."""
    hits = {d for _, _, d in find(text, today)}
    return hits.pop() if len(hits) == 1 else None
