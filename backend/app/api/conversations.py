"""Internal HTTP endpoints (CH-03). Mounted only with INTERNAL_API_ENABLED=true (PHASE_03 D15): on for
the laptop, off on EC2 until the Phase 4 console has a login. Without it, anyone who knows an AWB could
book re-attempts on our tenant and read customer transcripts.

    POST /api/conversations {"awb"}             start a conversation on our own key (TMS_API_KEY)
    POST /api/conversations/{id}/messages       one customer message (http, pacer and test conversations)
    GET  /api/conversations?awb=…               our own key's conversations, newest first (all without awb)
    GET  /api/conversations/{id}                messages, state, desk reason and the silence clock

A reminder is sent by the timer, not as an answer, so it only shows up in the GET (D14). Phase 4's
web chat and the flow test's simulated customers read the same endpoint. Eval conversations belong
to the judges and are never served here.

With test mode on and this API off, `test_router` serves only test conversations' messages, so the
model test keeps working.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.common import MessageIn, error, open_conversation, services, take_turn
from app.models import Conversation, Message, Ndr

router = APIRouter(prefix="/api/conversations")
test_router = APIRouter(prefix="/api/conversations")

ANSWERED_HERE = ("http", "pacer", "test")


class StartHttp(BaseModel):
    awb: str = Field(min_length=1, max_length=64)


@router.post("")
async def start(body: StartHttp, request: Request) -> Any:
    svc = services(request)
    if svc.own_key_id is None:
        return error(503, "our TMS key is not configured (TMS_API_KEY is not set)")
    return await open_conversation(svc, svc.own_key_id, body.awb.strip(), source="http")


@router.post("/{conversation_id}/messages")
async def message(conversation_id: str, body: MessageIn, request: Request) -> Any:
    return await take_turn(services(request), conversation_id, body.text, ANSWERED_HERE)


@test_router.post("/{conversation_id}/messages")
async def test_message(conversation_id: str, body: MessageIn, request: Request) -> Any:
    return await take_turn(services(request), conversation_id, body.text, ("test",))


@router.get("")
async def find(request: Request, awb: str | None = Query(default=None, max_length=64),
               limit: int = Query(default=50, ge=1, le=500)) -> Any:
    svc = services(request)
    if svc.own_key_id is None:
        return error(503, "our TMS key is not configured (TMS_API_KEY is not set)")
    query = (select(Conversation, Ndr.awb).join(Ndr, Ndr.id == Conversation.ndr_pk)
             .where(Conversation.tms_key_id == svc.own_key_id, Conversation.source.in_(ANSWERED_HERE))
             .order_by(Conversation.created_at.desc(), Conversation.id.desc()).limit(limit))
    if awb:
        query = query.where(Ndr.awb == awb.strip())
    async with svc.sessionmaker() as s:
        rows = (await s.execute(query)).all()
    return {"conversations": [
        {"conversation_id": c.id, "awb": a, "source": c.source, "state": c.state, "desk_reason": c.desk_reason,
         "reminders_sent": c.reminders_sent, "created_at": c.created_at.isoformat()} for c, a in rows]}


@router.get("/{conversation_id}")
async def read(conversation_id: str, request: Request) -> Any:
    svc = services(request)
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, conversation_id)
        if conv is None or conv.source not in ANSWERED_HERE:
            return error(404, "unknown conversation")
        ndr = await s.get(Ndr, conv.ndr_pk)
        rows = (await s.scalars(select(Message).where(Message.conversation_id == conversation_id)
                                .order_by(Message.id))).all()
    return {
        "conversation_id": conv.id, "awb": ndr.awb if ndr else None, "reason_code": ndr.reason_code if ndr else None,
        "source": conv.source, "state": conv.state,
        "outcome": conv.outcome, "desk_reason": conv.desk_reason, "language": conv.language,
        "silence_deadline": conv.silence_deadline.isoformat() if conv.silence_deadline else None,
        "silence_stage": conv.silence_stage, "reminders_sent": conv.reminders_sent,
        "messages": [{"direction": m.direction, "sender": m.sender, "text": m.text, "template_id": m.template_id,
                      "at": m.created_at.isoformat()} for m in rows],
    }
