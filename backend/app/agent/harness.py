"""The agent harness: one customer turn = model + tools + guards (CONV-06, CONV-07, CONV-12).

    customer text (already masked) ─► [system prompt | facts | history | message]
        ─► Sarvam ─► tool calls? ── yes ─► execute with rules ─► effect? ── yes ─► stop: code speaks
               │                                   └─ no (tool said "not possible") ─► feed result back, next round
               └─ text ─► guards ─► ok ─► send the model's text
                            └─ problem ─► nudge the model, next round (max `max_rounds`)

What the harness guarantees, whatever the model does:
- A staged slot is always read back by a code template with real values (R7). The model's
  own words next to a successful tool call are thrown away.
- `confirm` only counts if a slot is staged and the read-back was the last bot message.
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
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.agent import tools
from app.agent.prompt import SYSTEM_PROMPT, Facts, context_message
from app.agent.sarvam import Llm, LlmError, LlmReply, Prices, Usage
from app.agent.tools import EFFECT_RANK, Confirm, Desk, Effect, OptOut, Stage
from app.rules import slots as rules_slots
from app.rules.claims import find_claims, find_self_confirmation
from app.rules.masking import has_unmasked_digits, resolve_dates, unmask, unresolved_placeholders
from app.rules.optout import looks_like_opt_out
from app.rules.promises import find_promises
from app.rules.slots import SlotConfig
from app.templates.messages import format_day, format_slot, render

log = logging.getLogger(__name__)

NUDGES = {
    "missed_opt_out": "The customer asked to stop receiving messages. Call opt_out now. Write nothing else.",
    "empty_reply": "Your reply was empty. Reply to the customer in one or two sentences, or call a tool.",
    "invented_placeholder": "Your reply contains a placeholder the customer never wrote. Rewrite it without it.",
    "false_claim": (
        "Your reply says something is booked, scheduled, confirmed or done. Nothing has been booked and only "
        "the system may say so. If the customer gave a day and a time, call stage_reattempt. If they agreed "
        "to the read-back, call confirm. Otherwise ask one short question."
    ),
    "missed_stage": (
        "The customer's message names a day and a time of day. Call stage_reattempt now instead of replying. "
        "If that slot cannot be booked, the tool tells you which slot to offer instead."
    ),
    "repeated_reply": (
        "You already sent exactly this reply and it did not help. Say what you understood and ask for the "
        "missing part differently, or call hand_to_desk(unclear)."
    ),
    "self_readback": (
        "Do not ask the customer to confirm: the system does that. If you know both the day and the time of "
        "day (from any of the customer's messages), call stage_reattempt now. Otherwise ask only for the "
        "missing part."
    ),
}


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

    @property
    def dates(self) -> dict:
        return resolve_dates(self.mask_map, rules_slots.today(self.now))

    @property
    def last_bot_was_readback(self) -> bool:
        for item in reversed(self.history):
            if item.role == "bot":
                return bool(item.template_id and item.template_id.startswith("readback."))
        return False


@dataclass(frozen=True)
class Reply:
    text: str  # model text is masked (engine unmasks); template text is final
    template_id: str | None  # None = written by the model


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
                inp.dates)},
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
                                earlier_customer_turns=sum(h.role == "customer" for h in inp.history))
        for _ in range(self.max_rounds):
            try:
                reply = await self.llm.chat(messages, tools.SCHEMAS)
            except LlmError as exc:
                log.warning("agent: model unavailable (%s); holding message + desk", exc.kind)
                out.guards.append(f"llm_error:{exc.kind}")
                out.reply = self._template("holding", inp)
                out.effect = Desk("llm_error")
                return out
            self._count(out, reply)

            if reply.tool_calls:
                done = self._run_tools(reply, ctx, inp, out, messages)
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
            tried_stage = any(t["name"] == "stage_reattempt" for t in out.tool_log)
            problem = self._text_problem(text, inp, tried_stage, out.guards)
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
            out.reply = self._template("rephrase_slot", inp)
        return out

    def _run_tools(self, reply: LlmReply, ctx: tools.ToolContext, inp: TurnInput, out: TurnResult,
                   messages: list[dict[str, Any]]) -> bool:
        results = []
        for tc in reply.tool_calls:
            outcome = tools.execute(ctx, tc.name, tc.arguments)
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
                      guards: list[str] | None = None) -> str | None:
        guards = guards or []
        if not text:
            return "empty_reply"
        if unresolved_placeholders(text, inp.mask_map):
            return "invented_placeholder"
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
        return None

    # --- replies -----------------------------------------------------------------------

    def _reply_for(self, effect: Effect, inp: TurnInput) -> Reply | None:
        if isinstance(effect, Stage):
            return self._readback(effect, inp)
        if isinstance(effect, Confirm):
            return None  # the engine writes to the TMS, then sends "Booked" or the holding message
        if isinstance(effect, OptOut):
            return self._template("optout_confirmed", inp)
        return self._template("desk_handoff", inp)

    def _readback(self, stage: Stage, inp: TurnInput) -> Reply:
        kind = "readback.alternative" if stage.offered_instead else "readback.reattempt"
        r = render(kind, inp.language, brand=inp.facts.brand,
                   slot_text=format_slot(stage.date, stage.slot, inp.language, inp.slot_cfg.hours))
        return Reply(r.text, r.template_id)

    def _template(self, message_type: str, inp: TurnInput) -> Reply:
        values: dict[str, object] = {}
        if message_type == "rephrase_slot":
            last = rules_slots.last_window_day(inp.now, inp.slot_cfg)
            values["last_day"] = format_day(last, inp.language) if last else ""
        r = render(message_type, inp.language, **values)
        return Reply(r.text, r.template_id)

    def _count(self, out: TurnResult, reply: LlmReply) -> None:
        out.calls.append(reply)
        out.usage = out.usage + reply.usage
        out.cost_inr += self.prices.cost_inr(reply.usage)
