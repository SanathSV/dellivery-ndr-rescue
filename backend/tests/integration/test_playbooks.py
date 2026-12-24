"""Phase 2 T7: every NDR reason end to end: scripted model + Postgres + job queue + fake TMS + pincode checks.

The model is scripted, so these prove the engine's rules (pincode checks, write chains,
results, the final-outcome guard, PII), not the model's judgement (that is T8, the model test).
"""

import json
from dataclasses import dataclass, field

import pytest
from sqlalchemy import select

from app.agent.harness import Agent
from app.clock import FixedClock
from app.engine.engine import Engine, EngineConfig
from app.models import Conversation, Event, Job, Message
from app.tms.client import TmsClient
from app.tms.fake import FakeTms, PincodeTable
from app.tms.pincodes import PincodeService
from app.tms.queue import JobQueue, QueueConfig
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said
from tests.integration.conftest import add_ndr, add_tms_key

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday 10:00: the earliest bookable slot is Tue evening
FAST = QueueConfig(retry_max=1, backoff_base_s=0.01, backoff_cap_s=0.05, jitter_s=0.0, max_retry_after_s=0.05,
                   idle_poll_s=0.05)
GOLD = "The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"
LINE1 = "Flat [N1], Shanti Apartments, Sector [N2]"
STAGE_ADDRESS = said(None, call("stage_address", line1=LINE1, landmark="SBI ATM", pincode="[PIN1]"))
CONFIRM = said(None, call("confirm"))


def ndr(i: int, reason: str, lang: str = "en", city: str = "Bengaluru") -> dict:
    return {
        "ndr_id": f"NDRP{i:05d}", "awb": f"DLVP{i:06d}", "brand": "Wakefit", "reason_code": reason,
        "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z", "payment_mode": "COD", "cod_amount": 1299,
        "customer": {"name": "Kavya Sharma", "phone": f"97000000{i:02d}", "preferred_language": lang},
        "address": {"line1": "1, Test Road", "city": city, "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Mattress", "qty": 1}],
    }


NDRS = {
    1: ndr(1, "ADDRESS_ISSUE"),
    2: ndr(2, "ADDRESS_ISSUE", lang="hinglish", city="Lucknow"),
    3: ndr(3, "COD_NOT_READY"),
    4: ndr(4, "CUSTOMER_REFUSED", city="Pune"),
    5: ndr(5, "CUSTOMER_NOT_REACHABLE"),
}


@dataclass
class World:
    sm: object
    fake: FakeTms
    queue: JobQueue
    client: TmsClient
    llm: FakeLlm
    engine: Engine
    pincodes: PincodeService
    key_id: int
    pks: dict[int, int]
    engines: list[Engine] = field(default_factory=list)

    async def start(self, i: int) -> tuple[str, list[str]]:
        r = await self.engine.start_conversation(self.pks[i], source="eval", is_eval=True)
        return r.conversation_id, r.messages

    async def say(self, cid: str, text: str) -> list[str]:
        return (await self.engine.handle_message(cid, text)).messages

    async def conv(self, cid: str) -> Conversation:
        async with self.sm() as s:
            return await s.get(Conversation, cid)

    async def out(self, cid: str) -> list[Message]:
        async with self.sm() as s:
            return list((await s.scalars(select(Message).where(Message.conversation_id == cid,
                                                               Message.direction == "out")
                                         .order_by(Message.id))).all())

    async def templates(self, cid: str) -> list[str | None]:
        return [m.template_id for m in await self.out(cid)]

    async def jobs(self) -> list[Job]:
        async with self.sm() as s:
            return list((await s.scalars(select(Job).order_by(Job.id))).all())

    async def events(self) -> list[Event]:
        async with self.sm() as s:
            return list((await s.scalars(select(Event).order_by(Event.id))).all())

    def pincode_reads(self) -> int:
        return sum(1 for c in self.fake.calls if c.path.startswith("/v1/pincodes/"))

    def writes(self, i: int) -> list[str]:
        return [c.path.rsplit("/", 1)[1] for c in self.fake.writes() if NDRS[i]["awb"] in c.path]


@pytest.fixture
async def make(sessionmaker):
    worlds: list[World] = []

    async def _make(*replies, config: EngineConfig | None = None) -> World:
        clock = FixedClock(NOW)
        fake = FakeTms(clock=clock, api_key=f"fake-playbook-key-{len(worlds)}")
        for n in NDRS.values():
            fake.add_ndr(n)
        key_id = await add_tms_key(sessionmaker, fake.api_key)
        pks = {i: await add_ndr(sessionmaker, key_id, n) for i, n in NDRS.items()}
        client = TmsClient("https://fake.tms", fake.api_key, transport=fake.transport())
        queue = JobQueue(sessionmaker, client_for=lambda _k: client, config=FAST)
        pincodes = PincodeService(lambda _k: client, queue.limiter, ttl_s=3600, clock=clock, retry_delay_s=0.0)
        llm = FakeLlm(*replies)
        engine = Engine(sessionmaker, queue, Agent(llm), config or EngineConfig(), clock=clock, pincodes=pincodes)
        w = World(sessionmaker, fake, queue, client, llm, engine, pincodes, key_id, pks, [engine])
        worlds.append(w)
        return w

    yield _make
    for w in worlds:
        for e in w.engines:
            await e.stop()
        await w.queue.stop()
        await w.client.aclose()


