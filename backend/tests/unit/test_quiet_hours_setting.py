"""The night pause the desk can change (26 Dec): the checks on a new setting, with no database."""

from datetime import time

import pytest

from app.desk.quiet_hours import QuietHoursError, QuietSetting, changed, of
from app.rules.silence import QuietHours

NIGHT = QuietSetting(True, "21:00", "08:00")


def test_the_env_value_becomes_the_starting_setting():
    assert of(QuietHours(time(21, 0), time(8, 0))) == NIGHT
    assert of(None) == QuietSetting(False, "21:00", "08:00")  # QUIET_HOURS empty: off, times ready to switch on
    assert NIGHT.hours == QuietHours(time(21, 0), time(8, 0)) and of(None).hours is None


def test_switching_off_keeps_the_times_and_unset_fields_stay():
    off = changed(NIGHT, enabled=False)
    assert off == QuietSetting(False, "21:00", "08:00") and off.hours is None
    assert changed(off, enabled=True) == NIGHT
    assert changed(NIGHT, start="22:30") == QuietSetting(True, "22:30", "08:00")
    assert changed(NIGHT, start=" 9:05 ", end="11:00") == QuietSetting(True, "09:05", "11:00")  # tidied


@pytest.mark.parametrize("kw", [
    {"start": "25:00"}, {"end": "08:60"}, {"start": "8am"}, {"start": ""}, {"start": "08:00"},  # same as the end
    {"start": 2100}, {"enabled": "no"}, {"enabled": 1},
])
def test_bad_values_are_refused(kw):
    with pytest.raises(QuietHoursError):
        changed(NIGHT, **kw)
