"""T10: the engine end to end: scripted fake model + Postgres + job queue + fake TMS.

The model is scripted (tests.fakes.FakeLlm), so these tests prove the engine's rules,
not the model's judgement (that is the live agent eval). Queue timings are scaled down.
"""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import date

import pytest
from sqlalchemy import select

from app.agent.harness import Agent
from app.clock import FixedClock
from app.engine.core import PHASE_1_REASONS
from app.engine.engine import ConversationNotFound, Engine, EngineConfig, NdrNotFound
from app.models import Conversation, Cost, Event, Job, Message, OptOut
from app.tms.client import TmsClient
from app.tms.fake import FakeTms
from app.tms.queue import JobQueue, QueueConfig
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said
from tests.integration.conftest import add_ndr, add_tms_key

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday: bookable 22..25 Dec
THU, FRI = date(2026, 12, 24), date(2026, 12, 25)
FAST = QueueConfig(retry_max=1, backoff_base_s=0.01, backoff_cap_s=0.05, jitter_s=0.0, max_retry_after_s=0.05,
                   idle_poll_s=0.05)
NAME, PHONE = "Kavya Sharma", "9800000001"


def ndr(i: int, reason: str = "CUSTOMER_NOT_REACHABLE", lang: str | None = "en", phone: str | None = None) -> dict:
    return {
        "ndr_id": f"NDRE{i:05d}", "awb": f"DLVE{i:06d}", "brand": "Plum", "reason_code": reason,
        "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z", "payment_mode": "COD", "cod_amount": 399,
        "customer": {"name": NAME, "phone": phone or f"98000000{i:02d}", "preferred_language": lang},
        "address": {"line1": "Flat 302, Shanti Apartments", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Face wash", "qty": 1}],
    }


NDRS = {
    1: ndr(1, phone=PHONE),
    2: ndr(2, lang="hi"),
    3: ndr(3, lang="ta"),
    4: ndr(4, reason="ADDRESS_ISSUE"),
    5: ndr(5, reason="FUTURE_DELIVERY_REQUESTED"),
    6: ndr(6, phone=PHONE),  # same phone as NDR 1 (a second shipment of the same customer)
}
STAGE_THU_MORNING = said(None, call("stage_reattempt", day_offset=2, slot="morning"))
CONFIRM = said(None, call("confirm"))


@dataclass
class World:
    sm: object
    fake: FakeTms
    queue: JobQueue
    client: TmsClient
    llm: FakeLlm
    engine: Engine
    key_id: int
    pks: dict[int, int]
    engines: list[Engine] = field(default_factory=list)

    async def start(self, i: int) -> tuple[str, list[str]]:
        r = await self.engine.start_conversation(self.pks[i], source="eval", is_eval=True)
        return r.conversation_id, r.messages

    async def say(self, cid: str, text: str, engine: Engine | None = None) -> list[str]:
        return (await (engine or self.engine).handle_message(cid, text)).messages

    async def conv(self, cid: str) -> Conversation:
        async with self.sm() as s:
            return await s.get(Conversation, cid)

    async def rows(self, model, **where) -> list:
        async with self.sm() as s:
            q = select(model)
            for k, v in where.items():
                q = q.where(getattr(model, k) == v)
            order = model.id if hasattr(model, "id") else model.phone
            return list((await s.scalars(q.order_by(order))).all())

    async def out_templates(self, cid: str) -> list[str | None]:
        return [m.template_id for m in await self.rows(Message, conversation_id=cid) if m.direction == "out"]

    async def event_types(self, cid: str) -> list[str]:
        return [e.type for e in await self.rows(Event, conversation_id=cid)]

    async def finish_jobs(self) -> list[Job]:
        for job in await self.rows(Job):
            await self.queue.wait_for(job.id, 10)
        return await self.rows(Job)

    def new_engine(self, config: EngineConfig | None = None) -> Engine:
        e = Engine(self.sm, self.queue, Agent(self.llm), config or EngineConfig(), clock=FixedClock(NOW))
        self.engines.append(e)
        return e


async def until(predicate, timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not await predicate():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


@pytest.fixture
async def make(sessionmaker):
    worlds: list[World] = []

    async def _make(autostart: bool = True, config: EngineConfig | None = None, llm: FakeLlm | None = None) -> World:
        clock = FixedClock(NOW)
        fake = FakeTms(clock=clock, api_key=f"fake-tms-key-{len(worlds)}")  # each world is its own tenant
        for n in NDRS.values():
            fake.add_ndr(n)
        key_id = await add_tms_key(sessionmaker, fake.api_key)
        pks = {i: await add_ndr(sessionmaker, key_id, n) for i, n in NDRS.items()}
        client = TmsClient("https://fake.tms", fake.api_key, transport=fake.transport())
        queue = JobQueue(sessionmaker, client_for=lambda _k: client, config=FAST, autostart=autostart)
        llm = llm or FakeLlm()
        engine = Engine(sessionmaker, queue, Agent(llm), config or EngineConfig(), clock=clock)
        w = World(sessionmaker, fake, queue, client, llm, engine, key_id, pks, [engine])
        worlds.append(w)
        return w

    yield _make
    for w in worlds:
        for e in w.engines:
            await e.stop()
        await w.queue.stop()
        await w.client.aclose()


# --- happy path ------------------------------------------------------------------------


@pytest.mark.parametrize("i,day_text,yes,opener_lang,lang", [
    (1, "day after tomorrow morning", "yes", "en", "en"),
    (2, "parso subah theek hai", "haan sahi hai", "hinglish", "hinglish"),
    (2, "परसों सुबह ठीक है", "हाँ", "hinglish", "hi"),
    (3, "நாளை மறுநாள் காலை", "ஆம்", "ta", "ta"),
])
async def test_happy_path_books_once_and_says_booked_only_after_the_tms(make, i, day_text, yes, opener_lang, lang):
    w = await make()
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    awb = NDRS[i]["awb"]
    cid, opener = await w.start(i)
    assert len(opener) == 1 and await w.out_templates(cid) == [f"opener.CUSTOMER_NOT_REACHABLE.{opener_lang}"]

    readback = await w.say(cid, day_text)
    assert len(readback) == 1 and (await w.out_templates(cid))[-1] == f"readback.reattempt.{lang}"
    assert w.fake.writes() == [] and (await w.conv(cid)).state == "awaiting_confirm"

    booked = await w.say(cid, yes)
    assert len(booked) == 1 and "✔" in booked[0] and (await w.out_templates(cid))[-1] == f"booked.{lang}"
    assert w.fake.bookings(awb) == 1
    assert w.fake.shipments[awb]["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
    conv = await w.conv(cid)
    assert (conv.state, conv.outcome, conv.booking["settled"]) == ("booked", "rescue_booked", "done")
    assert conv.resolved_at is not None
    assert len(await w.rows(Cost, conversation_id=cid)) == 2  # one row per model turn
    types = await w.event_types(cid)
    assert types.index("write_requested") < types.index("write_settled")
    assert [c.idempotency_key for c in w.fake.writes()] == [f"{NDRS[i]['ndr_id']}:reattempt"]


async def test_future_delivery_reason_gets_its_own_opener(make):
    w = await make()
    cid, opener = await w.start(5)
    assert len(opener) == 1 and await w.out_templates(cid) == ["opener.FUTURE_DELIVERY_REQUESTED.en"]


# --- STOP ---------------------------------------------------------------------------------


async def test_stop_mid_flow_drops_the_staged_slot_and_nothing_follows(make):
    w = await make()
    w.llm.add(STAGE_THU_MORNING)
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")

    assert len(await w.say(cid, "STOP")) == 1
    conv = await w.conv(cid)
    assert (conv.state, conv.staged_action) == ("opted_out", None)
    jobs = await w.finish_jobs()
    assert [(j.action, j.status) for j in jobs] == [("opt-out", "done")]
    assert w.fake.shipments[NDRS[1]["awb"]]["opted_out"] and w.fake.bookings(NDRS[1]["awb"]) == 0
    assert [(r.phone, r.source) for r in await w.rows(OptOut)] == [(PHONE, f"conversation:{cid}")]

    assert await w.say(cid, "hello?") == []
    assert (await w.out_templates(cid))[-1] == "optout_confirmed.en"
    assert len(w.llm.requests) == 1  # the model never saw anything after STOP

    # The same phone on another shipment: no opener, nothing at all (send-time check).
    cid2, opener2 = await w.start(6)
    assert opener2 == [] and (await w.conv(cid2)).state == "opted_out"
    assert await w.say(cid2, "hi") == []


async def test_a_stop_on_one_tms_tenant_does_not_silence_another(make):
    """Every NDR made with POST /v1/sandbox/ndr has the same phone. A STOP blocks that phone on the
    tenant (TMS key) it was said on, every shipment there, but never on another judge's tenant."""
    a, b = await make(), await make()
    cid, _ = await a.start(1)
    assert len(await a.say(cid, "STOP")) == 1
    await a.finish_jobs()
    assert [(r.tms_key_id, r.phone) for r in await a.rows(OptOut)] == [(a.key_id, PHONE)]

    same_tenant, opener = await a.start(6)  # same phone, same tenant: nothing at all
    assert opener == [] and (await a.conv(same_tenant)).state == "opted_out"
    assert await a.say(same_tenant, "hi") == []

    other_tenant, opener = await b.start(1)  # same phone, another tenant: a normal conversation
    assert len(opener) == 1 and (await b.conv(other_tenant)).state == "active"
    b.llm.add(STAGE_THU_MORNING)
    assert len(await b.say(other_tenant, "day after tomorrow morning")) == 1
    assert (await b.conv(other_tenant)).state == "awaiting_confirm"


async def test_stop_while_the_confirmed_write_is_in_flight(make):
    """Decision A: the booking the customer confirmed lands first, then the opt-out. No 'booked' message."""
    w = await make(autostart=False)  # the worker starts only when the test says so
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    awb = NDRS[1]["awb"]
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")
    yes = asyncio.create_task(w.say(cid, "yes"))

    async def write_queued():
        return any(j.action == "reattempt" for j in await w.rows(Job))
    await until(write_queued)

    assert len(await w.say(cid, "STOP")) == 1  # handled at once: the lock is not held while waiting
    w.queue.ensure_worker(w.key_id)
    assert await asyncio.wait_for(yes, 10) == []
    await w.finish_jobs()

    assert [c.path.rsplit("/", 1)[1] for c in w.fake.writes()] == ["reattempt", "opt-out"]
    assert w.fake.bookings(awb) == 1 and w.fake.shipments[awb]["opted_out"]
    assert await w.out_templates(cid) == ["opener.CUSTOMER_NOT_REACHABLE.en", "readback.reattempt.en",
                                          "optout_confirmed.en"]
    conv = await w.conv(cid)
    assert (conv.state, conv.booking["settled"]) == ("opted_out", "done")


async def test_reworded_opt_out_through_the_tool(make):
    w = await make()
    w.llm.add(said(None, call("opt_out")))
    cid, _ = await w.start(1)
    assert len(await w.say(cid, "please stop messaging me")) == 1
    jobs = await w.finish_jobs()
    assert [(j.action, j.status) for j in jobs] == [("opt-out", "done")]
    rows = await w.rows(OptOut)
    assert len(rows) == 1 and rows[0].source == f"conversation:{cid}"
    assert "opted_out" in await w.event_types(cid)


# --- staging / confirm rules -------------------------------------------------------------


async def test_confirm_with_nothing_staged_writes_nothing(make):
    w = await make()
    w.llm.add(CONFIRM, said("Which day and time suit you?"))
    cid, _ = await w.start(1)
    assert await w.say(cid, "yes") == ["Which day and time suit you?"]
    assert await w.rows(Job) == [] and w.fake.writes() == []


async def test_after_booking_same_slot_is_already_booked_and_a_change_goes_to_the_desk(make):
    w = await make()
    w.llm.add(STAGE_THU_MORNING, CONFIRM, STAGE_THU_MORNING,
              said(None, call("stage_reattempt", day_offset=3, slot="evening")))
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")
    await w.say(cid, "yes")

    again = await w.say(cid, "so it is day after tomorrow morning right")
    assert len(again) == 1 and (await w.out_templates(cid))[-1] == "already_booked.en"

    change = await w.say(cid, "actually come on Friday evening instead")
    assert len(change) == 1 and (await w.out_templates(cid))[-1] == "desk_handoff.en"
    conv = await w.conv(cid)
    assert (conv.state, conv.desk_reason) == ("desk", "change_after_write")
    assert w.fake.bookings(NDRS[1]["awb"]) == 1 and len(await w.rows(Job)) == 1  # TMS-10: no second write
    assert await w.say(cid, "hello?") == []  # the desk answers from here


# --- write failures --------------------------------------------------------------------


async def test_failed_write_sends_holding_and_creates_a_desk_item(make):
    w = await make()
    w.fake.inject("500", "500")  # both attempts fail; the follow-up read shows no booking
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")
    out = await w.say(cid, "yes")
    assert len(out) == 1 and (await w.out_templates(cid))[-1] == "holding.en"
    conv = await w.conv(cid)
    assert (conv.state, conv.desk_reason) == ("desk", "write_failed")
    assert "desk_item_created" in await w.event_types(cid)
    assert w.fake.bookings(NDRS[1]["awb"]) == 0
    keys = {c.idempotency_key for c in w.fake.writes()}
    assert keys == {"NDRE00001:reattempt"}  # every attempt used the same key


async def test_bad_date_moves_to_the_next_working_day_with_the_same_key(make):
    w = await make()
    w.fake.closed_dates.add(THU)  # a closure our rules don't know about
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    awb = NDRS[1]["awb"]
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")
    out = await w.say(cid, "yes")
    assert len(out) == 1 and "Fri 25 Dec" in out[0] and (await w.out_templates(cid))[-1] == "date_moved.en"
    assert w.fake.shipments[awb]["next_attempt"] == {"date": "2026-12-25", "slot": "morning"}
    assert w.fake.bookings(awb) == 1
    posts = w.fake.writes()
    assert [(p.body["date"], p.status) for p in posts] == [("2026-12-24", 422), ("2026-12-25", 200)]
    assert {p.idempotency_key for p in posts} == {"NDRE00001:reattempt"}
    conv = await w.conv(cid)
    assert conv.booking["landed"]["date"] == "2026-12-25" and conv.state == "booked"
    assert "bad_date_moved" in await w.event_types(cid)


async def test_bad_date_with_no_later_day_goes_to_the_desk(make):
    w = await make()
    w.fake.closed_dates.add(FRI)
    w.llm.add(said(None, call("stage_reattempt", day_offset=3, slot="morning")), CONFIRM)
    cid, _ = await w.start(1)
    await w.say(cid, "Friday morning")
    out = await w.say(cid, "yes")
    assert len(out) == 1 and (await w.out_templates(cid))[-1] == "holding.en"
    conv = await w.conv(cid)
    assert (conv.state, conv.desk_reason) == ("desk", "bad_date_no_slot")
    assert w.fake.bookings(NDRS[1]["awb"]) == 0


async def test_slow_write_gets_holding_then_booked_even_across_a_restart(make):
    """CH-03: turn timeout → holding message; the result is still recorded and told, after a restart too."""
    w = await make(autostart=False, config=EngineConfig(turn_timeout_s=0.2))
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")
    assert len(await w.say(cid, "yes")) == 1
    assert (await w.out_templates(cid))[-1] == "holding.en" and (await w.conv(cid)).state == "writing"

    await w.engine.stop()  # the process "restarts": its background settler is gone
    engine2 = w.new_engine()
    await engine2.recover()
    w.queue.ensure_worker(w.key_id)

    async def booked():
        return (await w.conv(cid)).state == "booked"
    await until(booked)
    assert (await w.out_templates(cid))[-2:] == ["holding.en", "booked.en"]
    assert w.fake.bookings(NDRS[1]["awb"]) == 1


# --- other reasons, persistence, locking, PII ----------------------------------------------------


async def test_a_reason_switched_off_gets_a_polite_handoff_and_no_write(make):
    # BOT_REASONS without ADDRESS_ISSUE; the fake model has no replies: any call to it fails the test
    w = await make(config=EngineConfig(bot_reasons=PHASE_1_REASONS))
    cid, opener = await w.start(4)
    assert opener == []
    assert "desk_item_created" in await w.event_types(cid)
    out = await w.say(cid, "where is my parcel?")
    assert len(out) == 1 and await w.out_templates(cid) == ["desk_handoff.en"]
    assert await w.say(cid, "hello?") == []
    assert await w.rows(Job) == [] and w.llm.requests == [] and (await w.conv(cid)).state == "desk"


async def test_state_lives_in_the_database_not_in_the_engine(make):
    w = await make()
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    cid, _ = await w.start(1)
    await w.say(cid, "day after tomorrow morning")
    out = await w.say(cid, "yes", engine=w.new_engine())  # a fresh engine picks up the staged slot
    assert len(out) == 1 and (await w.out_templates(cid))[-1] == "booked.en"


async def test_turns_of_one_conversation_never_interleave(make):
    w = await make(llm=FakeLlm(said("Which day suits you?"), said("And which time?"), delay_s=0.05))
    cid, _ = await w.start(1)
    await asyncio.gather(w.say(cid, "hello"), w.say(cid, "anyone there"))
    assert [m.direction for m in await w.rows(Message, conversation_id=cid)] == ["out", "in", "out", "in", "out"]
    second = json.dumps(w.llm.requests[1])
    assert "hello" in second and "Which day suits you?" in second  # the second turn saw the first one


async def test_opt_out_on_another_shipment_blocks_a_reply_already_being_written(make):
    """Send-time check (CONV-09): the phone opts out while this conversation's model call is running."""
    w = await make(llm=FakeLlm(said("Which day suits you?"), delay_s=0.3))
    cid1, _ = await w.start(1)
    cid6, _ = await w.start(6)  # same phone, another shipment
    pending = asyncio.create_task(w.say(cid6, "hello"))
    await asyncio.sleep(0.1)
    assert len(await w.say(cid1, "STOP")) == 1
    assert await pending == []
    assert "send_blocked_opted_out" in await w.event_types(cid6)
    assert (await w.conv(cid6)).state == "opted_out"


async def test_no_customer_data_reaches_the_model_or_the_events(make):
    w = await make()
    w.llm.add(said("Which day suits you?"), said("Which time suits you?"))
    cid, _ = await w.start(1)
    await w.say(cid, "This is Kavya, call 9876543210, pin 411021")
    await w.say(cid, "24th dec")  # history is reloaded from the database for this turn
    sent = json.dumps(w.llm.requests, ensure_ascii=False)
    for secret in ("Kavya", "Sharma", "9876543210", "411021", "24th", "Shanti"):
        assert secret not in sent
    assert "[NAME]" in sent and "[PHONE1]" in sent and "[DATE1]" in sent
    customer = [m for m in await w.rows(Message, conversation_id=cid) if m.direction == "in"]
    assert "9876543210" in customer[0].text and "[PHONE1]" in customer[0].safe_text  # the desk sees real text
    timeline = json.dumps([e.data for e in await w.rows(Event)], ensure_ascii=False)
    for secret in ("Kavya", "Sharma", "9876543210", "411021", PHONE, "Shanti"):
        assert secret not in timeline


async def test_unknown_ids(make):
    w = await make()
    with pytest.raises(NdrNotFound):
        await w.engine.start_conversation(999_999, source="eval")
    with pytest.raises(ConversationNotFound):
        await w.engine.handle_message("c_nope", "hi")


# --- one booking per shipment, across conversations (bug found by the user, 23 Dec) ---------------
# A second eval conversation on an already-booked AWB reused the idempotency key, so the TMS kept
# the first booking (correct), but the bot told the customer "the courier couldn't take the earlier
# date" (wrong). Now the booking belongs to the shipment, not to one conversation.


async def test_new_conversation_on_a_booked_shipment_is_told_it_is_already_booked(make):
    w = await make()
    w.llm.add(STAGE_THU_MORNING, CONFIRM, said(None, call("stage_reattempt", day_offset=3, slot="evening")))
    cid1, _ = await w.start(1)
    await w.say(cid1, "day after tomorrow morning")
    await w.say(cid1, "yes")

    cid2, opener = await w.start(1)
    assert len(opener) == 1 and "Thu 24 Dec" in opener[0]
    assert await w.out_templates(cid2) == ["already_booked.en"] and (await w.conv(cid2)).state == "booked"
    out = await w.say(cid2, "make it Friday evening")
    assert len(out) == 1 and (await w.out_templates(cid2))[-1] == "desk_handoff.en"
    conv2 = await w.conv(cid2)
    assert (conv2.state, conv2.desk_reason) == ("desk", "change_after_write")
    assert w.fake.bookings(NDRS[1]["awb"]) == 1 and len(await w.rows(Job)) == 1


async def test_yes_in_an_older_conversation_never_claims_the_date_moved(make):
    w = await make()
    w.llm.add(STAGE_THU_MORNING, said(None, call("stage_reattempt", day_offset=3, slot="evening")),
              CONFIRM, CONFIRM)
    cid1, _ = await w.start(1)
    cid2, _ = await w.start(1)  # both conversations open before anything is booked
    await w.say(cid1, "day after tomorrow morning")
    await w.say(cid2, "Friday evening")
    assert "✔" in (await w.say(cid1, "yes"))[0]

    out = await w.say(cid2, "yes")  # same idempotency key: the TMS keeps Thursday morning
    templates = await w.out_templates(cid2)
    assert len(out) == 1 and templates[-1] == "desk_handoff.en" and "date_moved.en" not in templates
    conv2 = await w.conv(cid2)
    assert (conv2.state, conv2.desk_reason) == ("desk", "change_after_write")
    assert "desk_item_created" in await w.event_types(cid2)
    assert w.fake.bookings(NDRS[1]["awb"]) == 1
    assert w.fake.shipments[NDRS[1]["awb"]]["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}


async def test_conversation_started_while_the_write_is_in_flight_hears_the_result(make):
    w = await make(autostart=False)
    w.llm.add(STAGE_THU_MORNING, CONFIRM)
    cid1, _ = await w.start(1)
    await w.say(cid1, "day after tomorrow morning")
    yes = asyncio.create_task(w.say(cid1, "yes"))

    async def write_queued():
        return any(j.action == "reattempt" for j in await w.rows(Job))
    await until(write_queued)

    cid2, opener = await w.start(1)
    assert len(opener) == 1 and await w.out_templates(cid2) == ["holding.en"]
    assert (await w.conv(cid2)).state == "writing"
    w.queue.ensure_worker(w.key_id)
    assert "✔" in (await asyncio.wait_for(yes, 10))[0]

    async def told():
        return (await w.conv(cid2)).state == "booked"
    await until(told)
    assert await w.out_templates(cid2) == ["holding.en", "booked.en"]  # one holding message, then the result
    assert w.fake.bookings(NDRS[1]["awb"]) == 1
