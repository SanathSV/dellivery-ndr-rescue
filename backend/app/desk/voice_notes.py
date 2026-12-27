"""Voice notes on or off, from the desk (27 Dec).

Two levels. The server decides whether voice notes can exist at all: VOICE_NOTES_ENABLED, the chat on and
a Sarvam key (`main`), because the audio goes to Sarvam unmasked and that needs the client's OK and 0-day
retention. The desk then switches them on or off at any time, with no restart: on by default once the
server allows them. The desk's choice is saved in the `settings` table (key "voice_notes"), so it holds
across restarts and deploys. Every change is an event `voice_notes_changed` by `agent:<name>` (the audit).

Off: the chat page hides its mic at its next refresh, and `POST /api/chat/voice` answers 404 at once.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.engine.events as events
from app.models import Setting

log = logging.getLogger(__name__)

KEY = "voice_notes"


class VoiceNotesSwitch:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]):
        self._sm = sessionmaker
        self.enabled = True  # the desk's choice; it only matters where the server allows voice notes
        self.updated_by: str | None = None
        self.updated_at: datetime | None = None

    async def load(self) -> None:
        """At startup: the desk's saved choice. A bad saved value is ignored (with a warning)."""
        async with self._sm() as s:
            row = await s.get(Setting, KEY)
        if row is None:
            return
        value = (row.value or {}).get("enabled") if isinstance(row.value, dict) else None
        if not isinstance(value, bool):
            log.warning("the saved voice_notes setting is not valid; voice notes stay on")
            return
        self.enabled, self.updated_by, self.updated_at = value, row.updated_by, row.updated_at

    def state(self, available: bool) -> dict[str, Any]:
        return {"available": available, "enabled": self.enabled, "on": available and self.enabled,
                "updated_by": self.updated_by,
                "updated_at": self.updated_at.isoformat() if self.updated_at else None}

    async def update(self, agent: str, now: datetime, enabled: bool) -> bool:
        """Switch voice notes on or off. Returns whether anything changed."""
        if enabled == self.enabled:
            return False
        async with self._sm() as s, s.begin():
            row = await s.get(Setting, KEY, with_for_update=True)
            if row is None:
                row = Setting(key=KEY, value={})
                s.add(row)
            row.value, row.updated_by, row.updated_at = {"enabled": enabled}, agent, now
            events.add(s, "voice_notes_changed", actor=f"agent:{agent}", at=now,
                       data={"old": self.enabled, "new": enabled})
        self.enabled, self.updated_by, self.updated_at = enabled, agent, now
        return True
