"""Phase 3 T8: paced openers (INT-03..06) with the real engine (no model calls: openers are templates)."""

import asyncio
from datetime import time, timedelta

import pytest
from sqlalchemy import select

from app.agent.harness import Agent
from app.clock import FixedClock
from app.engine.engine import Engine
from app.intake.pacer import BACKPRESSURE, CAPPED, EMPTY, OPENED, QUIET, Pacer
from app.models import Conversation, Message, Ndr, OptOut
from app.rules.silence import QuietHours
from app.tms.ndrs import store_seen
from app.tms.queue import JobQueue
from tests.conftest import ist
from tests.fakes import FakeLlm
from tests.integration.conftest import add_tms_key

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)
QUIET_HOURS = QuietHours(time(21, 0), time(8, 0))


def ndr(i: int, reason: str, attempt: int = 1, cod: int = 399, phone: str | None = None,
        attempted: str = "2026-12-21T10:00:00.000Z") -> dict:
    return {
        "ndr_id": f"NDRP{i:05d}", "awb": f"DLVP{i:06d}", "brand": "Plum", "reason_code": reason,
        "attempt_no": attempt, "attempted_at": attempted, "payment_mode": "COD", "cod_amount": cod,
        "customer": {"name": "Test", "phone": phone or f"96{i:08d}", "preferred_language": "en"},
        "address": {"line1": "Flat 1", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "S", "name": "Face wash", "qty": 1}],
    }


class Rig:
    def __init__(self, sm, key_id, engine, queue, clock):
        self.sm, self.key_id, self.engine, self.queue, self.clock = sm, key_id, engine, queue, clock
        self.queued = 0

    async def add(self, rows: list[dict], *, new: bool = False, seen=NOW) -> None:
        async with self.sm() as s, s.begin():
            await store_seen(s, self.key_id, rows, seen, new_arrival=new)

    def pacer(self, **kw) -> Pacer:
        ready = asyncio.Event()
        ready.set()

        async def pending() -> int:
            return self.queued

        defaults = dict(open_conversation=lambda pk: self.engine.start_conversation(pk, source="pacer"),
                        to_desk=lambda pk, why: self.engine.start_at_desk(pk, source="pacer", reason=why),
                        pending_writes=pending, feed_ready=ready, open_since=lambda: NOW - timedelta(minutes=5),
                        interval_s=3.0, max_queue=50, high_value_threshold=1500, quiet=QUIET_HOURS, clock=self.clock)
        return Pacer(self.sm, self.key_id, **{**defaults, **kw})

    async def opened(self) -> list[str]:
        """ndr_ids with a conversation, in the order they were opened."""
        async with self.sm() as s:
            rows = (await s.execute(select(Ndr.ndr_id).join(Conversation, Conversation.ndr_pk == Ndr.id)
                                    .order_by(Conversation.created_at, Conversation.id))).all()
        return [r[0] for r in rows]


@pytest.fixture
async def rig(sessionmaker):
    key_id = await add_tms_key(sessionmaker, "pacer-key")
    queue = JobQueue(sessionmaker, client_for=lambda _k: None, autostart=False)
    clock = FixedClock(NOW)
    engine = Engine(sessionmaker, queue, Agent(FakeLlm()), clock=clock)
    yield Rig(sessionmaker, key_id, engine, queue, clock)
    await engine.stop()
    await queue.stop()


async def test_most_urgent_first(rig):
    await rig.add([
        ndr(1, "CUSTOMER_REFUSED"),
        ndr(2, "CUSTOMER_NOT_REACHABLE"),
        ndr(3, "ADDRESS_ISSUE"),
        ndr(4, "COD_NOT_READY"),
        ndr(5, "FUTURE_DELIVERY_REQUESTED", attempt=1),
        ndr(6, "FUTURE_DELIVERY_REQUESTED", attempt=2, attempted="2026-12-20T10:00:00.000Z"),
        ndr(7, "FUTURE_DELIVERY_REQUESTED", attempt=2, attempted="2026-12-21T12:00:00.000Z"),
    ])
    await rig.add([ndr(8, "CUSTOMER_REFUSED")], new=True)  # a new arrival beats every reason
    p = rig.pacer()
    for _ in range(9):
        await p.tick()
    assert await rig.opened() == ["NDRP00008", "NDRP00007", "NDRP00006", "NDRP00005", "NDRP00004", "NDRP00003",
                                  "NDRP00002", "NDRP00001"]
    assert p.stats.openers == 8 and await p.tick() == EMPTY


