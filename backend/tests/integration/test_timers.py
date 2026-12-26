"""Phase 3 T4/T5: silence (TIME-01..05) through the engine, Postgres, the job queue and a fake TMS.

The clock is a FixedClock the tests move, so "45 minutes" takes no time; the loop tests use real
time with sub-second delays. The model is scripted (tests.fakes.FakeLlm).
"""

import asyncio
import time as wall
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.agent.harness import Agent
from app.clock import FixedClock, SystemClock
from app.engine.engine import Engine, EngineConfig
from app.engine.timers import SilenceTimers
from app.models import Conversation, Event, Message
from app.rules.silence import SilenceConfig
from app.tms.client import TmsClient
from app.tms.fake import FakeTms
from app.tms.queue import JobQueue, QueueConfig
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said
from tests.integration.conftest import add_ndr, add_tms_key

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
FAST = QueueConfig(retry_max=1, backoff_base_s=0.01, backoff_cap_s=0.05, jitter_s=0.0, max_retry_after_s=0.05,
                   idle_poll_s=0.05)
SILENCE = SilenceConfig(reminder_delay_s=60, handoff_delay_s=60)  # quiet hours 21:00-08:00 (the default)
PHONE = "9811100001"


def ndr(i: int, phone: str | None = None, reason: str = "CUSTOMER_NOT_REACHABLE") -> dict:
    return {
        "ndr_id": f"NDRS{i:05d}", "awb": f"DLVS{i:06d}", "brand": "Plum", "reason_code": reason,
        "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z", "payment_mode": "COD", "cod_amount": 399,
        "customer": {"name": "Kavya Sharma", "phone": phone or f"98111000{i:02d}", "preferred_language": "en"},
        "address": {"line1": "Flat 302", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Face wash", "qty": 1}],
    }


@dataclass
class World:
    sm: object
    clock: FixedClock
    fake: FakeTms
    queue: JobQueue
    client: TmsClient
    llm: FakeLlm
    engine: Engine
    pks: dict[int, int]
    extra: list = field(default_factory=list)

    async def start(self, i: int, source: str = "http") -> str:
        return (await self.engine.start_conversation(self.pks[i], source=source)).conversation_id

    async def conv(self, cid: str) -> Conversation:
        async with self.sm() as s:
            return await s.get(Conversation, cid)

    async def out(self, cid: str) -> list[str]:
        async with self.sm() as s:
            rows = (await s.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.id))).all()
        return [m.template_id or "model" for m in rows if m.direction == "out"]

    async def events(self, cid: str) -> list[str]:
        async with self.sm() as s:
            return [e.type for e in (await s.scalars(select(Event).where(Event.conversation_id == cid)
                                                     .order_by(Event.id))).all()]

    async def later(self, cid: str, seconds: float) -> list[str]:
        """Move time on and let the timer act, as the loop would."""
        self.clock.advance(seconds=seconds)
        return await self.engine.on_silence(cid)


@pytest.fixture
async def make(sessionmaker):
    worlds: list[World] = []

    async def _make(*replies, silence: SilenceConfig = SILENCE, at=NOW, clock=None) -> World:
        clock = clock or FixedClock(at)
        fake = FakeTms(clock=clock, api_key=f"fake-timer-key-{len(worlds)}")
        ndrs = {1: ndr(1, PHONE), 2: ndr(2, PHONE), 3: ndr(3)}
        for n in ndrs.values():
            fake.add_ndr(n)
        key_id = await add_tms_key(sessionmaker, fake.api_key)
        pks = {i: await add_ndr(sessionmaker, key_id, n) for i, n in ndrs.items()}
        client = TmsClient("https://fake.tms", fake.api_key, transport=fake.transport())
        queue = JobQueue(sessionmaker, client_for=lambda _k: client, config=FAST)
        llm = FakeLlm(*replies)
        engine = Engine(sessionmaker, queue, Agent(llm), EngineConfig(silence=silence), clock=clock)
        w = World(sessionmaker, clock, fake, queue, client, llm, engine, pks)
        worlds.append(w)
        return w

    yield _make
    for w in worlds:
        for t in w.extra:
            await t.stop()
        await w.engine.stop()
        await w.queue.stop()
        await w.client.aclose()


