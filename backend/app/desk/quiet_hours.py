"""The night pause the desk can change (26 Dec): quiet hours on or off, and when they start and end.

QUIET_HOURS in .env is the starting value. Once an agent changes it in the console, it is saved in the
`settings` table (key "quiet_hours") and wins over .env, across restarts and deploys. It is read when
used: the pacer checks it before every opener and the silence timer before every reminder, so a change
applies within one pacer interval, with no restart. Every change is an event `quiet_hours_changed` by
`agent:<name>` with the old and new value (the audit).

Off: openers and reminders go out at any hour. A desk handoff never waited for the morning anyway, and
a reminder already moved to the morning keeps that time. All times are IST.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.engine.events as events
from app.models import Setting
from app.rules.silence import QuietHours, is_quiet, parse_quiet_hours

log = logging.getLogger(__name__)

KEY = "quiet_hours"
SHOWN_WHEN_NONE = QuietHours(time(21, 0), time(8, 0))  # QUIET_HOURS empty: off, with these times to switch on


class QuietHoursError(ValueError):
    pass


@dataclass(frozen=True)
class QuietSetting:
    enabled: bool
    start: str  # "21:00", IST
    end: str

    @property
    def hours(self) -> QuietHours | None:
        return parse_quiet_hours(f"{self.start}-{self.end}") if self.enabled else None


def _hhmm(t: time) -> str:
    return t.strftime("%H:%M")


def of(hours: QuietHours | None) -> QuietSetting:
    shown = hours or SHOWN_WHEN_NONE
    return QuietSetting(hours is not None, _hhmm(shown.start), _hhmm(shown.end))


def changed(old: QuietSetting, *, enabled: Any = ..., start: Any = ..., end: Any = ...) -> QuietSetting:
    """The new setting, checked. Unset arguments keep the old value. Pure (tested on its own)."""
    if enabled is not ... and not isinstance(enabled, bool):
        raise QuietHoursError("enabled must be true or false")
    for name, value in (("start", start), ("end", end)):
        if value is not ... and not isinstance(value, str):
            raise QuietHoursError(f"{name} must be a time like 21:00")
    new_start = old.start if start is ... else start.strip()
    new_end = old.end if end is ... else end.strip()
    try:
        hours = parse_quiet_hours(f"{new_start}-{new_end}")
    except ValueError:
        raise QuietHoursError("times must look like 21:00 (24-hour, IST), and start and end must differ") from None
    assert hours is not None
    return QuietSetting(old.enabled if enabled is ... else enabled, _hhmm(hours.start), _hhmm(hours.end))


class QuietHoursSwitch:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], default: QuietHours | None):
        self._sm = sessionmaker
        self.default = of(default)  # from .env
        self.setting = self.default
        self.updated_by: str | None = None
        self.updated_at: datetime | None = None

    def current(self) -> QuietHours | None:
        """The pause in force: None when it is off. Called on every pacer tick, so no database here."""
        return self.setting.hours

    async def load(self) -> None:
        """At startup: a saved setting wins over .env. A bad saved value is ignored (with a warning)."""
        async with self._sm() as s:
            row = await s.get(Setting, KEY)
        if row is None:
            return
        try:
            v = row.value or {}
            self.setting = changed(self.default, enabled=v.get("enabled", ...), start=v.get("start", ...),
                                   end=v.get("end", ...))
            self.updated_by, self.updated_at = row.updated_by, row.updated_at
        except (QuietHoursError, AttributeError):
            log.warning("the saved quiet_hours setting is not valid; using QUIET_HOURS from .env")

    def state(self, now: datetime) -> dict[str, Any]:
        return {**asdict(self.setting), "quiet_now": is_quiet(now, self.current()),
                "default": asdict(self.default), "timezone": "IST",
                "updated_by": self.updated_by,
                "updated_at": self.updated_at.isoformat() if self.updated_at else None}

    async def update(self, agent: str, now: datetime, *, enabled: Any = ..., start: Any = ...,
                     end: Any = ...) -> dict[str, Any]:
        new = changed(self.setting, enabled=enabled, start=start, end=end)
        old = self.setting
        changes = [{"field": f, "old": getattr(old, f), "new": getattr(new, f)}
                   for f in ("enabled", "start", "end") if getattr(old, f) != getattr(new, f)]
        if changes:
            async with self._sm() as s, s.begin():
                row = await s.get(Setting, KEY, with_for_update=True)
                if row is None:
                    row = Setting(key=KEY, value={})
                    s.add(row)
                row.value, row.updated_by, row.updated_at = asdict(new), agent, now
                events.add(s, "quiet_hours_changed", actor=f"agent:{agent}", at=now,
                           data={"old": asdict(old), "new": asdict(new)})
            self.setting, self.updated_by, self.updated_at = new, agent, now
        return {"quiet_hours": self.state(now), "changes": changes}
