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
    staged: Stage | None = None
    last_bot_was_readback: bool = False
    slot_cfg: SlotConfig = field(default_factory=lambda: rules_slots.DEFAULT)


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
        "Propose a new delivery day and time slot that the customer asked for. Use when the customer has "
        "named BOTH a day and a time of day (in this message or together with an earlier one). Give "
        "day_offset (0 today, 1 tomorrow, 2 day after tomorrow, 3) or date (YYYY-MM-DD from the bookable "
        "list), not both. The system checks it and reads it back to the customer.",
        {
            "day_offset": {"type": "integer", "minimum": 0, "maximum": 3},
            "date": {"type": "string", "description": "YYYY-MM-DD, only for weekday names like 'Friday'"},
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
    said_date = rules_slots.extract_date(ctx.now, ctx.customer_text, ctx.slot_cfg)
    said_slot = rules_slots.extract_slot(ctx.customer_text)
    if said_date is not None and said_date != d:
        return ToolOutcome({"ok": False, "problem": "day does not match the customer's words",
                            "customer_day_offset": (said_date - rules_slots.today(ctx.now)).days})
    if said_slot is not None and said_slot != slot:
        return ToolOutcome({"ok": False, "problem": "slot does not match the customer's words",
                            "customer_slot": said_slot})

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
        out["suggest"] = _slot_ref(ctx.now, alt)
        out["next"] = "Tell the customer briefly and offer the suggested slot; stage it only after they agree."
    else:
        last = rules_slots.last_window_day(ctx.now, ctx.slot_cfg)
        out["last_bookable_date"] = last.isoformat() if last else None
        out["next"] = "Ask for a day within the bookable days; if they insist on later, call hand_to_desk(beyond_window)."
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