async def test_the_desk_switch_for_the_night_pause_applies_at_the_next_tick(rig):
    await rig.add([ndr(1, "COD_NOT_READY")], new=True)
    rig.clock.advance(hours=12)  # 22:00 IST
    pause = [QUIET_HOURS]
    p = rig.pacer(quiet=lambda: pause[0], open_since=lambda: NOW - timedelta(minutes=5))
    assert await p.tick() == QUIET and await rig.opened() == []
    pause[0] = None  # an agent switched it off in the console
    assert await p.tick() == OPENED and await rig.opened() == ["NDRP00001"]


async def test_the_desk_sees_ndrs_on_hold_and_what_they_wait_for(rig):
    phone = "9600000077"  # like the sandbox: every test NDR has the same phone
    await rig.add([ndr(1, "CUSTOMER_NOT_REACHABLE", phone=phone, attempted="2026-12-21T09:00:00.000Z"),
                   ndr(2, "CUSTOMER_NOT_REACHABLE", phone=phone, attempted="2026-12-21T11:00:00.000Z")], new=True)
    p = rig.pacer(new_only=True)
    assert [(w["awb"], w["why"]) for w in await p.waiting()] == [("DLVP000002", "next"), ("DLVP000001", "next")]
    assert await p.tick() == OPENED and await rig.opened() == ["NDRP00002"]  # the newest attempt first
    held = await p.waiting()
    assert len(held) == 1 and held[0]["awb"] == "DLVP000001" and held[0]["why"] == "phone_busy"
    async with rig.sm() as s:
        cid = await s.scalar(select(Conversation.id))
    assert held[0]["blocked_by"] == {"conversation_id": cid, "awb": "DLVP000002", "state": "active"}
    assert await p.tick() == EMPTY  # still one at a time: nothing is sent to it
    rig.clock.advance(hours=12)  # 22:00 IST
    await rig.add([ndr(3, "COD_NOT_READY")], new=True, seen=rig.clock.now())
    by_awb = {w["awb"]: w for w in await p.waiting()}
    assert by_awb["DLVP000003"]["why"] == "night_pause" and by_awb["DLVP000003"]["opener_at"] == "2026-12-23T08:00:00+05:30"
    assert by_awb["DLVP000001"]["why"] == "phone_busy"  # the phone comes first: it waits after 08:00 too
    async with rig.sm() as s, s.begin():
        (await s.get(Conversation, cid)).state = "closed"
    assert (await p.waiting())[0]["why"] == "night_pause"


async def test_new_only_opens_new_arrivals_and_leaves_the_backlog_alone(rig):
    await rig.add([ndr(1, "FUTURE_DELIVERY_REQUESTED"), ndr(2, "COD_NOT_READY")])  # the backlog
    await rig.add([ndr(3, "CUSTOMER_REFUSED"), ndr(4, "CUSTOMER_NOT_REACHABLE")], new=True)
    p = rig.pacer(new_only=True)
    for _ in range(4):
        await p.tick()
    assert await rig.opened() == ["NDRP00004", "NDRP00003"]  # new arrivals only, still by reason
    assert p.stats.openers == 2 and await p.tick() == EMPTY
    await rig.add([ndr(5, "ADDRESS_ISSUE")], new=True)  # a later arrival is opened at once
    await p.tick()
    assert await rig.opened() == ["NDRP00004", "NDRP00003", "NDRP00005"]


