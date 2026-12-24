"""The no-reply step (TIME-02, VOICE-01): what happens when a customer stays silent after the reminder.

One swappable method, chosen by NO_REPLY_ESCALATION:

    desk   DeskEscalation: the case goes to the ops desk (today)
    voice  VoiceEscalation: call VOICE_TEST_NUMBER, then the desk if nobody answers (Phase 7, not built)

The engine checks everything that must stop it BEFORE calling `escalate` (PHASE_03 §4), so a future
voice version can't skip them: the conversation is locked and the deadline checked again (a reply
may have just arrived), the bot is still waiting for the customer, the phone hasn't opted out on this
tenant, nothing is booked, returned or being written, and an eval conversation is marked so it never
gets a call (TIME-05). Quiet hours apply to calls (`SilentCase.quiet_now`); a desk handoff never waits.

The engine applies the result (state, desk reason, events). Nothing is sent to the customer: they
are silent, and a third message would be spam (D5). A staged change that never got its yes is kept
for the desk to see and is never written.

A voice version should place the call and return quickly (the conversation is locked meanwhile), and
report the call's outcome later.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

NO_REPLY = "no_reply"  # the customer never wrote
SILENT_AT_READBACK = "went_silent_at:readback"  # a change was read back and never got a yes
SILENT_IN_CHAT = "went_silent_at:chat"  # the customer wrote, then went quiet
SILENCE_REASONS = (NO_REPLY, SILENT_AT_READBACK, SILENT_IN_CHAT)


def is_silence_reason(desk_reason: str | None) -> bool:
    """A desk item made by silence: a reply brings the bot back (TIME-04, PHASE_03 D10)."""
    return desk_reason in SILENCE_REASONS


@dataclass(frozen=True)
class SilentCase:
    """What the no-reply step may know. No phone number, address or name: a voice version gets the
    test number from its own setting, never a customer's."""

    conversation_id: str
    reason_code: str
    language: str
    is_eval: bool  # never a call for an eval conversation (TIME-05)
    customer_replied: bool  # the customer wrote at least once
    staged_action: str | None  # reattempt | address | prepaid | rto, waiting for a yes; None if nothing
    reminders_sent: int
    now: datetime
    quiet_now: bool = False  # inside quiet hours: no call


@dataclass(frozen=True)
class EscalationResult:
    kind: str  # "desk" (voice later)
    desk_reason: str
    data: dict[str, Any] = field(default_factory=dict)  # for the event log: no PII


def desk_reason_for(case: SilentCase) -> str:
    if case.staged_action is not None:
        return SILENT_AT_READBACK
    return SILENT_IN_CHAT if case.customer_replied else NO_REPLY


class NoReplyEscalation(Protocol):
    name: str

    async def escalate(self, case: SilentCase) -> EscalationResult: ...


class DeskEscalation:
    """Today's no-reply step: the case goes to the desk with why it went quiet."""

    name = "desk"

    async def escalate(self, case: SilentCase) -> EscalationResult:
        return EscalationResult("desk", desk_reason_for(case))


def make_escalation(name: str) -> NoReplyEscalation:
    """NO_REPLY_ESCALATION -> the no-reply step. Only "desk" exists until Phase 7 builds the call."""
    value = (name or "desk").strip().lower()
    if value == "desk":
        return DeskEscalation()
    if value == "voice":
        raise ValueError("NO_REPLY_ESCALATION=voice is not built yet (Phase 7); use desk")
    raise ValueError(f"NO_REPLY_ESCALATION must be desk, got {name!r}")
