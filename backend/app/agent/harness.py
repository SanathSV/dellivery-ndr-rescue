"""The agent harness: one customer turn = model + tools + guards (CONV-06, CONV-07, CONV-12).

    customer text (already masked) ─► [system prompt | facts | history | message]
        ─► Sarvam ─► tool calls? ── yes ─► execute with rules ─► effect? ── yes ─► stop: code speaks
               │                                   └─ no (tool said "not possible") ─► feed result back, next round
               └─ text ─► guards ─► ok ─► send the model's text
                            └─ problem ─► nudge the model, next round (max `max_rounds`)

What the harness guarantees, whatever the model does:
- A staged change (slot, address, prepaid, return) is always read back by a code template with
  real values (R7). The model's own words next to a successful tool call are thrown away.
  Read-backs that hold the customer's digits (an address) keep a masked copy for the model.
- `confirm` only counts if a change is staged and the read-back was the last bot message.
- Model text that claims a booking ("rescheduled", "kar diya", "बुक हो गया") is never sent.
- Model text that promises a refund or discount is replaced by the safe template (R4).
- Customer text must arrive masked; unmasked digits raise before anything is sent (R3).
- If Sarvam fails after one retry: the holding template plus a desk hand-off.

The harness changes nothing itself: it returns an `effect` (stage / confirm / opt-out /
desk) and the reply to send. The engine persists, enqueues TMS jobs and sends.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.agent import tools
from app.agent.prompt import SYSTEM_PROMPT, Facts, context_message
from app.agent.sarvam import Llm, LlmError, LlmReply, Prices, Usage
from app.agent.tools import EFFECT_RANK, AskAgain, Confirm, Desk, Effect, OptOut, PincodeLookup, Stage
from app.rules import slots as rules_slots
from app.rules.claims import find_claims, find_self_confirmation
from app.rules.masking import (PLACEHOLDER, describe_numbers, has_unmasked_digits, resolve_dates, unmask,
                                unresolved_placeholders)
from app.rules.optout import looks_like_opt_out
from app.rules.promises import find_promises
from app.rules.slots import SlotConfig
from app.templates.messages import TEMPLATES, format_address, format_day, format_slot, render

log = logging.getLogger(__name__)

NUDGES = {
    "missed_opt_out": "The customer asked to stop receiving messages. Call opt_out now. Write nothing else.",
    "empty_reply": "Your reply was empty. Reply to the customer in one or two sentences, or call a tool.",
    "invented_placeholder": (
        "Your reply contains a placeholder the customer never wrote. Rewrite it without it, and do not write that "
        "number in digits either: if the customer gave it in words, ask them to type the digits."
    ),
    "typed_number": (
        "Your reply has a long number you wrote in digits yourself. Never do that: the customer's numbers reach "
        "you only as placeholders such as [PIN1], which you may use as they are. If the customer gave a number in "
        "words, ask them to type it in digits. Rewrite your reply."
    ),
    "false_claim": (
        "Your reply says something is booked, scheduled, updated, sent, cancelled or done. Nothing has been "
        "done and only the system may say so. If the customer gave a day and a time, call stage_reattempt; an "
        "address, stage_address; wants to pay online, stage_prepaid; doesn't want the parcel, stage_rto. If "
        "they agreed to the read-back, call confirm. Otherwise ask one short question."
    ),
    "missed_address": (
        "The customer has sent an address with a pincode (the pincode may be in an earlier message). Call "
        "stage_address now with line1, landmark and pincode exactly as they wrote them (placeholders "
        "included). The system checks the pincode and tells you what is missing."
    ),
    "missed_stage": (
        "The customer's message names a day and a time of day. Call stage_reattempt now instead of replying. "
        "If that slot cannot be booked, the tool tells you which slot to offer instead."
    ),
    "missed_prepaid": (
        "The customer's message is about paying online. If they want to pay online (or ask whether they can), "
        "call stage_prepaid now instead of replying: add a day and slot only if they named one, the system picks "
        "the earliest slot otherwise and reads it all back. If they don't want to pay online, answer them."
    ),
    "repeated_reply": (
        "You already sent exactly this reply and it did not help. Say what you understood and ask for the "
        "missing part differently, or call hand_to_desk(unclear)."
    ),
    "self_readback": (
        "Do not ask the customer to confirm: the system does that. If you know what they want (a day and a "
        "time, an address, paying online, or a return), call the matching stage tool now. Otherwise ask "
        "only for the missing part."
    ),
}


# Messages after which the customer's "yes" confirms the staged change: the read-backs, and the
# reminder sent when a read-back got no answer (PHASE_03 D3).
READBACK_TEMPLATES = ("readback.", "reminder.readback.")

# When the model loops (max_rounds), each playbook asks again in its own way.
REPHRASE = {"ADDRESS_ISSUE": "rephrase_address", "COD_NOT_READY": "rephrase_cod",
            "CUSTOMER_REFUSED": "rephrase_refused"}


def _has_pincode(masked_text: str) -> bool:
    return any(m.group(1) == "PIN" for m in PLACEHOLDER.finditer(masked_text))


_LONG_NUMBER = re.compile(r"\d(?: ?\d){4,}")  # 5+ digits, maybe spaced ("560 100")

# The customer brings up paying online (model test 25 Dec, CONV144: "Online pay kar sakta hoon kya?" got
# "which day?" in text, twice, and no stage_prepaid).
_PAY_ONLINE = re.compile(
    r"\b(?:online|upi|prepaid|pre-paid|gpay|g-pay|google\s*pay|phone\s*pe|phonepe|paytm|pay(?:ment)?\s+link|link\s+bhej\w*)\b"
    r"|ऑनलाइन|यूपीआई|ஆன்லைன்|యూపీఐ|ఆన్లైన్|ఆన్\u200cలైన్|ಆನ್ಲೈನ್|ಆನ್\u200cಲೈನ್",
    re.IGNORECASE,
)


# Placeholders the model sees in history but that are never put back: in a reply they'd reach the
# customer as "[ADDRESS]". Treated like an invented placeholder (27 Dec).
_WORD_PLACEHOLDER = re.compile(r"\[(?:ADDRESS|PINCODE|CITY|LANDMARK|NAME|NUMBER)\]")


def _typed_number(text: str, amount: str) -> bool:
    """The model wrote a run of 5+ digits itself (placeholders and the order amount aside): a pincode or a
    phone number it transcribed from words or made up. Customer numbers only reach it as placeholders, so
    such a number is never the customer's, and it would also go back to the model as history unmasked."""
    text = PLACEHOLDER.sub(" ", text)
    for form in {amount, amount.replace(",", "")} - {""}:
        text = text.replace(form, " ")
    return bool(_LONG_NUMBER.search(text))


