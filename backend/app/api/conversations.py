"""Internal HTTP turn endpoint (CH-03). Always on.

Starts conversations on our own TMS key (TMS_API_KEY). The message endpoint also serves
test-mode conversations (the test runner and the simulator talk to the bot here).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.common import MessageIn, error, open_conversation, services, take_turn

router = APIRouter(prefix="/api/conversations")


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
    return await take_turn(services(request), conversation_id, body.text, ("http", "test"))
