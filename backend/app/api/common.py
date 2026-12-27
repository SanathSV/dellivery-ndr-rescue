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

from app.auth import Signer, TryLimiter
from app.engine.engine import ConversationNotFound, Engine
from app.live.hub import Hub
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
    brands: Any = None  # app.desk.brands.BrandBook (Phase 4)
    quiet_hours: Any = None  # app.desk.quiet_hours.QuietHoursSwitch: the night pause the desk can change
    speech: Any = None  # app.speech.SarvamSpeech, when the chat is on and a Sarvam key is set (27 Dec)
    voice_notes: Any = None  # app.desk.voice_notes.VoiceNotesSwitch: the desk's on/off (27 Dec)

    def voice_notes_on(self) -> bool:
        """The server allows voice notes and the desk has them on."""
        return self.speech is not None and (self.voice_notes is None or self.voice_notes.enabled)
    voice_note_max_bytes: int = 1_500_000


@dataclass
class WebState:
    """What the web chat and the desk console share (Phase 4): token signing, try limits, the live hub.
    Made with the app (not at startup), so routers and sockets can reach it from `app.state.web`."""
    signer: Signer
    hub: Hub
    chat_awb: TryLimiter  # wrong AWB / last-4 pairs per AWB (D4)
    chat_ip: TryLimiter  # ... and per client address (stops guessing across AWBs)
    login_ip: TryLimiter  # wrong desk passwords per client address (D6)
    origins: tuple[str, ...]
    chat_ttl_s: float
    desk_ttl_s: float
    desk_password: str | None
    demo_ndr: bool
    rto_cost: tuple[float, float]
    assumed_success: float


def web(request: Any) -> WebState:
    return request.app.state.web


def client_ip(request: Any) -> str:
    """The caller's address. Behind Caddy (EC2) every request comes from the proxy, which sets
    X-Forwarded-For to the real client (it ignores a client-sent one by default), so its last entry
    is used; locally there is no proxy."""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[-1].strip()[:64]
    return request.client.host if request.client else "unknown"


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
    ndr_pk = await lookup_ndr(svc, key_id, awb)
    if isinstance(ndr_pk, JSONResponse):
        return ndr_pk
    reply = await svc.engine.start_conversation(ndr_pk, source=source, is_eval=is_eval)
    return {"conversation_id": reply.conversation_id, "messages": messages(reply.messages)}


async def lookup_ndr(svc: Services, key_id: int, awb: str) -> int | JSONResponse:
    """Read one NDR by AWB with this TMS key (`GET /v1/ndr?awb=`) and store it. Returns its row id."""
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
        return await upsert_ndr(s, key_id, match[0])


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
