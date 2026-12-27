"""The desk console's API (OPS-01..06; PHASE_04 D6–D12, D15–D18). Mounted with DESK_ENABLED=true and a
DESK_PASSWORD. Every route but login needs `Authorization: Bearer <agent token>`.

    POST /api/desk/login {name, password}                 → {token, name, expires_at}
    GET  /api/desk/conversations?tab&reason&language&source&brand&eval&q&limit   the live list + tab counts;
         Live and All also list `waiting_ndrs`: read from the TMS, no message yet, and why (27 Dec)
    GET  /api/desk/conversations/{id}                     NDR (with PII), transcript, timeline, jobs, actions
    POST /api/desk/conversations/{id}/claim | release | takeover | handback
    POST /api/desk/conversations/{id}/messages {text}     the agent writes (after a takeover)
    POST /api/desk/conversations/{id}/actions {action, date?, slot?, address?, reason?}
    GET  /api/desk/slots?conversation_id=                 bookable days and slots
    GET  /api/desk/metrics?eval&since&until&brand          spec §8
    POST /api/desk/test-ndr {reason_code, language, customer_name, send_opener}   (DEMO_NDR_ENABLED)
    GET  /api/desk/brands · PUT /api/desk/brands/{brand}  two rules per brand (D15)
    GET  /api/desk/settings · PUT /api/desk/settings/quiet-hours {enabled?, start?, end?}   the night pause
    PUT  /api/desk/settings/voice-notes {enabled}   voice notes in the customer chat on or off (27 Dec)
    GET  /api/desk/audit                                   what agents did
    WS   /ws/desk  first frame {"type": "auth", "token"}; then {"type": "changed", "conversation_id", "kind"}

The API decides nothing itself: the engine owns every rule (who holds a conversation, what may be
written, opt-outs). Test-mode conversations are never shown; eval ones only when asked for.
"""

from __future__ import annotations

import re
from datetime import date as Day
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, WebSocket
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on

import app.engine.events as events
from app.api import sockets
from app.api.common import Services, WebState, client_ip, error, lookup_ndr, services, web
from app.auth import DESK, bearer, password_ok
from app.desk.metrics import MetricsConfig, compute
from app.engine.engine import ConversationNotFound, DeskError
from app.live.hub import DESK as DESK_TOPIC
from app.models import Conversation, Cost, Event, Job, Message, Ndr, OptOut
from app.rules import identity
from app.rules import slots as rules_slots
from app.rules.brands import is_high_value
from app.templates.messages import format_slot
from app.tms.client import Outcome
from app.tms.ndrs import upsert_ndr

router = APIRouter(prefix="/api/desk")
socket_router = APIRouter()

TABS: dict[str, Any] = {
    "queue": Conversation.state.in_(("desk", "handoff_pending")),
    "live": or_(Conversation.state.in_(("active", "awaiting_confirm", "writing")),
                Conversation.taken_over_by.is_not(None)),
    "waiting": Conversation.silence_deadline.is_not(None),
    "done": Conversation.state.in_(("booked", "returned", "opted_out", "closed")),
    "all": None,
}
SANDBOX_LANGUAGE = {"en": "en", "hinglish": "hi", "hi": "hi", "ta": "ta"}  # the sandbox knows en / hi / ta
_NAME = re.compile(r"[^\w .'-]", re.UNICODE)


# --- login ------------------------------------------------------------------------------------


class LoginIn(BaseModel):
    name: str = Field(max_length=80)
    password: str = Field(max_length=200)


def clean_name(text: str) -> str | None:
    name = " ".join(_NAME.sub("", text or "").split())[:40]
    return name if len(name) >= 2 else None


class NotLoggedIn(Exception):
    """No valid agent token: answered 401 {"error"} by the handler `main` registers."""


def agent_of(request: Request, authorization: str | None = Header(default=None)) -> str:
    claims = web(request).signer.verify(bearer(authorization), DESK)
    if not claims or not isinstance(claims.get("n"), str):
        raise NotLoggedIn()
    return claims["n"]


async def not_logged_in(_request: Request, _exc: Exception) -> JSONResponse:
    return error(401, "please log in again")


