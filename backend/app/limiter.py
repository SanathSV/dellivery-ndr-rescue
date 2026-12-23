"""Sliding-window rate limiter, shared by the TMS queue (TMS-03) and the Sarvam client.

At most `rate_per_min` sends in any rolling 60 s window. We stay under each
provider's limit on purpose: TMS 26 of 30 per key, Sarvam 50 of 60 per account.
A 429 pauses all sends for Retry-After (TMS-04).
The clock is injectable so tests can check the window without waiting.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


class SlidingWindowLimiter:
    def __init__(
        self,
        rate_per_min: int = 26,
        window_s: float = 60.0,
        now: Callable[[], float] = time.monotonic,
        min_interval_s: float = 0.0,
    ):
        """`min_interval_s` spaces sends evenly. Use it for providers that refill a token
        bucket continuously (Sarvam): a burst of 50 at once can still get 429s there."""
        if rate_per_min < 1:
            raise ValueError("rate_per_min must be at least 1")
        self.rate = rate_per_min
        self.window = window_s
        self._now = now
        self._sent: deque[float] = deque()
        self._paused_until = 0.0
        self.min_interval_s = min_interval_s

    def _purge(self, t: float) -> None:
        while self._sent and self._sent[0] <= t - self.window:
            self._sent.popleft()

    def in_window(self) -> int:
        self._purge(self._now())
        return len(self._sent)

    def wait_time(self) -> float:
        """Seconds until one more send is allowed (0 = now)."""
        t = self._now()
        self._purge(t)
        wait = max(0.0, self._paused_until - t)
        if len(self._sent) >= self.rate:
            wait = max(wait, self._sent[0] + self.window - t)
        if self.min_interval_s and self._sent:
            wait = max(wait, self._sent[-1] + self.min_interval_s - t)
        return wait

    def record(self) -> None:
        self._sent.append(self._now())

    def pause(self, seconds: float) -> None:
        """Stop all sends on this key for `seconds` (after a 429)."""
        self._paused_until = max(self._paused_until, self._now() + max(0.0, seconds))

    async def acquire(self, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        while (wait := self.wait_time()) > 0:
            await sleep(wait)
        self.record()
