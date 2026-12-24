"""Phase 3 T2: silence rules (TIME-01..03) and the no-reply step's seam (TIME-02, VOICE-01)."""

from datetime import time, timedelta

import pytest

from app.engine.escalation import (
    NO_REPLY,
    SILENT_AT_READBACK,
    SILENT_IN_CHAT,
    DeskEscalation,
    SilentCase,
    is_silence_reason,
    make_escalation,
)
from app.rules import silence as s
from tests.conftest import ist

CFG = s.SilenceConfig(reminder_delay_s=2700, handoff_delay_s=1800, max_reminders=1,
                      quiet=s.QuietHours(time(21, 0), time(8, 0)))


@pytest.mark.parametrize("hh, mm, quiet", [
    (20, 59, False), (21, 0, True), (23, 30, True), (0, 0, True), (7, 59, True), (8, 0, False), (12, 0, False),
])
def test_quiet_hours_wrap_past_midnight(hh, mm, quiet):
    assert CFG.quiet.contains(ist(2026, 12, 22, hh, mm)) is quiet


def test_a_reminder_due_at_night_waits_until_eight():
    assert s.reminder_time(ist(2026, 12, 22, 21, 15), CFG) == ist(2026, 12, 23, 8, 0)
    assert s.reminder_time(ist(2026, 12, 23, 6, 40), CFG) == ist(2026, 12, 23, 8, 0)
    assert s.reminder_time(ist(2026, 12, 23, 8, 0), CFG) is None
    assert s.reminder_time(ist(2026, 12, 22, 20, 59), CFG) is None


def test_quiet_hours_that_do_not_wrap():
    q = s.QuietHours(time(13, 0), time(14, 0))
    assert q.contains(ist(2026, 12, 22, 13, 30)) and not q.contains(ist(2026, 12, 22, 14, 0))
    assert q.ends_after(ist(2026, 12, 22, 13, 30)) == ist(2026, 12, 22, 14, 0)


@pytest.mark.parametrize("value, expected", [
    ("21:00-08:00", s.QuietHours(time(21, 0), time(8, 0))),
    (" 22:30 - 07:15 ", s.QuietHours(time(22, 30), time(7, 15))),
    ("", None),
    (None, None),
])
def test_parse_quiet_hours(value, expected):
    assert s.parse_quiet_hours(value) == expected


@pytest.mark.parametrize("bad", ["21-8", "9pm-8am", "21:00", "21:00-21:00", "25:00-08:00"])
def test_a_bad_quiet_hours_setting_fails_loudly(bad):
    with pytest.raises(ValueError):
        s.parse_quiet_hours(bad)


def test_no_quiet_hours_means_any_time():
    cfg = s.SilenceConfig(quiet=None)
    assert s.reminder_time(ist(2026, 12, 22, 23, 0), cfg) is None
    assert not s.is_quiet(ist(2026, 12, 22, 23, 0), None)


def test_one_reminder_then_the_no_reply_step():
    now = ist(2026, 12, 22, 10, 0)
    assert s.next_deadline(now, 0, CFG) == (now + timedelta(seconds=2700), s.WAITING)
    assert s.due_action(s.WAITING, 0, CFG) == s.REMIND
    # after the reminder (and after any later reply): the handoff delay, then the no-reply step
    assert s.next_deadline(now, 1, CFG) == (now + timedelta(seconds=1800), s.REMINDED)
    assert s.due_action(s.REMINDED, 1, CFG) == s.ESCALATE
    # the count is what decides: a stage that says "waiting" never buys a second reminder
    assert s.due_action(s.WAITING, 1, CFG) == s.ESCALATE


def test_settings_in_seconds_allow_a_flow_in_under_a_minute():
    fast = s.SilenceConfig(reminder_delay_s=10, handoff_delay_s=10)
    now = ist(2026, 12, 22, 10, 0)
    assert s.next_deadline(now, 0, fast)[0] == now + timedelta(seconds=10)


def test_zero_reminders_goes_straight_to_the_no_reply_step():
    cfg = s.SilenceConfig(max_reminders=0)
    assert s.next_deadline(ist(2026, 12, 22, 10, 0), 0, cfg)[1] == s.REMINDED
    assert s.due_action(s.WAITING, 0, cfg) == s.ESCALATE


@pytest.mark.parametrize("kwargs", [{"reminder_delay_s": 0}, {"handoff_delay_s": -1}, {"max_reminders": -1}])
def test_bad_timer_settings_fail_at_startup(kwargs):
    with pytest.raises(ValueError):
        s.SilenceConfig(**kwargs)


# --- the no-reply step ----------------------------------------------------------------------


def case(**kw) -> SilentCase:
    base = dict(conversation_id="c1", reason_code="CUSTOMER_NOT_REACHABLE", language="en", is_eval=False,
                customer_replied=False, staged_action=None, reminders_sent=1, now=ist(2026, 12, 22, 11, 30))
    return SilentCase(**{**base, **kw})


@pytest.mark.parametrize("kw, reason", [
    ({}, NO_REPLY),
    ({"customer_replied": True}, SILENT_IN_CHAT),
    ({"customer_replied": True, "staged_action": "reattempt"}, SILENT_AT_READBACK),
])
async def test_the_desk_learns_why_the_customer_went_quiet(kw, reason):
    r = await DeskEscalation().escalate(case(**kw))
    assert (r.kind, r.desk_reason) == ("desk", reason)
    assert is_silence_reason(r.desk_reason)


def test_other_desk_reasons_are_not_silence():
    for reason in ("abusive", "refund_or_discount", "wants_call", "high_value", None):
        assert not is_silence_reason(reason)


def test_the_escalation_is_chosen_by_a_setting():
    assert isinstance(make_escalation("desk"), DeskEscalation)
    assert isinstance(make_escalation(" DESK "), DeskEscalation)
    with pytest.raises(ValueError, match="Phase 7"):
        make_escalation("voice")
    with pytest.raises(ValueError):
        make_escalation("sms")


def test_the_case_carries_no_customer_details():
    fields = set(SilentCase.__dataclass_fields__)
    assert not fields & {"phone", "name", "customer_name", "address", "line1", "pincode", "text"}
