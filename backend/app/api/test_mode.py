"""Test mode. Mounted only when TEST_MODE_ENABLED=true; never enabled on EC2.

Each test conversation gets its own in-memory fake TMS (own key, own queue worker) with
"today" pinned, so a test runner can replay sample conversations on any weekday without
touching the real sandbox, and then read exactly which TMS calls the bot made.

Pincode checks are the one exception (PHASE_02 D7): the fake forwards them to the real TMS
through our own key (read-only, cached, within that key's 26/min), so serviceability is the
TMS's own list. Without our own key it uses an offline table.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime, time
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.common import error, messages, services
from app.clock import IST, FixedClock, to_ist
from app.models import Conversation, Cost, Message
from app.tms.fake import FakeTms, PincodeTable
from app.tms.ndrs import upsert_ndr
from app.tms.pincodes import ForwardedPincodes

router = APIRouter(prefix="/api/test")

DEFAULT_TODAY = datetime(2026, 12, 22, 10, 0, tzinfo=IST)  # a Tuesday: the whole window is bookable


class Case(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str | None = "en"
    city: str | None = "Mumbai"
    brand: str = "Plum"
    today: str | None = None  # "YYYY-MM-DD" (10:00 IST) or an ISO date-time; default Tue 22 Dec 2026 10:00 IST
    customer_name: str = Field(default="Test Customer", max_length=100)
    item: str = "Face wash"
    amount: int = 499


class StartTest(BaseModel):
    case: Case


def _today(value: str | None) -> datetime | None:
    if not value:
        return DEFAULT_TODAY
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), time(10, 0), tzinfo=IST)
        dt = datetime.fromisoformat(value)
        return to_ist(dt if dt.tzinfo else dt.replace(tzinfo=IST))
    except ValueError:
        return None


@router.post("/conversations")
async def start(body: StartTest, request: Request) -> Any:
    svc = services(request)
    if svc.engine is None:
        return error(503, "the agent is not configured (SARVAM_API_KEY is not set)")
    now = _today(body.case.today)
    if now is None:
        return error(422, "case.today must be YYYY-MM-DD or an ISO date-time")
    tag = secrets.token_hex(5).upper()
    ndr = {
        "ndr_id": f"NDRT{tag}", "awb": f"DLVT{tag}", "brand": body.case.brand,
        "reason_code": body.case.reason_code, "attempt_no": 1, "payment_mode": "COD",
        "cod_amount": body.case.amount, "attempted_at": now.isoformat(),
        "customer": {"name": body.case.customer_name, "phone": "70" + str(secrets.randbelow(10**8)).zfill(8),
                     "preferred_language": body.case.language},
        "address": {"line1": "1, Test Road", "city": body.case.city, "pincode": "400001"},
        "items": [{"sku": "TEST", "name": body.case.item, "qty": 1}],
    }
    pincodes = ForwardedPincodes(svc.pincodes, svc.own_key_id) \
        if svc.pincodes is not None and svc.own_key_id is not None else PincodeTable()
    fake = FakeTms(api_key=f"fake-{secrets.token_hex(8)}", clock=FixedClock(now), pincodes=pincodes)
    fake.add_ndr(ndr)
    key_id = await svc.registry.register(fake.api_key, "fake", label=f"test {tag}", transport=fake.transport())
    async with svc.sessionmaker() as s, s.begin():
        ndr_pk = await upsert_ndr(s, key_id, ndr)
    reply = await svc.engine.start_conversation(ndr_pk, source="test", clock_override=now)
    svc.test_tms[reply.conversation_id] = fake
    return {"conversation_id": reply.conversation_id, "messages": messages(reply.messages), "awb": ndr["awb"]}


@router.get("/conversations/{conversation_id}")
async def summary(conversation_id: str, request: Request) -> Any:
    """What the model test grades: the outcome, every message with its template id, and the cost.

    Test conversations only (fake customers); this router is never mounted on EC2.
    """
    svc = services(request)
    if conversation_id not in svc.test_tms:
        return error(404, "unknown test conversation")
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, conversation_id)
        rows = (await s.scalars(select(Message).where(Message.conversation_id == conversation_id)
                                .order_by(Message.id))).all()
        turns, cost = (await s.execute(
            select(func.count(Cost.id), func.coalesce(func.sum(Cost.amount_inr), 0))
            .where(Cost.conversation_id == conversation_id, Cost.kind == "model"))).one()
    return {"conversation_id": conversation_id, "state": conv.state, "outcome": conv.outcome,
            "desk_reason": conv.desk_reason, "language": conv.language,
            "model_turns": turns, "cost_inr": float(cost),
            "messages": [{"direction": m.direction, "text": m.text, "template_id": m.template_id} for m in rows]}


@router.get("/conversations/{conversation_id}/tms-calls")
async def tms_calls(conversation_id: str, request: Request) -> Any:
    fake = services(request).test_tms.get(conversation_id)
    if fake is None:
        return error(404, "unknown test conversation")
    return {"calls": [{"at": c.at.isoformat(), "method": c.method, "path": c.path,
                       "idempotency_key": c.idempotency_key, "body": c.body, "status": c.status,
                       "fault": c.fault, "replayed": c.replayed} for c in fake.calls]}
