"""What the three adapters share: request/response models, errors, and the two engine calls.

Response shapes are the eval contract (CH-04): start → {"conversation_id", "messages": [{"text"}]},
message → {"messages": [{"text"}]}. Errors are {"error": "..."}.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.engine.engine import ConversationNotFound, Engine
from app.models import Conversation
from app.tms.client import Outcome
from app.tms.ndrs import upsert_ndr
from app.tms.pincodes import PincodeService
from app.tms.queue import JobQueue
from app.tms.registry import TmsRegistry

MAX_BODY_TEXT = 20_000  # far above the 2,000 chars the engine keeps; stops absurd bodies
# The sandbox answers ~1 in 10 reads with a random 5xx (24 Dec: 3 of 33 NDR lookups in one rehearsal),
# so a lookup that fails that way is tried again before the judge gets a 502. Reads are safe to repeat.
LOOKUP_RETRY_DELAYS_S: tuple[float, ...] = (0.5, 1.5)


class MessageIn(BaseModel):
    text: str = Field(max_length=MAX_BODY_TEXT)


@dataclass
class Services:
    sessionmaker: async_sessionmaker[AsyncSession]
    registry: TmsRegistry
    queue: JobQueue
    engine: Engine | None  # None when no model is configured (SARVAM_API_KEY missing)
    own_key_id: int | None = None
    pincodes: PincodeService | None = None
    test_tms: dict[str, Any] = field(default_factory=dict)  # test mode: conversation id -> its FakeTms
    feed: Any = None  # app.intake.feed.FeedReader on our own key, when INTAKE_ENABLED (Phase 3)
    pacer: Any = None  # app.intake.pacer.Pacer, when PACER_ENABLED


def services(request: Request) -> Services:
    return request.app.state.services


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def messages(texts: list[str]) -> list[dict[str, str]]:
    return [{"text": t} for t in texts]


async def open_conversation(svc: Services, key_id: int, awb: str, *, source: str,
                            is_eval: bool = False) -> dict[str, Any] | JSONResponse:
    """Read the NDR with this conversation's TMS key, store it, start the conversation."""
    if svc.engine is None:
        return error(503, "the agent is not configured (SARVAM_API_KEY is not set)")
    client = svc.registry.client_for(key_id)
    for delay in (*LOOKUP_RETRY_DELAYS_S, None):
        await svc.queue.limiter(key_id).acquire()  # the key's 26/min budget covers reads too
        res = await client.get_ndr_by_awb(awb)
        if res.outcome is not Outcome.TRANSIENT or delay is None:
            break
        await asyncio.sleep(delay)
    if res.status == 401:
        return error(401, "the TMS rejected this API key")
    if res.outcome is Outcome.RATE_LIMITED:
        svc.queue.limiter(key_id).pause(res.retry_after_s or 5.0)
        return error(503, "the TMS is rate limiting this key; try again shortly")
    if res.status == 404:
        return error(404, "no NDR with this AWB for this TMS key")
    if not res.ok:
        return error(502, f"the TMS did not answer the NDR lookup (status {res.status})")
    rows = res.data.get("data") if isinstance(res.data, dict) else None
    match = [r for r in rows or [] if isinstance(r, dict) and r.get("awb") == awb]
    if not match:
        return error(404, "no NDR with this AWB for this TMS key")
    async with svc.sessionmaker() as s, s.begin():
        ndr_pk = await upsert_ndr(s, key_id, match[0])
    reply = await svc.engine.start_conversation(ndr_pk, source=source, is_eval=is_eval)
    return {"conversation_id": reply.conversation_id, "messages": messages(reply.messages)}


async def take_turn(svc: Services, conversation_id: str, text: str,
                    sources: tuple[str, ...]) -> dict[str, Any] | JSONResponse:
    """One customer message. Each adapter only serves its own conversations (eval vs internal/test)."""
    if svc.engine is None:
        return error(503, "the agent is not configured (SARVAM_API_KEY is not set)")
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, conversation_id)
    if conv is None or conv.source not in sources:
        return error(404, "unknown conversation")
    try:
        reply = await svc.engine.handle_message(conversation_id, text)
    except ConversationNotFound:
        return error(404, "unknown conversation")
    return {"messages": messages(reply.messages)}
