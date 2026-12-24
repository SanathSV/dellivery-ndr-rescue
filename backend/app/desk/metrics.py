"""Console metrics (spec §8, OPS-06; PHASE_04 D12). Read from our own database, live: nothing is
simulated and no special run is needed. Eval (judges') conversations are left out unless asked for;
test-mode conversations (the model test) never count.

    contacted          conversations with at least one bot message (the opener)
    reply rate         contacted conversations with a customer message / contacted
    resolved           at a final outcome: booked, returned, opted out, closed by the desk
    rescued            re-attempts the TMS confirmed (incl. address and prepaid fixes) / contacted.
                       "Rescued" = booked, not delivered; another conversation's booking isn't counted twice
    time to resolve    resolution − the NDR's ingest, median
    first contact      first message − the failed attempt, median, NDRs that arrived while we ran, daytime only
    ₹ per rescue       Σ model costs / rescued (Ritu's bar: ₹10)
    RTO cost avoided   rescued × ₹150–200 × P(the re-attempt delivers). P is an ASSUMPTION: 0.70 is Ritu's
                       target ("re-attempt success above 70%"), not a measured number, so it is shown at
                       0.5 / 0.7 / 0.9 too, and labelled as an estimate
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, exists, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Conversation, Cost, Event, Job, Message, Ndr, OptOut, TmsKey

IST = timezone(timedelta(hours=5, minutes=30))
RESCUE_ACTIONS = ("reattempt", "address", "prepaid")
RESOLVED = ("booked", "returned", "opted_out", "closed")
SENSITIVITY = (0.5, 0.7, 0.9)
DAYTIME = (8, 21)  # IST hours an NDR counts as "daytime" for first contact (quiet hours outside)


@dataclass(frozen=True)
class MetricsConfig:
    rto_cost_min: float = 150.0
    rto_cost_max: float = 200.0
    assumed_success: float = 0.70


def rto_avoided(rescued: int, p: float, cfg: MetricsConfig) -> tuple[float, float]:
    return (round(rescued * cfg.rto_cost_min * p, 2), round(rescued * cfg.rto_cost_max * p, 2))


def median_minutes(deltas: list[timedelta]) -> float | None:
    values = [d.total_seconds() / 60 for d in deltas if d is not None and d.total_seconds() >= 0]
    return round(statistics.median(values), 1) if values else None


def ratio(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def _scope(eval_mode: str, since: datetime | None, until: datetime | None, brand: str | None) -> list[Any]:
    cond: list[Any] = [Conversation.source != "test"]
    if eval_mode == "exclude":
        cond.append(Conversation.is_eval.is_(False))
    elif eval_mode == "only":
        cond.append(Conversation.is_eval.is_(True))
    if since is not None:
        cond.append(Conversation.created_at >= since)
    if until is not None:
        cond.append(Conversation.created_at < until)
    if brand:
        cond.append(Ndr.brand == brand)
    return cond


async def compute(sm: async_sessionmaker[AsyncSession], cfg: MetricsConfig, *, eval_mode: str = "exclude",
                  since: datetime | None = None, until: datetime | None = None,
                  brand: str | None = None) -> dict[str, Any]:
    scope = _scope(eval_mode, since, until, brand)
    bot_msg = exists().where(Message.conversation_id == Conversation.id, Message.direction == "out")
    cust_msg = exists().where(Message.conversation_id == Conversation.id, Message.sender == "customer")
    booking = Conversation.booking
    rescued_cond = and_(booking["settled"].astext == "done",
                        booking["landed"]["action"].astext.in_(RESCUE_ACTIONS),
                        func.coalesce(booking["inherited"].astext, "false") != "true")
    async with sm() as s:
        base = select(Conversation.id).join(Ndr, Ndr.id == Conversation.ndr_pk).where(*scope)
        row = (await s.execute(
            select(func.count(Conversation.id),
                   func.count(Conversation.id).filter(bot_msg),
                   func.count(Conversation.id).filter(and_(bot_msg, cust_msg)),
                   func.count(Conversation.id).filter(Conversation.state.in_(RESOLVED)),
                   func.count(Conversation.id).filter(rescued_cond),
                   func.count(Conversation.id).filter(Conversation.state.in_(("desk", "handoff_pending"))))
            .join(Ndr, Ndr.id == Conversation.ndr_pk).where(*scope))).one()
        total, contacted, replied, resolved, rescued, at_desk = (int(x or 0) for x in row)
        landed = Conversation.booking.op("#>>")(literal_column("'{landed,action}'"))  # no bound params: GROUP BY-safe
        mix_rows = (await s.execute(
            select(Conversation.state, landed, func.count(Conversation.id))
            .join(Ndr, Ndr.id == Conversation.ndr_pk).where(*scope)
            .group_by(Conversation.state, landed))).all()
        resolve_rows = (await s.execute(
            select(Conversation.resolved_at, Ndr.ingested_at).join(Ndr, Ndr.id == Conversation.ndr_pk)
            .where(*scope, Conversation.resolved_at.is_not(None)))).all()
        first_msg = (select(Message.conversation_id, func.min(Message.created_at).label("first_at"))
                     .where(Message.direction == "out").group_by(Message.conversation_id).subquery())
        contact_rows = (await s.execute(
            select(first_msg.c.first_at, Ndr.attempted_at)
            .select_from(Conversation).join(Ndr, Ndr.id == Conversation.ndr_pk)
            .join(first_msg, first_msg.c.conversation_id == Conversation.id)
            .where(*scope, Ndr.new_arrival.is_(True), Ndr.attempted_at.is_not(None)))).all()
        cost = await s.scalar(select(func.coalesce(func.sum(Cost.amount_inr), 0))
                              .where(Cost.conversation_id.in_(base)))
        safety = await _safety(s, scope, base, since, until)
        health = await _health(s)
    by_outcome: dict[str, int] = {}
    for state, landed, n in mix_rows:
        key = f"booked_{landed}" if state in ("booked", "desk") and landed in RESCUE_ACTIONS else state
        by_outcome[key] = by_outcome.get(key, 0) + int(n)
    daytime = [first - attempted for first, attempted in contact_rows
               if DAYTIME[0] <= attempted.astimezone(IST).hour < DAYTIME[1]]
    cost_inr = Decimal(cost or 0)
    return {
        "scope": {"eval": eval_mode, "since": since.isoformat() if since else None,
                  "until": until.isoformat() if until else None, "brand": brand},
        "conversations": total, "contacted": contacted, "replied": replied, "reply_rate": ratio(replied, contacted),
        "resolved": resolved, "rescued": rescued, "rescued_rate": ratio(rescued, contacted), "at_desk": at_desk,
        "median_minutes_to_resolve": median_minutes([r - i for r, i in resolve_rows]),
        "median_minutes_to_first_contact": median_minutes(daytime), "first_contact_sample": len(daytime),
        "outcomes": by_outcome,
        "cost_inr": float(round(cost_inr, 4)),
        "inr_per_rescue": float(round(cost_inr / rescued, 4)) if rescued else None,
        "rto_cost_avoided": {
            "estimate": True, "assumed_success": cfg.assumed_success,
            "assumption": "share of re-attempts that deliver; 0.70 is Ritu's target, not measured",
            "rto_cost_inr": [cfg.rto_cost_min, cfg.rto_cost_max],
            "at_assumed": rto_avoided(rescued, cfg.assumed_success, cfg),
            "sensitivity": {str(p): rto_avoided(rescued, p, cfg) for p in SENSITIVITY},
        },
        "safety": safety,
        "health": health,
    }


async def _safety(s: AsyncSession, scope: list[Any], base: Any, since: datetime | None,
                  until: datetime | None) -> dict[str, int]:
    """Spec §8 safety counters for the same conversations (TMS errors over the same dates)."""
    double = await s.scalar(select(func.count()).select_from(
        select(Job.ndr_pk).where(Job.kind == "write", Job.action == "reattempt", Job.status == "done",
                                 Job.conversation_id.in_(base))
        .group_by(Job.tms_key_id, Job.ndr_pk).having(func.count(Job.id) > 1).subquery()))
    after_stop = await s.scalar(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(Ndr, Ndr.id == Conversation.ndr_pk)
        .join(OptOut, and_(OptOut.tms_key_id == Ndr.tms_key_id, OptOut.phone == Ndr.phone))
        .where(*scope, Message.direction == "out", Message.created_at > OptOut.at,
               or_(Message.template_id.is_(None), ~Message.template_id.like("optout_confirmed.%"))))
    ev_time: list[Any] = []
    if since is not None:
        ev_time.append(Event.at >= since)
    if until is not None:
        ev_time.append(Event.at < until)
    promise = await s.scalar(select(func.count(Event.id)).where(
        Event.type == "agent_turn", Event.data["guards"].astext.like("%promise_blocked%"),
        Event.conversation_id.in_(base)))
    rate_limited = await s.scalar(select(func.count(Event.id)).where(Event.type == "tms_rate_limited", *ev_time))
    retries = await s.scalar(select(func.count(Event.id)).where(Event.type == "tms_retry_scheduled", *ev_time))
    failed = await s.scalar(select(func.count(Job.id)).where(Job.kind == "write", Job.status == "failed",
                                                             Job.conversation_id.in_(base)))
    opted = await s.scalar(select(func.count(Conversation.id)).join(Ndr, Ndr.id == Conversation.ndr_pk)
                           .where(*scope, Conversation.state == "opted_out"))
    return {"double_bookings": int(double or 0), "messages_after_stop": int(after_stop or 0),
            "promise_replacements": int(promise or 0), "tms_429": int(rate_limited or 0),
            "tms_5xx_retries": int(retries or 0), "failed_writes": int(failed or 0), "opted_out": int(opted or 0)}


async def _health(s: AsyncSession) -> list[dict[str, Any]]:
    """Queue depth per TMS key (OPS-06). Keys are shown by kind and id, never the secret. Our own keys
    always; a judge's key only while it has queued, in-flight or failed writes (no rows of zeros)."""
    queued = func.count(Job.id).filter(Job.status == "queued")
    in_flight = func.count(Job.id).filter(Job.status.in_(("sending", "verifying")))
    failed = func.count(Job.id).filter(and_(Job.status == "failed", Job.kind == "write"))
    rows = (await s.execute(
        select(TmsKey.id, TmsKey.kind, TmsKey.label, queued, in_flight, failed)
        .join(Job, Job.tms_key_id == TmsKey.id).where(TmsKey.kind != "fake")
        .group_by(TmsKey.id, TmsKey.kind, TmsKey.label)
        .having(or_(TmsKey.kind == "own", queued + in_flight + failed > 0)).order_by(TmsKey.id))).all()
    return [{"key": f"{kind}#{kid}", "label": label if kind == "own" else None, "queued": int(q),
             "in_flight": int(f), "failed_writes": int(fw)} for kid, kind, label, q, f, fw in rows]