def _sent_address(inp: TurnInput) -> bool:
    """This message has a pincode, or a house number while the customer sent a pincode earlier (X30:
    "Pincode 226010 hai", then "Flat 12, Gomti Nagar, ..."). The mask map only holds what the customer typed."""
    if _has_pincode(inp.customer_text):
        return True
    has_number = any(m.group(1) == "N" for m in PLACEHOLDER.finditer(inp.customer_text))
    return has_number and any(_has_pincode(key) for key in inp.mask_map)


def readback(stage: Stage, lang: str, facts: Facts, slot_cfg: SlotConfig) -> Reply:
    """The code read-back of a staged change (R7). An address read-back's model copy shows
    placeholders and [CITY], never the customer's digits (CONV-05)."""
    slot_text = format_slot(stage.date, stage.slot, lang, slot_cfg.hours) if stage.date and stage.slot else ""
    if stage.action == "address" and stage.address is not None:
        a = stage.address
        real = format_address(a.line1, a.landmark, a.city, a.pincode, lang)
        safe = format_address(a.line1_safe, a.landmark_safe, "[CITY]" if a.city else None, a.pincode_safe, lang)
        r = render("readback.address", lang, brand=facts.brand, address_text=real, slot_text=slot_text)
        return Reply(r.text, r.template_id,
                     render("readback.address", lang, brand=facts.brand, address_text=safe, slot_text=slot_text).text)
    if stage.action == "prepaid":
        r = render("readback.prepaid", lang, brand=facts.brand, amount=facts.amount, slot_text=slot_text)
        return Reply(r.text, r.template_id)
    if stage.action == "rto":
        r = render("readback.rto", lang, brand=facts.brand, item=facts.item)
        return Reply(r.text, r.template_id)
    kind = "readback.alternative" if stage.offered_instead else "readback.reattempt"
    r = render(kind, lang, brand=facts.brand, slot_text=slot_text)
    return Reply(r.text, r.template_id)


