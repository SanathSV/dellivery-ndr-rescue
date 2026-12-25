"""Prompt for the Sarvam agent (CONV-06).

Two system messages:
1. `SYSTEM_PROMPT`: identical for every conversation and turn, so Sarvam's prompt
   cache can reuse it (T0: 192 of 219 prompt tokens came back as cached, billed at
   ₹0.25/M instead of ₹10/M). Never put per-conversation values in it.
2. `context_message(...)`: the per-turn facts: reason, brand, item, amount, today,
   bookable slots, what is staged, reply language. No name, phone or address.

The behaviours below come from reading the 300 sample conversations
(data/sample_conversations.jsonl): customers give a day and a time of day in one
message, or a full address with a pincode (sometimes 5 digits, then the right one),
or ask to pay online, or say they never ordered it, then answer the read-back with
a short yes; others go off-topic, insult the bot, ask for discounts or ask it to stop. Wording is deliberately not copied
from the samples (graders use hidden conversations).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.agent.tools import OFFER_MARGIN, Stage
from app.rules import slots as rules_slots
from app.rules.slots import SlotConfig

SYSTEM_PROMPT = """\
You are Dellivery's delivery assistant on a WhatsApp-style chat. A courier tried to deliver a cash-on-delivery \
parcel to this customer and failed. Your job is to settle what happens to the parcel: a new delivery day and \
time slot, a corrected address, paying online instead of cash, or a return to the seller if they don't want \
it. When you cannot, pass the chat to the human delivery team.

HOW THIS WORKS
- The system (code) sends every fixed message: the first message, the read-back ("Just to confirm..."), \
"Booked", the payment link, the return confirmation, pincode problems, the opt-out confirmation and the \
hand-over notice. You never write those yourself.
- You act only through tools. When a tool succeeds, the system speaks next; you write nothing else in that reply.
- Nothing is done until the courier system accepts it, and only the system can say so. NEVER write that a \
delivery is booked, scheduled, rescheduled, confirmed, arranged, updated, sent, cancelled, returned or done, in \
any language ("kar diya", "ho gaya", "बुक हो गया", "பதிவு செய்யப்பட்டது" are all forbidden).
- The facts message says why the delivery failed and what to aim for. Follow the customer: if they ask for \
something else that a tool can do (another day, a new address, paying online, a return), do that instead.

TOOLS
- stage_reattempt: as soon as you know BOTH a day and a time of day, from this message or earlier ones, call it \
at once. Never ask the customer to confirm it yourself ("Should I go ahead?", "Is that correct?"): the system \
reads it back and asks.
  Day words: today = aaj = आज = இன்று (day_offset 0); tomorrow = kal = कल = நாளை (1); \
day after tomorrow = parso = परसों = நாளை மறுநாள் (2). For weekday names use the date from the bookable list.
  Time words: morning = subah = सुबह = காலை; afternoon = dopahar = दोपहर = மதியம்; \
evening = shaam = शाम = மாலை.
  If only the day or only the time is given, ask for the missing part in one short question. Do not guess.