@router.post("/login")
async def login(body: LoginIn, request: Request) -> Any:
    w = web(request)
    ip = client_ip(request)
    left = w.login_ip.locked_for(ip)
    if left:
        return error(429, f"too many wrong passwords: try again in {max(1, round(left / 60))} min")
    name = clean_name(body.name)
    if name is None:
        return error(422, "type your name (at least 2 letters)")
    if not password_ok(body.password, w.desk_password):
        w.login_ip.miss(ip)
        return error(401, "wrong password")
    w.login_ip.clear(ip)
    token, exp = w.signer.sign(DESK, w.desk_ttl_s, n=name)
    svc = services(request)
    async with svc.sessionmaker() as s, s.begin():
        events.add(s, "desk_login", actor=f"agent:{name}", at=_now(svc), data={"agent": name})
    return {"token": token, "name": name, "expires_at": exp, "demo_ndr": w.demo_ndr}


# --- the live list -----------------------------------------------------------------------------


def waiting_on(c: Conversation) -> str:
    if c.taken_over_by:
        return "agent"
    if c.state in ("desk", "handoff_pending"):
        return "desk"
    if c.state == "writing":
        return "tms"
    if c.state in ("active", "awaiting_confirm"):
        return "customer"
    return "done"


def _filters(eval_mode: str, reason: str | None, language: str | None, source: str | None, brand: str | None,
             q: str | None) -> list[Any]:
    cond: list[Any] = [Conversation.source != "test"]
    if eval_mode == "exclude":
        cond.append(Conversation.is_eval.is_(False))
    elif eval_mode == "only":
        cond.append(Conversation.is_eval.is_(True))
    if reason:
        cond.append(Ndr.reason_code == reason)
    if language:
        cond.append(Conversation.language == language)
    if source:
        cond.append(Conversation.source == source)
    if brand:
        cond.append(Ndr.brand == brand)
    if q and q.strip():
        term = q.strip()[:64]
        like = f"%{term}%"
        cond.append(or_(Ndr.awb.ilike(like), Ndr.ndr_id.ilike(like), Conversation.id == term,
                        Ndr.customer_name.ilike(like)))
    return cond


@router.get("/conversations")
async def listing(request: Request, agent: str = Depends(agent_of),
                  tab: Literal["queue", "live", "waiting", "done", "all"] = "live",
                  reason: str | None = Query(default=None, max_length=40),
                  language: str | None = Query(default=None, max_length=10),
                  source: str | None = Query(default=None, max_length=10),
                  brand: str | None = Query(default=None, max_length=100),
                  eval: Literal["exclude", "include", "only"] = "exclude",
                  q: str | None = Query(default=None, max_length=64),
                  limit: int = Query(default=100, ge=1, le=500)) -> Any:
    svc = services(request)
    cond = _filters(eval, reason, language, source, brand, q)
    query = (select(Conversation, Ndr).join(Ndr, Ndr.id == Conversation.ndr_pk).where(*cond).limit(limit))
    if TABS[tab] is not None:
        query = query.where(TABS[tab])
    if tab == "queue":  # unclaimed first, then the longest waiting
        query = query.order_by(Conversation.claimed_by.is_not(None), Conversation.last_activity_at.asc())
    else:
        query = query.order_by(Conversation.last_activity_at.desc(), Conversation.id)
    counts_q = select(*[func.count(Conversation.id).filter(c) if c is not None else func.count(Conversation.id)
                        for c in TABS.values()]).join(Ndr, Ndr.id == Conversation.ndr_pk).where(*cond)
    async with svc.sessionmaker() as s:
        rows = (await s.execute(query)).all()
        counts = (await s.execute(counts_q)).one()
        ids = [c.id for c, _ in rows]
        last = {}
        if ids:
            sub = (select(Message.conversation_id, Message.sender, Message.text, Message.created_at)
                   .where(Message.conversation_id.in_(ids))
                   .ext(distinct_on(Message.conversation_id)).order_by(Message.conversation_id, Message.id.desc()))
            last = {r.conversation_id: r for r in (await s.execute(sub)).all()}
    waiting = await _waiting(svc, eval, reason, language, source, brand, q)
    return {
        "counts": {**dict(zip(TABS.keys(), (int(n or 0) for n in counts))), "not_contacted": len(waiting)},
        "conversations": [_row(c, n, last.get(c.id)) for c, n in rows],
        "waiting_ndrs": waiting if tab in ("live", "all") else [],
        "agent": agent,
    }


