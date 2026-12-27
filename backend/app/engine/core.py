"""Conversation core: one conversation's turn logic, in memory (CONV-02, -03, -05, -07, -09).

This is the decision part of the engine with no I/O of its own:

    customer text ─► STOP guard (code) ─► mask ─► mirror language ─► agent harness
                  ─► apply the effect to the state ─► unmask ─► messages to send

The T10 engine wraps it with what needs I/O: loading and saving the state, the
per-conversation lock, the TMS job queue (confirm ─► P1 write ─► `after_write`)
and events. The dev chat and the agent eval use the core directly, with a
simulated write, so the same logic is exercised everywhere.

PII: the customer's name is only used to fill the opener. The model gets
`safe_text` copies: customer text masked, bot text with the name replaced by [NAME], and
messages that repeat the customer's address or pincode with their placeholders instead.

Phase 2: every NDR reason has a playbook (`bot_reasons`, all five by default; a reason left
out gets the polite hand-off). A confirmed address or prepaid switch is written before the
re-attempt (the engine chains the jobs, TMS-09); a confirmed return is one write.

Phase 4: `paused` (a desk agent took the conversation over, OPS-04): the customer's message is kept
and STOP still works (a reworded "stop messaging me" too), but the bot says nothing. A brand with
paying online switched off (`NdrView.prepaid_allowed`, PHASE_04 D18) gets the cash-only opener and
reminder, and the agent never sees `stage_prepaid`. A conversation the desk closed stays silent.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal

from app.agent.harness import Agent, HistoryItem, TurnInput, TurnResult, readback
from app.agent.prompt import Facts
from app.agent.tools import AskAgain, Confirm, Desk, Effect, OptOut, PincodeLookup, Stage, restaged, still_bookable
from app.clock import Clock
from app.rules import language as rules_language
from app.rules import slots as rules_slots
from app.rules.masking import mask, redact_known, unmask
from app.rules.address_ask import asks_for_address
from app.rules.optout import looks_like_opt_out
from app.rules.slots import SlotConfig
from app.rules.stop import is_stop
from app.templates.messages import (
    REMINDER_REASONS,
    TEMPLATES,
    format_address,
    format_amount,
    format_day,
    format_slot,
    render,
)

PHASE_1_REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED")
ALL_REASONS = PHASE_1_REASONS + ("ADDRESS_ISSUE", "COD_NOT_READY", "CUSTOMER_REFUSED")
FINAL = ("booked", "returned")  # a written outcome: no further bot writes (TMS-10)
SILENT = ("desk", "confirming", "closed")  # the desk replies, or the write result will
CASH_ONLY = ".cash_only"  # template variant for a brand without online payment (PHASE_04 D18)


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
    prepaid_allowed: bool = True  # the brand offers paying online (PHASE_04 D18); eval: always True
    attempted_at: datetime | None = None
    # The address on the NDR, only for code's "which address do you have?" reply (27 Dec). Never in
    # facts(): the model doesn't see it.
    line1: str | None = None
    pincode: str | None = None

    def facts(self) -> Facts:
        return Facts(self.reason_code, self.brand, self.item, format_amount(self.amount), self.attempt_no,
                     prepaid_allowed=self.prepaid_allowed, attempted_at=self.attempted_at)

    def variant(self, message_type: str) -> str:
        """The cash-only version of a COD template when the brand has no online payment."""
        return message_type + CASH_ONLY if not self.prepaid_allowed and message_type + CASH_ONLY in TEMPLATES \
            else message_type


@dataclass
class Message:
    role: str  # "bot" | "customer"
    text: str  # what the customer sees or wrote (real values)
    safe_text: str  # what the model may see
    template_id: str | None = None  # None for customer text and model-written bot text


@dataclass
class ConvState:
    language: str
    # active | confirming (write in flight) | booked | returned | opted_out | desk | handoff_pending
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
                 hindi_opener_script: str = "roman", bot_reasons: tuple[str, ...] = ALL_REASONS,
                 ops_contact: str = "support@dellivery.example"):
        self.agent = agent
        self.clock = clock
        self.slot_cfg = slot_cfg
        self.hindi_opener_script = hindi_opener_script
        self.bot_reasons = tuple(bot_reasons)
        self.ops_contact = ops_contact

    @staticmethod
    def _earlier(state: ConvState) -> list[str]:
        """The customer's messages before the one just added (a language asked for by name sticks)."""
        return [m.text for m in state.messages[:-1] if m.role == "customer"]

    # --- start ------------------------------------------------------------------------

    def start(self, ndr: NdrView, booked: Stage | None = None,
              writing: Stage | None = None) -> tuple[ConvState, list[Message]]:
        """`booked` / `writing`: the shipment already has a re-attempt or a return from an earlier
        conversation, done or still being written. The customer is told that instead of being
        asked again (TMS-10: one outcome per shipment; a change goes to the desk)."""
        lang, _ = rules_language.initial_language(ndr.preferred_language, ndr.city, self.hindi_opener_script)
        state = ConvState(language=lang)
        if ndr.reason_code not in self.bot_reasons:
            # A reason switched off (BOT_REASONS) or unknown: a polite hand-off on the first message.
            state.status, state.desk_reason = "handoff_pending", "reason_not_enabled"
            return state, []
        if booked is not None and booked.action == "rto":
            state.status, state.booked = "returned", booked
            r = render("rto_confirmed", lang, brand=ndr.brand)
            return state, [self._bot(state, ndr, r.text, r.template_id)]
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
        r = render(ndr.variant(f"opener.{ndr.reason_code}"), lang, name=ndr.customer_name, brand=ndr.brand,
                   item=ndr.item, amount=format_amount(ndr.amount), last_day=format_day(last, lang) if last else "")
        return state, [self._bot(state, ndr, r.text, r.template_id)]

    # --- one customer message ------------------------------------------------------------------

    async def handle(self, ndr: NdrView, state: ConvState, text: str,
                     pincode_lookup: PincodeLookup | None = None, paused: bool = False) -> TurnOutput:
        """`pincode_lookup`: the TMS pincode check for this conversation's tenant (engine); None in
        the dev chat and the agent eval, where an address is read back unchecked. `paused`: a desk
        agent has taken the conversation over: only STOP is acted on."""
        masked, state.mask_map = mask(text, state.mask_map, today=rules_slots.today(self.clock.now()))
        safe = redact_known(masked, {"[NAME]": ndr.customer_name})
        state.messages.append(Message("customer", text, safe))

        if state.status == "opted_out":
            return TurnOutput([])  # never message an opted-out customer again (R5)

        # In code, before anything else (CONV-09). Where the model doesn't run (a hand-off is pending or
        # the desk has it), a reworded "stop messaging me" counts too: nobody else would act on it.
        quiet_bot = paused or state.status in ("handoff_pending", "desk", "closed")
        reworded = not is_stop(text) and quiet_bot and looks_like_opt_out(text)
        if is_stop(text) or reworded:
            if reworded:
                state.language = rules_language.mirror(state.language, text, self._earlier(state))  # their words' language
            state.status, state.staged = "opted_out", None
            r = render("optout_confirmed", state.language)
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], OptOut())

        state.language = rules_language.mirror(state.language, text, self._earlier(state))

        if paused:
            return TurnOutput([])  # the agent replies (OPS-04)
        if state.status == "handoff_pending":
            state.status = "desk"
            r = render("desk_handoff", state.language)
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], Desk(state.desk_reason or "unclear"))
        if state.status in SILENT:
            return TurnOutput([])  # the desk replies, or the write result will
        if asks_for_address(text):
            shown = self._address_on_file(ndr, state)
            if shown:
                return TurnOutput(shown)  # answered by code: no model call, the address never leaves us

        inp = TurnInput(ndr.facts(), self.clock.now(), state.language, state.history()[:-1], safe,
                        state.mask_map, state.staged, self.slot_cfg, city=ndr.city,
                        pincode_lookup=pincode_lookup, ops_contact=self.ops_contact)
        result = await self.agent.run_turn(inp)
        effect = result.effect
        if state.status in FINAL and isinstance(effect, Stage):
            return self._after_booking(ndr, state, effect, result)
        if isinstance(effect, Stage):
            state.staged = effect
        elif isinstance(effect, AskAgain):
            state.staged = None  # the earlier read-back no longer stands; nothing waits for a yes
        elif isinstance(effect, Confirm):
            state.status, state.pending_write, state.staged = "confirming", effect.staged, None
        elif isinstance(effect, OptOut):
            state.status, state.staged = "opted_out", None
        elif isinstance(effect, Desk):
            state.status, state.desk_reason = "desk", effect.reason

        sent = []
        if result.reply is not None:
            r = result.reply
            real = r.text if r.template_id else unmask(r.text, state.mask_map)
            sent.append(self._bot(state, ndr, real, r.template_id,
                                  safe_text=r.safe_text if r.safe_text is not None else r.text))
        return TurnOutput(sent, effect, result)

    # --- the one reminder (Phase 3, TIME-02) ------------------------------------------------------

    def reminder(self, ndr: NdrView, state: ConvState) -> tuple[list[Message], Stage | None]:
        """The reminder after silence (PHASE_03 D3). Returns (messages, the stale change it replaced).

        - a read-back waits for a yes: `reminder.readback`, so a "yes" after it still confirms. If the
          read-back's slot can no longer be booked (D4), the change is staged again at the nearest
          bookable slot and read back afresh instead; with nothing bookable, the general reminder
        - the customer never wrote: the opener's question again, per reason, with today's last day
        - otherwise (they went quiet mid-chat): the general reminder
        """
        lang, now, stale = state.language, self.clock.now(), None
        staged = state.staged
        if staged is not None and not still_bookable(now, staged, self.slot_cfg):
            stale, state.staged = staged, restaged(now, staged, self.slot_cfg)
            if state.staged is not None:
                r = readback(state.staged, lang, ndr.facts(), self.slot_cfg)
                return [self._bot(state, ndr, r.text, r.template_id, safe_text=r.safe_text)], stale
        if state.staged is not None:
            r = render("reminder.readback", lang, brand=ndr.brand)
        elif not any(m.role == "customer" for m in state.messages) and ndr.reason_code in REMINDER_REASONS:
            last = rules_slots.last_window_day(now, self.slot_cfg)
            r = render(ndr.variant(f"reminder.{ndr.reason_code}"), lang, brand=ndr.brand, item=ndr.item,
                       last_day=format_day(last, lang) if last else "")
        else:
            r = render("reminder.general", lang, brand=ndr.brand, item=ndr.item)
        return [self._bot(state, ndr, r.text, r.template_id)], stale

    # --- after the TMS answered a confirmed write ----------------------------------------------

    def after_write(self, ndr: NdrView, state: ConvState, ok: bool, landed: Stage | None = None,
                    desk_reason: str = "write_failed", holding_sent: bool = False,
                    moved_by_tms: bool = False, payment_link: str | None = None,
                    pincode_refused: bool = False, link_only: bool = False) -> list[Message]:
        """`landed` is the slot the TMS actually booked (the re-attempt at the end of the chain).

        It differs from the slot this conversation asked for in two cases:
        - `moved_by_tms`: the TMS refused the date (BAD_DATE) and we booked the next working
          day: tell them the date moved.
        - otherwise the shipment was already booked by an earlier conversation (same
          idempotency key, so the TMS kept the first booking): a change after a write goes
          to the desk (TMS-10). Never claim the courier moved the date (bug found 23 Dec).

        Chains (TMS-09): `pincode_refused`: the address write got NOT_SERVICEABLE / BAD_PINCODE,
        so the re-attempt never ran. `link_only`: the switch to prepaid landed (with
        `payment_link`) but the re-attempt did not: the customer still gets the link.

        `holding_sent`: the customer already got the holding message (the turn timed out
        while the write was in flight), so a failure adds a desk item but no second message,
        except a payment link, which always reaches the customer.
        """
        wanted, state.pending_write = state.pending_write, None
        lang = state.language
        if state.status == "opted_out":
            if ok:
                state.booked = self._landed(wanted, landed)  # recorded for the desk; no message after STOP
            return []
        wanted = wanted or landed
        if wanted is not None and wanted.action == "prepaid" and link_only and payment_link:
            state.status, state.desk_reason = "desk", desk_reason
            r = render("payment_link_holding", lang, amount=format_amount(ndr.amount), payment_link=payment_link)
            return [self._bot(state, ndr, r.text, r.template_id,
                              safe_text=r.text.replace(payment_link, "[PAYMENT_LINK]"))]
        if not ok or wanted is None or (wanted.action != "rto" and (landed or wanted).date is None):
            if pincode_refused and wanted is not None and wanted.address is not None:
                state.status = "desk"
                state.desk_reason = desk_reason if desk_reason in ("not_serviceable", "bad_pincode") \
                    else "not_serviceable"
                if holding_sent:
                    return []
                a = wanted.address
                r = render("pincode_not_serviceable_desk", lang, pincode=a.pincode)
                safe = render("pincode_not_serviceable_desk", lang, pincode=a.pincode_safe).text
                return [self._bot(state, ndr, r.text, r.template_id, safe_text=safe)]
            state.status, state.desk_reason = "desk", desk_reason
            if holding_sent:
                return []
            r = render("holding", lang)
            return [self._bot(state, ndr, r.text, r.template_id)]
        if wanted.action == "rto":
            state.status, state.booked = "returned", wanted
            r = render("rto_confirmed", lang, brand=ndr.brand)
            return [self._bot(state, ndr, r.text, r.template_id)]
        booked = self._landed(wanted, landed)
        differs = landed is not None and (landed.date, landed.slot) != (wanted.date, wanted.slot)
        if differs and not moved_by_tms:
            state.status, state.booked, state.desk_reason = "desk", booked, "change_after_write"
            r = render("desk_handoff", lang)
            return [self._bot(state, ndr, r.text, r.template_id)]
        if wanted.action == "prepaid" and not payment_link:
            # Booked, but we have no link to send (never invent one): the desk sends it.
            state.status, state.booked, state.desk_reason = "desk", booked, "payment_link_missing"
            r = render("holding", lang)
            return [] if holding_sent else [self._bot(state, ndr, r.text, r.template_id)]
        state.status, state.booked = "booked", booked
        slot_text = format_slot(booked.date, booked.slot, lang, self.slot_cfg.hours)
        amount = format_amount(ndr.amount)
        if wanted.action == "address" and wanted.address is not None:
            a = wanted.address
            r = render("booked_address", lang, slot_text=slot_text, amount=amount,
                       address_text=format_address(a.line1, a.landmark, a.city, a.pincode, lang))
            safe = render("booked_address", lang, slot_text=slot_text, amount=amount,
                          address_text=format_address(a.line1_safe, a.landmark_safe, "[CITY]" if a.city else None,
                                                      a.pincode_safe, lang)).text
            return [self._bot(state, ndr, r.text, r.template_id, safe_text=safe)]
        if wanted.action == "prepaid":
            r = render("booked_prepaid", lang, slot_text=slot_text, amount=amount, payment_link=payment_link)
            return [self._bot(state, ndr, r.text, r.template_id,
                              safe_text=r.text.replace(payment_link or "", "[PAYMENT_LINK]"))]
        kind = "date_moved" if differs else "booked"
        values = {"slot_text": slot_text}
        if kind == "booked":
            values["amount"] = amount
        r = render(kind, lang, **values)
        return [self._bot(state, ndr, r.text, r.template_id)]

    @staticmethod
    def _landed(wanted: Stage | None, landed: Stage | None) -> Stage | None:
        """What was written: the wanted change, at the slot the TMS actually booked."""
        if wanted is None:
            return landed
        if landed is None or wanted.action == "rto":
            return wanted
        return replace(wanted, date=landed.date, slot=landed.slot)

    def desk_holding(self, ndr: NdrView, state: ConvState) -> list[Message]:
        """PHASE_04 D17: the customer opened the web chat on an NDR that goes straight to the desk (high
        value): one line saying the team will reply here, instead of an empty chat."""
        r = render("desk_handoff", state.language)
        return [self._bot(state, ndr, r.text, r.template_id)]

    def holding(self, ndr: NdrView, state: ConvState) -> list[Message]:
        """The write is still in flight when the turn runs out of time (CH-03)."""
        if state.status == "opted_out":
            return []
        r = render("holding", state.language)
        return [self._bot(state, ndr, r.text, r.template_id)]

    def _after_booking(self, ndr: NdrView, state: ConvState, stage: Stage, result: TurnResult) -> TurnOutput:
        """TMS-10 final-outcome guard: a booked or returned conversation accepts no further bot writes.

        Asking for what was already written again is answered from the record; anything else
        (another day, a new address, a return after a booking) goes to the desk."""
        booked = state.booked
        if state.status == "returned" and stage.action == "rto":
            r = render("rto_confirmed", state.language, brand=ndr.brand)
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], None, result)
        same = booked is not None and booked.action != "rto" and (
            stage == booked or (stage.action == "reattempt" and (stage.date, stage.slot) == (booked.date, booked.slot)))
        if same:
            r = render("already_booked", state.language,
                       slot_text=format_slot(booked.date, booked.slot, state.language, self.slot_cfg.hours))
            return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], None, result)
        state.status, state.desk_reason = "desk", "change_after_write"
        r = render("desk_handoff", state.language)
        return TurnOutput([self._bot(state, ndr, r.text, r.template_id)], Desk("change_after_write"), result)

    # --- helpers --------------------------------------------------------------------------------

    def _address_on_file(self, ndr: NdrView, state: ConvState) -> list[Message]:
        """"Which address do you have?" (27 Dec): the address on the NDR, or the new one once an address
        change is written, from a template. The model's copy has placeholders only. If a read-back was
        waiting for a yes, it is asked again, so the booking goes on. Nothing on the NDR: [] (the model
        answers as before)."""
        lang, booked = state.language, state.booked
        if booked is not None and booked.action == "address" and booked.address is not None:
            a, kind = booked.address, "address_on_file.updated"
            real = format_address(a.line1, a.landmark, a.city, a.pincode, lang)
            safe = format_address(a.line1_safe, a.landmark_safe, "[CITY]" if a.city else None, a.pincode_safe, lang)
        elif (ndr.line1 or "").strip() and (ndr.pincode or "").strip():
            kind = "address_on_file"
            real = format_address(ndr.line1 or "", None, ndr.city, ndr.pincode or "", lang)
            safe = format_address("[ADDRESS]", None, "[CITY]" if ndr.city else None, "[PINCODE]", lang)
        else:
            return []
        r = render(kind, lang, brand=ndr.brand, address_text=real)
        out = [self._bot(state, ndr, r.text, r.template_id,
                         safe_text=render(kind, lang, brand=ndr.brand, address_text=safe).text)]
        if state.staged is not None:
            rb = readback(state.staged, lang, ndr.facts(), self.slot_cfg)
            out.append(self._bot(state, ndr, rb.text, rb.template_id, safe_text=rb.safe_text))
        return out

    def _bot(self, state: ConvState, ndr: NdrView, text: str, template_id: str | None,
             safe_text: str | None = None) -> Message:
        safe = safe_text if safe_text is not None else redact_known(text, {"[NAME]": ndr.customer_name})
        m = Message("bot", text, safe, template_id)
        state.messages.append(m)
        return m
