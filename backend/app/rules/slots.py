"""Re-attempt slot rules (CONV-08, R6). Pure functions, no I/O.

A slot is valid when:
- its date is in today..today+window_days (IST),
- the date is not a closed weekday (Sunday) and not in blocked_dates,
- the slot starts at least buffer_h hours from now.

Also: relative-day and slot words in en / hinglish / hi / ta, used by code to
cross-check what the model extracted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from app.clock import IST, to_ist

SLOT_NAMES = ("morning", "afternoon", "evening")


def _default_hours() -> dict[str, tuple[int, int]]:
    return {"morning": (9, 12), "afternoon": (12, 16), "evening": (16, 20)}


@dataclass(frozen=True)
class SlotConfig:
    hours: dict[str, tuple[int, int]] = field(default_factory=_default_hours)
    buffer_h: float = 2.0
    window_days: int = 3
    blocked_dates: frozenset[date] = frozenset()
    closed_weekdays: frozenset[int] = frozenset({6})  # Monday=0 ... Sunday=6


DEFAULT = SlotConfig()


class Slot(NamedTuple):
    date: date
    slot: str


# Rejection reasons returned by check().
UNKNOWN_SLOT = "unknown_slot"
BEFORE_TODAY = "before_today"
BEYOND_WINDOW = "beyond_window"
CLOSED_DAY = "closed_day"
BLOCKED_DATE = "blocked_date"
TOO_SOON = "too_soon"


def today(now: datetime) -> date:
    return to_ist(now).date()


def slot_start(d: date, slot: str, cfg: SlotConfig = DEFAULT) -> datetime:
    start_hour, _ = cfg.hours[slot]
    return datetime.combine(d, time(hour=start_hour), tzinfo=IST)


def is_working_day(d: date, cfg: SlotConfig = DEFAULT) -> bool:
    return d.weekday() not in cfg.closed_weekdays and d not in cfg.blocked_dates


def check(now: datetime, d: date, slot: str, cfg: SlotConfig = DEFAULT) -> str | None:
    """Return None if (d, slot) is bookable at `now`, else the reason it is not."""
    if slot not in cfg.hours:
        return UNKNOWN_SLOT
    t = today(now)
    if d < t:
        return BEFORE_TODAY
    if d > t + timedelta(days=cfg.window_days):
        return BEYOND_WINDOW
    if d.weekday() in cfg.closed_weekdays:
        return CLOSED_DAY
    if d in cfg.blocked_dates:
        return BLOCKED_DATE
    if slot_start(d, slot, cfg) < to_ist(now) + timedelta(hours=cfg.buffer_h):
        return TOO_SOON
    return None


def is_valid(now: datetime, d: date, slot: str, cfg: SlotConfig = DEFAULT) -> bool:
    return check(now, d, slot, cfg) is None


def _ordered_slots(cfg: SlotConfig) -> list[str]:
    return sorted(cfg.hours, key=lambda s: cfg.hours[s][0])


def valid_slots(now: datetime, cfg: SlotConfig = DEFAULT) -> list[Slot]:
    """Every bookable slot in the window, in chronological order."""
    t = today(now)
    out: list[Slot] = []
    for offset in range(cfg.window_days + 1):
        d = t + timedelta(days=offset)
        for s in _ordered_slots(cfg):
            if check(now, d, s, cfg) is None:
                out.append(Slot(d, s))
    return out


def earliest(now: datetime, cfg: SlotConfig = DEFAULT) -> Slot | None:
    """The next slot today if one is still bookable, otherwise the next valid day's first slot."""
    slots = valid_slots(now, cfg)
    return slots[0] if slots else None


def nearest_valid(now: datetime, d: date, slot: str, cfg: SlotConfig = DEFAULT) -> Slot | None:
    """For an invalid request, the first bookable slot at or after the requested start.

    Returns None when nothing in the window is at or after the request
    (e.g. a date beyond the window): that is a desk case, not a silent swap.
    """
    slots = valid_slots(now, cfg)
    if slot not in cfg.hours:
        return None
    requested = slot_start(d, slot, cfg)
    for s in slots:
        if slot_start(s.date, s.slot, cfg) >= requested:
            return s
    return None


