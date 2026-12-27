"""Opening conversations for stored NDRs at a safe pace, most urgent first (INT-03..06).

    every PACER_INTERVAL_S (3 s = 20 a minute), after the feed's first full read:
      quiet hours (21:00-08:00 IST)                 -> nothing (no proactive messages at night)
      our key has > PACER_MAX_QUEUE queued writes   -> nothing (the TMS is behind: writes first)
      the next NDR by priority:
        COD >= the brand's threshold                -> the desk, no bot contact (INT-05); next NDR
                                                       (Phase 4: per brand from the console, D15;
                                                       HIGH_VALUE_THRESHOLD when the brand has none)
        otherwise                                   -> Engine.start_conversation(source="pacer")

Priority (INT-03): new arrivals first; then FUTURE_DELIVERY_REQUESTED > COD_NOT_READY >
ADDRESS_ISSUE > CUSTOMER_NOT_REACHABLE > CUSTOMER_REFUSED; then attempt 2 before attempt 1; then the
most recent attempt.

Never picked: an NDR that already has a conversation; one the feed hasn't listed as open since the
latest full read began (closed meanwhile); a phone that opted out on this tenant; a phone with an
open conversation on this tenant (INT-06: one at a time). PACER_MAX_OPENERS caps the total (0 = no cap).
`waiting()` lists, for the desk, the NDRs not contacted yet and why (27 Dec): every sandbox test NDR has
the same phone, so a new one waits while an earlier one is open, and the desk shows it on hold.
PACER_NEW_ONLY (26 Dec): only new arrivals, i.e. NDRs first seen by a tail poll after the first full read.
The backlog that was already in the feed is left alone (on the demo server: the sandbox's 2,000 sample
NDRs, which no one can answer). An NDR that arrives while the server is restarting is found by the
startup full read and counts as backlog, so it is not opened.

Off by default (PACER_ENABLED=false, PHASE_03 D9): until customers have a way to answer (the Phase 4
web chat), every opener would come back as a no-reply desk item.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, exists, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.clock import Clock, SystemClock
import app.engine.events as events
from app.models import Conversation, Ndr, OptOut
from app.rules.brands import BrandRules, defaults, is_high_value
from app.rules.silence import QuietHours, is_quiet

log = logging.getLogger(__name__)

PRIORITY = ("FUTURE_DELIVERY_REQUESTED", "COD_NOT_READY", "ADDRESS_ISSUE", "CUSTOMER_NOT_REACHABLE",
            "CUSTOMER_REFUSED")
# A conversation in any other state is still open: the phone gets no second one (INT-06).
CLOSED_STATES = ("booked", "returned", "opted_out", "closed")

OPENED, HIGH_VALUE, QUIET, BACKPRESSURE, EMPTY, CAPPED = (
    "opened", "high_value", "quiet_hours", "backpressure", "empty", "capped")


@dataclass
class PacerStats:
    openers: int = 0
    high_value: int = 0
    paused: dict[str, int] | None = None

    def __post_init__(self) -> None:
        self.paused = self.paused or {}


class Pacer:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        tms_key_id: int,
        *,
        open_conversation: Callable[[int], Awaitable[Any]],
        to_desk: Callable[[int, str], Awaitable[Any]],
        pending_writes: Callable[[], Awaitable[int]],
        feed_ready: asyncio.Event,
        open_since: Callable[[], datetime | None],
        interval_s: float = 3.0,
        max_queue: int = 50,
        max_openers: int = 0,
        new_only: bool = False,
        high_value_threshold: float = 1500.0,
        quiet: QuietHours | None | Callable[[], QuietHours | None] = None,
        clock: Clock | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        brand_rules: Callable[[str | None], Awaitable[BrandRules]] | None = None,
    ):
        """`open_conversation(ndr_pk)`: sends the opener. `to_desk(ndr_pk, reason)`: a desk item, no message.
        `feed_ready`: set after the feed's first full read. `open_since()`: when the latest full read began.
        `quiet`: fixed quiet hours, or a function asked on every tick (the desk's switch, 26 Dec)."""
        if interval_s <= 0:
            raise ValueError("PACER_INTERVAL_S must be more than 0 seconds")
        self._sm = sessionmaker
        self.key_id = tms_key_id
        self._open = open_conversation
        self._to_desk = to_desk
        self._pending_writes = pending_writes
        self._feed_ready = feed_ready
        self._open_since = open_since
        self.interval_s = interval_s
        self.max_queue = max_queue
        self.max_openers = max_openers
        self.new_only = new_only
        self.high_value_threshold = Decimal(str(high_value_threshold))
        self._brand_rules = brand_rules  # Phase 4: the brand's own threshold, read at use time
        self.quiet = quiet
        self.clock = clock or SystemClock()
        self._sleep = sleep
        self.stats = PacerStats()
        self._paused_for: str | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"pacer-{self.key_id}")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        await self._feed_ready.wait()
        while True:
            try:
                if await self.tick() == CAPPED:
                    log.info("pacer: %d openers sent, the cap (PACER_MAX_OPENERS); stopping", self.stats.openers)
                    return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad NDR must not stop the pacer
                log.exception("pacer tick failed")
            await self._sleep(self.interval_s)

    async def tick(self) -> str:
        """At most one opener. Returns what happened."""
        if self.max_openers and self.stats.openers >= self.max_openers:
            return CAPPED
        quiet = self.quiet() if callable(self.quiet) else self.quiet
        if is_quiet(self.clock.now(), quiet):
            return await self._pause(QUIET)
        if await self._pending_writes() > self.max_queue:
            return await self._pause(BACKPRESSURE)
        while True:
            ndr = await self.next_ndr()
            if ndr is None:
                return await self._pause(EMPTY)
            if await self._high_value(ndr):
                await self._to_desk(ndr.id, "high_value")  # no bot contact; doesn't use the pace
                self.stats.high_value += 1
                continue
            await self._resume()
            await self._open(ndr.id)
            self.stats.openers += 1
            return OPENED

    def _not_contacted(self, since: datetime) -> list[Any]:
        """NDRs this pacer would open, before the one-at-a-time rule: ours, (new,) still open, no
        conversation yet, the phone didn't opt out."""
        return [
            Ndr.tms_key_id == self.key_id,
            Ndr.new_arrival.is_(True) if self.new_only else true(),
            Ndr.last_seen_open_at >= since,
            ~exists().where(Conversation.ndr_pk == Ndr.id),
            ~exists().where(OptOut.tms_key_id == Ndr.tms_key_id, OptOut.phone == Ndr.phone),
        ]

    @staticmethod
    def _phone_busy() -> Any:
        """The phone has an open conversation on this tenant (INT-06)."""
        other_conv, other_ndr = aliased(Conversation), aliased(Ndr)
        return exists().where(other_conv.ndr_pk == other_ndr.id, other_ndr.tms_key_id == Ndr.tms_key_id,
                              other_ndr.phone == Ndr.phone, other_conv.state.notin_(CLOSED_STATES))

    @staticmethod
    def _order() -> tuple[Any, ...]:
        rank = case({r: i for i, r in enumerate(PRIORITY)}, value=Ndr.reason_code, else_=len(PRIORITY))
        return (Ndr.new_arrival.desc(), rank, Ndr.attempt_no.desc().nulls_last(),
                Ndr.attempted_at.desc().nulls_last(), Ndr.id)

    async def next_ndr(self) -> Ndr | None:
        since = self._open_since()
        if since is None:
            return None
        query = select(Ndr).where(*self._not_contacted(since), ~self._phone_busy()).order_by(*self._order()).limit(1)
        async with self._sm() as s:
            return await s.scalar(query)

    async def waiting(self, *, where: tuple[Any, ...] = (), limit: int = 50) -> list[dict[str, Any]]:
        """For the desk (27 Dec): NDRs read from the TMS with no message sent yet, in the pacer's order,
        and why: `phone_busy` (another conversation on the same phone is open: `blocked_by`), `night_pause`
        (quiet hours: the opener goes when they end) or `next` (it goes within a few seconds). Sends nothing.
        `where`: extra conditions on Ndr (the desk's filters)."""
        since = self._open_since()
        if since is None:
            return []
        async with self._sm() as s:
            rows = (await s.scalars(select(Ndr).where(*self._not_contacted(since), *where)
                                    .order_by(*self._order()).limit(limit))).all()
            phones = {n.phone for n in rows if n.phone}
            open_by_phone: dict[str, tuple[str, str, str]] = {}
            if phones:
                found = (await s.execute(
                    select(Ndr.phone, Conversation.id, Ndr.awb, Conversation.state)
                    .join(Ndr, Ndr.id == Conversation.ndr_pk)
                    .where(Ndr.tms_key_id == self.key_id, Ndr.phone.in_(phones),
                           Conversation.state.notin_(CLOSED_STATES))
                    .order_by(Conversation.created_at, Conversation.id))).all()
                for phone, cid, awb, state in found:
                    open_by_phone.setdefault(phone, (cid, awb, state))
        quiet = self.quiet() if callable(self.quiet) else self.quiet
        now = self.clock.now()
        night = is_quiet(now, quiet)
        out = []
        for n in rows:
            blocker = open_by_phone.get(n.phone) if n.phone else None
            why = "phone_busy" if blocker else "night_pause" if night else "next"
            out.append({
                "awb": n.awb, "ndr_id": n.ndr_id, "brand": n.brand, "reason_code": n.reason_code,
                "customer_name": n.customer_name, "language": n.preferred_language,
                "cod_amount": float(n.cod_amount) if n.cod_amount is not None else None,
                "new_arrival": n.new_arrival, "read_at": n.ingested_at.isoformat() if n.ingested_at else None,
                "why": why,
                "blocked_by": {"conversation_id": blocker[0], "awb": blocker[1], "state": blocker[2]} if blocker else None,
                "opener_at": quiet.ends_after(now).isoformat() if night and quiet is not None and not blocker else None,
            })
        return out

    async def _high_value(self, ndr: Ndr) -> bool:
        rules = await self._brand_rules(ndr.brand) if self._brand_rules else defaults(self.high_value_threshold)
        return is_high_value(ndr.cod_amount, ndr.payment_mode, rules)

    async def _pause(self, why: str) -> str:
        assert self.stats.paused is not None
        self.stats.paused[why] = self.stats.paused.get(why, 0) + 1
        if self._paused_for != why:  # the timeline gets the change, not every tick
            self._paused_for = why
            await self._event("pacer_paused", {"why": why})
        return why

    async def _resume(self) -> None:
        if self._paused_for is not None:
            self._paused_for = None
            await self._event("pacer_resumed", {})

    async def _event(self, type_: str, data: dict[str, Any]) -> None:
        async with self._sm() as s, s.begin():
            events.add(s, type_, actor="pacer", at=self.clock.now(), data={"tms_key_id": self.key_id, **data})