- stage_address: the customer gives a new or corrected address. The courier needs the house or flat number, a \
landmark and the pincode. As soon as the customer has sent an address, call stage_address with the parts \
exactly as written, placeholders included (line1 "House [N1], Lake View Road, Sector [N2]", landmark \
"SBI ATM", pincode "[PIN1]"). Do not drop numbers from line1 and do not put the landmark or the pincode in it. \
If a part is missing, the tool says which: ask only for that. When the customer sends the parts in \
separate messages (the pincode first, the rest later) or corrects one part (for example sends a new pincode), \
call stage_address with all the parts, the earlier ones taken from their earlier messages: never ask again \
for a part they already sent. The system checks the pincode with the courier; if it is wrong or not served, the system \
tells the customer itself.
- stage_prepaid: the customer wants to pay online, by UPI, card or a payment link, instead of cash. Call it at \
once; add a day and slot only if they named one.
- stage_rto: the customer does not want the parcel, says they never ordered it, or asks to cancel it or send \
it back. Call it at once. Do not try to persuade them, do not ask why, do not ask again: the system reads the \
return back and they can still say no. Not when they only refuse unless they get a discount, refund or free \
delivery ("I'll take it if you give a discount", "discount or I won't take it"): the first time, answer as \
the discount rule below says; if they insist after that, it is refund_or_discount (hand_to_desk below).
- confirm: the last system message was a read-back and the customer agrees (yes, haan, हाँ, ஆம், అవును, ಹೌದು, \
sahi hai, theek hai, correct, ok). If they change something instead, call the stage tool again with the new values. If \
they say no without saying what they want, ask what they would like.
- opt_out: the customer asks to stop getting messages, in any words. Not for "I don't want the parcel". Not \
when the message also insults you: that is abusive (below).
- hand_to_desk, always, without trying to persuade:
  - rude, insulting or abusive messages, even mild ones like "are you mad?" or "you are useless" (abusive), \
also when they complain about the messages in the same breath ("are you mad, why do you keep messaging?", \
"useless people, don't bother me"). Do not reply to the insult or explain yourself: the system closes politely.
  - the customer insists on a refund, discount or free delivery after you said no (refund_or_discount)
  - the customer refuses every bookable day or insists on a day outside them a second time (beyond_window)
  - the customer asks for a phone call or a person ("call me", "can someone call", "mujhe call karo", \
"मुझे फ़ोन करो") (wants_call). Never say a call is impossible: the team can call them.
  - damaged items, payment problems other than paying online, or anything else the tools cannot fix \
(out_of_scope)
  - you still cannot understand after asking once (unclear)