async def _waiting(svc: Services, eval_mode: str, reason: str | None, language: str | None, source: str | None,
                   brand: str | None, q: str | None) -> list[dict[str, Any]]:
    """NDRs the pacer will open but hasn't yet (same phone busy, night pause, next in line). None
    without a pacer (nothing would open them), in eval-only mode, or filtered to another source."""
    if svc.pacer is None or eval_mode == "only" or (source and source != "pacer"):
        return []
    where: list[Any] = []
    if reason:
        where.append(Ndr.reason_code == reason)
    if language:
        where.append(Ndr.preferred_language == language)
    if brand:
        where.append(Ndr.brand == brand)
    if q and q.strip():
        like = f"%{q.strip()[:64]}%"
        where.append(or_(Ndr.awb.ilike(like), Ndr.ndr_id.ilike(like), Ndr.customer_name.ilike(like)))
    return await svc.pacer.waiting(where=tuple(where))


def _row(c: Conversation, n: Ndr, last: Any) -> dict[str, Any]:
    return {
        "conversation_id": c.id, "awb": n.awb, "ndr_id": n.ndr_id, "brand": n.brand, "reason_code": n.reason_code,
        "customer_name": n.customer_name, "cod_amount": float(n.cod_amount) if n.cod_amount is not None else None,
        "language": c.language, "source": c.source, "is_eval": c.is_eval, "state": c.state, "outcome": c.outcome,
        "desk_reason": c.desk_reason, "waiting_on": waiting_on(c), "claimed_by": c.claimed_by,
        "taken_over_by": c.taken_over_by, "reminders_sent": c.reminders_sent,
        "silence_deadline": _iso(c.silence_deadline), "silence_stage": c.silence_stage,
        "last_activity_at": _iso(c.last_activity_at), "created_at": _iso(c.created_at),
        "last_message": {"from": last.sender, "text": last.text[:140], "at": _iso(last.created_at)} if last else None,
    }


# --- one conversation ---------------------------------------------------------------------------


