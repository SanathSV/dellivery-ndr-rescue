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

Phase 2 chains (TMS-09): a confirmed address is two jobs, address → re-attempt; prepaid is
payment-mode → re-attempt; a return is one rto job. The turn waits for the chain's last job
and reads the first one's result for the payment link or the reason it failed. A pincode
the TMS refused at write time corrects the pincode cache at once.

Desk items are, in Phase 1, the conversation's `desk` state + `desk_reason` + a
`desk_item_created` event (the desk console reads them in a later phase).

Phase 3 silence (TIME-01..05): every step that leaves the bot waiting for the customer sets
`silence_deadline` (`rules.silence`); any other state clears it. The timer loop (`engine.timers`)
calls `on_silence` when a deadline passes: under the lock, checked again, it sends the one reminder
(quiet hours move it to 08:00) or runs the no-reply step (`engine.escalation`: the desk today, a
call later). A reply after a silence handoff brings the bot back (TIME-04; no desk claims exist yet).
Test conversations are never touched by the timer: test mode moves their clock (`advance_clock`).

Phase 4 desk (OPS-04/05): an agent can claim a conversation, take it over (the bot is paused: the
customer's messages are kept, STOP still works, no silence clock), write to the customer (the same
send-time opt-out check), hand it back (a conversation the bot never opened gets its opener then,
D17), book through the bot's own write path (same jobs, same `{ndr_id}:{action}` keys, same "Booked ✔"),
retry a failed write with the same key, or close it. A claimed or taken-over silence handoff is not
handed back to the bot when the customer writes (D8). Brand rules (`brand_rules`, D15–D18) come from
the store and never apply to eval conversations (D16). `on_change(conversation_id, kind)` is told after
every saved step, so the live pages can update (CH-01).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.harness import Agent
from app.agent.tools import Confirm, Desk, OptOut, Stage, StagedAddress
from app.clock import Clock, FixedClock, SystemClock
from app.engine import events
from app.engine.core import ALL_REASONS, ConversationCore, ConvState, Message, NdrView, TurnOutput
from app.engine.escalation import DeskEscalation, EscalationResult, NoReplyEscalation, SilentCase, is_silence_reason
from app.models import Conversation, Cost, Job, Ndr
from app.rules.brands import BrandRules
from app.rules.masking import PLACEHOLDER, mask, redact_known
from app.rules.promises import find_promises
from app.models import Message as MessageRow
from app.models import OptOut as OptOutRow
from app.rules import language as rules_language
from app.rules import silence as rules_silence
from app.rules import slots as rules_slots
from app.rules.silence import QuietHours, SilenceConfig
from app.rules.slots import SlotConfig
from app.tms.queue import ACTIVE, JobQueue, JobView

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EngineConfig:
    turn_timeout_s: float = 60.0  # CH-03 / CH-04: reply within this, else the holding message
    max_text_chars: int = 2000  # longer customer messages are cut
    hindi_opener_script: str = "roman"
    slot_cfg: SlotConfig = field(default_factory=lambda: rules_slots.DEFAULT)
    late_wait_s: float = 300.0  # one wait of a background settler before it checks again
    bot_reasons: tuple[str, ...] = ALL_REASONS  # BOT_REASONS: the playbooks switched on
    ops_contact: str = "support@dellivery.example"  # OPS_CONTACT: shown in the polite close
    silence: SilenceConfig = field(default_factory=SilenceConfig)  # REMINDER_DELAY_S, HANDOFF_DELAY_S, ...


@dataclass(frozen=True)
class Reply:
    conversation_id: str
    messages: list[str]  # texts to deliver, in order (may be empty)


class ConversationNotFound(LookupError):
    pass


class NdrNotFound(LookupError):
    pass


class DeskError(Exception):
    """A desk request that can't be done as asked (Phase 4). `status` is the HTTP status to answer."""

    def __init__(self, status: int, message: str, **data: Any):
        super().__init__(message)
        self.status, self.message, self.data = status, message, data


DESK_ACTIONS = ("reattempt", "address", "prepaid", "rto")
_PINCODE = re.compile(r"^[0-9]{6}$")


# --- state <-> database ------------------------------------------------------------------

_DB_STATE = {"confirming": "writing"}  # core status -> conversations.state
_CORE_STATUS = {"writing": "confirming", "awaiting_confirm": "active"}
_OUTCOME = {"booked": "rescue_booked", "returned": "rto_confirmed", "opted_out": "opted_out", "desk": "desk",
            "closed": "desk_closed"}
_RESOLVED = ("booked", "returned", "opted_out", "closed")
_PINCODE_REFUSALS = ("NOT_SERVICEABLE", "BAD_PINCODE")
# The first job of a chain, per confirmed action; its re-attempt follows (TMS-09).
_CHAIN_HEAD = {"address": "address", "prepaid": "payment-mode"}


def _stage_json(s: Stage | None) -> dict[str, Any] | None:
    """The staged change, for our own database (conversations.staged_action / booking). It holds
    the real address the customer gave, like the messages table; events never get it."""
    if s is None:
        return None
    out: dict[str, Any] = {"action": s.action, "date": s.date.isoformat() if s.date else None, "slot": s.slot,
                           "offered_instead": s.offered_instead}
    if s.address is not None:
        out["address"] = {k: getattr(s.address, k) for k in StagedAddress.__dataclass_fields__}
    if s.reason is not None:
        out["reason"] = s.reason
    return out


def _stage_of(d: dict[str, Any] | None) -> Stage | None:
    if not d:
        return None
    action = d.get("action", "reattempt")
    if action != "rto" and not d.get("date"):
        return None
    a = d.get("address")
    return Stage(action, date.fromisoformat(d["date"]) if d.get("date") else None, d.get("slot"),
                 bool(d.get("offered_instead", False)), address=StagedAddress(**a) if a else None,
                 reason=d.get("reason"))


def _event_stage(s: Stage) -> dict[str, Any]:
    """A staged change for the event log: what and when, never the address."""
    return {"action": s.action, "date": s.date.isoformat() if s.date else None, "slot": s.slot,
            "offered_instead": s.offered_instead}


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


