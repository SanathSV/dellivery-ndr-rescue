"""The silence timer loop (TIME-02): acts on every conversation whose silence deadline has passed.

    loop: conversations with silence_deadline <= now (oldest first) ─► on_silence(id), one by one
          then sleep until the earliest future deadline, at most TIMER_SCAN_S,
          or until the engine reports an earlier deadline (poke)

So a 10 s REMINDER_DELAY_S fires within milliseconds of its deadline, and TIMER_SCAN_S is only a
safety net. The deadlines live in the database, so after a restart the first pass picks up every
overdue one, once: `on_silence` saves the reminder and its count in one transaction.

Test conversations are never timed here (PHASE_03 D6): test mode moves their clock itself.
One conversation failing is logged (no PII) and skipped; the loop never dies.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clock import Clock, SystemClock
from app.models import Conversation

log = logging.getLogger(__name__)

OnSilence = Callable[[str], Awaitable[object]]


class SilenceTimers:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], on_silence: OnSilence, *,
                 scan_s: float = 30.0, clock: Clock | None = None, batch: int = 200):
        if scan_s <= 0:
            raise ValueError("TIMER_SCAN_S must be more than 0 seconds")
        self._sm = sessionmaker
        self._on_silence = on_silence
        self.scan_s = scan_s
        self.clock = clock or SystemClock()
        self.batch = batch
        self._wake = asyncio.Event()
        self._wake_at: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self.handled = 0  # conversations acted on (for tests and logs)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="silence-timers")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def poke(self, deadline: datetime) -> None:
        """The engine set a deadline. Wake now if it is earlier than the planned wake-up."""
        if self._wake_at is None or deadline < self._wake_at:
            self._wake.set()

    async def run_once(self) -> tuple[int, datetime | None]:
        """Act on every due conversation. Returns (how many, the next future deadline or None)."""
        handled = 0
        while True:
            now = self.clock.now()
            async with self._sm() as s:
                due = list((await s.scalars(
                    select(Conversation.id)
                    .where(Conversation.silence_deadline <= now, Conversation.source != "test")
                    .order_by(Conversation.silence_deadline).limit(self.batch))).all())
            for cid in due:
                try:
                    await self._on_silence(cid)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - one conversation must not stop the others
                    log.exception("silence timer failed for conversation %s", cid)
            handled += len(due)
            if len(due) < self.batch:
                break
        # Measured from the `now` of the last due query, not a new now: a deadline that passed in
        # between (or that a sleep woke a few ms too early for: Windows timers are ~15 ms coarse) comes
        # back as "due now" (sleep 0) instead of being skipped until TIMER_SCAN_S. Deadlines at or
        # before that `now` were acted on above, so a conversation that keeps failing can't spin the loop.
        async with self._sm() as s:
            nxt = await s.scalar(select(func.min(Conversation.silence_deadline))
                                 .where(Conversation.silence_deadline > now, Conversation.source != "test"))
        self.handled += handled
        return handled, nxt

    async def _run(self) -> None:
        while True:
            try:
                self._wake.clear()
                self._wake_at = None  # while running, any new deadline means "look again"
                _, nxt = await self.run_once()
                sleep = self.scan_s
                if nxt is not None:
                    sleep = min(sleep, max(0.0, (nxt - self.clock.now()).total_seconds()))
                self._wake_at = self.clock.now() + timedelta(seconds=sleep)
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=sleep)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - e.g. the database is briefly unreachable
                log.exception("silence timer loop error; retrying in %.0f s", self.scan_s)
                await asyncio.sleep(self.scan_s)
