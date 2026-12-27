"""The customer's web chat (CH-01, CH-02; PHASE_04 D4, D5, D17). Mounted with CHAT_ENABLED=true.

    POST /api/chat/start {awb, phone_last4}   → {session, conversation_id, state, agent, messages, quick_replies}
    GET  /api/chat/messages?after=<id>        everything after the page's last message id
    POST /api/chat/messages {text, after}     one customer message, answered after the turn is acted on
    POST /api/chat/voice  (body: the audio)   a voice note → {text}; the page sends it as the customer's message
                                              (27 Dec; off when the desk switches voice notes off)
    WS   /ws/chat  first frame {"type": "auth", "session", "after"}; then the server pushes new messages

The session is a signed token for ONE conversation (Authorization: Bearer). The customer proves who
they are with the AWB and the last 4 digits of the NDR's phone; 5 wrong pairs lock that AWB for 15
minutes. Only our own key's NDRs and our own conversations (pacer, http, web) are served: eval
(judges') and test conversations never are. A customer with no conversation yet starts one
(source `web`, any hour: they asked); a high-value NDR goes to the desk with one holding line.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Header, Query, Request, WebSocket
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

import app.engine.events as events
from app.api import sockets
from app.api.common import MAX_BODY_TEXT, Services, WebState, client_ip, error, lookup_ndr, services, web
from app.auth import CHAT, bearer
from app.engine.engine import ConversationNotFound
from app.live.hub import conversation_topic
from app.models import Conversation, Message, Ndr
from app.rules import identity
from app.rules.brands import defaults, is_high_value
from app.speech import SpeechError

router = APIRouter(prefix="/api/chat")
socket_router = APIRouter()

SERVED = ("pacer", "http", "web")
DEFAULT_THRESHOLD = 1500  # only when no brand store is wired (tests); the app passes HIGH_VALUE_THRESHOLD
NO_MATCH = "That AWB and phone number don't match. Check the AWB on your parcel or SMS, and the last 4 digits."
READBACKS = ("readback.", "reminder.readback.")
YES_NO = {"en": ("Yes", "No"), "hinglish": ("Haan", "Nahi"), "hi": ("हाँ", "नहीं"), "ta": ("ஆம்", "இல்லை"),
          "te": ("అవును", "కాదు"), "kn": ("ಹೌದು", "ಇಲ್ಲ")}
# What the customer is shown about the conversation (never the internal state names).
CUSTOMER_STATE = {"active": "open", "awaiting_confirm": "open", "writing": "confirming", "desk": "team",
                  "handoff_pending": "team", "booked": "done", "returned": "done", "closed": "done",
                  "opted_out": "opted_out"}
MAX_MESSAGES_PER_MIN = 12
MAX_VOICE_PER_MIN = 4
_recent: dict[str, deque[float]] = {}
_recent_voice: dict[str, deque[float]] = {}
SPEECH_ERROR = {
    "bad_audio": (422, "We couldn't hear that recording. Please try again, or type your message."),
    "busy": (503, "Voice notes are busy right now. Please try again in a minute, or type your message."),
    "unavailable": (503, "Voice notes aren't working right now. Please type your message."),
}
_starting: dict[int, asyncio.Lock] = {}  # one start per NDR at a time: two tabs never make two conversations


class StartIn(BaseModel):
    awb: str = Field(max_length=64)
    phone_last4: str = Field(max_length=16)


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_BODY_TEXT)
    after: int = Field(default=0, ge=0)


def _session(request_or_ws: Any, authorization: str | None) -> str | None:
    claims = web(request_or_ws).signer.verify(bearer(authorization), CHAT)
    return claims.get("c") if claims else None


async def snapshot(svc: Services, cid: str, after: int = 0) -> dict[str, Any] | None:
    """The page's view: messages after `after` (customer-safe fields only), state, agent, quick replies."""
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, cid)
        if conv is None or conv.source not in SERVED:
            return None
        rows = (await s.scalars(select(Message).where(Message.conversation_id == cid, Message.id > after)
                                .order_by(Message.id))).all()
        last_out = await s.scalar(select(Message.template_id).where(
            Message.conversation_id == cid, Message.direction == "out").order_by(Message.id.desc()).limit(1))
        brand = await s.scalar(select(Ndr.brand).where(Ndr.id == conv.ndr_pk))
    agent = (conv.taken_over_by or "").split(" ")[0] or None
    asking = conv.state == "awaiting_confirm" and (last_out or "").startswith(READBACKS) and not conv.taken_over_by
    quick = list(YES_NO.get(conv.language, YES_NO["en"])) if asking else []
    return {
        "conversation_id": cid, "brand": brand, "language": conv.language,
        "state": "team" if conv.taken_over_by else CUSTOMER_STATE.get(conv.state, "open"),
        "agent": agent, "quick_replies": quick, "voice_notes": svc.voice_notes_on(),
        "messages": [{"id": m.id, "from": m.sender, "author": (m.author or "").split(" ")[0] or None,
                      "text": m.text, "at": m.created_at.isoformat()} for m in rows],
    }