async def test_high_value_goes_to_the_desk_with_no_message(rig):
    await rig.add([ndr(1, "FUTURE_DELIVERY_REQUESTED", cod=2499), ndr(2, "CUSTOMER_REFUSED", cod=399)])
    p = rig.pacer()
    assert await p.tick() == OPENED
    async with rig.sm() as s:
        convs = {c.desk_reason: c for c in (await s.scalars(select(Conversation))).all()}
        hv = convs["high_value"]
        msgs = (await s.scalars(select(Message).where(Message.conversation_id == hv.id))).all()
    assert hv.state == "desk" and hv.source == "pacer" and msgs == [] and hv.silence_deadline is None
    assert p.stats.high_value == 1 and p.stats.openers == 1  # the desk item didn't use the pace


async def test_no_openers_at_night(rig):
    await rig.add([ndr(1, "COD_NOT_READY")])
    rig.clock = FixedClock(ist(2026, 12, 22, 21, 30))
    p = rig.pacer(clock=rig.clock)
    assert await p.tick() == QUIET and await rig.opened() == []
    rig.clock.advance(hours=10, minutes=30)  # 08:00
    assert await p.tick() == OPENED


async def test_backpressure_pauses_openers(rig):
    await rig.add([ndr(1, "COD_NOT_READY")])
    p = rig.pacer()
    rig.queued = 51
    assert await p.tick() == BACKPRESSURE and await rig.opened() == []
    rig.queued = 50
    assert await p.tick() == OPENED


async def test_one_open_conversation_per_phone_and_never_an_opted_out_phone(rig):
    await rig.add([ndr(1, "FUTURE_DELIVERY_REQUESTED", phone="9600000001"),
                   ndr(2, "COD_NOT_READY", phone="9600000001"),
                   ndr(3, "ADDRESS_ISSUE", phone="9600000003")])
    async with rig.sm() as s, s.begin():
        s.add(OptOut(tms_key_id=rig.key_id, phone="9600000003", source="test", at=NOW))
    p = rig.pacer()
    assert await p.tick() == OPENED
    assert await p.tick() == EMPTY  # NDR 2 waits for NDR 1's conversation; NDR 3's phone said STOP
    async with rig.sm() as s, s.begin():
        c = (await s.scalars(select(Conversation))).one()
        c.state = "booked"
    assert await p.tick() == OPENED
    assert await rig.opened() == ["NDRP00001", "NDRP00002"]


async def test_an_ndr_the_feed_no_longer_lists_is_not_opened(rig):
    await rig.add([ndr(1, "COD_NOT_READY")], seen=NOW - timedelta(hours=2))  # before the latest full read
    p = rig.pacer()
    assert await p.tick() == EMPTY


async def test_the_cap_and_the_pace(rig):
    await rig.add([ndr(i, "COD_NOT_READY") for i in range(1, 6)])
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    p = rig.pacer(max_openers=3, sleep=sleep)
    await p._run()  # returns at the cap
    assert p.stats.openers == 3 and sleeps == [3.0, 3.0, 3.0]  # one opener per interval, never two
    assert await p.tick() == CAPPED


async def test_nothing_before_the_first_full_read(rig):
    await rig.add([ndr(1, "COD_NOT_READY")])
    ready = asyncio.Event()
    p = rig.pacer(feed_ready=ready)
    p.start()
    await asyncio.sleep(0.1)
    assert await rig.opened() == []
    await p.stop()


async def test_a_brand_threshold_decides_high_value(rig):
    """D15: the brand's own threshold, read when the NDR is picked (a lower one sends a ₹399 COD to the desk)."""
    from decimal import Decimal

    from app.rules.brands import BrandRules, defaults

    async def rules(brand):
        return BrandRules(Decimal(300), custom=True) if brand == "Plum" else defaults(1500)

    await rig.add([ndr(1, "FUTURE_DELIVERY_REQUESTED", cod=399)])
    p = rig.pacer(brand_rules=rules)
    assert await p.tick() == EMPTY  # the desk item doesn't use the pace; nothing else to open
    async with rig.sm() as s:
        conv = (await s.scalars(select(Conversation))).one()
    assert (conv.state, conv.desk_reason) == ("desk", "high_value") and p.stats.high_value == 1
