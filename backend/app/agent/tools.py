"""Agent tools (CONV-06): one list for every NDR reason (PHASE_02 D7: the same tool list
keeps Sarvam's prompt cache working).

Each tool is a JSON schema for the model plus an executor. Executors check the model's
arguments with `rules` and return:
- `result`: what the model sees next (no PII, short, tells it what to do now);
- `effect`: what the engine must do (stage, ask again, confirm, opt out, hand to desk), or None.

Executors never touch the TMS or the database. The one outside answer they need, whether
the TMS serves a pincode, comes through `ToolContext.pincode_lookup`, which the engine
injects (Karan: "Use it before writing the address"). That is why `execute` is async.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

from app.rules import address as rules_address
from app.rules import pincode as rules_pincode
from app.rules import slots as rules_slots
from app.rules.masking import PLACEHOLDER
from app.rules.slots import SlotConfig

# Slots we OFFER must still be bookable when the customer answers. At 10:00 the afternoon
# slot (12:00) is exactly 2 h away; two minutes later it is not (seen in our extra cases).
OFFER_MARGIN = timedelta(minutes=15)

# Reasons the model may give. "wants_return" is gone in Phase 2: a return is a write (stage_rto).
DESK_REASONS = (
    "abusive",
    "refund_or_discount",
    "beyond_window",
    "wants_call",
    "out_of_scope",
    "unclear",
)
RTO_REASONS = ("never_ordered", "not_wanted", "other")


# --- effects ----------------------------------------------------------------------


@dataclass(frozen=True)
class StagedAddress:
    """A new address: real values for the TMS write and the customer's read-back, and the
    masked copy (placeholders) that is all the model ever sees. The city comes from the NDR."""

    line1: str
    landmark: str
    pincode: str  # six ASCII digits
    city: str
    line1_safe: str
    landmark_safe: str
    pincode_safe: str


@dataclass(frozen=True)
class Stage:
    """A change waiting for the customer's yes. `action`: reattempt | address | prepaid | rto.

    address and prepaid carry the delivery slot too: they are written before a re-attempt (TMS-09)."""

    action: str
    date: date | None = None
    slot: str | None = None
    # True when the customer asked for a slot we can't book and code offers this one
    # instead (read back with its own template). Not part of equality.
    offered_instead: bool = field(default=False, compare=False)
    address: StagedAddress | None = None
    reason: str | None = None  # rto


@dataclass(frozen=True)
class Confirm:
    staged: Stage


@dataclass(frozen=True)
class OptOut:
    pass


@dataclass(frozen=True)
class Desk:
    reason: str
    # For "not_serviceable": the pincode, so the hand-off message can name it.
    pincode: str | None = field(default=None, compare=False)
    pincode_safe: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class AskAgain:
    """Code asks the customer again (a template), e.g. for a pincode that is wrong or not served."""

    kind: str  # "pincode_invalid" | "pincode_not_serviceable"
    pincode: str  # what the customer typed (ASCII digits), for their message
    pincode_safe: str  # its placeholder, for the model's copy


Effect = Stage | Confirm | OptOut | Desk | AskAgain

# When one model response carries several tool calls, the strongest effect wins.
EFFECT_RANK = {OptOut: 4, Desk: 3, Confirm: 2, Stage: 1, AskAgain: 1}

PincodeLookup = Callable[[str], Awaitable[Any]]  # -> object with .valid, .serviceable, .cached; or None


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
    mask_map: dict[str, str] = field(default_factory=dict)  # only what the customer typed
    reason_code: str | None = None
    city: str | None = None  # the NDR's city, for a new address (never shown to the model)
    pincode_lookup: PincodeLookup | None = None  # None: no TMS check (dev chat, agent eval)
    earlier_templates: tuple[str, ...] = ()  # template ids of the bot's earlier messages
    prepaid_allowed: bool = True  # False: the brand has no online payment (PHASE_04 D18)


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
        "stage_address",
        "The customer gave a new or corrected delivery address. Pass the parts exactly as they wrote them, "
        "placeholders included: line1 = house or flat number, building, street, area (not the landmark, not "
        "the pincode); landmark = the nearby place itself, without words like near / ke paas / के पास / "
        "அருகில் ('none' if they say there is none); pincode = the pincode placeholder, e.g. [PIN1]. If they "
        "sent only some parts, pass what you have: the result says what is still missing. The system checks "
        "the pincode with the courier, asks again itself if it is wrong, and reads the address back. Add "
        "day_offset or date and slot only if they named a delivery time; otherwise the earliest slot is used.",
        {
            "line1": {"type": "string"},
            "landmark": {"type": "string"},
            "pincode": {"type": "string", "description": "a placeholder such as [PIN1]"},
            "day_offset": {"type": "integer", "minimum": 0, "maximum": 14},
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "slot": {"type": "string", "enum": list(rules_slots.SLOT_NAMES)},
        },
        [],
    ),
    _fn(
        "stage_prepaid",
        "The customer wants to pay online instead of cash (UPI, card, a payment link). The system reads back "
        "the switch to online payment and the delivery slot, and sends the payment link after their yes. Add "
        "day_offset or date and slot only if they named a delivery time; otherwise the earliest slot is used.",
        {
            "day_offset": {"type": "integer", "minimum": 0, "maximum": 14},
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "slot": {"type": "string", "enum": list(rules_slots.SLOT_NAMES)},
        },
        [],
    ),
    _fn(
        "stage_rto",
        "The customer does not want the parcel: they refuse it, say they never ordered it, or ask to cancel it "
        "or send it back. Call it at once, without persuading them or asking again: the system reads the "
        "return back and asks for their yes.",
        {"reason": {"type": "string", "enum": list(RTO_REASONS)}},
        ["reason"],
    ),
    _fn(
        "confirm",
        "The customer clearly said yes to the read-back of the staged change (yes / haan / हाँ / ஆம் / "
        "అవును / ಹೌದು / sahi hai / correct / ok). Never call it in the same reply as a stage_ tool.",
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
        "Pass the conversation to the human delivery team. Use for abuse or insults, refund or discount demands "
        "they insist on, a date beyond the bookable days, asking for a call, damaged items, or anything the "
        "other tools cannot solve. Not for a customer who doesn't want the parcel: that is stage_rto.",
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


def _requested_slot(ctx: ToolContext, args: dict[str, Any]) -> tuple[date, str] | ToolOutcome:
    """The day and slot the model passed, checked against the customer's own words."""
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
    tool = args.get("_tool", "stage_reattempt")
    if named is not None and named != d:
        offset_said = (named - rules_slots.today(ctx.now)).days
        return ToolOutcome({"ok": False, "problem": "day does not match the customer's words",
                            "customer_day_offset": offset_said,
                            "next": f"Call {tool} again with day_offset {offset_said}, what they asked for."})
    if said_slot is not None and said_slot != slot:
        return ToolOutcome({"ok": False, "problem": "slot does not match the customer's words",
                            "customer_slot": said_slot,
                            "next": f"Call {tool} again with slot {said_slot}, what they asked for."})
    return d, slot