@router.post("/start")
async def start(body: StartIn, request: Request) -> Any:
    svc, w = services(request), web(request)
    if svc.own_key_id is None:
        return error(503, "the chat is not available right now")
    ip = client_ip(request)
    awb = identity.clean_awb(body.awb)
    if w.chat_ip.locked_for(ip) or (awb and w.chat_awb.locked_for(awb.upper())):
        left = max(w.chat_ip.locked_for(ip), w.chat_awb.locked_for(awb.upper()) if awb else 0)
        return error(429, f"Too many tries. Please try again in {max(1, round(left / 60))} minutes.")
    ndr = await _find_ndr(svc, awb) if awb else None
    if ndr is None or not identity.matches(ndr.phone, body.phone_last4):
        w.chat_ip.miss(ip)
        if awb:
            w.chat_awb.miss(awb.upper())
        await _event(svc, "chat_login_failed", ndr.id if ndr else None, None, {"awb_found": ndr is not None})
        return error(401, NO_MATCH)
    w.chat_awb.clear(awb.upper())  # type: ignore[union-attr]
    cid = await _conversation_for(svc, ndr)
    if isinstance(cid, JSONResponse):
        return cid
    token, exp = w.signer.sign(CHAT, w.chat_ttl_s, c=cid)
    snap = await snapshot(svc, cid)
    return {"session": token, "expires_at": exp, **(snap or {})}


@router.get("/messages")
async def read(request: Request, after: int = Query(default=0, ge=0),
               authorization: str | None = Header(default=None)) -> Any:
    cid = _session(request, authorization)
    if cid is None:
        return error(401, "your chat session has ended: open the chat again")
    snap = await snapshot(services(request), cid, after)
    return snap if snap is not None else error(404, "unknown conversation")


@router.post("/messages")
async def send(body: ChatIn, request: Request, authorization: str | None = Header(default=None)) -> Any:
    svc = services(request)
    cid = _session(request, authorization)
    if cid is None:
        return error(401, "your chat session has ended: open the chat again")
    if svc.engine is None:
        return error(503, "the chat is not available right now")
    if not _allow(cid, _recent, MAX_MESSAGES_PER_MIN):
        return error(429, "You're sending messages very fast. Please wait a moment.")
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, cid)
    if conv is None or conv.source not in SERVED:
        return error(404, "unknown conversation")
    try:
        await svc.engine.handle_message(cid, body.text)
    except ConversationNotFound:
        return error(404, "unknown conversation")
    return await snapshot(svc, cid, body.after)


@router.post("/voice")
async def voice(request: Request, authorization: str | None = Header(default=None),
                content_type: str | None = Header(default=None)) -> Any:
    """A voice note (the request body is the audio) → its text. Nothing is added to the conversation here:
    the page sends the text as the customer's message, through the same path as typed text."""
    svc = services(request)
    if not svc.voice_notes_on():
        return error(404, "voice notes are off")
    cid = _session(request, authorization)
    if cid is None:
        return error(401, "your chat session has ended: open the chat again")
    if not (content_type or "").lower().startswith("audio/"):
        return error(415, "send the recording as audio")
    if not _allow(cid, _recent_voice, MAX_VOICE_PER_MIN):
        return error(429, "That's a lot of voice notes. Please wait a moment.")
    audio = bytearray()
    async for chunk in request.stream():  # stop reading at the limit: never hold a huge body
        audio += chunk
        if len(audio) > svc.voice_note_max_bytes:
            return error(413, "That recording is too long. Please keep it under 25 seconds.")
    if len(audio) < 500:
        return error(422, SPEECH_ERROR["bad_audio"][1])
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, cid)
    if conv is None or conv.source not in SERVED:
        return error(404, "unknown conversation")
    try:
        heard = await svc.speech.transcribe(bytes(audio), content_type or "")
    except SpeechError as e:
        await _event(svc, "voice_note_failed", conv.ndr_pk, cid, {"why": e.kind, "status": e.status, "bytes": len(audio)})
        status, message = SPEECH_ERROR.get(e.kind, SPEECH_ERROR["unavailable"])
        return error(status, message)
    # The event keeps sizes and the language, never the words (events hold no customer text).
    await _event(svc, "voice_note_transcribed", conv.ndr_pk, cid,
                 {"bytes": len(audio), "language": heard.language_code, "chars": len(heard.text)})
    if not heard.text:
        return error(422, SPEECH_ERROR["bad_audio"][1])
    return {"text": heard.text[:1000], "language": heard.language_code}