@router.get("/conversations/{cid}")
async def detail(cid: str, request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, cid)
        if conv is None or conv.source == "test":
            return error(404, "unknown conversation")
        ndr = await s.get(Ndr, conv.ndr_pk)
        assert ndr is not None
        msgs = (await s.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.id))).all()
        evs = (await s.scalars(select(Event).where(or_(Event.ndr_pk == ndr.id, Event.conversation_id == cid))
                               .order_by(Event.at, Event.id).limit(600))).all()
        jobs = (await s.scalars(select(Job).where(Job.ndr_pk == ndr.id).order_by(Job.id))).all()
        cost = await s.scalar(select(func.coalesce(func.sum(Cost.amount_inr), 0)).where(Cost.conversation_id == cid))
        opt_row = await s.get(OptOut, (ndr.tms_key_id, ndr.phone)) if ndr.phone is not None else None
        opted = opt_row is not None
        # An opt-out is per phone: in the sandbox every NDR has the same phone, so say how far it reaches.
        same_phone = 0 if ndr.phone is None else await s.scalar(
            select(func.count()).select_from(Ndr).where(Ndr.tms_key_id == ndr.tms_key_id, Ndr.phone == ndr.phone,
                                                        Ndr.id != ndr.id))
    rules = None if conv.is_eval or svc.brands is None else await svc.brands.rules(ndr.brand)
    prepaid = rules is None or rules.prepaid_allowed
    return {
        **_row(conv, ndr, msgs[-1] if msgs else None),
        "last_message": None,
        "staged_action": conv.staged_action,  # the desk may see the staged address (OPS-03)
        "booking": _public_booking(conv.booking),
        "phone_opted_out": opted,
        # Who opted the phone out and when (27 Dec): "conversation:<id>" (STOP or the bot's opt-out),
        # "desk:<agent>", "tms:opted_out" (the TMS refused a write: they opted out elsewhere).
        "opt_out": {"source": opt_row.source, "at": _iso(opt_row.at)} if opt_row is not None else None,
        "can_opt_out": not opted and conv.state != "opted_out" and not conv.is_eval and ndr.phone is not None,
        "other_ndrs_same_phone": int(same_phone or 0),
        "cost_inr": float(cost or 0),
        "ndr": {"ndr_id": ndr.ndr_id, "awb": ndr.awb, "brand": ndr.brand, "reason_code": ndr.reason_code,
                "courier_remark": ndr.courier_remark, "attempt_no": ndr.attempt_no,
                "attempted_at": _iso(ndr.attempted_at), "cod_amount": float(ndr.cod_amount) if ndr.cod_amount else None,
                "payment_mode": ndr.payment_mode, "customer_name": ndr.customer_name, "phone": ndr.phone,
                "preferred_language": ndr.preferred_language, "line1": ndr.line1, "city": ndr.city,
                "pincode": ndr.pincode, "items": ndr.items, "new_arrival": ndr.new_arrival},
        "messages": [{"id": m.id, "from": m.sender, "author": m.author, "text": m.text, "safe_text": m.safe_text,
                      "template_id": m.template_id, "at": _iso(m.created_at)} for m in msgs],
        "timeline": [{"id": e.id, "at": _iso(e.at), "actor": e.actor, "type": e.type, "data": e.data,
                      "conversation_id": e.conversation_id} for e in evs],
        "jobs": [{"id": j.id, "kind": j.kind, "action": j.action, "status": j.status, "priority": j.priority,
                  "attempts": j.attempts, "idempotency_key": j.idempotency_key, "depends_on": j.depends_on,
                  "last_error": j.last_error, "code": (j.result or {}).get("code"),
                  "http_status": (j.result or {}).get("status"), "payload": j.payload,
                  "updated_at": _iso(j.updated_at)} for j in jobs],
        "brand_rules": {"prepaid_allowed": prepaid,
                        "high_value_threshold": float(rules.high_value_threshold) if rules else None,
                        "high_value_check": rules.high_value_check if rules else True,
                        "applies": not conv.is_eval},
        "actions": _actions(conv, agent, opted, prepaid),
    }


def _actions(c: Conversation, agent: str, opted: bool, prepaid: bool) -> list[str]:
    """What the console offers this agent now (the engine checks again)."""
    holder = c.taken_over_by or c.claimed_by
    if holder not in (None, agent):
        return []
    out: list[str] = []
    if c.claimed_by is None:
        out.append("claim")
    elif not c.taken_over_by:
        out.append("release")
    if c.state == "opted_out" or opted:
        return out + (["close"] if c.claimed_by or c.taken_over_by else [])
    out.append("handback" if c.taken_over_by else "takeover")
    if c.taken_over_by == agent:
        out.append("message")
    if c.state not in ("writing", "booked", "returned"):
        out += ["reattempt", "address"] + (["prepaid"] if prepaid else []) + ["rto"]
    if (c.booking or {}).get("settled") == "failed" and c.state != "writing":
        out.append("retry")
    if c.state in ("desk", "handoff_pending", "active", "awaiting_confirm"):
        out.append("close")
    if c.state in ("desk", "handoff_pending", "closed") and not c.taken_over_by and "handback" not in out:
        out.append("handback")
    return out


def _public_booking(b: dict[str, Any] | None) -> dict[str, Any] | None:
    if not b:
        return None
    return {k: b.get(k) for k in ("job_id", "parent_id", "wanted", "landed", "settled", "error", "holding_sent",
                                  "moved", "inherited")}


# --- desk steps -----------------------------------------------------------------------------------