# --- one reminder, then the desk (TIME-01, TIME-02) -------------------------------------------


async def test_one_reminder_then_the_desk_and_nothing_is_written(make):
    w = await make()
    cid = await w.start(1)
    c = await w.conv(cid)
    assert (c.silence_deadline, c.silence_stage, c.reminders_sent) == (NOW + timedelta(seconds=60), "waiting", 0)

    assert await w.later(cid, 59) == []  # not due yet
    sent = await w.later(cid, 2)
    assert len(sent) == 1 and "When should our courier try again?" in sent[0]
    c = await w.conv(cid)
    assert (c.reminders_sent, c.silence_stage, c.state) == (1, "reminded", "active")

    assert await w.later(cid, 61) == []  # the no-reply step sends nothing (D5)
    c = await w.conv(cid)
    assert (c.state, c.desk_reason, c.outcome, c.silence_deadline) == ("desk", "no_reply", "desk", None)
    assert await w.out(cid) == ["opener.CUSTOMER_NOT_REACHABLE.en", "reminder.CUSTOMER_NOT_REACHABLE.en"]
    assert w.fake.writes() == []
    ev = await w.events(cid)
    assert ev.count("reminder_sent") == 1 and "silence_escalated" in ev and "desk_item_created" in ev

    assert await w.later(cid, 3600) == []  # and nothing more, ever
    assert len(await w.out(cid)) == 2


async def test_a_reply_restarts_the_clock_but_never_buys_a_second_reminder(make):
    w = await make(said("Which day suits you?"))
    cid = await w.start(1)
    await w.later(cid, 61)  # the reminder
    w.clock.advance(seconds=30)
    await w.engine.handle_message(cid, "hello?")
    c = await w.conv(cid)
    assert c.silence_stage == "reminded" and c.silence_deadline == w.clock.now() + timedelta(seconds=60)
    assert await w.later(cid, 45) == []
    assert (await w.conv(cid)).state == "active"  # the reply moved the deadline
    assert await w.later(cid, 16) == []
    c = await w.conv(cid)
    assert (c.state, c.desk_reason, c.reminders_sent) == ("desk", "went_silent_at:chat", 1)
    assert [t for t in await w.out(cid) if t.startswith("reminder.")] == ["reminder.CUSTOMER_NOT_REACHABLE.en"]


async def test_a_readback_left_unanswered_goes_to_the_desk_and_is_never_written(make):
    w = await make(said(None, call("stage_reattempt", day_offset=2, slot="morning")))
    cid = await w.start(1)
    await w.engine.handle_message(cid, "day after tomorrow morning")
    await w.later(cid, 61)
    assert (await w.out(cid))[-1] == "reminder.readback.en"
    await w.later(cid, 61)
    c = await w.conv(cid)
    assert (c.state, c.desk_reason) == ("desk", "went_silent_at:readback")
    assert c.staged_action["date"] == "2026-12-24"  # kept for the desk to see
    await asyncio.sleep(0.2)
    assert w.fake.writes() == []


# --- what stops the timer -------------------------------------------------------------------


async def test_stop_clears_the_clock(make):
    w = await make()
    cid = await w.start(1)
    await w.engine.handle_message(cid, "STOP")
    assert (await w.conv(cid)).silence_deadline is None
    assert await w.later(cid, 3600) == []
    assert await w.out(cid) == ["opener.CUSTOMER_NOT_REACHABLE.en", "optout_confirmed.en"]


