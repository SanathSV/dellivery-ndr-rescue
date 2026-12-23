"""Time in IST.

India has no daylight saving, so a fixed +05:30 offset is exact and avoids
needing tzdata on Windows. Code that depends on "now" takes a Clock so tests
and test-mode conversations can pin it.
"""

from datetime import datetime, timedelta, timezone
from typing import Protocol

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_ist() -> datetime:
    return datetime.now(IST)


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime; attach a timezone first")
    return dt.astimezone(IST)


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return now_ist()


class FixedClock:
    """A clock pinned to one instant; `advance` moves it forward (tests, test mode)."""

    def __init__(self, at: datetime):
        self._at = to_ist(at)

    def now(self) -> datetime:
        return self._at

    def advance(self, **kwargs: float) -> None:
        self._at = self._at + timedelta(**kwargs)