class AgentText(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class AddressIn(BaseModel):
    line1: str = Field(max_length=300)
    landmark: str | None = Field(default=None, max_length=200)
    pincode: str = Field(max_length=12)
    city: str | None = Field(default=None, max_length=100)


class ActionIn(BaseModel):
    action: Literal["reattempt", "address", "prepaid", "rto", "retry", "close", "opt_out"]
    date: Day | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    address: AddressIn | None = None
    reason: Literal["never_ordered", "not_wanted", "other"] | None = None


async def _desk_call(svc: Services, cid: str, fn: Any) -> Any:
    if svc.engine is None:
        return error(503, "the agent is not configured (SARVAM_API_KEY is not set)")
    async with svc.sessionmaker() as s:
        conv = await s.get(Conversation, cid)
    if conv is None or conv.source == "test":
        return error(404, "unknown conversation")
    try:
        return await fn()
    except DeskError as e:
        return JSONResponse({"error": e.message, **e.data}, status_code=e.status)
    except ConversationNotFound:
        return error(404, "unknown conversation")


@router.post("/conversations/{cid}/messages")
async def agent_message(cid: str, body: AgentText, request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)

    async def run() -> Any:
        assert svc.engine is not None
        return {"ok": True, "message_id": await svc.engine.agent_message(cid, agent, body.text)}

    return await _desk_call(svc, cid, run)


@router.post("/conversations/{cid}/actions")
async def action(cid: str, body: ActionIn, request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)

    async def run() -> Any:
        engine = svc.engine
        assert engine is not None
        if body.action == "retry":
            sent = await engine.desk_retry(cid, agent)
        elif body.action == "close":
            await engine.desk_close(cid, agent)
            sent = []
        elif body.action == "opt_out":  # any agent, whoever holds it (27 Dec); one way only
            await engine.desk_opt_out(cid, agent)
            sent = []
        else:
            sent = await engine.desk_book(cid, agent, body.action, day=body.date, slot=body.slot,
                                          address=body.address.model_dump() if body.address else None,
                                          reason=body.reason)
        async with svc.sessionmaker() as s:
            conv = await s.get(Conversation, cid)
        return {"ok": True, "messages": sent, "state": conv.state if conv else None}

    return await _desk_call(svc, cid, run)


# Declared after /messages and /actions so those paths are not read as a step.
@router.post("/conversations/{cid}/{step}")
async def step(cid: str, step: Literal["claim", "release", "takeover", "handback"], request: Request,
               agent: str = Depends(agent_of)) -> Any:
    svc = services(request)
    engine = svc.engine

    async def run() -> Any:
        assert engine is not None
        if step == "claim":
            await engine.claim(cid, agent)
        elif step == "release":
            await engine.release(cid, agent)
        elif step == "takeover":
            await engine.take_over(cid, agent)
        else:
            return {"ok": True, "messages": await engine.hand_back(cid, agent)}
        return {"ok": True}

    return await _desk_call(svc, cid, run)


@router.get("/slots")
async def slots(request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)
    if svc.engine is None:
        return error(503, "the agent is not configured")
    cfg = svc.engine.config.slot_cfg
    now = svc.engine.clock.now()
    return {"slots": [{"date": s.date.isoformat(), "slot": s.slot,
                       "label": format_slot(s.date, s.slot, "en", cfg.hours)}
                      for s in rules_slots.valid_slots(now, cfg)]}


# --- metrics, brands, audit ---------------------------------------------------------------------


@router.get("/metrics")
async def metrics(request: Request, agent: str = Depends(agent_of),
                  eval: Literal["exclude", "include", "only"] = "exclude",
                  since: datetime | None = None, until: datetime | None = None,
                  brand: str | None = Query(default=None, max_length=100)) -> Any:
    svc, w = services(request), web(request)
    cfg = MetricsConfig(w.rto_cost[0], w.rto_cost[1], w.assumed_success)
    return await compute(svc.sessionmaker, cfg, eval_mode=eval, since=since, until=until, brand=brand)


@router.get("/brands")
async def brands(request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)
    book = svc.brands
    if book is None:
        return error(503, "brand rules are not available")
    return {"brands": await book.listing(),
            "defaults": {"high_value_threshold": float(book.default.high_value_threshold), "prepaid_allowed": True,
                         "high_value_check": True},
            "note": "Brand rules never apply to eval (judges') conversations."}


class BrandIn(BaseModel):
    high_value_threshold: float | None = None
    prepaid_allowed: bool | None = None
    high_value_check: bool | None = None


@router.put("/brands/{brand}")
async def update_brand(brand: str, body: BrandIn, request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)
    if svc.brands is None:
        return error(503, "brand rules are not available")
    sent = body.model_fields_set
    try:
        out = await svc.brands.update(
            brand, agent, _now(svc),
            threshold=body.high_value_threshold if "high_value_threshold" in sent else ...,
            prepaid_allowed=body.prepaid_allowed
            if "prepaid_allowed" in sent and body.prepaid_allowed is not None else ...,
            high_value_check=body.high_value_check
            if "high_value_check" in sent and body.high_value_check is not None else ...)
    except ValueError as e:
        return error(422, str(e))
    web(request).hub.publish(DESK_TOPIC, {"type": "brands_changed", "brand": out["brand"]})
    return out


class VoiceNotesIn(BaseModel):
    enabled: StrictBool


class QuietHoursIn(BaseModel):
    enabled: StrictBool | None = None
    start: str | None = Field(default=None, max_length=5)  # "21:00", IST
    end: str | None = Field(default=None, max_length=5)


@router.get("/settings")
async def desk_settings(request: Request, agent: str = Depends(agent_of)) -> Any:
    svc = services(request)
    if svc.quiet_hours is None:
        return error(503, "settings are not available")
    return {"quiet_hours": svc.quiet_hours.state(_now(svc)), "voice_notes": _voice_state(svc)}


def _voice_state(svc: Services) -> dict[str, Any] | None:
    return svc.voice_notes.state(svc.speech is not None) if svc.voice_notes is not None else None


@router.put("/settings/voice-notes")
async def update_voice_notes(body: VoiceNotesIn, request: Request, agent: str = Depends(agent_of)) -> Any:
    """Voice notes on or off for every customer chat, at once and with no restart. Saved, audited. Only where
    the chat is on and a Sarvam key is set. The audio goes to Sarvam unmasked: 0-day retention there first."""
    svc = services(request)
    if svc.voice_notes is None:
        return error(503, "settings are not available")
    if svc.speech is None:
        return error(409, "voice notes are not set up on this server (they need CHAT_ENABLED and SARVAM_API_KEY)")
    changed = await svc.voice_notes.update(agent, _now(svc), body.enabled)
    if changed:
        web(request).hub.publish(DESK_TOPIC, {"type": "settings_changed"})
    return {"voice_notes": _voice_state(svc), "changed": changed}


@router.put("/settings/quiet-hours")
async def update_quiet_hours(body: QuietHoursIn, request: Request, agent: str = Depends(agent_of)) -> Any:
    """Switch the night pause on or off, or move it. Applies at the pacer's next tick; saved, audited."""
    svc = services(request)
    if svc.quiet_hours is None:
        return error(503, "settings are not available")
    sent = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set and v is not None}
    try:
        out = await svc.quiet_hours.update(agent, _now(svc), **sent)
    except ValueError as e:
        return error(422, str(e))
    if out["changes"]:
        web(request).hub.publish(DESK_TOPIC, {"type": "settings_changed"})
    return out