@socket_router.websocket("/ws/chat")
async def chat_socket(ws: WebSocket) -> None:
    w: WebState = ws.app.state.web
    svc: Services = ws.app.state.services
    first = await sockets.accept(ws, w.origins)
    if first is None:
        return
    claims = w.signer.verify(first.get("session"), CHAT)
    cid = claims.get("c") if claims else None
    snap = await snapshot(svc, cid) if cid else None
    if snap is None:
        await sockets.close(ws, sockets.CLOSE_AUTH)
        return
    after = int(first.get("after") or 0) if str(first.get("after") or "0").isdigit() else 0
    topic = conversation_topic(cid)  # type: ignore[arg-type]
    q = w.hub.subscribe(topic)
    seen = {"after": after, "state": None}

    async def push(_notices: list[dict[str, Any]] | None = None) -> None:
        snap = await snapshot(svc, cid, seen["after"])  # type: ignore[arg-type]
        if snap is None:
            return
        view = (snap["state"], snap["agent"], tuple(snap["quick_replies"]))
        if snap["messages"] or view != seen["state"]:
            await ws.send_json({"type": "update", **snap})
            if snap["messages"]:
                seen["after"] = snap["messages"][-1]["id"]
            seen["state"] = view

    try:
        await push()
        await sockets.pump(ws, q, push)
    finally:
        w.hub.unsubscribe(topic, q)


# --- helpers -----------------------------------------------------------------------------------


async def _find_ndr(svc: Services, awb: str) -> Ndr | None:
    """Our own key's NDR with this AWB: stored by the feed reader, else read from the TMS once."""
    async with svc.sessionmaker() as s:
        ndr = await s.scalar(select(Ndr).where(Ndr.tms_key_id == svc.own_key_id, func.upper(Ndr.awb) == awb.upper())
                             .order_by(Ndr.id.desc()).limit(1))
    if ndr is not None:
        return ndr
    ndr_pk = await lookup_ndr(svc, svc.own_key_id, awb)  # type: ignore[arg-type]
    if isinstance(ndr_pk, JSONResponse):
        return None
    async with svc.sessionmaker() as s:
        return await s.get(Ndr, ndr_pk)


async def _conversation_for(svc: Services, ndr: Ndr) -> str | JSONResponse:
    """The NDR's newest conversation of ours, or a new one the customer starts (D5)."""
    async with _starting.setdefault(ndr.id, asyncio.Lock()):
        return await _find_or_start(svc, ndr)


async def _find_or_start(svc: Services, ndr: Ndr) -> str | JSONResponse:
    async with svc.sessionmaker() as s:
        cid = await s.scalar(select(Conversation.id).where(Conversation.ndr_pk == ndr.id,
                                                           Conversation.source.in_(SERVED))
                             .order_by(Conversation.created_at.desc()).limit(1))
    if cid is not None:
        return cid
    if svc.engine is None:
        return error(503, "the chat is not available right now")
    rules = await svc.brands.rules(ndr.brand) if svc.brands is not None else defaults(DEFAULT_THRESHOLD)
    if is_high_value(ndr.cod_amount, ndr.payment_mode, rules):
        return await svc.engine.start_at_desk(ndr.id, source="web", reason="high_value", holding_line=True)
    return (await svc.engine.start_conversation(ndr.id, source="web")).conversation_id


async def _event(svc: Services, type_: str, ndr_pk: int | None, cid: str | None, data: dict[str, Any]) -> None:
    async with svc.sessionmaker() as s, s.begin():
        events.add(s, type_, actor="customer", at=_now(svc), ndr_pk=ndr_pk, conversation_id=cid, data=data)


def _now(svc: Services) -> datetime:
    return svc.engine.clock.now() if svc.engine is not None else datetime.now(timezone.utc)


def _allow(cid: str, recent: dict[str, deque[float]], per_min: int) -> bool:
    now = time.monotonic()
    q = recent.setdefault(cid, deque())
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= per_min:
        return False
    q.append(now)
    if len(recent) > 20_000:
        recent.pop(next(iter(recent)))
    return True