@dataclass(frozen=True)
class HistoryItem:
    role: str  # "customer" | "bot"
    text: str  # PII-free: customer text masked; bot text without name or address
    template_id: str | None = None


@dataclass
class TurnInput:
    facts: Facts
    now: datetime
    language: str  # reply language, already mirrored by the engine
    history: list[HistoryItem]
    customer_text: str  # this message, masked
    mask_map: dict[str, str] = field(default_factory=dict)  # only to check placeholders and promises
    staged: Stage | None = None
    slot_cfg: SlotConfig = field(default_factory=lambda: rules_slots.DEFAULT)
    city: str | None = None  # the NDR's city, for a new address; never sent to the model
    pincode_lookup: PincodeLookup | None = None  # the TMS pincode check (engine); None = no check
    ops_contact: str = "support@dellivery.example"  # shown in the polite close (abuse)

    @property
    def dates(self) -> dict:
        return resolve_dates(self.mask_map, rules_slots.today(self.now))

    @property
    def numbers(self) -> dict[str, str]:
        return describe_numbers(self.mask_map)

    @property
    def last_bot_was_readback(self) -> bool:
        """The bot's last message was a read-back, or the reminder about one (Phase 3): a "yes" now confirms."""
        for item in reversed(self.history):
            if item.role == "bot":
                return bool(item.template_id and item.template_id.startswith(READBACK_TEMPLATES))
        return False


@dataclass(frozen=True)
class Reply:
    text: str  # model text is masked (engine unmasks); template text is final
    template_id: str | None  # None = written by the model
    safe_text: str | None = None  # a template's masked copy for the model, when the text holds customer digits


@dataclass
class TurnResult:
    reply: Reply | None  # None when the engine speaks next (after confirm: "Booked" or holding)
    effect: Effect | None
    calls: list[LlmReply] = field(default_factory=list)
    tool_log: list[dict[str, Any]] = field(default_factory=list)
    guards: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    cost_inr: Decimal = Decimal("0")

    @property
    def rounds(self) -> int:
        return len(self.calls)