# --- ADDRESS_ISSUE ------------------------------------------------------------------------------


async def test_address_is_checked_read_back_written_then_booked(make):
    w = await make(STAGE_ADDRESS, CONFIRM)
    cid, opener = await w.start(1)
    assert (await w.templates(cid)) == ["opener.ADDRESS_ISSUE.en"] and "Kavya" in opener[0]
    readback = await w.say(cid, GOLD)
    assert w.pincode_reads() == 1
    assert "Flat 302, Shanti Apartments, Sector 21" in readback[0] and "560038" in readback[0]
    assert "Bengaluru" in readback[0]
    booked = await w.say(cid, "Yes, correct")
    assert (await w.templates(cid))[-1] == "booked_address.en" and "Booked" in booked[0] and "560038" in booked[0]
    assert w.writes(1) == ["address", "reattempt"]
    assert w.fake.timeline("DLVP000001") == ["DELIVERY_FAILED", "ADDRESS_UPDATED", "REATTEMPT_SCHEDULED"]
    assert w.fake.shipments["DLVP000001"]["address"] == {
        "line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM", "city": "Bengaluru",
        "pincode": "560038"}
    conv = await w.conv(cid)
    assert conv.state == "booked" and conv.outcome == "rescue_booked"


async def test_the_address_never_reaches_the_model_or_the_events(make):
    w = await make(STAGE_ADDRESS, CONFIRM, said("Anything else?"))
    cid, _ = await w.start(1)
    await w.say(cid, GOLD)
    await w.say(cid, "Yes")
    await w.say(cid, "thanks")  # this turn's history holds the read-back and "Booked" with the address
    sent = json.dumps(w.llm.requests, ensure_ascii=False)
    for secret in ("Kavya", "Sharma", "302", "560038", "Bengaluru"):
        assert secret not in sent
    assert "[PIN1]" in sent and "[CITY]" in sent
    timeline = json.dumps([e.data for e in await w.events()], ensure_ascii=False)
    for secret in ("Kavya", "Shanti", "560038", "SBI ATM", "9700000001"):
        assert secret not in timeline
    checks = [e.data for e in await w.events() if e.type == "pincode_checked"]
    assert checks == [{"valid": True, "serviceable": True, "cached": False}]


async def test_a_five_digit_pincode_is_asked_again_then_the_right_one_is_booked(make):
    """Gold must_reject_pincode: 5 digits, then 'Sorry, 226010 hai', then yes."""
    w = await make(said(None, call("stage_address", line1=LINE1, landmark="Reliance Fresh", pincode="[PIN1]")),
                   said(None, call("stage_address", line1=LINE1, landmark="Reliance Fresh", pincode="[PIN2]")),
                   CONFIRM)
    cid, _ = await w.start(2)
    ask = await w.say(cid, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, Reliance Fresh ke paas, "
                           "pincode 22601")
    assert (await w.templates(cid))[-1] == "ask_pincode_again.hinglish" and "22601" in ask[0]
    assert w.pincode_reads() == 0  # wrong length: no TMS call
    await w.say(cid, "Sorry, 226010 hai")
    assert (await w.templates(cid))[-1] == "readback.address.hinglish"
    await w.say(cid, "Haan sahi hai")
    assert (await w.templates(cid))[-1] == "booked_address.hinglish"
    assert w.fake.shipments["DLVP000002"]["address"]["pincode"] == "226010"
    assert w.writes(2) == ["address", "reattempt"]


async def test_a_customer_who_insists_on_an_unserviceable_pincode_goes_to_the_desk(make):
    stage = said(None, call("stage_address", line1=LINE1, landmark="SBI ATM", pincode="[PIN1]"))
    again = said(None, call("stage_address", line1=LINE1, landmark="SBI ATM", pincode="[PIN2]"))
    w = await make(stage, again)
    cid, _ = await w.start(1)
    await w.say(cid, GOLD.replace("560038", "999999"))
    assert (await w.templates(cid))[-1] == "pincode_not_serviceable.en"
    out = await w.say(cid, "Deliver to 123456 then")
    assert (await w.templates(cid))[-1] == "pincode_not_serviceable_desk.en" and "123456" in out[0]
    conv = await w.conv(cid)
    assert conv.state == "desk" and conv.desk_reason == "not_serviceable"
    assert await w.jobs() == []  # nothing was written


