"""In-process publish/subscribe for the live pages (CH-01, PHASE_04 D2). No app imports.

The engine calls `publish` after it saved something; each open socket has a small queue. A notice
only says WHAT changed; the socket handler reads the data itself (messages after the client's last
id), so a missed or dropped notice costs nothing: the next one, or a reconnect, catches up.

Topics: `conv:<conversation id>` (that customer's chat page) and `desk` (every console).
Single process, as agreed for the pilot: a second server process would need a shared bus.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)

DESK = "desk"


def conversation_topic(conversation_id: str) -> str:
    return f"conv:{conversation_id}"


class Hub:
    def __init__(self, queue_size: int = 64):
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self.queue_size = queue_size

    def subscribe(self, topic: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(self.queue_size)
        self._subs.setdefault(topic, set()).add(q)
        return q

    def unsubscribe(self, topic: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subs.get(topic)
        if subs is not None:
            subs.discard(q)
            if not subs:
                del self._subs[topic]

    def publish(self, topic: str, notice: dict[str, Any]) -> int:
        """Never blocks and never raises: a full queue drops the notice (the client resyncs)."""
        n = 0
        for q in list(self._subs.get(topic, ())):
            try:
                q.put_nowait(notice)
                n += 1
            except asyncio.QueueFull:
                log.debug("live: a slow socket on %s missed a notice", topic.split(":")[0])
        return n

    def changed(self, conversation_id: str, kind: str = "update") -> None:
        """A conversation changed: tell its chat page and every console."""
        self.publish(conversation_topic(conversation_id), {"type": "changed", "kind": kind})
        self.publish(DESK, {"type": "changed", "conversation_id": conversation_id, "kind": kind})

    def subscribers(self, topic: str) -> int:
        return len(self._subs.get(topic, ()))