def _view(ndr: Ndr, prepaid_allowed: bool = True) -> NdrView:
    names = [str(i.get("name")) for i in (ndr.items or []) if isinstance(i, dict) and i.get("name")]
    item = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "") if names else "your order"
    return NdrView(ndr.ndr_id, ndr.reason_code, ndr.brand or "", item, ndr.cod_amount,
                   customer_name=ndr.customer_name or "", city=ndr.city,
                   preferred_language=ndr.preferred_language, attempt_no=ndr.attempt_no,
                   prepaid_allowed=prepaid_allowed, attempted_at=ndr.attempted_at,
                   line1=ndr.line1, pincode=ndr.pincode)


def _desk_reason(view: JobView) -> str:
    res = view.result or {}
    if res.get("code") == "BAD_DATE":
        return "bad_date_no_slot"
    if view.last_error == "rejected":
        return f"tms_rejected:{res.get('code') or res.get('status')}"[:60]
    return view.last_error or "write_failed"


def _payment_link(job: JobView | None) -> str | None:
    """The link the TMS returned for the switch to prepaid (its write or its verification read)."""
    if job is None or job.action != "payment-mode" or job.status != "done":
        return None
    data = (job.result or {}).get("data")
    link = data.get("payment_link") if isinstance(data, dict) else None
    return link if isinstance(link, str) and link.startswith("https://") else None


async def _opted_out(s: AsyncSession, ndr: Ndr) -> bool:
    """Has this NDR's phone opted out on this NDR's TMS tenant? (R5, per tenant: see `models.OptOut`)"""
    if not ndr.phone:
        return False
    return await s.get(OptOutRow, (ndr.tms_key_id, ndr.phone)) is not None


def _desk_plan(stage: Stage, jobs: dict[str, JobView]) -> list[tuple[str, dict[str, Any], JobView | None]]:
    """The writes a desk booking needs, in chain order, each with the existing job under its key (or None).

    Keys are `{ndr_id}:{action}` (TMS-06): a key already used can only be sent again as the same write,
    except after a 422 (the TMS doesn't store it) or when the job never went out (cancelled), where a
    new body under the same key is safe. Anything else is refused with the reason (D10)."""
    for a in ("reattempt", "rto"):
        j = jobs.get(a)
        if j is not None and j.status == "done":
            raise DeskError(409, "this shipment already has a " + ("re-attempt" if a == "reattempt" else "return")
                            + " written: no second write (one outcome per shipment, TMS-10)")
        if j is not None and j.status in ACTIVE:
            raise DeskError(409, "a write for this shipment is in flight: wait for the TMS answer")
    if stage.action == "rto":
        steps: list[tuple[str, dict[str, Any]]] = [("rto", {"reason": stage.reason or "other"})]
    else:
        steps = []
        if stage.action == "address" and stage.address is not None:
            a = stage.address
            steps.append(("address", {"line1": a.line1, "landmark": a.landmark or None, "city": a.city,
                                      "pincode": a.pincode}))
        elif stage.action == "prepaid":
            steps.append(("payment-mode", {"mode": "prepaid"}))
        assert stage.date is not None
        steps.append(("reattempt", {"date": stage.date.isoformat(), "slot": stage.slot}))
    plan: list[tuple[str, dict[str, Any], JobView | None]] = []
    for act, payload in steps:
        j = jobs.get(act)
        if j is None:
            plan.append((act, payload, None))
        elif j.status == "done":
            if act == "payment-mode" or (act == "address" and j.payload == payload):
                plan.append((act, payload, j))  # already written as asked: only what follows runs
            else:
                raise DeskError(409, f"the {act} write already landed under its key; a different {act} would be "
                                     "ignored by the TMS (same key)")
        elif j.status in ACTIVE:
            raise DeskError(409, "a write for this shipment is in flight: wait for the TMS answer")
        elif j.status == "cancelled" or (j.result or {}).get("status") == 422:
            plan.append((act, payload, j))
        else:
            raise DeskError(409, "the last try of this write may have reached the TMS: use Retry (same key, "
                                 "same request)")
    return plan


async def _prior_write(s: AsyncSession, ndr: Ndr) -> tuple[Job | None, Stage | None, bool]:
    """An earlier conversation's re-attempt or return for this shipment, done or in flight (TMS-10).
    Returns (the job, what it writes, done)."""
    prior = await s.scalar(
        select(Job).where(Job.ndr_pk == ndr.id, Job.kind == "write", Job.action.in_(("reattempt", "rto")),
                          Job.status.in_(("done", "queued", "sending", "verifying")))
        .order_by(Job.id.desc()).limit(1))
    slot = _stage_of({"action": prior.action, **(prior.payload or {})}) if prior else None
    return prior, slot, prior is not None and prior.status == "done"


@dataclass
class _Loaded:
    conv: Conversation
    ndr: Ndr
    state: ConvState
    phone_opted_out: bool
    rules: BrandRules | None = None  # None: the defaults (an eval conversation, or no store)

    @property
    def prepaid_allowed(self) -> bool:
        return self.rules is None or self.rules.prepaid_allowed


