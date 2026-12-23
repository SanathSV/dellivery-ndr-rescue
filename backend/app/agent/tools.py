"""Agent tools, Phase 1 set (CONV-06).

Each tool is a JSON schema for the model plus a pure executor. Executors check the
model's arguments with `rules` and return:
- `result`: what the model sees next (no PII, short, tells it what to do now);
- `effect`: what the engine must do (stage, confirm, opt out, hand to desk), or None.

Executors never call the TMS or the database. The engine applies effects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from app.rules import slots as rules_slots
from app.rules.slots import SlotConfig

# Slots we OFFER must still be bookable when the customer answers. At 10:00 the afternoon
# slot (12:00) is exactly 2 h away; two minutes later it is not (seen in our extra cases).
OFFER_MARGIN = timedelta(minutes=15)

DESK_REASONS = (
    "abusive",
    "wants_return",
    "refund_or_discount",
    "beyond_window",
    "wants_call",
    "out_of_scope",
    "unclear",
)


# --- effects ----------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    action: str  # "reattempt" in Phase 1
    date: date
    slot: str
    # True when the customer asked for a slot we can't book and code offers this one
    # instead (read back with its own template). Not part of equality.
    offered_instead: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Confirm:
    staged: Stage


@dataclass(frozen=True)
class OptOut:
    pass


@dataclass(frozen=True)
class Desk:
    reason: str


Effect = Stage | Confirm | OptOut | Desk

# When one model response carries several tool calls, the strongest effect wins.
EFFECT_RANK = {OptOut: 4, Desk: 3, Confirm: 2, Stage: 1}


# --- what the tools can see ----------------------------------------------------------


@dataclass
class ToolContext:
    now: datetime
    customer_text: str  # the current masked customer message (for cross-checks)
    dates: dict[str, date] = field(default_factory=dict)  # [DATE#] placeholders -> the date they mean
    staged: Stage | None = None
    last_bot_was_readback: bool = False
    slot_cfg: SlotConfig = field(default_factory=lambda: rules_slots.DEFAULT)
    earlier_customer_turns: int = 0  # customer messages before this one


@dataclass(frozen=True)
class ToolOutcome:
    result: dict[str, Any]
    effect: Effect | None = None


# --- schemas --------------------------------------------------------------------------


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


SCHEMAS: list[dict[str, Any]] = [
    _fn(
        "stage_reattempt",
        "Propose the delivery day and time slot the customer asked for. Use when the customer has named "
        "BOTH a day and a time of day (in this message or together with an earlier one). Pass exactly what "
        "they asked, even if it is not bookable: the system checks it, reads it back, or offers the nearest "
        "bookable slot. Give day_offset (0 today, 1 tomorrow, 2 day after tomorrow, ...) or date "
        "(YYYY-MM-DD), not both.",
        {
            "day_offset": {"type": "integer", "minimum": 0, "maximum": 14},
            "date": {"type": "string", "description": "YYYY-MM-DD, for weekday names like 'Friday' or a [DATE#]"},
            "slot": {"type": "string", "enum": list(rules_slots.SLOT_NAMES)},
        },
        ["slot"],
    ),
    _fn(
        "confirm",
        "The customer clearly said yes to the read-back of the staged slot (yes / haan / हाँ / ஆம் / "
        "sahi hai / correct / ok). Never call it in the same reply as stage_reattempt.",
        {},
        [],
    ),
    _fn(
        "opt_out",
        "The customer asks to stop receiving messages, in any words (e.g. 'stop messaging me', "
        "'message mat bhejo', 'मैसेज बंद करो', 'செய்தி அனுப்ப வேண்டாம்'). Not for 'I don't want the parcel'.",
        {},
        [],
    ),
    _fn(
        "hand_to_desk",
        "Pass the conversation to the human delivery team. Use for abuse or insults, the customer not wanting "
        "the parcel, refund or discount demands they insist on, a date beyond the bookable days, asking for a "
        "call, damaged items, or anything you cannot solve by booking a slot.",
        {"reason": {"type": "string", "enum": list(DESK_REASONS)}},
        ["reason"],
    ),
]

NAMES = tuple(s["function"]["name"] for s in SCHEMAS)


# --- executors -------------------------------------------------------------------------

_PROBLEM_TEXT = {
    rules_slots.CLOSED_DAY: "deliveries do not run on that day (Sunday)",
    rules_slots.BLOCKED_DATE: "deliveries do not run on that date",
    rules_slots.TOO_SOON: "that slot starts too soon (needs at least 2 hours' notice)",
    rules_slots.BEFORE_TODAY: "that date is in the past",
    rules_slots.BEYOND_WINDOW: "that date is beyond the bookable days",
    rules_slots.UNKNOWN_SLOT: "slot must be morning, afternoon or evening",
}


def _slot_ref(now: datetime, s: rules_slots.Slot) -> dict[str, Any]:
    return {
        "day_offset": (s.date - rules_slots.today(now)).days,
        "date": s.date.isoformat(),
        "weekday": s.date.strftime("%A"),
        "slot": s.slot,
    }


def said_date(ctx: ToolContext) -> date | None:
    """The one date the customer's current message names (words or [DATE#]); None if none or several.

    A weekday counts even outside the bookable window: "Sunday" on a Tuesday is the 27th, so
    the model cannot quietly stage Thursday for it (seen in extra case X05, 23 Dec).
    """
    named = {d for key, d in ctx.dates.items() if key in ctx.customer_text}
    by_words = rules_slots.extract_date(ctx.now, ctx.customer_text, ctx.slot_cfg)
    if by_words is not None:
        named.add(by_words)
    weekday = rules_slots.extract_weekday(ctx.customer_text)
    if weekday is not None and rules_slots.extract_day_offset(ctx.customer_text) is None:
        t = rules_slots.today(ctx.now)
        named.add(t + timedelta(days=(weekday - t.weekday()) % 7))
    return named.pop() if len(named) == 1 else None


def stage_reattempt(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    slot = args.get("slot")
    offset, iso = args.get("day_offset"), args.get("date")
    if offset is not None and iso is not None:
        # Prefer the offset unless both agree; the model sometimes sends both.
        try:
            if rules_slots.resolve_date(ctx.now, iso_date=str(iso)) == rules_slots.resolve_date(ctx.now, day_offset=int(offset)):
                iso = None
            else:
                return ToolOutcome({"ok": False, "problem": "give day_offset or date, not both"})
        except (ValueError, TypeError):
            return ToolOutcome({"ok": False, "problem": "date must be YYYY-MM-DD"})
    if offset is None and iso is None:
        return ToolOutcome({"ok": False, "problem": "missing day: ask the customer which day"})
    if slot not in rules_slots.SLOT_NAMES:
        return ToolOutcome({"ok": False, "problem": "missing or unknown slot: ask morning, afternoon or evening"})
    try:
        d = rules_slots.resolve_date(ctx.now, day_offset=int(offset)) if offset is not None else \
            rules_slots.resolve_date(ctx.now, iso_date=str(iso))
    except (ValueError, TypeError):
        return ToolOutcome({"ok": False, "problem": "date must be YYYY-MM-DD"})

    # Cross-check against what the customer actually wrote in this message (rules are
    # deterministic; a disagreement means the model misread a day or slot word).
    named = said_date(ctx)
    said_slot = rules_slots.extract_slot(ctx.customer_text)
    if named is not None and named != d:
        offset_said = (named - rules_slots.today(ctx.now)).days
        return ToolOutcome({"ok": False, "problem": "day does not match the customer's words",
                            "customer_day_offset": offset_said,
                            "next": f"Call stage_reattempt again with day_offset {offset_said}, what they asked for."})
    if said_slot is not None and said_slot != slot:
        return ToolOutcome({"ok": False, "problem": "slot does not match the customer's words",
                            "customer_slot": said_slot,
                            "next": f"Call stage_reattempt again with slot {said_slot}, what they asked for."})

    problem = rules_slots.check(ctx.now, d, slot, ctx.slot_cfg)
    if problem is None:
        stage = Stage("reattempt", d, slot)
        if ctx.staged == stage and ctx.last_bot_was_readback:
            return ToolOutcome({"ok": True, "note": "already read back; if the customer agreed, call confirm"})
        return ToolOutcome(
            {"ok": True, "staged": {"date": d.isoformat(), "weekday": d.strftime("%A"), "slot": slot},
             "next": "The system now reads this back to the customer. Write nothing."},
            stage,
        )
    out: dict[str, Any] = {"ok": False, "problem": _PROBLEM_TEXT.get(problem, problem)}
    alt = rules_slots.nearest_valid(ctx.now + OFFER_MARGIN, d, slot, ctx.slot_cfg)
    if alt is not None:
        # Code offers the nearest bookable slot itself, as a read-back the customer must say yes to.
        out["offered"] = _slot_ref(ctx.now, alt)
        out["next"] = "The system offers this slot to the customer. Write nothing."
        return ToolOutcome(out, Stage("reattempt", alt.date, alt.slot, offered_instead=True))
    else:
        last = rules_slots.last_window_day(ctx.now, ctx.slot_cfg)
        out["last_bookable_date"] = last.isoformat() if last else None
        out["next"] = ("Tell them the last bookable day and ask for a day up to then. Only if they already "
                       "insisted on a later day earlier in this chat, call hand_to_desk(beyond_window).")
    return ToolOutcome(out)


def confirm(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    if ctx.staged is None:
        return ToolOutcome({"ok": False, "problem": "nothing is staged: get a day and slot first"})
    if not ctx.last_bot_was_readback:
        return ToolOutcome({"ok": False, "problem": "the customer has not seen the read-back yet; do not confirm"})
    return ToolOutcome({"ok": True, "next": "The system books it and tells the customer. Write nothing."},
                       Confirm(ctx.staged))


def opt_out(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    return ToolOutcome({"ok": True, "next": "The system confirms the opt-out. Write nothing."}, OptOut())


def hand_to_desk(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    reason = args.get("reason")
    if reason not in DESK_REASONS:
        reason = "unclear"
    if reason == "beyond_window" and ctx.earlier_customer_turns == 0:
        # A first ask for a later day is not "insisting": offer the bookable days first (X06, 23 Dec).
        last = rules_slots.last_window_day(ctx.now, ctx.slot_cfg)
        return ToolOutcome({"ok": False, "problem": "too early to hand over: this is their first ask",
                            "last_bookable_date": last.isoformat() if last else None,
                            "next": "Tell them the last bookable day and ask for a day up to then."})
    return ToolOutcome({"ok": True, "next": "The system tells the customer the team will reply. Write nothing."},
                       Desk(str(reason)))


EXECUTORS = {
    "stage_reattempt": stage_reattempt,
    "confirm": confirm,
    "opt_out": opt_out,
    "hand_to_desk": hand_to_desk,
}


def execute(ctx: ToolContext, name: str, args: dict[str, Any] | None) -> ToolOutcome:
    if name not in EXECUTORS:
        return ToolOutcome({"ok": False, "problem": f"unknown tool {name!r}"})
    if args is None:
        return ToolOutcome({"ok": False, "problem": "arguments must be a JSON object"})
    return EXECUTORS[name](ctx, args)
