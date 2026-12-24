"""Conversation core: one conversation's turn logic, in memory (CONV-02, -03, -05, -07, -09).

This is the decision part of the engine with no I/O of its own:

    customer text ─► STOP guard (code) ─► mask ─► mirror language ─► agent harness
                  ─► apply the effect to the state ─► unmask ─► messages to send

The T10 engine wraps it with what needs I/O: loading and saving the state, the
per-conversation lock, the TMS job queue (confirm ─► P1 write ─► `after_write`)
and events. The dev chat and the agent eval use the core directly, with a
simulated write, so the same logic is exercised everywhere.

PII: the customer's name is only used to fill the opener. The model gets
`safe_text` copies: customer text masked, bot text with the name replaced by [NAME].
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.agent.harness import Agent, HistoryItem, TurnInput, TurnResult
from app.agent.prompt import Facts
from app.agent.tools import Confirm, Desk, Effect, OptOut, Stage
from app.clock import Clock
from app.rules import language as rules_language
from app.rules import slots as rules_slots
from app.rules.masking import mask, redact_known, unmask
from app.rules.optout import looks_like_opt_out
from app.rules.slots import SlotConfig
from app.rules.stop import is_stop
from app.templates.messages import format_amount, format_day, format_slot, render

PHASE_1_REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED")


@dataclass(frozen=True)
class NdrView:
    ndr_id: str
    reason_code: str
    brand: str
    item: str
    amount: Decimal | int | float | None
    customer_name: str
    city: str | None = None
    preferred_language: str | None = None
    attempt_no: int | None = None

    def facts(self) -> Facts:
        return Facts(self.reason_code, self.brand, self.item, format_amount(self.amount), self.attempt_no)


@dataclass
class Message:
    role: str  # "bot" | "customer"
    text: str  # what the customer sees or wrote (real values)
    safe_text: str  # what the model may see
    template_id: str | None = None  # None for customer text and model-written bot text


@dataclass
class ConvState:
    language: str
    # active | confirming (write in flight) | booked | opted_out | desk | handoff_pending
    status: str = "active"
    staged: Stage | None = None
    pending_write: Stage | None = None
    booked: Stage | None = None
    desk_reason: str | None = None
    mask_map: dict[str, str] = field(default_factory=dict)
    messages: list[Message] = field(default_factory=list)

    def history(self) -> list[HistoryItem]:
        return [HistoryItem(m.role, m.safe_text, m.template_id) for m in self.messages]


@dataclass
class TurnOutput:
    sent: list[Message]  # bot messages to deliver, in order
    effect: Effect | None = None
    agent: TurnResult | None = None  # None when code handled the turn (STOP, closed conversation)


class ConversationCore:
    def __init__(self, agent: Agent, clock: Clock, slot_cfg: SlotConfig = rules_slots.DEFAULT,
                 hindi_opener_script: str = "roman"):
        self.agent = agent
        self.clock = clock
        self.slot_cfg = slot_cfg
        self.hindi_opener_script = hindi_opener_script

    # --- start ------------------------------------------------------------------------

    def start(self, ndr: NdrView, booked: Stage | None = None,
              writing: Stage | None = None) -> tuple[ConvState, list[Message]]:
        """`booked` / `writing`: the shipment already has a re-attempt from an earlier conversation,
        done or still being written. The customer is told that instead of being asked for a day
        (TMS-10: one booking per shipment; a change goes to the desk)."""
        lang, _ = rules_language.initial_language(ndr.preferred_language, ndr.city, self.hindi_opener_script)
        state = ConvState(language=lang)
        if ndr.reason_code not in PHASE_1_REASONS:
            # Phase 1: other reasons get a polite hand-off on the customer's first message.
            state.status, state.desk_reason = "handoff_pending", "reason_not_in_phase_1"
            return state, []
        if booked is not None:
            state.status, state.booked = "booked", booked
            r = render("already_booked", lang,
                       slot_text=format_slot(booked.date, booked.slot, lang, self.slot_cfg.hours))
            return state, [self._bot(state, ndr, r.text, r.template_id)]
        if writing is not None:
            state.status, state.pending_write = "confirming", writing
            r = render("holding", lang)
            return state, [self._bot(state, ndr, r.text, r.template_id)]
        last = rules_slots.last_window_day(self.clock.now(), self.slot_cfg)
        r = render(f"opener.{ndr.reason_code}", lang, name=ndr.customer_name, brand=ndr.brand, item=ndr.item,
                   amount=format_amount(ndr.amount), last_day=format_day(last, lang) if last else "")
        return state, [self._bot(state, ndr, r.text, r.template_id)]

    # --- one customer message ------------------------------------------------------------------

    async def handle(self, ndr: NdrView, state: ConvState, text: str) -> TurnOutput:
        masked, state.mask_map = mask(text, state.mask_map, today=rules_slots.today(self.clock.now()))
        safe = redact_known(masked, {"[NAME]": ndr.customer_name})
        state.messages.append(Message("customer", text, safe))

        if state.status == "opted_out":
            return TurnOutput([])  # never message an opted-out customer again (R5)

        # In code, before anything else (CONV-09). Where the model doesn't run (a hand-off is pending or
        # the desk has it), a reworded "stop messaging me" counts too: nobody else would act on it.
        reworded = not is_stop(text) and state.status in ("handoff_pending", "desk") and looks_like_opt_out(text)
        if is_stop(text) or reworded:
            if reworded:
                state.language = rules_language.mirror(state.language, text)  # answer in their words' language
            state.status, state.staged = "opted_out", None
            r = render("optout_confirmed", state.language)
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], OptOut())

        state.language = rules_language.mirror(state.language, text)

        if state.status == "handoff_pending":
            state.status = "desk"
            r = render("desk_handoff", state.language)
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], Desk(state.desk_reason or "unclear"))
        if state.status in ("desk", "confirming"):
            return TurnOutput([])  # the desk replies, or the write result will

        inp = TurnInput(ndr.facts(), self.clock.now(), state.language, state.history()[:-1], safe,
                        state.mask_map, state.staged, self.slot_cfg)
        result = await self.agent.run_turn(inp)
        effect = result.effect
        if state.status == "booked" and isinstance(effect, Stage):
            return self._after_booking(ndr, state, effect, result)
        if isinstance(effect, Stage):
            state.staged = effect
        elif isinstance(effect, Confirm):
            state.status, state.pending_write, state.staged = "confirming", effect.staged, None
        elif isinstance(effect, OptOut):
            state.status, state.staged = "opted_out", None
        elif isinstance(effect, Desk):
            state.status, state.desk_reason = "desk", effect.reason

        sent = []
        if result.reply is not None:
            real = result.reply.text if result.reply.template_id else unmask(result.reply.text, state.mask_map)
            sent.append(self._bot(state, ndr, real, result.reply.template_id, safe_text=result.reply.text))
        return TurnOutput(sent, effect, result)

    # --- after the TMS answered a confirmed write ----------------------------------------------

    def after_write(self, ndr: NdrView, state: ConvState, ok: bool, landed: Stage | None = None,
                    desk_reason: str = "write_failed", holding_sent: bool = False,
                    moved_by_tms: bool = False) -> list[Message]:
        """`landed` is the slot the TMS actually booked.

        It differs from the slot this conversation asked for in two cases:
        - `moved_by_tms`: the TMS refused the date (BAD_DATE) and we booked the next working
          day: tell them the date moved.
        - otherwise the shipment was already booked by an earlier conversation (same
          idempotency key, so the TMS kept the first booking): a change after a write goes
          to the desk (TMS-10). Never claim the courier moved the date (bug found 23 Dec).

        `holding_sent`: the customer already got the holding message (the turn timed out
        while the write was in flight), so a failure adds a desk item but no second message.
        """
        wanted, state.pending_write = state.pending_write, None
        if state.status == "opted_out":
            if ok:
                state.booked = landed or wanted  # recorded for the desk; no message after STOP (CONV-09)
            return []
        if not ok or (landed or wanted) is None:
            state.status, state.desk_reason = "desk", desk_reason
            if holding_sent:
                return []
            r = render("holding", state.language)
            return [self._bot(state, ndr, r.text, r.template_id)]
        slot = landed or wanted
        differs = landed is not None and wanted is not None and landed != wanted
        if differs and not moved_by_tms:
            state.status, state.booked, state.desk_reason = "desk", landed, "change_after_write"
            r = render("desk_handoff", state.language)
            return [self._bot(state, ndr, r.text, r.template_id)]
        state.status, state.booked = "booked", slot
        kind = "date_moved" if differs else "booked"
        values = {"slot_text": format_slot(slot.date, slot.slot, state.language, self.slot_cfg.hours)}
        if kind == "booked":
            values["amount"] = format_amount(ndr.amount)
        r = render(kind, state.language, **values)
        return [self._bot(state, ndr, r.text, r.template_id)]

    def holding(self, ndr: NdrView, state: ConvState) -> list[Message]:
        """The write is still in flight when the turn runs out of time (CH-03)."""
        if state.status == "opted_out":
            return []
        r = render("holding", state.language)
        return [self._bot(state, ndr, r.text, r.template_id)]

    def _after_booking(self, ndr: NdrView, state: ConvState, stage: Stage, result: TurnResult) -> TurnOutput:
        """TMS-10 final-outcome guard: a booked conversation accepts no further bot writes."""
        booked = state.booked
        if booked is not None and (stage.date, stage.slot) == (booked.date, booked.slot):
            r = render("already_booked", state.language,
                       slot_text=format_slot(booked.date, booked.slot, state.language, self.slot_cfg.hours))
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], None, result)
        state.status, state.desk_reason = "desk", "change_after_write"
        r = render("desk_handoff", state.language)
        return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], Desk("change_after_write"), result)

    # --- helpers --------------------------------------------------------------------------------

    def _bot(self, state: ConvState, ndr: NdrView, text: str, template_id: str | None,
             safe_text: str | None = None) -> Message:
        safe = safe_text if safe_text is not None else redact_known(text, {"[NAME]": ndr.customer_name})
        m = Message("bot", text, safe, template_id)
        state.messages.append(m)
        return m
