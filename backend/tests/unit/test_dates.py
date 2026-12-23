"""Dates written with digits become [DATE#] and are explained to the model in words (live bug, 23 Dec)."""

from datetime import date

import pytest

from app.agent.prompt import date_lines
from app.rules import dates
from app.rules.masking import has_unmasked_digits, mask, resolve_dates, unmask
from tests.conftest import ist

WED = date(2026, 12, 23)


@pytest.mark.parametrize("text,found", [
    ("24th dec afternoon", "2026-12-24"),
    ("come on 25th afternoon", "2026-12-25"),
    ("25 tarikh ko shaam", "2026-12-25"),
    ("24/12 evening", "2026-12-24"),
    ("Dec 26th morning", "2026-12-26"),
    ("२४ दिसंबर शाम", "2026-12-24"),
    ("24 டிசம்பர் மாலை", "2026-12-24"),
    ("1st jan", "2027-01-01"),
])
def test_dates_are_found(text, found):
    assert [d.isoformat() for _, _, d in dates.find(text, WED)] == [found]


@pytest.mark.parametrize("text", [
    "House 14, 2nd Cross", "25th Main Road", "4th floor", "flat 302", "Sector 21", "20% off", "5 baje",
    "I'll go to the market 24", "2 மேலும்", "B-17, Green Park",
])
def test_address_numbers_are_not_dates(text):
    assert dates.find(text, WED) == []


def test_bare_ordinal_far_away_is_not_a_date():
    assert dates.find("19th", WED) == []  # 19 Jan is too far ahead to be a delivery day


def test_mask_turns_a_date_into_a_placeholder_and_back():
    masked, m = mask("24th dec afternoon, my pin is 411021", {}, today=WED)
    assert masked == "[DATE1] afternoon, my pin is [PIN1]"
    assert not has_unmasked_digits(masked)
    assert unmask(masked, m) == "24th dec afternoon, my pin is 411021"
    assert resolve_dates(m, WED) == {"[DATE1]": date(2026, 12, 24)}
    again, m2 = mask("ok 24th dec then", m, today=WED)
    assert again == "ok [DATE1] then" and m2 == m  # same value, same placeholder


def test_without_today_dates_stay_plain_numbers():
    assert mask("24th dec", {})[0] == "[N1]th dec"


def test_model_is_told_the_day_in_words_not_the_customers_digits():
    now = ist(2026, 12, 24, 10, 0)  # Thursday: window 24..27 Dec
    lines = date_lines({"[DATE1]": date(2026, 12, 25), "[DATE2]": date(2026, 12, 27),
                        "[DATE3]": date(2026, 12, 30)}, now)
    assert lines == ["- [DATE1] = Friday, day_offset 1", "- [DATE2] = Sunday, no deliveries",
                     "- [DATE3] = Wednesday, after the last bookable day"]
    assert not any(day in "".join(lines) for day in ("25", "27", "30"))  # no day-of-month digits