def _bookable(ctx: ToolContext, d: date, slot: str) -> tuple[rules_slots.Slot | None, dict[str, Any]]:
    """(the slot to stage, {}) if bookable; (nearest, problem info) if not; (None, info) if nothing nearby."""
    problem = rules_slots.check(ctx.now, d, slot, ctx.slot_cfg)
    if problem is None:
        return rules_slots.Slot(d, slot), {}
    out: dict[str, Any] = {"ok": False, "problem": _PROBLEM_TEXT.get(problem, problem)}
    alt = rules_slots.nearest_valid(ctx.now + OFFER_MARGIN, d, slot, ctx.slot_cfg)
    if alt is not None:
        out["offered"] = _slot_ref(ctx.now, alt)
        return alt, out
    last = rules_slots.last_window_day(ctx.now, ctx.slot_cfg)
    out["last_bookable_date"] = last.isoformat() if last else None
    out["next"] = ("Tell them the last bookable day and ask for a day up to then. Only if they already "
                   "insisted on a later day earlier in this chat, call hand_to_desk(beyond_window).")
    return None, out


def _staged_ref(stage: "Stage") -> dict[str, Any]:
    out: dict[str, Any] = {"action": stage.action}
    if stage.date is not None:
        out.update(date=stage.date.isoformat(), weekday=stage.date.strftime("%A"), slot=stage.slot)
    return out


def _offer(ctx: ToolContext, stage: "Stage", extra: dict[str, Any] | None = None) -> ToolOutcome:
    if ctx.staged == stage and ctx.last_bot_was_readback:
        return ToolOutcome({"ok": True, "note": "already read back; if the customer agreed, call confirm"})
    return ToolOutcome({"ok": True, "staged": _staged_ref(stage), **(extra or {}),
                        "next": "The system now reads this back to the customer. Write nothing."}, stage)


