"""Silence rules (TIME-01..03): when the timer acts next, and quiet hours. Pure functions, IST.

    bot message that waits for the customer ─► deadline = now + REMINDER_DELAY_S (stage "waiting")
    deadline passes, stage waiting, fewer than MAX_REMINDERS sent ─► the reminder
        ─► deadline = now + HANDOFF_DELAY_S (stage "reminded")
    deadline passes, stage reminded ─► the no-reply step (desk today, a call later)

A customer reply restarts the clock, but the count of reminders is never reset: after the one
reminder, the next silence goes straight to the no-reply step (Ritu: "One reminder. Then it comes
to my team. We don't spam."). Every timing is in seconds (PHASE_03 D1).

Quiet hours (TIME-03): a reminder due between 21:00 and 08:00 IST waits until 08:00. A desk
handoff is not a message to the customer, so it never waits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from app.clock import to_ist

WAITING = "waiting"  # the reminder is due at the deadline
REMINDED = "reminded"  # the no-reply step is due at the deadline
REMIND = "remind"
ESCALATE = "escalate"
_QUIET = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


@dataclass(frozen=True)
class QuietHours:
    """A daily IST period with no proactive messages. `start > end` wraps past midnight (21:00-08:00)."""

    start: time
    end: time

    def contains(self, at: datetime) -> bool:
        t = to_ist(at).time()
        if self.start <= self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end

    def ends_after(self, at: datetime) -> datetime:
        """The end of the quiet period that contains `at` (call only when `contains(at)`)."""
        local = to_ist(at)
        end = local.replace(hour=self.end.hour, minute=self.end.minute, second=0, microsecond=0)
        return end if end > local else end + timedelta(days=1)


def parse_quiet_hours(value: str | None) -> QuietHours | None:
    """"21:00-08:00" -> QuietHours; "" or None -> None (no quiet hours). A bad value raises ValueError."""
    value = (value or "").strip()
    if not value:
        return None
    m = _QUIET.match(value)
    try:
        if m is None:
            raise ValueError
        start, end = time(int(m[1]), int(m[2])), time(int(m[3]), int(m[4]))
    except ValueError:
        raise ValueError(f"QUIET_HOURS must look like 21:00-08:00, got {value!r}") from None
    if start == end:
        raise ValueError("QUIET_HOURS start and end must differ (leave it empty for none)")
    return QuietHours(start, end)


@dataclass(frozen=True)
class SilenceConfig:
    reminder_delay_s: float = 2700.0
    handoff_delay_s: float = 2700.0
    max_reminders: int = 1
    quiet: QuietHours | None = QuietHours(time(21, 0), time(8, 0))

    def __post_init__(self) -> None:
        if self.reminder_delay_s <= 0 or self.handoff_delay_s <= 0:
            raise ValueError("REMINDER_DELAY_S and HANDOFF_DELAY_S must be more than 0 seconds")
        if self.max_reminders < 0:
            raise ValueError("MAX_REMINDERS can't be negative")


def next_deadline(now: datetime, reminders_sent: int, cfg: SilenceConfig) -> tuple[datetime, str]:
    """After a bot message that waits for the customer (an opener, a question, a read-back, the
    reminder itself): when the timer acts next, and what it does then."""
    if reminders_sent < cfg.max_reminders:
        return now + timedelta(seconds=cfg.reminder_delay_s), WAITING
    return now + timedelta(seconds=cfg.handoff_delay_s), REMINDED


def due_action(stage: str | None, reminders_sent: int, cfg: SilenceConfig) -> str:
    """What a passed deadline means: the reminder, or the no-reply step."""
    if stage == WAITING and reminders_sent < cfg.max_reminders:
        return REMIND
    return ESCALATE


def reminder_time(at: datetime, cfg: SilenceConfig) -> datetime | None:
    """None if a reminder may go out at `at`; otherwise when quiet hours end (it waits until then)."""
    if cfg.quiet is not None and cfg.quiet.contains(at):
        return cfg.quiet.ends_after(at)
    return None


def is_quiet(at: datetime, quiet: QuietHours | None) -> bool:
    return quiet is not None and quiet.contains(at)