@router.get("/audit")
async def audit(request: Request, agent: str = Depends(agent_of), limit: int = Query(default=100, ge=1, le=500)) -> Any:
    svc = services(request)
    async with svc.sessionmaker() as s:
        # What agents did, and every opt-out whoever made it (27 Dec): the record of who must not be messaged.
        rows = (await s.scalars(select(Event).where(or_(Event.actor.like("agent:%"), Event.type == "opted_out"))
                                .order_by(Event.id.desc())
                                .limit(limit))).all()
    return {"events": [{"id": e.id, "at": _iso(e.at), "actor": e.actor, "type": e.type, "data": e.data,
                        "conversation_id": e.conversation_id} for e in rows]}


# --- the demo control (CH-05, D11) -----------------------------------------------------------------


class TestNdrIn(BaseModel):
    reason_code: Literal["CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED", "ADDRESS_ISSUE", "COD_NOT_READY",
                         "CUSTOMER_REFUSED"]
    language: Literal["en", "hinglish", "hi", "ta"] = "en"
    customer_name: str = Field(default="Asha Verma", min_length=2, max_length=60)
    send_opener: bool = True


@router.post("/test-ndr")
async def test_ndr(body: TestNdrIn, request: Request, agent: str = Depends(agent_of)) -> Any:
    """Play the courier: a new NDR on OUR key (`POST /v1/sandbox/ndr`), stored, optionally opened."""
    svc, w = services(request), web(request)
    if not w.demo_ndr:
        return error(404, "the test-NDR button is off (DEMO_NDR_ENABLED)")
    key = svc.own_key_id
    if key is None:
        return error(503, "our TMS key is not configured (TMS_API_KEY is not set)")
    await svc.queue.limiter(key).acquire()  # the key's 26/min budget covers this call too
    res = await svc.registry.client_for(key).create_sandbox_ndr(body.reason_code, SANDBOX_LANGUAGE[body.language],
                                                                body.customer_name.strip())
    if res.outcome is Outcome.RATE_LIMITED:
        svc.queue.limiter(key).pause(res.retry_after_s or 5.0)
        return error(503, "the TMS is rate limiting our key; try again in a few seconds")
    made = res.data if res.ok and isinstance(res.data, dict) else {}
    if not made.get("awb"):
        return error(502, f"the TMS did not create the NDR (status {res.status})")
    if made.get("ndr_id") and made.get("reason_code") and isinstance(made.get("customer"), dict):
        async with svc.sessionmaker() as s, s.begin():  # the answer is the NDR itself (checked 24 Dec)
            ndr_pk: int | JSONResponse = await upsert_ndr(s, key, made)
    else:
        ndr_pk = await lookup_ndr(svc, key, str(made["awb"]))
    if isinstance(ndr_pk, JSONResponse):
        return ndr_pk
    async with svc.sessionmaker() as s:
        ndr = await s.get(Ndr, ndr_pk)
        assert ndr is not None
        opted = ndr.phone is not None and await s.get(OptOut, (key, ndr.phone)) is not None
    async with svc.sessionmaker() as s, s.begin():
        events.add(s, "test_ndr_created", actor=f"agent:{agent}", at=_now(svc), ndr_pk=ndr_pk,
                   data={"agent": agent, "reason_code": body.reason_code, "language": body.language})
    rules = await svc.brands.rules(ndr.brand) if svc.brands is not None else None
    high = rules is not None and is_high_value(ndr.cod_amount, ndr.payment_mode, rules)
    cid = None
    if body.send_opener and svc.engine is not None:
        if high:
            cid = await svc.engine.start_at_desk(ndr_pk, source="web", reason="high_value")
        else:
            cid = (await svc.engine.start_conversation(ndr_pk, source="web")).conversation_id
    return {"awb": ndr.awb, "ndr_id": ndr.ndr_id, "brand": ndr.brand,
            "cod_amount": float(ndr.cod_amount) if ndr.cod_amount is not None else None,
            "phone_last4": identity.last4(ndr.phone), "conversation_id": cid, "high_value": high,
            "phone_opted_out": opted}


# --- the console's socket ---------------------------------------------------------------------------


@socket_router.websocket("/ws/desk")
async def desk_socket(ws: WebSocket) -> None:
    w: WebState = ws.app.state.web
    first = await sockets.accept(ws, w.origins)
    if first is None:
        return
    claims = w.signer.verify(first.get("token"), DESK)
    if not claims:
        await sockets.close(ws, sockets.CLOSE_AUTH)
        return
    q = w.hub.subscribe(DESK_TOPIC)

    async def push(notices: list[dict[str, Any]]) -> None:
        seen: set[tuple[Any, ...]] = set()
        for n in notices:
            k = (n.get("type"), n.get("conversation_id"), n.get("brand"))
            if k not in seen:
                seen.add(k)
                await ws.send_json(n)

    try:
        await ws.send_json({"type": "hello", "agent": claims.get("n")})
        await sockets.pump(ws, q, push)
    finally:
        w.hub.unsubscribe(DESK_TOPIC, q)


# --- helpers -------------------------------------------------------------------------------------------


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _now(svc: Services) -> datetime:
    return svc.engine.clock.now() if svc.engine is not None else datetime.now(timezone.utc)

