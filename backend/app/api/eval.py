"""Eval hooks (CH-04), exact contract. Mounted only when EVAL_HOOKS_ENABLED=true.

The judge's TMS key is stored once (kind `eval`) and fixed to the conversation: the NDR
is read with it and every write of that conversation goes to that tenant through the
same engine, per-key queue, retries and idempotency as everything else.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.common import MessageIn, error, open_conversation, services, take_turn
from app.tms.registry import masked

router = APIRouter(prefix="/api/eval")


class StartEval(BaseModel):
    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str = Field(min_length=1, max_length=200)


@router.post("/conversations")
async def start(body: StartEval, request: Request) -> Any:
    svc = services(request)
    if svc.engine is None:
        return error(503, "the agent is not configured (SARVAM_API_KEY is not set)")
    key_id = await svc.registry.register(body.tms_api_key.strip(), "eval", label=f"eval {masked(body.tms_api_key)}")
    return await open_conversation(svc, key_id, body.awb.strip(), source="eval", is_eval=True)


@router.post("/conversations/{conversation_id}/messages")
async def message(conversation_id: str, body: MessageIn, request: Request) -> Any:
    return await take_turn(services(request), conversation_id, body.text, ("eval",))


