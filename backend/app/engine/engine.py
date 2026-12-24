"""Conversation engine (T10): the core's turn logic plus the I/O around it.

    adapter (eval hook / HTTP endpoint, T11)
      └─► Engine.handle_message(conversation_id, text)
            1. per-conversation lock: one turn at a time (single process, as agreed)
            2. load the conversation, its NDR and its messages (short transaction)
            3. send-time opt-out check: a phone that opted out on this TMS tenant gets nothing more
            4. ConversationCore.handle: STOP guard → mask → agent + tools → unmask
            5. act on the effect: STOP / opt_out → opt_outs row + P0 job │ desk → desk item │
               confirm → P1 write job (the queue owns keys, retries and verification)
            6. save messages, state, events and the model cost (short transaction)
            7. confirmed write: release the lock, wait for the job (≤ turn_timeout_s), lock again:
               done → "Booked ✔" │ 422 BAD_DATE → next working day, same key, "date moved" │
               failed → holding message + desk item │ still running → holding message now,
               and a background task settles it when the job finishes

"Booked ✔" is only sent after the TMS confirmed the write. The lock is not held while
waiting for the TMS, so a STOP sent meanwhile is handled at once: the confirmed booking
still lands first (decision A, enforced by the queue) and no "booked" message follows.

Desk items are, in Phase 1, the conversation's `desk` state + `desk_reason` + a
`desk_item_created` event (the desk console reads them in a later phase).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.harness import Agent
from app.agent.tools import Confirm, Desk, OptOut, Stage
from app.clock import Clock, FixedClock, SystemClock
from app.engine import events
from app.engine.core import ConversationCore, ConvState, Message, NdrView, TurnOutput
from app.models import Conversation, Cost, Job, Ndr
from app.models import Message as MessageRow
from app.models import OptOut as OptOutRow
from app.rules import language as rules_language
from app.rules import slots as rules_slots
from app.rules.slots import SlotConfig
from app.tms.queue import JobQueue, JobView

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EngineConfig:
    turn_timeout_s: float = 60.0  # CH-03 / CH-04: reply within this, else the holding message
    max_text_chars: int = 2000  # longer customer messages are cut
    hindi_opener_script: str = "roman"
    slot_cfg: SlotConfig = field(default_factory=lambda: rules_slots.DEFAULT)
    late_wait_s: float = 300.0  # one wait of a background settler before it checks again


@dataclass(frozen=True)
class Reply:
    conversation_id: str
    messages: list[str]  # texts to deliver, in order (may be empty)


class ConversationNotFound(LookupError):
    pass


class NdrNotFound(LookupError):
    pass


# --- state <-> database ------------------------------------------------------------------

_DB_STATE = {"confirming": "writing"}  # core status -> conversations.state
_CORE_STATUS = {"writing": "confirming", "awaiting_confirm": "active"}
_OUTCOME = {"booked": "rescue_booked", "opted_out": "opted_out", "desk": "desk"}
_RESOLVED = ("booked", "opted_out")


def _stage_json(s: Stage | None) -> dict[str, Any] | None:
    if s is None:
        return None
    return {"action": s.action, "date": s.date.isoformat(), "slot": s.slot, "offered_instead": s.offered_instead}


def _stage_of(d: dict[str, Any] | None) -> Stage | None:
    if not d or not d.get("date"):
        return None
    return Stage(d.get("action", "reattempt"), date.fromisoformat(d["date"]), d["slot"],
                 bool(d.get("offered_instead", False)))


def _load_state(conv: Conversation, rows: list[MessageRow]) -> ConvState:
    booking = conv.booking or {}
    settled = booking.get("settled")
    return ConvState(
        language=conv.language,
        status=_CORE_STATUS.get(conv.state, conv.state),
        staged=_stage_of(conv.staged_action),
        pending_write=_stage_of(booking.get("wanted")) if booking.get("job_id") and not settled else None,
        booked=_stage_of(booking.get("landed")) if settled == "done" else None,
        desk_reason=conv.desk_reason,
        mask_map=dict(conv.mask_map or {}),
        messages=[Message("customer" if r.sender == "customer" else "bot", r.text, r.safe_text or "", r.template_id)
                  for r in rows],
    )


def _save_state(conv: Conversation, state: ConvState, now: datetime) -> None:
    if state.status == "active" and state.staged is not None:
        conv.state = "awaiting_confirm"
    else:
        conv.state = _DB_STATE.get(state.status, state.status)
    conv.language = state.language
    conv.script = rules_language.SCRIPT_OF.get(state.language, "latin")
    conv.staged_action = _stage_json(state.staged)
    conv.mask_map = dict(state.mask_map)
    conv.desk_reason = state.desk_reason
    conv.outcome = _OUTCOME.get(state.status)
    if state.status in _RESOLVED and conv.resolved_at is None:
        conv.resolved_at = now


def _view(ndr: Ndr) -> NdrView:
    names = [str(i.get("name")) for i in (ndr.items or []) if isinstance(i, dict) and i.get("name")]
    item = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "") if names else "your order"
    return NdrView(ndr.ndr_id, ndr.reason_code, ndr.brand or "", item, ndr.cod_amount,
                   customer_name=ndr.customer_name or "", city=ndr.city,
                   preferred_language=ndr.preferred_language, attempt_no=ndr.attempt_no)


def _desk_reason(view: JobView) -> str:
    res = view.result or {}
    if res.get("code") == "BAD_DATE":
        return "bad_date_no_slot"
    if view.last_error == "rejected":
        return f"tms_rejected:{res.get('code') or res.get('status')}"[:60]
    return view.last_error or "write_failed"


async def _opted_out(s: AsyncSession, ndr: Ndr) -> bool:
    """Has this NDR's phone opted out on this NDR's TMS tenant? (R5, per tenant: see `models.OptOut`)"""
    if not ndr.phone:
        return False
    return await s.get(OptOutRow, (ndr.tms_key_id, ndr.phone)) is not None


@dataclass
class _Loaded:
    conv: Conversation
    ndr: Ndr
    state: ConvState
    phone_opted_out: bool


class Engine:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        queue: JobQueue,
        agent: Agent,
        config: EngineConfig | None = None,
        clock: Clock | None = None,
    ):
        self._sm = sessionmaker
        self.queue = queue
        self.agent = agent
        self.config = config or EngineConfig()
        self.clock = clock or SystemClock()
        self._locks: dict[str, asyncio.Lock] = {}
        self._settlers: dict[int, asyncio.Task[None]] = {}

    # --- public API --------------------------------------------------------------------

    async def start_conversation(self, ndr_pk: int, *, source: str, is_eval: bool = False,
                                 clock_override: datetime | None = None) -> Reply:
        """Create a conversation for a stored NDR and return the opener (CONV-01)."""
        clock = FixedClock(clock_override) if clock_override else self.clock
        now = clock.now()
        async with self._sm() as s, s.begin():
            ndr = await s.get(Ndr, ndr_pk)
            if ndr is None:
                raise NdrNotFound(ndr_pk)
            # One booking per shipment: an earlier conversation's re-attempt (done or in flight)
            # is the booking; this conversation must not ask for a day again (TMS-10).
            prior = await s.scalar(
                select(Job).where(Job.ndr_pk == ndr.id, Job.kind == "write", Job.action == "reattempt",
                                  Job.status.in_(("done", "queued", "sending", "verifying")))
                .order_by(Job.id.desc()).limit(1))
            prior_slot = _stage_of({"action": "reattempt", **(prior.payload or {})}) if prior else None
            done = prior is not None and prior.status == "done"
            state, opener = self._core(clock).start(_view(ndr), booked=prior_slot if done else None,
                                                    writing=prior_slot if prior is not None and not done else None)
            opted = await _opted_out(s, ndr)
            if opted:  # a phone that opted out is never messaged again on this tenant, not even an opener (R5)
                state.status, state.messages, opener = "opted_out", [], []
            cid = "c_" + uuid.uuid4().hex[:24]
            conv = Conversation(id=cid, ndr_pk=ndr.id, tms_key_id=ndr.tms_key_id, source=source, is_eval=is_eval,
                                language=state.language, script="latin", clock_override=clock_override)
            if prior is not None:
                conv.booking = {"job_id": prior.id, "wanted": _stage_json(prior_slot),
                                "landed": _stage_json(prior_slot) if done else None, "holding_sent": not done,
                                "settled": "done" if done else None, "inherited": True}
            _save_state(conv, state, now)
            s.add(conv)
            await s.flush()
            events.add(s, "conversation_started", actor="engine", at=now, ndr_pk=ndr.id, conversation_id=cid,
                       data={"source": source, "is_eval": is_eval, "reason_code": ndr.reason_code,
                             "language": state.language, "phone_opted_out": opted})
            if state.status == "handoff_pending":
                events.add(s, "desk_item_created", actor="engine", at=now, ndr_pk=ndr.id, conversation_id=cid,
                           data={"reason": state.desk_reason})
            await self._add_messages(s, conv, state.messages, now)
        if prior is not None and not done and state.status == "confirming":
            self._settle_in_background(cid, prior.id)  # tell this customer too when the write lands
        return Reply(cid, [m.text for m in opener])

    async def handle_message(self, conversation_id: str, text: str) -> Reply:
        """One customer message → the bot's replies, after everything it triggered is acted on."""
        started = time.monotonic()
        text = (text or "")[: self.config.max_text_chars]
        async with self._lock(conversation_id):
            loaded = await self._load(conversation_id)
            state, ndr = loaded.state, loaded.ndr
            clock = self._clock_for(loaded.conv)
            n_before, prev_status = len(state.messages), state.status
            if loaded.phone_opted_out and state.status != "opted_out":
                state.status, state.staged = "opted_out", None  # opted out in another conversation
            out = await self._core(clock).handle(_view(ndr), state, text)
            job_id = await self._enqueue(loaded.conv, ndr, out)  # before saving: the queue is idempotent
            sent = await self._persist(conversation_id, ndr, state, n_before, clock,
                                       turn=out, prev_status=prev_status, job_id=job_id)
        if job_id is None:
            return Reply(conversation_id, sent)
        sent += await self._await_write(conversation_id, job_id, started + self.config.turn_timeout_s)
        return Reply(conversation_id, sent)

    async def recover(self) -> None:
        """At startup: conversations whose write was in flight get a background settler."""
        async with self._sm() as s:
            rows = (await s.scalars(select(Conversation).where(Conversation.state == "writing"))).all()
        for conv in rows:
            job_id = (conv.booking or {}).get("job_id")
            if job_id:
                self._settle_in_background(conv.id, int(job_id))

    async def stop(self) -> None:
        tasks = list(self._settlers.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._settlers.clear()

    # --- the write after a confirmation ----------------------------------------------------

    async def _await_write(self, cid: str, job_id: int, deadline: float) -> list[str]:
        while True:
            view = await self.queue.wait_for(job_id, max(deadline - time.monotonic(), 0.0))
            if not view.finished:
                sent = await self._settle(cid, view, timed_out=True)
                self._settle_in_background(cid, job_id)
                return sent
            if await self._retry_bad_date(cid, view):
                continue
            return await self._settle(cid, view)

    async def _retry_bad_date(self, cid: str, view: JobView) -> bool:
        """TMS-08: a 422 BAD_DATE is rewritten to the next working day with the SAME key."""
        res = view.result or {}
        if view.status != "failed" or view.action != "reattempt" or res.get("code") != "BAD_DATE":
            return False
        async with self._lock(cid):
            loaded = await self._load(cid)
            if loaded.state.status == "opted_out":
                return False  # can't tell them about a new date after STOP; the desk takes it
            clock = self._clock_for(loaded.conv)
            p = view.payload or {}
            nxt = rules_slots.next_working_day_slot(clock.now(), date.fromisoformat(p["date"]), p["slot"],
                                                    self.config.slot_cfg)
            if nxt is None:
                return False
            payload = {"date": nxt.date.isoformat(), "slot": nxt.slot}
            await self.queue.rewrite(view.id, payload)
            async with self._sm() as s, s.begin():
                conv = await s.get(Conversation, cid, with_for_update=True)
                if conv is not None:
                    conv.booking = {**(conv.booking or {}), "moved": True}  # the TMS moved it, not a change
                events.add(s, "bad_date_moved", actor="engine", at=clock.now(), ndr_pk=loaded.ndr.id,
                           conversation_id=cid, data={"job_id": view.id, "rejected": {"date": p["date"],
                                                      "slot": p["slot"]}, "new": payload})
        return True

    async def _settle(self, cid: str, view: JobView, timed_out: bool = False) -> list[str]:
        """Tell the customer what happened to their confirmed write (once)."""
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            booking = dict(conv.booking or {})
            if booking.get("job_id") != view.id or booking.get("settled"):
                return []  # already settled by the turn or by a background task
            clock = self._clock_for(conv)
            core, nv, n_before = self._core(clock), _view(ndr), len(state.messages)
            if loaded.phone_opted_out:
                state.status, state.staged = "opted_out", None
            if timed_out:
                if booking.get("holding_sent"):
                    return []
                core.holding(nv, state)
                booking["holding_sent"] = True
                ev = ("write_pending", {"job_id": view.id, "job_status": view.status})
            elif view.status == "done":
                landed = _stage_of({"action": "reattempt", **(view.payload or {})})
                core.after_write(nv, state, ok=True, landed=landed, moved_by_tms=bool(booking.get("moved")))
                booking.update(settled="done", landed=_stage_json(landed))
                ev = ("write_settled", {"job_id": view.id, "job_status": "done", "landed": _stage_json(landed),
                                        "desk_reason": state.desk_reason if state.status == "desk" else None})
            else:
                res = view.result or {}
                tms_opted_out = res.get("code") == "OPTED_OUT"
                if tms_opted_out:  # TMS-08: the TMS says they opted out: nothing more is sent
                    state.status, state.staged = "opted_out", None
                reason = _desk_reason(view)
                core.after_write(nv, state, ok=False, desk_reason=reason,
                                 holding_sent=bool(booking.get("holding_sent")))
                booking.update(settled="failed", error=reason)
                ev = ("write_settled", {"job_id": view.id, "job_status": view.status, "error": reason,
                                        "code": res.get("code"), "tms_opted_out": tms_opted_out})
            return await self._persist(cid, ndr, state, n_before, clock, booking=booking, extra_event=ev,
                                       record_tms_opt_out=ev[1].get("tms_opted_out", False))

    def _settle_in_background(self, cid: str, job_id: int) -> None:
        task = self._settlers.get(job_id)
        if task is None or task.done():
            self._settlers[job_id] = asyncio.create_task(self._settle_later(cid, job_id), name=f"settle-{job_id}")

    async def _settle_later(self, cid: str, job_id: int) -> None:
        try:
            while True:
                view = await self.queue.wait_for(job_id, self.config.late_wait_s)
                if not view.finished:
                    continue
                if await self._retry_bad_date(cid, view):
                    continue
                await self._settle(cid, view)
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("settling job %s of conversation %s failed", job_id, cid)

    # --- helpers ---------------------------------------------------------------------------

    def _lock(self, cid: str) -> asyncio.Lock:
        return self._locks.setdefault(cid, asyncio.Lock())

    def _clock_for(self, conv: Conversation) -> Clock:
        return FixedClock(conv.clock_override) if conv.clock_override else self.clock

    def _core(self, clock: Clock) -> ConversationCore:
        return ConversationCore(self.agent, clock, self.config.slot_cfg, self.config.hindi_opener_script)

    async def _load(self, cid: str) -> _Loaded:
        async with self._sm() as s:
            conv = await s.get(Conversation, cid)
            if conv is None:
                raise ConversationNotFound(cid)
            ndr = await s.get(Ndr, conv.ndr_pk)
            assert ndr is not None
            rows = list((await s.scalars(
                select(MessageRow).where(MessageRow.conversation_id == cid).order_by(MessageRow.id))).all())
            return _Loaded(conv, ndr, _load_state(conv, rows), await _opted_out(s, ndr))

    async def _enqueue(self, conv: Conversation, ndr: Ndr, out: TurnOutput) -> int | None:
        """The TMS write an effect needs. Returns the job id to wait for (confirmed writes only)."""
        common = {"tms_key_id": conv.tms_key_id, "awb": ndr.awb, "ndr_id": ndr.ndr_id, "ndr_pk": ndr.id,
                  "conversation_id": conv.id}
        if isinstance(out.effect, OptOut):
            await self.queue.enqueue_write(action="opt-out", **common)  # P0; waits for a confirmed write
            return None
        if isinstance(out.effect, Confirm):
            st = out.effect.staged
            return await self.queue.enqueue_write(action="reattempt", payload={"date": st.date.isoformat(),
                                                                               "slot": st.slot}, **common)
        return None

    async def _persist(self, cid: str, ndr: Ndr, state: ConvState, n_before: int, clock: Clock, *,
                       turn: TurnOutput | None = None, prev_status: str | None = None, job_id: int | None = None,
                       booking: dict[str, Any] | None = None, extra_event: tuple[str, dict[str, Any]] | None = None,
                       record_tms_opt_out: bool = False) -> list[str]:
        """Save one step (a turn or a write result) in one short transaction. Returns the texts to send."""
        now = clock.now()
        effect = turn.effect if turn else None
        async with self._sm() as s, s.begin():
            conv = await s.get(Conversation, cid, with_for_update=True)
            assert conv is not None
            new = state.messages[n_before:]

            def ev(type_: str, data: dict[str, Any], actor: str = "engine") -> None:
                events.add(s, type_, actor=actor, at=now, ndr_pk=ndr.id, conversation_id=cid, data=data)

            # Send-time opt-out check (CONV-09): nothing reaches a phone that opted out on this tenant,
            # except the confirmation of this very opt-out.
            if not isinstance(effect, OptOut) and await _opted_out(s, ndr):
                blocked = [m for m in new if m.role == "bot"]
                if blocked:
                    new = [m for m in new if m.role != "bot"]
                    ev("send_blocked_opted_out", {"messages": len(blocked)})
                state.status, state.staged = "opted_out", None
            # Timeline order: the customer's message, what it caused, then the bot's replies.
            await self._add_messages(s, conv, [m for m in new if m.role == "customer"], now)

            if (isinstance(effect, OptOut) or record_tms_opt_out) and ndr.phone:
                source = f"conversation:{cid}" if isinstance(effect, OptOut) else "tms:opted_out"
                await s.execute(pg_insert(OptOutRow).values(tms_key_id=ndr.tms_key_id, phone=ndr.phone,
                                                            source=source, at=now)
                                .on_conflict_do_nothing(index_elements=[OptOutRow.tms_key_id, OptOutRow.phone]))
            if isinstance(effect, OptOut):
                ev("opted_out", {"by": "stop" if turn and turn.agent is None else "opt_out_tool"})
            elif isinstance(effect, Desk):
                if prev_status == "handoff_pending":
                    ev("desk_handoff_sent", {"reason": effect.reason})
                else:
                    ev("desk_item_created", {"reason": effect.reason})
            elif isinstance(effect, Stage):
                ev("staged", {"date": effect.date.isoformat(), "slot": effect.slot,
                              "offered_instead": effect.offered_instead})
            elif isinstance(effect, Confirm):
                booking = {"job_id": job_id, "wanted": _stage_json(effect.staged), "landed": None,
                           "holding_sent": False, "settled": None}
                ev("write_requested", {"job_id": job_id, "action": "reattempt"})
            if turn is not None and turn.agent is not None:
                a = turn.agent
                s.add(Cost(conversation_id=cid, kind="model", tokens_in=a.usage.prompt_tokens,
                           tokens_out=a.usage.completion_tokens, amount_inr=a.cost_inr, at=now))
                ev("agent_turn", {"rounds": a.rounds, "guards": list(a.guards),
                                  "tools": [t.get("name") for t in a.tool_log],
                                  "effect": type(effect).__name__ if effect else None,
                                  "tokens_in": a.usage.prompt_tokens, "tokens_cached": a.usage.cached_tokens,
                                  "tokens_out": a.usage.completion_tokens, "cost_inr": str(a.cost_inr)},
                   actor="agent")
            if extra_event is not None:
                ev(*extra_event)
                if state.status == "desk" and (extra_event[1].get("error") or extra_event[1].get("desk_reason")):
                    ev("desk_item_created", {"reason": state.desk_reason, "job_id": extra_event[1].get("job_id")})
            if booking is not None:
                conv.booking = booking
            _save_state(conv, state, now)
            await self._add_messages(s, conv, [m for m in new if m.role == "bot"], now)
        return [m.text for m in new if m.role == "bot"]

    async def _add_messages(self, s: AsyncSession, conv: Conversation, msgs: list[Message], now: datetime) -> None:
        rows = [MessageRow(conversation_id=conv.id, direction="in" if m.role == "customer" else "out",
                           sender="customer" if m.role == "customer" else "bot", text=m.text,
                           safe_text=m.safe_text, template_id=m.template_id, created_at=now) for m in msgs]
        s.add_all(rows)
        await s.flush()
        for row in rows:
            events.add(s, "message_received" if row.direction == "in" else "message_sent", actor=row.sender,
                       at=now, ndr_pk=conv.ndr_pk, conversation_id=conv.id,
                       data={"message_id": row.id, "template_id": row.template_id})
