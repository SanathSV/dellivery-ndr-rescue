"""Reading our own key's NDR feed, page by page (INT-01, INT-02; M2 pagination).

    startup   full read: GET /v1/ndr?status=open&page=1..N&per_page=50 until next_page is null
    every POLL_INTERVAL_S       tail poll: the last 2 pages (from the latest `total`) and anything after
    every FULL_READ_INTERVAL_S  full re-read

Every page goes through the key's own limiter (26/min, shared with its writes and pincode checks),
and waits while the key has queued writes (PHASE_03 D7: opt-outs and bookings go first). A 429
pauses the key's limiter for Retry-After; a 5xx or timeout is tried again (reads are safe to repeat).

Pages shift (D8): any write closes an NDR, so the open feed loses a row and every later row moves
one place up. Three things keep that from losing NDRs: each NDR is stored once by `ndr_id`; the tail
poll starts from the latest `total`; and the hourly full re-read catches anything a shift skipped.
New NDRs are added at the end of the feed, so an NDR first seen by a tail poll is a `new_arrival`
(it goes first, INT-03). One a full read finds late was only skipped by a shift: backlog, not new.
`last_seen_open_at` is when an NDR was last in the open feed: the pacer only opens NDRs seen since
the latest full read began.

Our own key only: a judge's key is theirs, and its 30/min is for their own conversations.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clock import Clock, SystemClock
import app.engine.events as events
from app.limiter import SlidingWindowLimiter
from app.tms.client import Outcome, TmsClient
from app.tms.ndrs import store_seen

log = logging.getLogger(__name__)

TAIL_PAGES = 2
MAX_PAGES = 1000  # a feed that never ends is a broken feed, not 50,000 NDRs


class FeedUnavailable(RuntimeError):
    """A page could not be read after the retries (the read is incomplete; the next one tries again)."""


@dataclass
class FeedStats:
    full_reads: int = 0
    tail_polls: int = 0
    pages: int = 0
    rows: int = 0
    new: int = 0
    rate_limited: int = 0  # 429s from the TMS (acceptance: none)
    retries: int = 0
    last_total: int | None = None
    last_full_read_pages: int = 0
    last_full_read_rows: int = 0


class FeedReader:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        tms_key_id: int,
        client: TmsClient,
        limiter: SlidingWindowLimiter,
        pending_writes: Callable[[], Awaitable[int]],
        *,
        per_page: int = 50,
        poll_interval_s: float = 60.0,
        full_read_interval_s: float = 3600.0,
        clock: Clock | None = None,
        retry_delays_s: tuple[float, ...] = (1.0, 3.0, 10.0),
        yield_poll_s: float = 1.0,
        max_yield_s: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if per_page < 1 or per_page > 100:
            raise ValueError("FEED_PER_PAGE must be 1..100")
        self._sm = sessionmaker
        self.key_id = tms_key_id
        self.client = client
        self.limiter = limiter
        self._pending_writes = pending_writes
        self.per_page = per_page
        self.poll_interval_s = poll_interval_s
        self.full_read_interval_s = full_read_interval_s
        self.clock = clock or SystemClock()
        self.retry_delays_s = retry_delays_s
        self.yield_poll_s = yield_poll_s
        self.max_yield_s = max_yield_s
        self._sleep = sleep
        self.first_read_done = asyncio.Event()
        # Told how many NDRs were new after a read that found some (the desk's live list, 27 Dec). Must not block.
        self.on_new: Callable[[int], None] | None = None
        self.last_full_read_started_at: datetime | None = None
        self.stats = FeedStats()
        self._task: asyncio.Task[None] | None = None

    # --- lifecycle --------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"feed-{self.key_id}")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                if self._full_read_due():
                    await self.full_read()
                else:
                    await self.tail_poll()
            except asyncio.CancelledError:
                raise
            except FeedUnavailable as exc:
                log.warning("feed read stopped early (%s); trying again in %.0f s", exc, self.poll_interval_s)
            except Exception:  # noqa: BLE001 - e.g. the database is briefly unreachable
                log.exception("feed read failed; trying again in %.0f s", self.poll_interval_s)
            await self._sleep(self.poll_interval_s)

    def _full_read_due(self) -> bool:
        started = self.last_full_read_started_at
        return started is None or self.clock.now() - started >= timedelta(seconds=self.full_read_interval_s)

    # --- reads ------------------------------------------------------------------------------

    async def full_read(self) -> tuple[int, int, int]:
        """Every page of the open feed. Returns (pages, rows, new NDRs)."""
        started = self.clock.now()
        page: int | None = 1
        pages = rows = new = 0
        total = None
        while page is not None:
            data = await self._page(page)
            batch, total, page = _rows(data), data.get("total"), _next(data, page)
            pages, rows = pages + 1, rows + len(batch)
            if pages >= MAX_PAGES and page is not None:
                raise FeedUnavailable(f"more than {MAX_PAGES} pages")
            new += await self._store(batch, self.clock.now(), False)
        self.last_full_read_started_at = started
        self.stats.full_reads += 1
        self.stats.last_total = total if isinstance(total, int) else self.stats.last_total
        self.stats.last_full_read_pages, self.stats.last_full_read_rows = pages, rows
        self.first_read_done.set()
        await self._event("feed_read_done", {"kind": "full", "pages": pages, "ndrs": rows, "new": new,
                                             "total": total, "rate_limited": self.stats.rate_limited})
        log.info("feed: full read of key %s: %d pages, %d NDRs (%d new), total %s",
                 self.key_id, pages, rows, new, total)
        if new:
            self._tell(new)
        return pages, rows, new

    async def tail_poll(self) -> int:
        """The last pages of the open feed, where new NDRs are appended. Returns how many were new."""
        total = self.stats.last_total or 0
        last_page = max(1, math.ceil(total / self.per_page))
        page: int | None = max(1, last_page - TAIL_PAGES + 1)
        new = 0
        while page is not None:
            data = await self._page(page)
            if isinstance(data.get("total"), int):
                self.stats.last_total = data["total"]
            new += await self._store(_rows(data), self.clock.now(), True)
            page = _next(data, page)
        self.stats.tail_polls += 1
        if new:
            await self._event("feed_read_done", {"kind": "tail", "new": new, "total": self.stats.last_total})
            log.info("feed: %d new NDRs on key %s", new, self.key_id)
            self._tell(new)
        return new

    def _tell(self, new: int) -> None:
        if self.on_new is not None:
            try:
                self.on_new(new)
            except Exception:  # noqa: BLE001 - a listener must never stop the feed
                log.exception("feed: on_new failed")

    async def _page(self, page: int) -> dict[str, Any]:
        for delay in (*self.retry_delays_s, None):
            await self._yield_to_writes()
            await self.limiter.acquire()
            res = await self.client.list_ndrs(status="open", page=page, per_page=self.per_page)
            if res.ok and isinstance(res.data, dict):
                self.stats.pages += 1
                return res.data
            if res.outcome is Outcome.RATE_LIMITED:
                self.stats.rate_limited += 1
                self.limiter.pause(res.retry_after_s or 5.0)  # every send on this key waits, writes too
            elif res.outcome is not Outcome.TRANSIENT:
                raise FeedUnavailable(f"page {page}: TMS answered {res.status} {res.code or ''}".strip())
            if delay is None:
                break
            self.stats.retries += 1
            await self._sleep(delay)
        raise FeedUnavailable(f"page {page}: no answer after {len(self.retry_delays_s) + 1} tries")

    async def _yield_to_writes(self) -> None:
        """Opt-outs and bookings first: wait while this key has queued writes (at most max_yield_s)."""
        waited = 0.0
        while waited < self.max_yield_s and await self._pending_writes() > 0:
            await self._sleep(self.yield_poll_s)
            waited += self.yield_poll_s

    async def _store(self, batch: list[dict[str, Any]], seen_at: datetime, mark_new: bool) -> int:
        if not batch:
            return 0
        async with self._sm() as s, s.begin():
            new = await store_seen(s, self.key_id, batch, seen_at, new_arrival=mark_new)
        self.stats.rows += len(batch)
        self.stats.new += new
        return new

    async def _event(self, type_: str, data: dict[str, Any]) -> None:
        async with self._sm() as s, s.begin():
            events.add(s, type_, actor="intake", at=self.clock.now(), data={"tms_key_id": self.key_id, **data})


def _rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("data")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _next(data: dict[str, Any], current: int) -> int | None:
    """The next page to read; None at the end (or if the TMS points backwards, which would loop)."""
    nxt = data.get("next_page")
    return nxt if isinstance(nxt, int) and nxt > current else None