class Agent:
    def __init__(self, llm: Llm, prices: Prices | None = None, max_rounds: int = 4):
        self.llm = llm
        self.prices = prices or Prices()
        self.max_rounds = max_rounds

    # --- building the request ------------------------------------------------------

    @staticmethod
    def messages_for(inp: TurnInput) -> list[dict[str, Any]]:
        for item in inp.history:
            if item.role == "customer" and has_unmasked_digits(item.text):
                raise ValueError("customer history must be masked before it reaches the agent")
        if has_unmasked_digits(inp.customer_text):
            raise ValueError("customer text must be masked before it reaches the agent")
        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": context_message(
                inp.facts, inp.now, inp.language, inp.staged, inp.last_bot_was_readback, inp.slot_cfg,
                inp.dates, inp.numbers)},
        ]
        for item in inp.history:
            msgs.append({"role": "user" if item.role == "customer" else "assistant", "content": item.text})
        msgs.append({"role": "user", "content": inp.customer_text})
        return msgs

    # --- the loop ------------------------------------------------------------------------

    async def run_turn(self, inp: TurnInput) -> TurnResult:
        messages = self.messages_for(inp)
        out = TurnResult(reply=None, effect=None)
        ctx = tools.ToolContext(now=inp.now, customer_text=inp.customer_text, dates=inp.dates, staged=inp.staged,
                                last_bot_was_readback=inp.last_bot_was_readback, slot_cfg=inp.slot_cfg,
                                earlier_customer_turns=sum(h.role == "customer" for h in inp.history),
                                mask_map=inp.mask_map, reason_code=inp.facts.reason_code, city=inp.city,
                                pincode_lookup=inp.pincode_lookup,
                                earlier_templates=tuple(h.template_id for h in inp.history
                                                        if h.role == "bot" and h.template_id),
                                prepaid_allowed=inp.facts.prepaid_allowed)
        schemas = tools.schemas_for(inp.facts.prepaid_allowed)
        for _ in range(self.max_rounds):
            try:
                reply = await self.llm.chat(messages, schemas)
            except LlmError as exc:
                log.warning("agent: model unavailable (%s); holding message + desk", exc.kind)
                out.guards.append(f"llm_error:{exc.kind}")
                out.reply = self._template("holding", inp)
                out.effect = Desk("llm_error")
                return out
            self._count(out, reply)

            if reply.tool_calls:
                done = await self._run_tools(reply, ctx, inp, out, messages)
                if done:
                    return out
                continue

            text = reply.text
            if looks_like_opt_out(inp.customer_text):
                # R5 safety net: never keep chatting with someone who asked us to stop.
                if "missed_opt_out" not in out.guards:
                    out.guards.append("missed_opt_out")
                    messages.append({"role": "assistant", "content": text or " "})
                    messages.append({"role": "system", "content": NUDGES["missed_opt_out"]})
                    continue
                out.guards.append("opt_out_by_rule")
                out.effect = OptOut()
                out.reply = self._template("optout_confirmed", inp)
                return out
            tried_stage = any(t["name"].startswith("stage_") for t in out.tool_log)
            tried_address = any(t["name"] == "stage_address" for t in out.tool_log)
            problem = self._text_problem(text, inp, tried_stage, out.guards, tried_address)
            if problem == "promise":
                out.guards.append("promise_blocked")
                out.reply = self._template("promise_safe", inp)
                return out
            if problem is None:
                out.reply = Reply(text, None)
                return out
            out.guards.append(problem)
            messages.append({"role": "assistant", "content": text or " "})
            messages.append({"role": "system", "content": NUDGES[problem]})

        out.guards.append("rounds_exhausted")
        if inp.staged is not None and inp.last_bot_was_readback:
            out.reply = self._readback(inp.staged, inp)
        else:
            out.reply = self._template(REPHRASE.get(inp.facts.reason_code, "rephrase_slot"), inp)
        return out

    async def _run_tools(self, reply: LlmReply, ctx: tools.ToolContext, inp: TurnInput, out: TurnResult,
                         messages: list[dict[str, Any]]) -> bool:
        results = []
        for tc in reply.tool_calls:
            outcome = await tools.execute(ctx, tc.name, tc.arguments)
            out.tool_log.append({"name": tc.name, "args": tc.arguments, "result": outcome.result})
            results.append((tc, outcome))
        effects = [o.effect for _, o in results if o.effect is not None]
        if effects:
            effect = max(effects, key=lambda e: EFFECT_RANK[type(e)])
            out.effect = effect
            out.reply = self._reply_for(effect, inp)
            return True
        messages.append({"role": "assistant", "content": reply.content or None,
                         "tool_calls": [tc.as_message() for tc in reply.tool_calls]})
        for tc, outcome in results:
            messages.append({"role": "tool", "tool_call_id": tc.id,
                             "content": json.dumps(outcome.result, ensure_ascii=False)})
        return False

    def _text_problem(self, text: str, inp: TurnInput, tried_stage: bool = False,
                      guards: list[str] | None = None, tried_address: bool = False) -> str | None:
        guards = guards or []
        if not text:
            return "empty_reply"
        if unresolved_placeholders(text, inp.mask_map) or _WORD_PLACEHOLDER.search(text):
            return "invented_placeholder"
        if _typed_number(text, inp.facts.amount):
            return "typed_number"
        if find_promises(unmask(text, inp.mask_map)):
            return "promise"
        if find_claims(text):
            return "false_claim"
        # The next two are nudged once per turn. Neither books anything, so if the model
        # repeats itself after a nudge, its text goes out rather than looping.
        if find_self_confirmation(text) and "self_readback" not in guards:
            return "self_readback"
        last_model_text = next((h.text for h in reversed(inp.history)
                                if h.role == "bot" and h.template_id is None), None)
        if last_model_text is not None and text.strip() == last_model_text.strip() and "repeated_reply" not in guards:
            return "repeated_reply"
        if not tried_stage:
            said_date = tools.said_date(tools.ToolContext(inp.now, inp.customer_text, inp.dates,
                                                          slot_cfg=inp.slot_cfg))
            said_slot = rules_slots.extract_slot(inp.customer_text)
            already_read_back = inp.last_bot_was_readback and inp.staged == Stage("reattempt", said_date, said_slot)
            # Nudge at most once per turn: for "28th morning" (beyond the window) the model may
            # rightly answer in text after the tool, and repeated nudges pushed it to the desk (X26).
            if (said_date is not None and said_slot is not None and not already_read_back
                    and "missed_stage" not in guards):
                return "missed_stage"
        # Paying online, answered in text: nudge once (the nudge lets the model answer a "no" in text).
        prepaid_read_back = inp.staged is not None and inp.staged.action == "prepaid" and inp.last_bot_was_readback
        if (inp.facts.prepaid_allowed and not tried_stage and not prepaid_read_back
                and "missed_prepaid" not in guards and _PAY_ONLINE.search(inp.customer_text)):
            return "missed_prepaid"
        # An address with a pincode, answered in text: nudge once to stage it (the code checks the pincode).
        # Only where an address is being collected: elsewhere a pincode alone isn't a new address.
        collecting = inp.facts.reason_code == "ADDRESS_ISSUE" or (inp.staged is not None and inp.staged.action == "address")
        if collecting and not tried_address and "missed_address" not in guards and _sent_address(inp):
            return "missed_address"
        return None

    # --- replies -----------------------------------------------------------------------

    def _reply_for(self, effect: Effect, inp: TurnInput) -> Reply | None:
        if isinstance(effect, Stage):
            return self._readback(effect, inp)
        if isinstance(effect, Confirm):
            return None  # the engine writes to the TMS, then sends "Booked" or the holding message
        if isinstance(effect, OptOut):
            return self._template("optout_confirmed", inp)
        if isinstance(effect, AskAgain):
            kind = "ask_pincode_again" if effect.kind == "pincode_invalid" else "pincode_not_serviceable"
            return self._with_pincode(kind, inp, effect.pincode, effect.pincode_safe)
        if isinstance(effect, Desk) and effect.reason == "abusive":
            return self._template("close_polite", inp)  # no argument, the ops contact, no write
        if isinstance(effect, Desk) and effect.reason == "not_serviceable" and effect.pincode:
            return self._with_pincode("pincode_not_serviceable_desk", inp, effect.pincode, effect.pincode_safe or "")
        return self._template("desk_handoff", inp)

    def _readback(self, stage: Stage, inp: TurnInput) -> Reply:
        return readback(stage, inp.language, inp.facts, inp.slot_cfg)

    def _with_pincode(self, message_type: str, inp: TurnInput, real: str, safe: str) -> Reply:
        r = render(message_type, inp.language, pincode=real)
        return Reply(r.text, r.template_id, render(message_type, inp.language, pincode=safe).text)

    def _template(self, message_type: str, inp: TurnInput) -> Reply:
        values: dict[str, object] = {}
        if message_type in ("rephrase_slot", "rephrase_cod", "rephrase_refused"):
            last = rules_slots.last_window_day(inp.now, inp.slot_cfg)
            values["last_day"] = format_day(last, inp.language) if last else ""
        if message_type == "close_polite":
            values.update(brand=inp.facts.brand, ops_contact=inp.ops_contact)
        if not inp.facts.prepaid_allowed and f"{message_type}.cash_only" in TEMPLATES:
            message_type = f"{message_type}.cash_only"  # PHASE_04 D18: never offer paying online
        r = render(message_type, inp.language, **values)
        return Reply(r.text, r.template_id)

    def _count(self, out: TurnResult, reply: LlmReply) -> None:
        out.calls.append(reply)
        out.usage = out.usage + reply.usage
        out.cost_inr += self.prices.cost_inr(reply.usage)
