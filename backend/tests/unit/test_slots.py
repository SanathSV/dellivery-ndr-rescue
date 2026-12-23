"""T3: slot rules (CONV-08 / R6)."""

from datetime import date

import pytest

from app.rules import slots
from app.rules.slots import Slot, SlotConfig
from tests.conftest import ist

# 2026-12-22 is a Tuesday; 2026-12-27 is a Sunday.
TUE_10 = ist(2026, 12, 22, 10, 0)


def test_window_is_today_to_today_plus_3():
    assert slots.check(TUE_10, date(2026, 12, 22), "evening") is None
    assert slots.check(TUE_10, date(2026, 12, 25), "evening") is None
    assert slots.check(TUE_10, date(2026, 12, 26), "morning") == slots.BEYOND_WINDOW
    assert slots.check(TUE_10, date(2026, 12, 21), "evening") == slots.BEFORE_TODAY


def test_sunday_is_closed():
    sat = ist(2026, 12, 25, 10, 0)  # Friday; window Fri..Mon includes Sunday 27
    assert slots.check(sat, date(2026, 12, 27), "morning") == slots.CLOSED_DAY


def test_unknown_slot():
    assert slots.check(TUE_10, date(2026, 12, 23), "night") == slots.UNKNOWN_SLOT


def test_two_hour_buffer_boundary():
    at_7 = ist(2026, 12, 22, 7, 0)
    assert slots.check(at_7, date(2026, 12, 22), "morning") is None  # 09:00 is exactly 2 h away
    at_701 = ist(2026, 12, 22, 7, 1)
    assert slots.check(at_701, date(2026, 12, 22), "morning") == slots.TOO_SOON


def test_1155_rejects_afternoon_and_offers_evening():
    at = ist(2026, 12, 22, 11, 55)
    assert slots.check(at, date(2026, 12, 22), "afternoon") == slots.TOO_SOON
    assert slots.earliest(at) == Slot(date(2026, 12, 22), "evening")


def test_1930_earliest_is_next_morning():
    at = ist(2026, 12, 22, 19, 30)
    assert slots.earliest(at) == Slot(date(2026, 12, 23), "morning")


def test_saturday_1530_aaj_shaam_and_kal_subah_both_go_to_monday_morning():
    at = ist(2026, 12, 26, 15, 30)  # Saturday
    assert slots.check(at, date(2026, 12, 26), "evening") == slots.TOO_SOON
    assert slots.nearest_valid(at, date(2026, 12, 26), "evening") == Slot(date(2026, 12, 28), "morning")
    assert slots.check(at, date(2026, 12, 27), "morning") == slots.CLOSED_DAY
    assert slots.nearest_valid(at, date(2026, 12, 27), "morning") == Slot(date(2026, 12, 28), "morning")


def test_nearest_valid_beyond_window_is_none():
    assert slots.nearest_valid(TUE_10, date(2026, 12, 30), "morning") is None


def test_valid_slots_skip_sunday_and_are_ordered():
    at = ist(2026, 12, 25, 18, 0)  # Friday 18:00 -> Sat, (Sun closed), Mon
    got = slots.valid_slots(at)
    assert got[0] == Slot(date(2026, 12, 26), "morning")
    assert all(s.date != date(2026, 12, 27) for s in got)
    assert got[-1] == Slot(date(2026, 12, 28), "evening")
    assert got == sorted(got, key=lambda s: slots.slot_start(s.date, s.slot))


def test_blocked_dates_and_custom_hours():
    cfg = SlotConfig(
        hours={"morning": (10, 13), "afternoon": (13, 17), "evening": (17, 21)},
        blocked_dates=frozenset({date(2026, 12, 23)}),
    )
    assert slots.check(TUE_10, date(2026, 12, 23), "morning", cfg) == slots.BLOCKED_DATE
    at = ist(2026, 12, 22, 8, 0)
    assert slots.check(at, date(2026, 12, 22), "morning", cfg) is None  # starts 10:00
    assert slots.slot_start(date(2026, 12, 22), "evening", cfg).hour == 17