def next_working_day_slot(
    now: datetime, rejected: date, slot: str, cfg: SlotConfig = DEFAULT
) -> Slot | None:
    """After a TMS `422 BAD_DATE`: the next valid day after the rejected date.

    Prefers the same slot; otherwise the first valid slot of the first later day
    that has one. None when the window has no later day (go to the desk).
    """
    later = [s for s in valid_slots(now, cfg) if s.date > rejected]
    if not later:
        return None
    first_day = later[0].date
    same_day = [s for s in later if s.date == first_day]
    for s in same_day:
        if s.slot == slot:
            return s
    return same_day[0]


def last_window_day(now: datetime, cfg: SlotConfig = DEFAULT) -> date | None:
    slots = valid_slots(now, cfg)
    return slots[-1].date if slots else None


def resolve_date(now: datetime, day_offset: int | None = None, iso_date: str | None = None) -> date:
    """Turn the model's `day_offset` or `date` argument into a calendar date (IST)."""
    if (day_offset is None) == (iso_date is None):
        raise ValueError("give exactly one of day_offset or iso_date")
    if day_offset is not None:
        return today(now) + timedelta(days=int(day_offset))
    return date.fromisoformat(iso_date)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Words customers use for days and slots (cross-checks; the model does the
# primary extraction). Latin and Devanagari phrases must match whole tokens;
# Tamil, Telugu and Kannada tokens may carry suffixes (நாளைக்கு = நாளை + க்கு, ನಾಳೆಗೆ), so prefixes count.

_TOKEN_SPLIT = re.compile(r"[\s,.!?;:।()\"'“”‘’\-]+")
_TAMIL = re.compile(r"[\u0B80-\u0BFF\u0C00-\u0CFF]")  # Tamil, Telugu, Kannada: prefixes count

_DAY_PHRASES: list[tuple[str, int]] = [
    ("day after tomorrow", 2),
    ("tomorrow", 1),
    ("tmrw", 1),
    ("tmr", 1),
    ("tmrrw", 1),
    ("tomo", 1),
    ("tomorow", 1),
    ("tommorow", 1),
    ("tommorrow", 1),
    ("today", 0),
    ("tonight", 0),
    ("parso", 2),
    ("parson", 2),
    ("parsoon", 2),
    ("kal", 1),
    ("aaj", 0),
    ("परसों", 2),
    ("परसो", 2),
    ("कल", 1),
    ("आज", 0),
    ("நாளை மறுநாள்", 2),
    ("நாளைமறுநாள்", 2),
    ("நாளன்னைக்கு", 2),
    ("நாளை", 1),
    ("இன்று", 0),
    ("இன்னைக்கு", 0),
    ("ఎల్లుండి", 2),
    ("రేపు", 1),
    ("రేపటి", 1),
    ("ఈరోజు", 0),
    ("ఈ రోజు", 0),
    ("ఇవాళ", 0),
    ("ನಾಳಿದ್ದು", 2),
    ("ನಾಡಿದ್ದು", 2),
    ("ನಾಳೆ", 1),
    ("ಇವತ್ತು", 0),
    ("ಇಂದು", 0),
]

_SLOT_PHRASES: list[tuple[str, str]] = [
    ("morning", "morning"),
    ("subah", "morning"),
    ("subha", "morning"),
    ("suba", "morning"),
    ("सुबह", "morning"),
    ("காலை", "morning"),
    ("afternoon", "afternoon"),
    ("dopahar", "afternoon"),
    ("dopehar", "afternoon"),
    ("dophar", "afternoon"),
    ("dupahar", "afternoon"),
    ("दोपहर", "afternoon"),
    ("மதியம்", "afternoon"),
    ("evening", "evening"),
    ("shaam", "evening"),
    ("sham", "evening"),
    ("शाम", "evening"),
    ("மாலை", "evening"),
    ("சாயங்காலம்", "evening"),
    ("சாயந்திரம்", "evening"),
    ("ఉదయ", "morning"),
    ("పొద్దున", "morning"),
    ("మధ్యాహ్న", "afternoon"),
    ("సాయంత్ర", "evening"),
    ("సాయంకాల", "evening"),
    ("ಬೆಳಿಗ್ಗೆ", "morning"),
    ("ಬೆಳಗ್ಗೆ", "morning"),
    ("ಮಧ್ಯಾಹ್ನ", "afternoon"),
    ("ಸಂಜೆ", "evening"),
]

_WEEKDAY_PHRASES: list[tuple[str, int]] = [
    *[(n, i) for i, n in enumerate(
        ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])],
    *[(n, i) for i, names in enumerate([
        ["somvar", "somvaar"], ["mangalvar", "mangalvaar"], ["budhvar", "budhvaar"],
        ["guruvar", "guruvaar", "veervar"], ["shukravar", "shukravaar"],
        ["shanivar", "shanivaar"], ["ravivar", "ravivaar", "itvaar"],
    ]) for n in names],
    *[(n, i) for i, names in enumerate([
        ["सोमवार"], ["मंगलवार"], ["बुधवार"], ["गुरुवार", "बृहस्पतिवार"], ["शुक्रवार"],
        ["शनिवार"], ["रविवार", "इतवार"],
    ]) for n in names],
    # Tamil stems: the full forms change before -கிழமை (வியாழன் -> வியாழக்கிழமை).
    *[(n, i) for i, n in enumerate(
        ["திங்க", "செவ்வாய்", "புதன்", "வியாழ", "வெள்ளி", "சனி", "ஞாயி"])],
    *[(n, i) for i, n in enumerate(
        ["సోమవార", "మంగళవార", "బుధవార", "గురువార", "శుక్రవార", "శనివార", "ఆదివార"])],
    *[(n, i) for i, n in enumerate(
        ["ಸೋಮವಾರ", "ಮಂಗಳವಾರ", "ಬುಧವಾರ", "ಗುರುವಾರ", "ಶುಕ್ರವಾರ", "ಶನಿವಾರ", "ಭಾನುವಾರ"])],
]


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_SPLIT.split(text.lower()) if t]


