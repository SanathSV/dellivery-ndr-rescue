"""Append-only event writer (WB-02): the timeline of every conversation and NDR.

Rows are only ever added. `data` holds ids, template ids, codes and counts, never
message text, names, phone numbers or addresses (SAFE-01): the timeline can be
shown and exported without leaking customer data.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event

# Keys that must never appear in event data (they would carry customer text or PII).
FORBIDDEN_KEYS = frozenset({"text", "safe_text", "name", "customer_name", "phone", "address", "line1", "landmark",
                            "pincode", "payment_link", "mask_map"})


def add(
    session: AsyncSession,
    type_: str,
    *,
    actor: str,
    at: datetime,
    ndr_pk: int | None = None,
    conversation_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> Event:
    bad = FORBIDDEN_KEYS.intersection(data or {})
    if bad:
        raise ValueError(f"event data must not contain {sorted(bad)}")
    event = Event(at=at, ndr_pk=ndr_pk, conversation_id=conversation_id, actor=actor, type=type_, data=data or {})
    session.add(event)
    return event