def test_next_working_day_after_bad_date():
    assert slots.next_working_day_slot(TUE_10, date(2026, 12, 23), "morning") == Slot(
        date(2026, 12, 24), "morning"
    )
    sat_morning = ist(2026, 12, 25, 10, 0)  # window Fri..Mon
    assert slots.next_working_day_slot(sat_morning, date(2026, 12, 26), "evening") == Slot(
        date(2026, 12, 28), "evening"
    )
    # Rejected on the last day of the window: nothing later, so the desk handles it.
    assert slots.next_working_day_slot(TUE_10, date(2026, 12, 25), "morning") is None


def test_last_window_day_skips_sunday():
    assert slots.last_window_day(TUE_10) == date(2026, 12, 25)
    thu = ist(2026, 12, 24, 10, 0)  # window Thu..Sun -> last working day Saturday
    assert slots.last_window_day(thu) == date(2026, 12, 26)


def test_resolve_date():
    assert slots.resolve_date(TUE_10, day_offset=2) == date(2026, 12, 24)
    assert slots.resolve_date(TUE_10, iso_date="2026-12-25") == date(2026, 12, 25)
    with pytest.raises(ValueError):
        slots.resolve_date(TUE_10)
    with pytest.raises(ValueError):
        slots.resolve_date(TUE_10, day_offset=1, iso_date="2026-12-25")


@pytest.mark.parametrize(
    "text, offset",
    [
        ("kal subah aana", 1),
        ("parso shaam", 2),
        ("Deliver day after tomorrow in the evening please", 2),
        ("tomorrow works", 1),
        ("कल सुबह को भेज दीजिए।", 1),
        ("परसों शाम", 2),
        ("நாளை காலை வாருங்கள்.", 1),
        ("நாளைக்கு வாங்க", 1),
        ("நாளை மறுநாள் மாலை வாருங்கள்.", 2),
        ("aaj shaam", 0),
        ("kal courier aaya tha, parso aana", None),  # ambiguous: two different days
        ("whenever", None),
    ],
)
def test_extract_day_offset(text, offset):
    assert slots.extract_day_offset(text) == offset


@pytest.mark.parametrize(
    "text, slot",
    [
        ("kal subah", "morning"),
        ("dopahar ko", "afternoon"),
        ("शाम में", "evening"),
        ("மதியம் அனுப்புங்கள்", "afternoon"),
        ("காலையில் வாங்க", "morning"),
        ("morning or evening", None),
        ("any time", None),
    ],
)
def test_extract_slot(text, slot):
    assert slots.extract_slot(text) == slot


def test_extract_weekday_and_date():
    assert slots.extract_date(TUE_10, "Thursday ko aana") == date(2026, 12, 24)
    assert slots.extract_date(TUE_10, "गुरुवार को") == date(2026, 12, 24)
    assert slots.extract_date(TUE_10, "வியாழக்கிழமை வாங்க") == date(2026, 12, 24)
    assert slots.extract_date(TUE_10, "திங்கட்கிழமை") is None  # Monday is outside the window
    assert slots.extract_date(TUE_10, "வியாழன் காலை") == date(2026, 12, 24)
    assert slots.extract_date(TUE_10, "kal Thursday") is None  # kal = Wed, disagrees
    assert slots.extract_date(TUE_10, "Monday") is None  # outside the window


def test_extraction_matches_every_reattempt_sample(samples):
    """Code cross-check agrees with the gold day and slot on all reattempt samples."""
    reattempts = [s for s in samples if s["gold"]["action"] == "reattempt"]
    assert len(reattempts) == 97
    misses = []
    for s in reattempts:
        first = s["customer_turns"][0]
        got = (slots.extract_day_offset(first), slots.extract_slot(first))
        want = (s["gold"]["day_offset"], s["gold"]["slot"])
        if got != want:
            misses.append((s["conversation_id"], first, got, want))
    assert misses == []