def _token_matches(token: str, word: str) -> bool:
    if _TAMIL.search(word):
        return token.startswith(word)
    return token == word


def _find_all(text: str, phrases: list[tuple[str, object]]) -> list[object]:
    """Values of all phrases found, longest phrases first, tokens consumed once."""
    tokens = _tokens(text)
    used = [False] * len(tokens)
    found: list[object] = []
    for phrase, value in sorted(phrases, key=lambda p: -len(p[0].split())):
        words = phrase.split()
        n = len(words)
        for i in range(len(tokens) - n + 1):
            if any(used[i : i + n]):
                continue
            if all(_token_matches(tokens[i + k], words[k]) for k in range(n)):
                found.append(value)
                for k in range(n):
                    used[i + k] = True
    return found


def _unique(values: list[object]) -> object | None:
    distinct = set(values)
    return distinct.pop() if len(distinct) == 1 else None


def extract_day_offset(text: str) -> int | None:
    """0/1/2 for today / tomorrow / day after tomorrow; None if absent or ambiguous."""
    return _unique(_find_all(text, _DAY_PHRASES))  # type: ignore[return-value]


def extract_slot(text: str) -> str | None:
    return _unique(_find_all(text, _SLOT_PHRASES))  # type: ignore[return-value]


def extract_weekday(text: str) -> int | None:
    return _unique(_find_all(text, _WEEKDAY_PHRASES))  # type: ignore[return-value]


def weekday_date(now: datetime, weekday: int, cfg: SlotConfig = DEFAULT) -> date | None:
    """The date of the given weekday inside the window (today counts), else None."""
    t = today(now)
    for offset in range(cfg.window_days + 1):
        d = t + timedelta(days=offset)
        if d.weekday() == weekday:
            return d
    return None


def extract_date(now: datetime, text: str, cfg: SlotConfig = DEFAULT) -> date | None:
    """A calendar date named by relative words or a weekday; None if absent or they disagree."""
    offset = extract_day_offset(text)
    weekday = extract_weekday(text)
    by_offset = today(now) + timedelta(days=offset) if offset is not None else None
    by_weekday = weekday_date(now, weekday, cfg) if weekday is not None else None
    if by_offset and by_weekday and by_offset != by_weekday:
        return None
    return by_offset or by_weekday