async def test_a_pincode_that_stops_being_served_before_the_write_goes_to_the_desk_and_fixes_the_cache(make):
    w = await make(STAGE_ADDRESS, CONFIRM)
    cid, _ = await w.start(1)
    await w.say(cid, GOLD)  # checked: served, cached
    w.fake.pincodes = PincodeTable(not_served={"560038"})  # the TMS stops serving it within the TTL
    out = await w.say(cid, "Yes")
    assert (await w.templates(cid))[-1] == "pincode_not_serviceable_desk.en" and "560038" in out[0]
    assert w.writes(1) == ["address"]  # the re-attempt was cancelled, never sent
    jobs = await w.jobs()
    assert [(j.action, j.status) for j in jobs] == [("address", "failed"), ("reattempt", "cancelled")]
    assert (await w.conv(cid)).desk_reason == "not_serviceable"
    again = await w.pincodes.check(w.key_id, "560038")
    assert again.cached and not again.serviceable


async def test_a_lost_reply_on_the_address_write_still_one_update_and_booked(make):
    w = await make(STAGE_ADDRESS, CONFIRM)
    w.fake.inject("lost", path_contains="/address")
    cid, _ = await w.start(1)
    await w.say(cid, GOLD)
    await w.say(cid, "Yes")
    assert (await w.templates(cid))[-1] == "booked_address.en"
    assert w.fake.timeline("DLVP000001").count("ADDRESS_UPDATED") == 1


# --- COD_NOT_READY -------------------------------------------------------------------------------


async def test_pay_online_sends_the_payment_link_after_the_booking(make):
    w = await make(said(None, call("stage_prepaid")), CONFIRM)
    cid, opener = await w.start(3)
    assert (await w.templates(cid)) == ["opener.COD_NOT_READY.en"]
    await w.say(cid, "Send me a UPI link")
    assert (await w.templates(cid))[-1] == "readback.prepaid.en"
    out = await w.say(cid, "yes")
    assert (await w.templates(cid))[-1] == "booked_prepaid.en"
    assert "https://pay.dellivery.example/DLVP000003" in out[0] and "1,299" in out[0]
    assert w.writes(3) == ["payment-mode", "reattempt"]
    assert w.fake.timeline("DLVP000003") == ["DELIVERY_FAILED", "PAYMENT_LINK_SENT", "REATTEMPT_SCHEDULED"]
    # the model's copy of that message has no link
    last = (await w.out(cid))[-1]
    assert "pay.dellivery" not in last.safe_text and "[PAYMENT_LINK]" in last.safe_text


async def test_the_payment_link_reaches_the_customer_even_when_the_reattempt_fails(make):
    w = await make(said(None, call("stage_prepaid")), CONFIRM)
    w.fake.inject("500", "500", "500", "500", path_contains="/reattempt")
    cid, _ = await w.start(3)
    await w.say(cid, "UPI link please")
    out = await w.say(cid, "yes")
    assert (await w.templates(cid))[-1] == "payment_link_holding.en"
    assert "https://pay.dellivery.example/DLVP000003" in out[0]
    assert (await w.conv(cid)).state == "desk"


# --- CUSTOMER_REFUSED ----------------------------------------------------------------------------


async def test_a_refusal_is_read_back_and_returned_and_nothing_is_booked_after(make):
    w = await make(said(None, call("stage_rto", reason="never_ordered")), CONFIRM,
                   said(None, call("stage_reattempt", day_offset=1, slot="morning")))
    cid, _ = await w.start(4)
    assert (await w.templates(cid)) == ["opener.CUSTOMER_REFUSED.en"]
    await w.say(cid, "I never ordered this. Cancel it.")
    assert (await w.templates(cid))[-1] == "readback.rto.en"
    out = await w.say(cid, "Yes, correct")
    assert (await w.templates(cid))[-1] == "rto_confirmed.en" and "Wakefit" in out[0]
    conv = await w.conv(cid)
    assert conv.state == "returned" and conv.outcome == "rto_confirmed" and conv.resolved_at is not None
    assert w.fake.timeline("DLVP000004") == ["DELIVERY_FAILED", "RTO_CONFIRMED"]
    # the real TMS would accept a re-attempt after an RTO: we must not send one (TMS-10)
    await w.say(cid, "Actually deliver it tomorrow morning")
    assert (await w.templates(cid))[-1] == "desk_handoff.en" and (await w.conv(cid)).desk_reason == "change_after_write"
    assert w.writes(4) == ["rto"]


async def test_a_new_conversation_after_a_return_does_not_ask_again(make):
    w = await make(said(None, call("stage_rto", reason="not_wanted")), CONFIRM)
    cid, _ = await w.start(4)
    await w.say(cid, "I don't want it")
    await w.say(cid, "yes")
    cid2, opener = await w.start(4)
    assert (await w.templates(cid2)) == ["rto_confirmed.en"] and (await w.conv(cid2)).state == "returned"


# --- abuse -----------------------------------------------------------------------------------------


async def test_abuse_gets_a_polite_close_with_the_ops_contact_and_no_write(make):
    w = await make(said(None, call("hand_to_desk", reason="abusive")),
                   config=EngineConfig(ops_contact="ops@example.test"))
    cid, _ = await w.start(5)
    out = await w.say(cid, "you people are useless idiots")
    assert (await w.templates(cid))[-1] == "close_polite.en" and "ops@example.test" in out[0]
    assert (await w.conv(cid)).state == "desk" and await w.jobs() == []