async def test_a_stop_in_another_conversation_of_the_same_phone_blocks_the_reminder(make):
    w = await make()
    cid = await w.start(1)
    other = await w.start(2)  # same phone, another shipment
    await w.engine.handle_message(other, "STOP")
    assert await w.later(cid, 61) == []
    c = await w.conv(cid)
    assert (c.state, c.silence_deadline) == ("opted_out", None)
    assert await w.out(cid) == ["opener.CUSTOMER_NOT_REACHABLE.en"]


async def test_a_booked_conversation_has_no_clock(make):
    w = await make(said(None, call("stage_reattempt", day_offset=2, slot="morning")), said(None, call("confirm")))
    cid = await w.start(3)
    await w.engine.handle_message(cid, "day after tomorrow morning")
    await w.engine.handle_message(cid, "yes")
    c = await w.conv(cid)
    assert (c.state, c.silence_deadline) == ("booked", None)
    assert await w.later(cid, 3600) == []


async def test_nothing_happens_while_the_write_is_in_flight(make):
    w = await make(said(None, call("stage_reattempt", day_offset=2, slot="morning")), said(None, call("confirm")))
    cid = await w.start(3)
    await w.engine.handle_message(cid, "day after tomorrow morning")
    async with w.sm() as s, s.begin():  # as if the turn is waiting for the TMS
        c = await s.get(Conversation, cid)
        c.state = "writing"
    assert await w.later(cid, 3600) == []
    assert (await w.conv(cid)).silence_deadline is None


# --- quiet hours (TIME-03) ------------------------------------------------------------------


async def test_a_reminder_due_at_night_waits_until_eight(make):
    w = await make(silence=SilenceConfig(reminder_delay_s=2700, handoff_delay_s=2700), at=ist(2026, 12, 22, 20, 30))
    cid = await w.start(1)
    assert await w.later(cid, 2701) == []  # 21:15: quiet hours
    c = await w.conv(cid)
    assert c.silence_deadline == ist(2026, 12, 23, 8, 0) and c.reminders_sent == 0
    assert "reminder_deferred" in await w.events(cid)
    w.clock.advance(hours=10)  # 07:15
    assert await w.engine.on_silence(cid) == []
    w.clock.advance(minutes=46)  # 08:01
    assert len(await w.engine.on_silence(cid)) == 1
    # the desk handoff doesn't wait for the morning: 45 minutes later, any time
    assert await w.later(cid, 2701) == []
    assert (await w.conv(cid)).desk_reason == "no_reply"


async def test_with_the_night_pause_switched_off_at_the_desk_the_reminder_goes_at_night(make):
    w = await make(silence=SilenceConfig(reminder_delay_s=2700, handoff_delay_s=2700), at=ist(2026, 12, 22, 20, 30))
    pause = [None]  # switched off in the console
    w.engine.quiet_hours = lambda: pause[0]
    cid = await w.start(1)
    assert len(await w.later(cid, 2701)) == 1  # 21:15, and the reminder goes
    assert (await w.conv(cid)).reminders_sent == 1


# --- back from the desk (TIME-04, PHASE_03 D10) ------------------------------------------------


async def test_a_reply_after_a_silence_handoff_brings_the_bot_back(make):
    w = await make(said(None, call("stage_reattempt", day_offset=2, slot="morning")))
    cid = await w.start(1)
    await w.later(cid, 61)
    await w.later(cid, 61)
    assert (await w.conv(cid)).state == "desk"
    sent = (await w.engine.handle_message(cid, "day after tomorrow morning")).messages
    assert "Thu 24 Dec" in sent[0]
    c = await w.conv(cid)
    assert (c.state, c.desk_reason) == ("awaiting_confirm", None)
    assert "resumed_after_handoff" in await w.events(cid)
    # still only one reminder for this conversation: the next silence goes to the desk directly
    assert c.silence_stage == "reminded"


async def test_other_desk_cases_stay_with_the_desk(make):
    w = await make(said(None, call("hand_to_desk", reason="wants_call")))
    cid = await w.start(1)
    await w.engine.handle_message(cid, "please call me")
    assert (await w.conv(cid)).desk_reason == "wants_call"
    assert (await w.engine.handle_message(cid, "hello? anyone?")).messages == []
    assert (await w.conv(cid)).state == "desk"