class Engine:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        queue: JobQueue,
        agent: Agent,
        config: EngineConfig | None = None,
        clock: Clock | None = None,
        pincodes: Any = None,
        escalation: NoReplyEscalation | None = None,
        brand_rules: Callable[[str | None], Awaitable[BrandRules]] | None = None,
    ):
        """`pincodes`: the TMS pincode check (`app.tms.pincodes.PincodeService`: `check(key_id, pin)`,
        `record_refusal(key_id, pin, code)`). None: addresses are read back unchecked and the
        address write is the only check. `escalation`: the no-reply step (NO_REPLY_ESCALATION)."""
        self._sm = sessionmaker
        self.queue = queue
        self.agent = agent
        self.config = config or EngineConfig()
        self.clock = clock or SystemClock()
        self.pincodes = pincodes
        self.escalation: NoReplyEscalation = escalation or DeskEscalation()
        self.brand_rules = brand_rules  # `app.desk.brands.BrandBook.rules` (Phase 4); None = defaults
        # Told about every new silence deadline (the timer loop wakes early for an earlier one).
        self.on_deadline: Callable[[datetime], None] | None = None
        # Told after every saved step (Phase 4 live pages): (conversation id, kind). Must not block.
        self.on_change: Callable[[str, str], None] | None = None
        # The quiet hours in force, asked at each reminder (the desk's switch, 26 Dec). None: config.silence.
        self.quiet_hours: Callable[[], QuietHours | None] | None = None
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
            # One outcome per shipment: an earlier conversation's re-attempt or return (done or in
            # flight) stands; this conversation must not ask again (TMS-10). The real TMS accepts a
            # re-attempt after an RTO (verified 24 Dec), so this check is ours to make.
            prior, prior_slot, done = await _prior_write(s, ndr)
            rules = await self._rules(is_eval or source == "test", ndr.brand)
            nv = _view(ndr, rules is None or rules.prepaid_allowed)
            state, opener = self._core(clock).start(nv, booked=prior_slot if done else None,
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
            self._track_silence(conv, state, now)
            s.add(conv)
            await s.flush()
            events.add(s, "conversation_started", actor="engine", at=now, ndr_pk=ndr.id, conversation_id=cid,
                       data={"source": source, "is_eval": is_eval, "reason_code": ndr.reason_code,
                             "language": state.language, "phone_opted_out": opted})
            if state.status == "handoff_pending":
                events.add(s, "desk_item_created", actor="engine", at=now, ndr_pk=ndr.id, conversation_id=cid,
                           data={"reason": state.desk_reason})
            await self._add_messages(s, conv, state.messages, now)
        self._poke(conv)
        self._changed(cid, "started")
        if prior is not None and not done and state.status == "confirming":
            self._settle_in_background(cid, prior.id)  # tell this customer too when the write lands
        return Reply(cid, [m.text for m in opener])

    async def start_at_desk(self, ndr_pk: int, *, source: str, reason: str, holding_line: bool = False) -> str:
        """A conversation that goes straight to the desk with no bot contact (INT-05: high value).

        `holding_line`: the customer opened the web chat themselves (PHASE_04 D17), so they get one line
        ("our team will reply here") instead of an empty chat."""
        now = self.clock.now()
        async with self._sm() as s, s.begin():
            ndr = await s.get(Ndr, ndr_pk)
            if ndr is None:
                raise NdrNotFound(ndr_pk)
            lang, _ = rules_language.initial_language(ndr.preferred_language, ndr.city,
                                                      self.config.hindi_opener_script)
            state = ConvState(language=lang, status="desk", desk_reason=reason)
            cid = "c_" + uuid.uuid4().hex[:24]
            conv = Conversation(id=cid, ndr_pk=ndr.id, tms_key_id=ndr.tms_key_id, source=source, is_eval=False,
                                language=lang, script="latin")
            _save_state(conv, state, now)
            s.add(conv)
            await s.flush()
            events.add(s, "conversation_started", actor="engine", at=now, ndr_pk=ndr.id, conversation_id=cid,
                       data={"source": source, "is_eval": False, "reason_code": ndr.reason_code, "language": lang,
                             "at_desk": True})
            events.add(s, "desk_item_created", actor="engine", at=now, ndr_pk=ndr.id, conversation_id=cid,
                       data={"reason": reason})
            if holding_line and not await _opted_out(s, ndr):
                await self._add_messages(s, conv, self._core(self.clock).desk_holding(_view(ndr), state), now)
        self._changed(cid, "started")
        return cid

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
            resumed: tuple[tuple[str, dict[str, Any]], ...] = ()
            held = loaded.conv.taken_over_by or loaded.conv.claimed_by
            if state.status == "desk" and is_silence_reason(state.desk_reason) and not held:
                # TIME-04: they went quiet and the case went to the desk; now they wrote, so the bot takes
                # it back (PHASE_03 D10: only silence handoffs). Not once an agent claimed it (PHASE_04 D8).
                resumed = (("resumed_after_handoff", {"desk_reason": state.desk_reason}),)
                state.status, state.desk_reason = "active", None
            elif state.status == "closed":
                # The desk closed it and the customer wrote again: back in the desk queue, the bot stays out.
                resumed = (("desk_item_created", {"reason": "wrote_after_close"}),)
                state.status, state.desk_reason = "desk", "wrote_after_close"
            out = await self._core(clock).handle(_view(ndr, loaded.prepaid_allowed), state, text,
                                                 pincode_lookup=self._pincode_lookup(loaded.conv.tms_key_id),
                                                 paused=loaded.conv.taken_over_by is not None)
            job_id, parent_id = await self._enqueue(loaded.conv, ndr, out)  # before saving: the queue is idempotent
            sent = await self._persist(conversation_id, ndr, state, n_before, clock,
                                       turn=out, prev_status=prev_status, job_id=job_id, parent_id=parent_id,
                                       also=resumed)
        if job_id is None:
            return Reply(conversation_id, sent)
        sent += await self._await_write(conversation_id, job_id, started + self.config.turn_timeout_s)
        return Reply(conversation_id, sent)

    async def on_silence(self, conversation_id: str) -> list[str]:
        """The conversation's silence deadline passed (TIME-02): the one reminder, or the no-reply step.

        Called by the timer loop (and by test mode after moving a test conversation's clock). Locked and
        checked again first, so a reply that arrived meanwhile wins. Returns the texts sent."""
        cfg = self.config.silence
        if self.quiet_hours is not None:
            cfg = replace(cfg, quiet=self.quiet_hours())
        async with self._lock(conversation_id):
            loaded = await self._load(conversation_id)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            clock = self._clock_for(conv)
            now = clock.now()
            if conv.silence_deadline is None or conv.silence_deadline > now:
                return []  # a reply came first, or it isn't due yet
            if loaded.phone_opted_out or state.status != "active" or conv.taken_over_by:
                # Opted out (here or in another conversation on this tenant), or no longer waiting for
                # the customer (a write is in flight, it's booked, returned, at the desk, or an agent has
                # taken it over): no clock.
                if loaded.phone_opted_out:
                    state.status, state.staged = "opted_out", None
                return await self._persist(conversation_id, ndr, state, len(state.messages), clock)
            if rules_silence.due_action(conv.silence_stage, conv.reminders_sent, cfg) == rules_silence.REMIND:
                later = rules_silence.reminder_time(now, cfg)
                if later is not None:  # TIME-03: no reminder in quiet hours (21:00-08:00); it waits
                    await self._defer_reminder(conversation_id, ndr.id, later, now)
                    return []
                n_before = len(state.messages)
                sent_msgs, stale = self._core(clock).reminder(_view(ndr, loaded.prepaid_allowed), state)
                also: list[tuple[str, dict[str, Any]]] = []
                if stale is not None:
                    also.append(("read_back_restaged", {"from": _event_stage(stale),
                                                        "to": _event_stage(state.staged) if state.staged else None}))
                return await self._persist(
                    conversation_id, ndr, state, n_before, clock, reminded=True, also=tuple(also),
                    extra_event=("reminder_sent", {"template_id": sent_msgs[0].template_id if sent_msgs else None,
                                                   "reminder": conv.reminders_sent + 1}))
            case = SilentCase(conversation_id=conversation_id, reason_code=ndr.reason_code, language=state.language,
                              is_eval=conv.is_eval, customer_replied=any(m.role == "customer" for m in state.messages),
                              staged_action=state.staged.action if state.staged else None,
                              reminders_sent=conv.reminders_sent, now=now,
                              quiet_now=rules_silence.is_quiet(now, cfg.quiet))
            result = await self._escalate(case)
            # No message to the customer (D5). A staged change stays for the desk to see; it is never written.
            state.status, state.desk_reason = "desk", result.desk_reason
            return await self._persist(conversation_id, ndr, state, len(state.messages), clock,
                                       extra_event=("silence_escalated", {"kind": result.kind,
                                                                          "desk_reason": result.desk_reason,
                                                                          "reminders_sent": conv.reminders_sent,
                                                                          **result.data}))

    async def advance_clock(self, conversation_id: str, seconds: float) -> datetime:
        """Test mode (PHASE_03 D6): move a test conversation's pinned "now" forward. Returns the new now.
        The caller then runs `on_silence`, exactly as the timer would."""
        async with self._lock(conversation_id):
            async with self._sm() as s, s.begin():
                conv = await s.get(Conversation, conversation_id, with_for_update=True)
                if conv is None:
                    raise ConversationNotFound(conversation_id)
                if conv.clock_override is None:
                    raise ValueError("only a test conversation has a clock to move")
                conv.clock_override = conv.clock_override + timedelta(seconds=seconds)
                return conv.clock_override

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

    # --- the desk (Phase 4, OPS-04 / OPS-05) ----------------------------------------------------
    #
    # Every desk step takes the conversation's lock, so it waits for a turn in progress, and is saved
    # with an event by `agent:<name>`. "Holding" a conversation = claimed or taken over; a second agent
    # gets a DeskError(409) instead of a silent overwrite.

    async def claim(self, cid: str, agent: str) -> None:
        async with self._lock(cid):
            conv = (await self._load(cid)).conv
            self._check_holder(conv, agent)
            if conv.claimed_by == agent:
                return
            await self._desk_update(conv, "desk_claimed", agent, claimed_by=agent, claimed_at=self.clock.now())

    async def release(self, cid: str, agent: str) -> None:
        async with self._lock(cid):
            conv = (await self._load(cid)).conv
            self._check_holder(conv, agent)
            if conv.taken_over_by:
                raise DeskError(409, "hand it back to the bot (or close it) first")
            if conv.claimed_by is None:
                return
            await self._desk_update(conv, "desk_released", agent, claimed_by=None, claimed_at=None)

    async def take_over(self, cid: str, agent: str) -> None:
        """OPS-04: the bot stops answering; the agent writes. STOP still works; no silence clock."""
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv = loaded.conv
            self._check_holder(conv, agent)
            if loaded.phone_opted_out or loaded.state.status == "opted_out":
                raise DeskError(409, "this customer opted out (STOP): nobody may message them again")
            if conv.taken_over_by == agent:
                return
            now = self.clock.now()
            await self._desk_update(conv, "takeover_started", agent, {"state": conv.state},
                                    taken_over_by=agent, taken_over_at=now, claimed_by=agent,
                                    claimed_at=conv.claimed_at if conv.claimed_by == agent else now,
                                    silence_deadline=None, silence_stage=None)

    async def hand_back(self, cid: str, agent: str) -> list[str]:
        """The bot answers the next message again. A desk item (high value, a hand-off, closed) becomes an
        active conversation; one the bot never opened gets the opener now (D17). Returns texts sent."""
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            self._check_holder(conv, agent)
            clock = self._clock_for(conv)
            n_before, prev = len(state.messages), state.status
            if loaded.phone_opted_out:
                state.status, state.staged = "opted_out", None
            elif state.status in ("desk", "handoff_pending", "closed"):
                if not state.messages:
                    async with self._sm() as s:
                        prior, _, _ = await _prior_write(s, ndr)
                    if prior is not None:
                        raise DeskError(409, "another conversation already wrote a re-attempt or return for this "
                                             "shipment: reply yourself or close it")
                    fresh, _ = self._core(clock).start(_view(ndr, loaded.prepaid_allowed))
                    state.language = fresh.language
                    state.messages.extend(fresh.messages)
                    state.status, state.desk_reason = fresh.status, fresh.desk_reason
                else:
                    state.status, state.desk_reason = "active", None
            return await self._persist(
                cid, ndr, state, n_before, clock, actor=f"agent:{agent}",
                also=(("handed_back", {"agent": agent, "from_state": prev,
                                       "opener": bool(state.messages[n_before:])}),),
                conv_updates={"taken_over_by": None, "taken_over_at": None, "claimed_by": None, "claimed_at": None})

    async def agent_message(self, cid: str, agent: str, text: str) -> int:
        """An agent's message to the customer (OPS-04). Only by the agent who took it over; never after
        STOP (the send-time check, CONV-09); never a promise of a refund or discount (R4). Returns its id."""
        text = (text or "").strip()[: self.config.max_text_chars]
        if not text:
            raise DeskError(422, "type a message first")
        if find_promises(text):
            raise DeskError(422, "nobody may promise a refund, a discount or free delivery (brand rule R4)")
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            if conv.taken_over_by != agent:
                raise DeskError(409, f"{conv.taken_over_by} has taken this over" if conv.taken_over_by
                                else "take the conversation over first: the bot is still answering")
            clock = self._clock_for(conv)
            now = clock.now()
            # What the model may see of it after a hand back: numbers and the customer's name hidden.
            masked, _ = mask(text, dict(state.mask_map), today=rules_slots.today(now))
            safe = redact_known(PLACEHOLDER.sub("[NUMBER]", masked), {"[NAME]": ndr.customer_name})
            mid = 0
            async with self._sm() as s, s.begin():
                row_conv = await s.get(Conversation, cid, with_for_update=True)
                assert row_conv is not None
                if loaded.phone_opted_out or state.status == "opted_out" or await _opted_out(s, ndr):
                    events.add(s, "send_blocked_opted_out", actor=f"agent:{agent}", at=now, ndr_pk=ndr.id,
                               conversation_id=cid, data={"messages": 1})
                    blocked = True
                else:
                    row = MessageRow(conversation_id=cid, direction="out", sender="agent", author=agent, text=text,
                                     safe_text=safe, template_id=None, created_at=now)
                    s.add(row)
                    await s.flush()
                    events.add(s, "message_sent", actor=f"agent:{agent}", at=now, ndr_pk=ndr.id,
                               conversation_id=cid, data={"message_id": row.id, "template_id": None, "by": "agent"})
                    row_conv.last_activity_at = now
                    blocked, mid = False, row.id
        if blocked:
            self._changed(cid, "state")
            raise DeskError(409, "this customer opted out (STOP): nothing more may be sent")
        self._changed(cid, "message")
        return mid

    async def desk_book(self, cid: str, agent: str, action: str, *, day: date | None = None, slot: str | None = None,
                        address: dict[str, Any] | None = None, reason: str | None = None) -> list[str]:
        """A desk booking through the bot's own write path (OPS-04): the same checks, jobs, keys and
        customer message ("Booked ✔"). Waits for the TMS like a turn (≤ turn_timeout_s). Returns texts sent."""
        if action not in DESK_ACTIONS:
            raise DeskError(422, f"unknown action {action!r}")
        started = time.monotonic()
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            self._check_holder(conv, agent)
            self._check_writable(loaded)
            if action == "prepaid" and not loaded.prepaid_allowed:
                raise DeskError(409, f"paying online is switched off for {ndr.brand} (Brands tab)")
            clock = self._clock_for(conv)
            stage = await self._desk_stage(conv, ndr, clock.now(), action, day, slot, address, reason)
            plan = _desk_plan(stage, await self._write_jobs(ndr.id))
            common = {"tms_key_id": conv.tms_key_id, "awb": ndr.awb, "ndr_id": ndr.ndr_id, "ndr_pk": ndr.id,
                      "conversation_id": conv.id}
            ids: list[int] = []
            for act, payload, existing in plan:
                parent = ids[-1] if ids else None
                if existing is None:
                    ids.append(await self.queue.enqueue_write(action=act, payload=payload, depends_on=parent, **common))
                elif existing.status == "done":
                    ids.append(existing.id)  # e.g. the switch to prepaid already landed: only the re-attempt runs
                else:
                    await self.queue.requeue(existing.id, payload=payload, depends_on=parent)
                    ids.append(existing.id)
            n_before, prev = len(state.messages), state.status
            state.status, state.pending_write, state.staged, state.desk_reason = "confirming", stage, None, None
            await self._persist(cid, ndr, state, n_before, clock, turn=TurnOutput([], Confirm(stage)), prev_status=prev,
                                job_id=ids[-1], parent_id=ids[0] if len(ids) > 1 else None, actor=f"agent:{agent}",
                                extra_event=("desk_action", {**_event_stage(stage), "agent": agent, "jobs": ids}),
                                conv_updates={"claimed_by": agent, "claimed_at": conv.claimed_at or clock.now()}
                                if conv.claimed_by is None else None)
        return await self._await_write(cid, ids[-1], started + self.config.turn_timeout_s)

    async def desk_retry(self, cid: str, agent: str) -> list[str]:
        """Send the conversation's failed write again with the SAME key and request (TMS-06). A write the
        TMS refused (422) is booked again with new values instead (`desk_book` rewrites it, same key)."""
        started = time.monotonic()
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            self._check_holder(conv, agent)
            if loaded.phone_opted_out or state.status == "opted_out":
                raise DeskError(409, "this customer opted out (STOP): no more writes for them")
            booking = dict(conv.booking or {})
            if booking.get("settled") != "failed" or not booking.get("job_id"):
                raise DeskError(409, "there is no failed write to retry")
            tail = await self.queue.get(int(booking["job_id"]))
            parent = await self._parent(booking)
            todo = [j for j in (parent, tail) if j is not None and j.status in ("failed", "cancelled")]
            if not todo:
                raise DeskError(409, "nothing failed to retry")
            for j in todo:
                res = j.result or {}
                if res.get("code") == "OPTED_OUT":
                    raise DeskError(409, "the TMS says this customer opted out: no more writes")
                if j.status == "failed" and res.get("status") == 422:
                    what = "address" if j.action == "address" else "date and slot"
                    raise DeskError(409, f"the TMS refused this write ({res.get('code')}): book it again with a "
                                         f"new {what} (same key)", code=res.get("code"))
            for j in todo:
                await self.queue.requeue(j.id, depends_on=j.depends_on)
            clock = self._clock_for(conv)
            n_before = len(state.messages)
            state.status, state.desk_reason = "confirming", None
            booking.update(settled=None, error=None, holding_sent=False, moved=False)
            await self._persist(cid, ndr, state, n_before, clock, booking=booking, actor=f"agent:{agent}",
                                extra_event=("desk_action", {"action": "retry", "agent": agent,
                                                             "jobs": [j.id for j in todo]}))
        return await self._await_write(cid, tail.id, started + self.config.turn_timeout_s)

    async def desk_close(self, cid: str, agent: str) -> None:
        """The desk is done with it, with no TMS write (spec §8 "closed by the desk"). A conversation with a
        written outcome keeps it; only the desk's hold is cleared."""
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            self._check_holder(conv, agent)
            if state.status == "confirming":
                raise DeskError(409, "a write is in flight: wait for the TMS answer")
            clock = self._clock_for(conv)
            prev = state.status
            if state.status not in ("booked", "returned", "opted_out", "closed"):
                state.status, state.staged, state.desk_reason = "closed", None, None
            await self._persist(cid, ndr, state, len(state.messages), clock, actor=f"agent:{agent}",
                                also=(("desk_closed", {"agent": agent, "from_state": prev}),),
                                conv_updates={"taken_over_by": None, "taken_over_at": None,
                                              "claimed_by": None, "claimed_at": None})

    async def desk_opt_out(self, cid: str, agent: str) -> bool:
        """The agent opts the customer out (27 Dec): they asked in words the bot didn't act on, or on a call.
        Like STOP: an opt_outs row for the phone on this TMS tenant (nothing more is ever sent to it) and the
        TMS is told (a P0 opt-out write). Unlike STOP, no message goes out: not even a confirmation.
        Any agent may do it, whoever holds the conversation: safety before ownership. One way only: the
        desk can't opt a customer back in. Returns False when it was already done."""
        async with self._lock(cid):
            loaded = await self._load(cid)
            conv, ndr, state = loaded.conv, loaded.ndr, loaded.state
            if conv.is_eval:
                raise DeskError(409, "a judges' conversation: only the customer's own STOP opts out there")
            if not ndr.phone:
                raise DeskError(422, "this NDR has no phone number to opt out")
            if loaded.phone_opted_out and state.status == "opted_out":
                return False
            clock = self._clock_for(conv)
            prev = state.status
            # Before saving, as for STOP: the queue is idempotent (one opt-out write per NDR).
            await self.queue.enqueue_write(action="opt-out", tms_key_id=conv.tms_key_id, awb=ndr.awb,
                                           ndr_id=ndr.ndr_id, ndr_pk=ndr.id, conversation_id=conv.id)
            state.status, state.staged = "opted_out", None
            await self._persist(cid, ndr, state, len(state.messages), clock, actor=f"agent:{agent}",
                                opt_out_source=f"desk:{agent}"[:40],  # opt_outs.source is 40 chars
                                also=(("opted_out", {"by": "desk", "agent": agent, "from_state": prev}),),
                                conv_updates={"taken_over_by": None, "taken_over_at": None})
        return True

    # --- desk helpers ---

    @staticmethod
    def _check_holder(conv: Conversation, agent: str) -> None:
        holder = conv.taken_over_by or conv.claimed_by
        if holder not in (None, agent):
            raise DeskError(409, f"{holder} has this conversation", holder=holder)

    @staticmethod
    def _check_writable(loaded: _Loaded) -> None:
        status = loaded.state.status
        if loaded.phone_opted_out or status == "opted_out":
            raise DeskError(409, "this customer opted out (STOP): no more writes for them")
        if status == "confirming":
            raise DeskError(409, "a write is in flight: wait for the TMS answer")
        if status in ("booked", "returned"):
            raise DeskError(409, "this shipment already has a written outcome: no second write (TMS-10). A change "
                                 "after a booking needs the TMS team's rule (open question for Karan)")

    async def _desk_stage(self, conv: Conversation, ndr: Ndr, now: datetime, action: str, day: date | None,
                          slot: str | None, address: dict[str, Any] | None, reason: str | None) -> Stage:
        """The agent's change as a Stage, checked like the bot's: a bookable slot (CONV-08), a served pincode."""
        if action == "rto":
            return Stage("rto", reason=reason if reason in ("never_ordered", "not_wanted", "other") else "other")
        if day is None or slot not in ("morning", "afternoon", "evening"):
            raise DeskError(422, "pick a day and a slot")
        if not rules_slots.is_valid(now, day, slot, self.config.slot_cfg):
            raise DeskError(422, "that slot can't be booked (today to 3 days ahead, no Sundays, at least 2 h away)")
        staged_address = None
        if action == "address":
            a = address or {}
            line1, landmark = str(a.get("line1") or "").strip(), str(a.get("landmark") or "").strip()
            pin = re.sub(r"\s", "", str(a.get("pincode") or ""))
            city = str(a.get("city") or ndr.city or "").strip()
            if not line1 or not city:
                raise DeskError(422, "the address needs the house or flat and street, and a city")
            if not _PINCODE.match(pin):
                raise DeskError(422, "the pincode must be 6 digits")
            if self.pincodes is not None:
                answer = await self.pincodes.check(conv.tms_key_id, pin)
                if answer is not None and not (answer.valid and answer.serviceable):
                    raise DeskError(422, "the courier doesn't deliver to that pincode (TMS pincode check)")
            staged_address = StagedAddress(line1, landmark, pin, city, "[ADDRESS]", "[LANDMARK]" if landmark else "",
                                           "[PIN]")
        return Stage(action, day, slot, address=staged_address)

    async def _write_jobs(self, ndr_pk: int) -> dict[str, JobView]:
        """The latest write job per action for this shipment (any conversation)."""
        async with self._sm() as s:
            rows = (await s.scalars(select(Job).where(Job.ndr_pk == ndr_pk, Job.kind == "write")
                                    .order_by(Job.id))).all()
        return {r.action: JobView.of(r) for r in rows}

    async def _desk_update(self, conv: Conversation, event: str, agent: str, data: dict[str, Any] | None = None,
                           **fields: Any) -> None:
        async with self._sm() as s, s.begin():
            row = await s.get(Conversation, conv.id, with_for_update=True)
            assert row is not None
            for k, v in fields.items():
                setattr(row, k, v)
            events.add(s, event, actor=f"agent:{agent}", at=self.clock.now(), ndr_pk=conv.ndr_pk,
                       conversation_id=conv.id, data={"agent": agent, **(data or {})})
        self._changed(conv.id, "desk")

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
            core, nv, n_before = self._core(clock), _view(ndr, loaded.prepaid_allowed), len(state.messages)
            if loaded.phone_opted_out:
                state.status, state.staged = "opted_out", None
            if timed_out:
                if booking.get("holding_sent"):
                    return []
                core.holding(nv, state)
                booking["holding_sent"] = True
                ev = ("write_pending", {"job_id": view.id, "job_status": view.status})
            elif view.status == "done":
                parent = await self._parent(booking)
                landed = _stage_of({"action": "reattempt", **(view.payload or {})}) if view.action == "reattempt" \
                    else None
                core.after_write(nv, state, ok=True, landed=landed, moved_by_tms=bool(booking.get("moved")),
                                 payment_link=_payment_link(parent), holding_sent=bool(booking.get("holding_sent")))
                booking.update(settled="done", landed=_stage_json(state.booked))
                ev = ("write_settled", {"job_id": view.id, "job_status": "done", "action": view.action,
                                        "parent_job_id": parent.id if parent else None,
                                        "landed": _event_stage(landed) if landed else None,
                                        "desk_reason": state.desk_reason if state.status == "desk" else None})
            else:
                parent = await self._parent(booking)
                # A chain whose first write failed: that write's answer is the reason (TMS-09).
                failed = parent if parent is not None and parent.status == "failed" else view
                res = failed.result or {}
                tms_opted_out = res.get("code") == "OPTED_OUT"
                if tms_opted_out:  # TMS-08: the TMS says they opted out: nothing more is sent
                    state.status, state.staged = "opted_out", None
                refused = failed.action == "address" and res.get("code") in _PINCODE_REFUSALS
                wanted = state.pending_write
                if refused and self.pincodes is not None and wanted is not None and wanted.address is not None:
                    self.pincodes.record_refusal(conv.tms_key_id, wanted.address.pincode, res.get("code"))
                link_only = parent is not None and parent.action == "payment-mode" and parent.status == "done"
                reason = ("bad_pincode" if res.get("code") == "BAD_PINCODE" else "not_serviceable") if refused \
                    else _desk_reason(failed)
                core.after_write(nv, state, ok=False, desk_reason=reason,
                                 holding_sent=bool(booking.get("holding_sent")), pincode_refused=refused,
                                 link_only=link_only, payment_link=_payment_link(parent) if link_only else None)
                booking.update(settled="failed", error=reason)
                ev = ("write_settled", {"job_id": view.id, "job_status": view.status, "action": view.action,
                                        "parent_job_id": parent.id if parent else None,
                                        "failed_job_id": failed.id, "error": reason, "code": res.get("code"),
                                        "tms_opted_out": tms_opted_out, "link_sent": link_only})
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

    # --- silence helpers (Phase 3) ------------------------------------------------------------

    def _track_silence(self, conv: Conversation, state: ConvState, now: datetime) -> None:
        """TIME-01: the bot spoke last and waits for the customer -> (re)start the clock; else no clock.
        No clock while a desk agent has taken the conversation over (OPS-04)."""
        if (state.status == "active" and state.messages and state.messages[-1].role == "bot"
                and not conv.taken_over_by):
            conv.silence_deadline, conv.silence_stage = rules_silence.next_deadline(
                now, conv.reminders_sent or 0, self.config.silence)
        else:
            conv.silence_deadline, conv.silence_stage = None, None

    def _poke(self, conv: Conversation) -> None:
        """Tell the timer loop about a new deadline (test conversations are never timed: D6)."""
        if conv.silence_deadline is not None and conv.source != "test" and self.on_deadline is not None:
            self.on_deadline(conv.silence_deadline)

    async def _defer_reminder(self, cid: str, ndr_pk: int, until: datetime, now: datetime) -> None:
        async with self._sm() as s, s.begin():
            conv = await s.get(Conversation, cid, with_for_update=True)
            assert conv is not None
            conv.silence_deadline = until  # not activity: the list keeps its order
            events.add(s, "reminder_deferred", actor="engine", at=now, ndr_pk=ndr_pk, conversation_id=cid,
                       data={"until": until.isoformat(), "why": "quiet_hours"})
        self._poke(conv)

    async def _escalate(self, case: SilentCase) -> EscalationResult:
        try:
            return await self.escalation.escalate(case)
        except Exception:  # noqa: BLE001 - the case must still reach a person
            log.exception("no-reply step %s failed for conversation %s; handing to the desk",
                          getattr(self.escalation, "name", "?"), case.conversation_id)
            return await DeskEscalation().escalate(case)

    # --- helpers ---------------------------------------------------------------------------

    def _lock(self, cid: str) -> asyncio.Lock:
        return self._locks.setdefault(cid, asyncio.Lock())

    def _clock_for(self, conv: Conversation) -> Clock:
        return FixedClock(conv.clock_override) if conv.clock_override else self.clock

    def _core(self, clock: Clock) -> ConversationCore:
        return ConversationCore(self.agent, clock, self.config.slot_cfg, self.config.hindi_opener_script,
                                bot_reasons=self.config.bot_reasons, ops_contact=self.config.ops_contact)

    def _pincode_lookup(self, tms_key_id: int):
        """The pincode check on this conversation's own TMS tenant (each key is its own client)."""
        if self.pincodes is None:
            return None
        pincodes = self.pincodes

        async def lookup(pincode: str):
            return await pincodes.check(tms_key_id, pincode)

        return lookup

    async def _parent(self, booking: dict[str, Any]) -> JobView | None:
        pid = booking.get("parent_id")
        return await self.queue.get(int(pid)) if pid else None

    async def _load(self, cid: str) -> _Loaded:
        async with self._sm() as s:
            conv = await s.get(Conversation, cid)
            if conv is None:
                raise ConversationNotFound(cid)
            ndr = await s.get(Ndr, conv.ndr_pk)
            assert ndr is not None
            rows = list((await s.scalars(
                select(MessageRow).where(MessageRow.conversation_id == cid).order_by(MessageRow.id))).all())
            opted = await _opted_out(s, ndr)
        rules = await self._rules(conv.is_eval or conv.source == "test", ndr.brand)
        return _Loaded(conv, ndr, _load_state(conv, rows), opted, rules)

    async def _rules(self, graded: bool, brand: str | None) -> BrandRules | None:
        """The brand's rules, or None (the defaults) for the judges' eval conversations (PHASE_04 D16) and
        for test-mode ones (the model test plays a judge: a brand rule set on the desk must not move it)."""
        if graded or self.brand_rules is None:
            return None
        try:
            return await self.brand_rules(brand)
        except Exception:  # noqa: BLE001 - a store problem must not stop a turn: the defaults apply
            log.exception("brand rules unavailable; using the defaults")
            return None

    def _changed(self, cid: str, kind: str) -> None:
        if self.on_change is not None:
            try:
                self.on_change(cid, kind)
            except Exception:  # noqa: BLE001 - a live-page problem never affects the conversation
                log.exception("on_change failed for %s", cid)

    async def _enqueue(self, conv: Conversation, ndr: Ndr, out: TurnOutput) -> tuple[int | None, int | None]:
        """The TMS writes an effect needs. Returns (the job to wait for, the chain's first job)."""
        common = {"tms_key_id": conv.tms_key_id, "awb": ndr.awb, "ndr_id": ndr.ndr_id, "ndr_pk": ndr.id,
                  "conversation_id": conv.id}
        if isinstance(out.effect, OptOut):
            await self.queue.enqueue_write(action="opt-out", **common)  # P0; waits for a confirmed write
            return None, None
        if not isinstance(out.effect, Confirm):
            return None, None
        st = out.effect.staged
        if st.action == "rto":
            return await self.queue.enqueue_write(action="rto", payload={"reason": st.reason or "other"},
                                                  **common), None
        parent = None
        if st.action == "address" and st.address is not None:
            a = st.address
            parent = await self.queue.enqueue_write(
                action="address", payload={"line1": a.line1, "landmark": a.landmark or None, "city": a.city,
                                           "pincode": a.pincode}, **common)
        elif st.action == "prepaid":
            parent = await self.queue.enqueue_write(action="payment-mode", payload={"mode": "prepaid"}, **common)
        tail = await self.queue.enqueue_write(action="reattempt", depends_on=parent,
                                              payload={"date": st.date.isoformat(), "slot": st.slot}, **common)
        return tail, parent

    async def _persist(self, cid: str, ndr: Ndr, state: ConvState, n_before: int, clock: Clock, *,
                       turn: TurnOutput | None = None, prev_status: str | None = None, job_id: int | None = None,
                       parent_id: int | None = None,
                       booking: dict[str, Any] | None = None, extra_event: tuple[str, dict[str, Any]] | None = None,
                       record_tms_opt_out: bool = False, opt_out_source: str | None = None, reminded: bool = False,
                       also: tuple[tuple[str, dict[str, Any]], ...] = (), actor: str = "engine",
                       conv_updates: dict[str, Any] | None = None) -> list[str]:
        """Save one step (a turn, a write result, a reminder, the no-reply step) in one short transaction,
        with the silence clock (TIME-01). Returns the texts to send.

        `reminded`: this step is the reminder: counted once and for all, in the same transaction as the
        message, so a restart can't send it twice. `also`: more events for the timeline, and with
        `extra_event` written as `actor` (a desk step: `agent:<name>`). `conv_updates`: desk columns."""
        now = clock.now()
        effect = turn.effect if turn else None
        async with self._sm() as s, s.begin():
            conv = await s.get(Conversation, cid, with_for_update=True)
            assert conv is not None
            for k, v in (conv_updates or {}).items():
                setattr(conv, k, v)
            conv.last_activity_at = now
            new = state.messages[n_before:]
            step_actor = actor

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

            if (isinstance(effect, OptOut) or record_tms_opt_out or opt_out_source) and ndr.phone:
                source = opt_out_source or (f"conversation:{cid}" if isinstance(effect, OptOut) else "tms:opted_out")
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
                ev("staged", _event_stage(effect))
            elif isinstance(effect, Confirm):
                booking = {"job_id": job_id, "parent_id": parent_id, "wanted": _stage_json(effect.staged),
                           "landed": None, "holding_sent": False, "settled": None}
                ev("write_requested", {"job_id": job_id, "parent_job_id": parent_id, "action": effect.staged.action})
            if turn is not None and turn.agent is not None:
                a = turn.agent
                s.add(Cost(conversation_id=cid, kind="model", tokens_in=a.usage.prompt_tokens,
                           tokens_out=a.usage.completion_tokens, amount_inr=a.cost_inr, at=now))
                for t in a.tool_log:  # valid / serviceable / cached; never the pincode itself
                    if isinstance(t.get("result"), dict) and t["result"].get("pincode_check"):
                        ev("pincode_checked", dict(t["result"]["pincode_check"]))
                ev("agent_turn", {"rounds": a.rounds, "guards": list(a.guards),
                                  "tools": [t.get("name") for t in a.tool_log],
                                  "effect": type(effect).__name__ if effect else None,
                                  "tokens_in": a.usage.prompt_tokens, "tokens_cached": a.usage.cached_tokens,
                                  "tokens_out": a.usage.completion_tokens, "cost_inr": str(a.cost_inr)},
                   actor="agent")
            for extra in also:
                ev(*extra, actor=step_actor)
            if extra_event is not None:
                ev(*extra_event, actor=step_actor)
                if state.status == "desk" and (extra_event[1].get("error") or extra_event[1].get("desk_reason")):
                    ev("desk_item_created", {"reason": state.desk_reason, "job_id": extra_event[1].get("job_id")})
            if booking is not None:
                conv.booking = booking
            if reminded:
                conv.reminders_sent = (conv.reminders_sent or 0) + 1
            _save_state(conv, state, now)
            self._track_silence(conv, state, now)
            await self._add_messages(s, conv, [m for m in new if m.role == "bot"], now)
        self._poke(conv)
        self._changed(cid, "message" if new else "state")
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