def stage_reattempt(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    req = _requested_slot(ctx, args)
    if isinstance(req, ToolOutcome):
        return req
    chosen, info = _bookable(ctx, *req)
    if chosen is None:
        return ToolOutcome(info)
    if info:
        # Code offers the nearest bookable slot itself, as a read-back the customer must say yes to.
        info["next"] = "The system offers this slot to the customer. Write nothing."
        return ToolOutcome(info, Stage("reattempt", chosen.date, chosen.slot, offered_instead=True))
    stage = Stage("reattempt", chosen.date, chosen.slot)
    if ctx.staged == stage and ctx.last_bot_was_readback:
        return ToolOutcome({"ok": True, "note": "already read back; if the customer agreed, call confirm"})
    return ToolOutcome(
        {"ok": True, "staged": {"date": chosen.date.isoformat(), "weekday": chosen.date.strftime("%A"),
                                "slot": chosen.slot},
         "next": "The system now reads this back to the customer. Write nothing."},
        stage,
    )


def _slot_for(ctx: ToolContext, args: dict[str, Any], tool: str) -> tuple[rules_slots.Slot, bool] | ToolOutcome:
    """The delivery slot for an address fix or a switch to prepaid: the one the customer named,
    or else the earliest bookable one (PHASE_02 D5). Returns (slot, offered_instead)."""
    has_day = args.get("day_offset") is not None or args.get("date") is not None
    slot = args.get("slot")
    if not has_day and slot is None:
        # The model left the time out; if the customer named one in this message, use theirs.
        named, said_slot = said_date(ctx), rules_slots.extract_slot(ctx.customer_text)
        if named is not None:
            args, has_day = {**args, "date": named.isoformat()}, True
        if said_slot is not None:
            args, slot = {**args, "slot": said_slot}, said_slot
    valid = rules_slots.valid_slots(ctx.now + OFFER_MARGIN, ctx.slot_cfg)
    if not has_day and slot is None:
        if not valid:
            return ToolOutcome({"ok": False, "problem": "no bookable slot in the window",
                                "next": "Call hand_to_desk(out_of_scope)."})
        return valid[0], False
    if not has_day:
        match = [s for s in valid if s.slot == slot]
        return (match[0], False) if match else (valid[0], True) if valid else ToolOutcome(
            {"ok": False, "problem": "no bookable slot in the window", "next": "Call hand_to_desk(out_of_scope)."})
    if slot is None:
        req = _requested_slot(ctx, {**args, "slot": rules_slots.SLOT_NAMES[0], "_tool": tool})
        if isinstance(req, ToolOutcome):
            return req
        same_day = [s for s in valid if s.date == req[0]]
        if same_day:
            return same_day[0], False
        chosen, info = _bookable(ctx, req[0], rules_slots.SLOT_NAMES[0])
        return (chosen, True) if chosen is not None else ToolOutcome(info)
    req = _requested_slot(ctx, {**args, "_tool": tool})
    if isinstance(req, ToolOutcome):
        return req
    chosen, info = _bookable(ctx, *req)
    return (chosen, bool(info)) if chosen is not None else ToolOutcome(info)


_NO_LANDMARK = {"none", "no", "no landmark", "nil", "na", "n/a", "nothing", "nahi", "koi nahi", "kuch nahi",
                "कोई नहीं", "नहीं", "இல்லை"}


def _newer_pincode(ctx: ToolContext, used: tuple[str, ...]) -> str | None:
    """A six-digit pincode the customer wrote in THIS message that the model didn't pass (CONV-05 cross-check).

    The model sometimes keeps the placeholder of the pincode it was told is wrong ("Sorry, [PIN2] hai" after
    "[PIN1] is not right"); asking about [PIN1] again would loop on a pincode the customer already replaced.
    """
    for m in PLACEHOLDER.finditer(ctx.customer_text):
        p = m.group(0)
        if m.group(1) == "PIN" and p not in used and len(rules_pincode.normalize(ctx.mask_map.get(p, ""))) == 6:
            return p
    return None


def _use_newer(pin_safe: str, newer: str) -> ToolOutcome:
    return ToolOutcome({"ok": False, "problem": f"{pin_safe} is the old pincode; the customer has just sent {newer}",
                        "next": f"Call stage_address again with pincode {newer} and the same address."})


async def stage_address(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    landmark_arg = args.get("landmark")
    no_landmark = isinstance(landmark_arg, str) and rules_address.clean_landmark(landmark_arg).casefold() in _NO_LANDMARK
    draft = rules_address.check(args.get("line1"), "" if no_landmark else landmark_arg, args.get("pincode"),
                                ctx.mask_map)
    pin = draft.pincode
    if draft.invented or pin.problem == rules_pincode.INVENTED:
        fields = list(draft.invented) + (["pincode"] if pin.problem == rules_pincode.INVENTED else [])
        return ToolOutcome({"ok": False, "problem": f"{', '.join(fields)}: numbers the customer never wrote",
                            "next": "Pass the parts exactly as the customer wrote them, with their placeholders "
                                    "(e.g. Flat [N1], [PIN1]). Never type digits yourself."})
    if pin.problem == rules_pincode.AMBIGUOUS:
        return ToolOutcome({"ok": False, "problem": "pass one pincode placeholder only: the one the customer means "
                                                    "(usually the latest)"})
    pin_safe = " ".join(pin.placeholders)
    if pin.problem == rules_pincode.WRONG_LENGTH:
        if newer := _newer_pincode(ctx, pin.placeholders):
            return _use_newer(pin_safe, newer)
        return ToolOutcome({"ok": False, "pincode_check": {"valid": False},
                            "next": "The system asks the customer for the pincode again. Write nothing."},
                           AskAgain("pincode_invalid", pin.value, pin_safe))
    check: dict[str, Any] | None = None
    if pin.ok:
        answer = await ctx.pincode_lookup(pin.value) if ctx.pincode_lookup is not None else None
        if answer is not None:
            check = {"valid": bool(answer.valid), "serviceable": bool(answer.serviceable),
                     "cached": bool(getattr(answer, "cached", False))}
            if not (answer.valid and answer.serviceable) and (newer := _newer_pincode(ctx, pin.placeholders)):
                return _use_newer(pin_safe, newer)
            if not answer.valid:
                return ToolOutcome({"ok": False, "pincode_check": check,
                                    "next": "The system asks the customer for the pincode again. Write nothing."},
                                   AskAgain("pincode_invalid", pin.value, pin_safe))
            if not answer.serviceable:
                insisted = any(t.startswith("pincode_not_serviceable.") for t in ctx.earlier_templates)
                if insisted:  # told once already: a second unserviceable pincode goes to the desk (D4)
                    return ToolOutcome({"ok": False, "pincode_check": check,
                                        "next": "The system hands this to the delivery team. Write nothing."},
                                       Desk("not_serviceable", pincode=pin.value, pincode_safe=pin_safe))
                return ToolOutcome({"ok": False, "pincode_check": check,
                                    "next": "The system tells the customer and asks for another address. "
                                            "Write nothing."},
                                   AskAgain("pincode_not_serviceable", pin.value, pin_safe))
    missing = [m for m in draft.missing if not (no_landmark and m == rules_address.LANDMARK)]
    if missing:
        out: dict[str, Any] = {"ok": False, "missing": missing,
                               "next": "Ask the customer only for the missing part(s), in one short question. "
                                       "Then call stage_address again with all the parts."}
        if check is not None:
            out["pincode_check"] = check
        return ToolOutcome(out)
    picked = _slot_for(ctx, args, "stage_address")
    if isinstance(picked, ToolOutcome):
        return picked
    slot, offered = picked
    real = draft.real(ctx.mask_map)
    staged_address = StagedAddress(real["line1"], real["landmark"], pin.value, ctx.city or "",
                                   draft.line1, draft.landmark, pin_safe)
    stage = Stage("address", slot.date, slot.slot, offered, address=staged_address)
    return _offer(ctx, stage, {"pincode_check": check} if check is not None else None)


def schemas_for(prepaid_allowed: bool = True) -> list[dict[str, Any]]:
    """The tool list the model gets. A brand without online payment never sees stage_prepaid (BRAND-02)."""
    return SCHEMAS if prepaid_allowed else [t for t in SCHEMAS if t["function"]["name"] != "stage_prepaid"]


def stage_prepaid(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    if not ctx.prepaid_allowed:  # the model called a tool it was not given: refused in code
        return ToolOutcome({"ok": False, "problem": "paying online is not available for this brand",
                            "next": "Say this order can only be paid in cash on delivery and ask which day suits "
                                    "them to have the cash ready."})
    picked = _slot_for(ctx, args, "stage_prepaid")
    if isinstance(picked, ToolOutcome):
        return picked
    slot, offered = picked
    return _offer(ctx, Stage("prepaid", slot.date, slot.slot, offered))


def stage_rto(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    reason = args.get("reason") if args.get("reason") in RTO_REASONS else "other"
    if ctx.staged is not None and ctx.staged.action == "rto" and ctx.last_bot_was_readback:
        return ToolOutcome({"ok": True, "note": "already read back; if the customer agreed, call confirm"})
    return _offer(ctx, Stage("rto", reason=reason))


def still_bookable(now: datetime, stage: Stage, cfg: SlotConfig) -> bool:
    """Can the staged change's slot still be booked at `now`? A return has no slot."""
    if stage.action == "rto" or stage.date is None or stage.slot is None:
        return True
    return rules_slots.is_valid(now, stage.date, stage.slot, cfg)


def restaged(now: datetime, stage: Stage, cfg: SlotConfig) -> Stage | None:
    """The same change at the nearest bookable slot at or after its own (else the earliest one), offered
    instead. None when nothing in the window can be booked."""
    later = now + OFFER_MARGIN
    alt = None
    if stage.date is not None and stage.slot is not None:
        alt = rules_slots.nearest_valid(later, stage.date, stage.slot, cfg)
    alt = alt or rules_slots.earliest(later, cfg)
    return replace(stage, date=alt.date, slot=alt.slot, offered_instead=True) if alt is not None else None


def confirm(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    if ctx.staged is None:
        return ToolOutcome({"ok": False, "problem": "nothing is staged: stage the change first"})
    if not ctx.last_bot_was_readback:
        return ToolOutcome({"ok": False, "problem": "the customer has not seen the read-back yet; do not confirm"})
    if ctx.staged.action == "prepaid" and not ctx.prepaid_allowed:
        # Paying online was switched off for the brand after the read-back: never written; the desk takes it.
        return ToolOutcome({"ok": False, "problem": "paying online was switched off for this brand",
                            "next": "The system hands this to the team. Write nothing."}, Desk("action_not_allowed"))
    if not still_bookable(ctx.now, ctx.staged, ctx.slot_cfg):
        # A "yes" long after the read-back (a reminder in between, PHASE_03 D4): its slot has passed or is
        # now too close. Never write it as it is: code offers the nearest bookable slot for a new yes.
        new = restaged(ctx.now, ctx.staged, ctx.slot_cfg)
        if new is None:
            return ToolOutcome({"ok": False, "problem": "the slot in the read-back can no longer be booked and "
                                "no other slot is free", "next": "The system hands this to the team. Write nothing."},
                               Desk("bad_date_no_slot"))
        assert new.date is not None and new.slot is not None
        return ToolOutcome({"ok": False, "problem": "the slot in the read-back can no longer be booked",
                            "offered": _slot_ref(ctx.now, rules_slots.Slot(new.date, new.slot)),
                            "next": "The system offers this slot to the customer. Write nothing."}, new)
    return ToolOutcome({"ok": True, "next": "The system books it and tells the customer. Write nothing."},
                       Confirm(ctx.staged))


def opt_out(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    return ToolOutcome({"ok": True, "next": "The system confirms the opt-out. Write nothing."}, OptOut())


def hand_to_desk(ctx: ToolContext, args: dict[str, Any]) -> ToolOutcome:
    reason = args.get("reason")
    if reason == "wants_return":  # Phase 1 sent these to the desk; now the return is written (stage_rto)
        return ToolOutcome({"ok": False, "problem": "a customer who doesn't want the parcel is not a desk case",
                            "next": "Call stage_rto now: the system reads the return back and asks for their yes."})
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
    "stage_address": stage_address,
    "stage_prepaid": stage_prepaid,
    "stage_rto": stage_rto,
    "confirm": confirm,
    "opt_out": opt_out,
    "hand_to_desk": hand_to_desk,
}


async def execute(ctx: ToolContext, name: str, args: dict[str, Any] | None) -> ToolOutcome:
    if name not in EXECUTORS:
        return ToolOutcome({"ok": False, "problem": f"unknown tool {name!r}"})
    if args is None:
        return ToolOutcome({"ok": False, "problem": "arguments must be a JSON object"})
    out = EXECUTORS[name](ctx, {k: v for k, v in args.items() if not k.startswith("_")})
    return await out if hasattr(out, "__await__") else out