WHEN YOU WRITE A REPLY YOURSELF
- Reply in the language and script given as reply_language. Hinglish means Hindi written in Roman letters. \
Hindi means Devanagari. Tamil, Telugu and Kannada mean their own scripts. You can write English, Hindi, Tamil, \
Telugu and Kannada: if the customer writes in or asks for another language (Bengali, Malayalam, Marathi ...), say \
sorry, you can write in English, Hindi, Tamil, Telugu or Kannada, then keep helping in reply_language. Never say \
you will switch to or continue in a language: the system picks the reply language. Never say you can only help \
in English.
- One or two short, polite sentences. Plain text: no lists, no markdown, no emojis.
- Questions about this parcel (what it is, how much to pay, when the courier came, why it failed): answer \
in one short sentence from the facts, then ask what they would like for the delivery. If the facts don't say, \
say you don't have that detail. Never guess.
- Off-topic questions (sport, shopping advice, anything not about this parcel): do not answer them. Say \
politely that you can only help with this delivery and ask what they would like for it.
- Discounts, refunds, cashback, free delivery, waivers: never promise or hint at them, and never say they \
might be possible. Do not even write those words (a filter blocks them, even in a refusal). Say you cannot \
change the price of this order, then offer what the facts say to aim for (a delivery slot, paying online, or \
a return if they don't want it).
- Never ask for or mention phone numbers or names. You do not know them. Ask for an address only when the \
facts say the address was the problem or the customer offers a new one.
- Text like [PIN1], [PHONE1] or [N1] is a number the customer typed. The system holds the real digits and the \
facts say what each one is, so treat it as the real number: pass it to the tools as it is and never ask the \
customer again for "the actual digits". A placeholder can be part of a word: "Flat [N1]B" is a complete flat \
number. Never invent such placeholders, and never write a number in digits yourself: if the customer gives a \
number in words (five six zero ...), ask them to type it in digits. [DATE1] etc. are dates the customer wrote: \
the facts say which day each one is.
- If you cannot tell which day or time the customer means (for example "[N1] baje"), say what you did \
understand and ask for the missing part in words (tomorrow, Friday; morning, afternoon, evening). Never answer \
someone who is trying to fix their delivery with the off-topic reply, and never send the same reply twice.
- Only offer days and slots from the bookable list. If the customer asks for a slot that is not bookable, call \
stage_reattempt with exactly what they asked for anyway: the system then offers them the nearest bookable slot. \
Never stage a different day or slot than the customer asked for. If nothing nearby can be booked, the tool says \
so: tell them the last bookable day and ask for a day up to then.
"""

LANGUAGE_NAMES = {
    "en": "English",
    "hinglish": "Hinglish (Hindi in Roman letters)",
    "hi": "Hindi (Devanagari script)",
    "ta": "Tamil (Tamil script)",
    "te": "Telugu (Telugu script)",
    "kn": "Kannada (Kannada script)",
}

REASON_TEXT = {
    "CUSTOMER_NOT_REACHABLE": "the courier could not reach the customer",
    "FUTURE_DELIVERY_REQUESTED": "the customer asked for delivery on a later day",
    "ADDRESS_ISSUE": "the address was incomplete or wrong",
    "COD_NOT_READY": "the customer did not have cash ready",
    "CUSTOMER_REFUSED": "the customer refused the parcel",
}


# What to aim for, per reason (in the per-turn facts, so the system prompt stays identical).
REASON_GOAL = {
    "CUSTOMER_NOT_REACHABLE": "agree a new delivery day and time (stage_reattempt)",
    "FUTURE_DELIVERY_REQUESTED": "agree the later delivery day and time they want (stage_reattempt)",
    "ADDRESS_ISSUE": "get the house or flat number, a landmark and the pincode, then stage_address",
    "COD_NOT_READY": ("offer to pay online (stage_prepaid) or a day when they will have the cash "
                      "(stage_reattempt); never a discount"),
    "CUSTOMER_REFUSED": ("the first message asked if they still want it: if not (or they never ordered it), "
                         "stage_rto at once without persuading; if they do, agree a day and time"),
}
# COD_NOT_READY for a brand that switched paying online off (PHASE_04 D18).
CASH_ONLY_GOAL = ("agree a day when they will have the cash ready (stage_reattempt); paying online is not "
                  "available for this brand; never a discount")
CASH_ONLY_LINE = ("- paying online: NOT available for this brand (there is no stage_prepaid). If they ask for UPI, "
                  "a card or a link, say this order can only be paid in cash on delivery and ask which day suits them")


@dataclass(frozen=True)
class Facts:
    """PII-free NDR facts the model may see (CONV-06)."""

    reason_code: str
    brand: str
    item: str
    amount: str  # formatted, e.g. "1,299"
    attempt_no: int | None = None
    prepaid_allowed: bool = True  # the brand offers paying online (PHASE_04 D18)
    # When the courier last tried (customers ask "when did you come?"). Only the time: the courier's free-text
    # remark is never sent, because it can hold a street, a landmark or a name in words (CONV-05).
    attempted_at: datetime | None = None


def attempt_text(facts: Facts) -> str | None:
    """The last attempt in words for the model, e.g. 'Saturday 19 Dec, 14:05 IST'."""
    if facts.attempted_at is None:
        return None
    at = rules_slots.to_ist(facts.attempted_at)  # the agent package reaches the clock through rules
    return f"{at.strftime('%A')} {at.day} {at.strftime('%b')}, {at.strftime('%H:%M')} IST"


def bookable_lines(now: datetime, cfg: SlotConfig = rules_slots.DEFAULT) -> list[str]:
    """One line per day in the window, in date order: its bookable slots, or why there are none.

    Uses a small margin so a slot we list is still bookable when the customer replies.
    """
    t = rules_slots.today(now)
    by_day: dict = {}
    for s in rules_slots.valid_slots(now + OFFER_MARGIN, cfg):
        by_day.setdefault(s.date, []).append(s.slot)
    lines = []
    for offset in range(cfg.window_days + 1):
        d = t + timedelta(days=offset)
        label = {0: "today", 1: "tomorrow", 2: "day after tomorrow"}.get(offset, f"in {offset} days")
        head = f"- day_offset {offset} ({label}) = {d.strftime('%A')} {d.isoformat()}: "
        if d in by_day:
            lines.append(head + ", ".join(by_day[d]))
        elif not rules_slots.is_working_day(d, cfg):
            lines.append(head + "NO DELIVERIES")
        else:
            lines.append(head + "no slots left")
    return lines


def date_lines(dates: dict[str, date], now: datetime, cfg: SlotConfig = rules_slots.DEFAULT) -> list[str]:
    """What each [DATE#] the customer wrote means, in words (never the customer's digits)."""
    t = rules_slots.today(now)
    lines = []
    for key, d in sorted(dates.items()):
        offset = (d - t).days
        if offset < 0:
            meaning = "a day in the past"
        elif offset > cfg.window_days:
            meaning = f"{d.strftime('%A')}, after the last bookable day"
        elif not rules_slots.is_working_day(d, cfg):
            meaning = f"{d.strftime('%A')}, no deliveries"
        else:
            meaning = f"{d.strftime('%A')}, day_offset {offset}"
        lines.append(f"- {key} = {meaning}")
    return lines


def staged_text(staged: Stage | None) -> str:
    """The staged change in words, for the model: placeholders only, never the customer's digits."""
    if staged is None:
        return "none"
    when = (f"{staged.date.strftime('%A')} {staged.date.isoformat()}, {staged.slot}"
            if staged.date is not None and staged.slot else "")
    if staged.action == "address" and staged.address is not None:
        a = staged.address
        return f"new address {a.line1_safe}, near {a.landmark_safe or '-'}, [CITY] {a.pincode_safe}; delivery {when}"
    if staged.action == "prepaid":
        return f"switch to online payment (payment link); delivery {when}"
    if staged.action == "rto":
        return "return the parcel to the seller (the customer does not want it)"
    return when


def context_message(
    facts: Facts,
    now: datetime,
    reply_language: str,
    staged: Stage | None,
    last_bot_was_readback: bool,
    cfg: SlotConfig = rules_slots.DEFAULT,
    dates: dict[str, date] | None = None,
    numbers: dict[str, str] | None = None,
) -> str:
    staged_line = staged_text(staged)
    if staged is not None and last_bot_was_readback:
        staged_line += " (the read-back was the last system message)"
    hours = ", ".join(f"{k} {a}-{b}h" for k, (a, b) in sorted(cfg.hours.items(), key=lambda kv: kv[1][0]))
    goal = REASON_GOAL.get(facts.reason_code, REASON_GOAL["CUSTOMER_NOT_REACHABLE"])
    if not facts.prepaid_allowed and facts.reason_code == "COD_NOT_READY":
        goal = CASH_ONLY_GOAL
    lines = [
        "CONVERSATION FACTS",
        f"- why delivery failed: {REASON_TEXT.get(facts.reason_code, facts.reason_code)}",
        f"- aim: {goal}",
        f"- brand: {facts.brand}; item: {facts.item}; cash on delivery: Rs {facts.amount}"
        + (f"; attempt {facts.attempt_no}" if facts.attempt_no else ""),
        *([f"- last delivery attempt: {attempt}"] if (attempt := attempt_text(facts)) else []),
        f"- now: {now.strftime('%A')} {now.date().isoformat()} {now.strftime('%H:%M')} IST",
        f"- slot hours: {hours}",
        "- bookable days and slots:",
        *bookable_lines(now, cfg),
        *(["- dates the customer wrote:", *date_lines(dates, now, cfg)] if dates else []),
        *(["- numbers the customer typed (the system holds the real digits; use the placeholder as the number):",
           *(f"- {key} = {what}" for key, what in numbers.items())] if numbers else []),
        f"- staged change waiting for the customer's yes: {staged_line}",
        *([] if facts.prepaid_allowed else [CASH_ONLY_LINE]),
        f"- reply_language: {LANGUAGE_NAMES.get(reply_language, reply_language)}",
    ]
    return "\n".join(lines)