# --- stale read-back (PHASE_03 D4) ------------------------------------------------------------


async def test_the_reminder_reoffers_a_readback_whose_slot_passed(make):
    w = await make(said(None, call("stage_reattempt", day_offset=0, slot="evening")),
                   silence=SilenceConfig(reminder_delay_s=4.5 * 3600, handoff_delay_s=2700))
    cid = await w.start(1)
    await w.engine.handle_message(cid, "today evening")
    await w.later(cid, 4.5 * 3600 + 1)  # 14:30: today 16:00 can no longer be booked
    assert (await w.out(cid))[-1] == "readback.alternative.en"
    c = await w.conv(cid)
    assert c.staged_action["date"] == "2026-12-23" and c.staged_action["slot"] == "morning"
    assert "read_back_restaged" in await w.events(cid)


# --- the loop (T5) ------------------------------------------------------------------------------


async def test_the_loop_fires_close_to_the_deadline_and_skips_test_conversations(make):
    clock = SystemClock()
    w = await make(silence=SilenceConfig(reminder_delay_s=0.6, handoff_delay_s=0.6, quiet=None), clock=clock)
    timers = SilenceTimers(w.sm, w.engine.on_silence, scan_s=30, clock=clock)
    w.extra.append(timers)
    w.engine.on_deadline = timers.poke
    timers.start()
    test_cid = (await w.engine.start_conversation(w.pks[3], source="test",
                                                  clock_override=clock.now())).conversation_id
    cid = await w.start(1)
    deadline = (await w.conv(cid)).silence_deadline
    t0 = wall.monotonic()
    while (await w.conv(cid)).reminders_sent == 0:
        assert wall.monotonic() - t0 < 5, "the reminder never came"
        await asyncio.sleep(0.02)
    late = (clock.now() - deadline).total_seconds()
    assert late < 1.0  # TIMER_SCAN_S is 30 s, but the loop woke at the deadline
    while (await w.conv(cid)).state != "desk":
        assert wall.monotonic() - t0 < 5, "the desk handoff never came"
        await asyncio.sleep(0.02)
    tc = await w.conv(test_cid)
    assert tc.reminders_sent == 0 and tc.state == "active"  # the timer never touches test conversations


async def test_after_a_restart_an_overdue_deadline_is_handled_once(make):
    w = await make(silence=SilenceConfig(reminder_delay_s=60, handoff_delay_s=60, quiet=None), clock=SystemClock())
    cid = await w.start(1)
    async with w.sm() as s, s.begin():  # the server was down when the deadline passed
        c = await s.get(Conversation, cid)
        c.silence_deadline = c.silence_deadline - timedelta(hours=2)
    timers = SilenceTimers(w.sm, w.engine.on_silence, scan_s=30)
    assert (await timers.run_once())[0] == 1
    assert (await timers.run_once())[0] == 0  # the next deadline is 60 s away
    assert [t for t in await w.out(cid) if t.startswith("reminder.")] == ["reminder.CUSTOMER_NOT_REACHABLE.en"]


async def test_one_failing_conversation_does_not_stop_the_loop(make):
    w = await make(silence=SilenceConfig(reminder_delay_s=60, handoff_delay_s=60, quiet=None), clock=SystemClock())
    a, b = await w.start(1), await w.start(3)
    async with w.sm() as s, s.begin():
        for cid in (a, b):
            c = await s.get(Conversation, cid)
            c.silence_deadline = c.silence_deadline - timedelta(hours=1)
    seen = []

    async def flaky(cid: str):
        seen.append(cid)
        if cid == a:
            raise RuntimeError("boom")
        return await w.engine.on_silence(cid)

    await SilenceTimers(w.sm, flaky, scan_s=30).run_once()
    assert set(seen) == {a, b} and (await w.conv(b)).reminders_sent == 1
