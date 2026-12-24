"""Pincode checks against the TMS, with a short cache (CONV-05, TMS-08, PHASE_02 D2/D3).

Karan (kick-off): "There's a pincode endpoint. Use it before writing the address."
`stage_address` asks this service before it reads an address back, so a pincode the TMS
doesn't serve is caught in the chat, not by a failed write.

- Read straight through the key's own rate limiter (26/min, shared with its writes), not
  as a queue job: the answer is needed mid-turn, like the NDR read at conversation start.
- Cache per (TMS key, pincode): each key is its own client system, so one tenant's answer
  is never used for another. TTL `PINCODE_CACHE_TTL_S` (default 3600; 600 in production;
  0 = no cache). Serviceability can change, but a stale "serviceable" cannot make the bot
  promise anything: "Booked" only follows the TMS accepting the address write, which checks
  the pincode itself. When that write is refused, `record_refusal` corrects the entry at once.
- A 5xx or timeout gets one quick retry; after that the answer is "unknown" (None) and the
  address is read back anyway (the write is the last check, D4).
- Format first: anything but six digits is invalid without a TMS call.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.clock import Clock, SystemClock
from app.limiter import SlidingWindowLimiter
from app.rules import pincode as rules_pincode
from app.tms.client import Outcome, TmsClient

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PincodeAnswer:
    valid: bool
    serviceable: bool
    cached: bool = False


class PincodeService:
    def __init__(self, client_for: Callable[[int], TmsClient], limiter_for: Callable[[int], SlidingWindowLimiter],
                 ttl_s: float = 3600.0, clock: Clock | None = None, retry_delay_s: float = 0.5):
        self._client_for = client_for
        self._limiter_for = limiter_for
        self.ttl_s = ttl_s
        self._clock = clock or SystemClock()
        self._retry_delay_s = retry_delay_s
        self._cache: dict[tuple[int, str], tuple[datetime, bool, bool]] = {}
        self.tms_reads = 0  # how many times the TMS was asked (tests, logs)

    async def check(self, tms_key_id: int, pincode: str) -> PincodeAnswer | None:
        """Valid and serviceable on this key's TMS; None when the TMS could not answer."""
        pin = rules_pincode.normalize(pincode)
        if not rules_pincode.is_valid_format(pincode) or len(pin) != rules_pincode.LENGTH:
            return PincodeAnswer(False, False)
        hit = self._cache.get((tms_key_id, pin))
        if hit is not None and hit[0] > self._clock.now():
            return PincodeAnswer(hit[1], hit[2], cached=True)
        data = await self._read(tms_key_id, pin)
        if data is None:
            return None
        answer = PincodeAnswer(bool(data.get("valid")), bool(data.get("serviceable")))
        self._remember(tms_key_id, pin, answer.valid, answer.serviceable)
        return answer

    def record_refusal(self, tms_key_id: int, pincode: str, code: str | None) -> None:
        """The TMS refused an address write for this pincode: correct the cache now (D2)."""
        pin = rules_pincode.normalize(pincode)
        if code in ("NOT_SERVICEABLE", "BAD_PINCODE") and pin:
            self._remember(tms_key_id, pin, code != "BAD_PINCODE", False, force=True)

    async def lookup_as(self, tms_key_id: int, pincode: str) -> dict[str, Any] | None:
        """The TMS's own answer shape, for a fake TMS that forwards pincode reads (test mode, D7)."""
        a = await self.check(tms_key_id, pincode)
        return None if a is None else {"pincode": pincode, "valid": a.valid, "serviceable": a.serviceable}

    # --- internals -----------------------------------------------------------------

    def _remember(self, key_id: int, pin: str, valid: bool, serviceable: bool, force: bool = False) -> None:
        if self.ttl_s <= 0 and not force:
            return
        ttl = self.ttl_s if self.ttl_s > 0 else 0.0
        self._cache[(key_id, pin)] = (self._clock.now() + timedelta(seconds=ttl), valid, serviceable)

    async def _read(self, key_id: int, pin: str) -> dict[str, Any] | None:
        client, limiter = self._client_for(key_id), self._limiter_for(key_id)
        for attempt in (1, 2):
            await limiter.acquire()
            self.tms_reads += 1
            res = await client.get_pincode(pin)
            if res.ok and isinstance(res.data, dict):
                return res.data
            if res.outcome is Outcome.REJECTED:
                if res.status == 404:  # the sandbox's answer to a malformed pincode ("No such route")
                    return {"valid": False, "serviceable": False}
                # 401/403/400 say nothing about the pincode: unknown, not "invalid"
                log.warning("pincode check refused on key %s (HTTP %s); reading the address back anyway",
                            key_id, res.status)
                return None
            if res.outcome is Outcome.RATE_LIMITED:
                limiter.pause(res.retry_after_s or 5.0)
                log.info("pincode check rate limited on key %s; reading the address back anyway", key_id)
                return None
            if attempt == 1:
                await asyncio.sleep(self._retry_delay_s)
        log.info("pincode check unavailable on key %s after a retry; reading the address back anyway", key_id)
        return None


class ForwardedPincodes:
    """A fake TMS's pincode source that asks the real TMS through our own key (test mode, D7).

    Pincode reads have no side effects and need no AWB, so the fake can forward them. Dates
    are not forwarded: test mode pins "today" and the TMS only judges a date through a write."""

    def __init__(self, service: PincodeService, own_key_id: int):
        self._service = service
        self._key = own_key_id

    async def lookup(self, pincode: str) -> dict[str, Any] | None:
        return await self._service.lookup_as(self._key, pincode)
