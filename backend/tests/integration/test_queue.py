"""T8: the TMS job queue against the fake TMS with injected failures (TMS-02..07, EVAL-05).

Timings are scaled down (backoff in milliseconds); the rules are the real ones.
"""

import asyncio
from dataclasses import dataclass

import pytest
from sqlalchemy import select

from app.clock import FixedClock
from app.models import Event, Job
from app.tms.client import TmsClient
from app.tms.fake import FakeTms
from app.tms.queue import JobQueue, QueueConfig
from tests.conftest import ist
from tests.integration.conftest import add_ndr, add_tms_key

pytestmark = pytest.mark.integration

TMS_NOW = ist(2026, 12, 22, 10, 0)  # the fake TMS's "today": Tuesday, window 22..25 Dec
FAST = QueueConfig(backoff_base_s=0.01, backoff_cap_s=0.05, jitter_s=0.0, max_retry_after_s=0.05, idle_poll_s=0.05)
WAIT = 10.0
THU_MORNING = {"date": "2026-12-24", "slot": "morning"}


def ndr(i: int) -> dict:
    return {
        "ndr_id": f"NDRQ{i:05d}",
        "awb": f"DLVQ{i:06d}",
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1,
        "attempted_at": "2026-12-21T10:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 399,
        "customer": {"name": "Test Person", "phone": f"90000000{i:02d}", "preferred_language": None},
        "address": {"line1": "1, Test Road", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
    }


@dataclass
class Ctx:
    fake: FakeTms
    queue: JobQueue
    client: TmsClient
    key_id: int
    ndr_pks: dict[int, int]
    sm: object

    async def write(self, i: int, action: str = "reattempt", payload: dict | None = None,
                    depends_on: int | None = None) -> int:
        n = ndr(i)
        return await self.queue.enqueue_write(
            tms_key_id=self.key_id, action=action, awb=n["awb"], ndr_id=n["ndr_id"],
            ndr_pk=self.ndr_pks[i], payload=payload if payload is not None else (THU_MORNING if action == "reattempt" else {}),
            depends_on=depends_on,
        )

    async def chain(self, i: int, parent_action: str, parent_payload: dict) -> tuple[int, int]:
        parent = await self.write(i, parent_action, parent_payload)
        return parent, await self.write(i, "reattempt", THU_MORNING, depends_on=parent)

    def posts(self, i: int) -> list:
        return [c for c in self.fake.writes() if ndr(i)["awb"] in c.path]


async def make_ctx(sm, autostart: bool = True) -> Ctx:
    fake = FakeTms(clock=FixedClock(TMS_NOW))
    for i in range(1, 5):
        fake.add_ndr(ndr(i))
    key_id = await add_tms_key(sm, fake.api_key)
    pks = {i: await add_ndr(sm, key_id, ndr(i)) for i in range(1, 5)}
    client = TmsClient("https://fake.tms", fake.api_key, transport=fake.transport())
    queue = JobQueue(sm, client_for=lambda _k: client, config=FAST, autostart=autostart)
    return Ctx(fake, queue, client, key_id, pks, sm)


@pytest.fixture
async def ctx(sessionmaker):
    c = await make_ctx(sessionmaker)
    yield c
    await c.queue.stop()
    await c.client.aclose()


@pytest.fixture
async def paused_ctx(sessionmaker):
    c = await make_ctx(sessionmaker, autostart=False)
    yield c
    await c.queue.stop()
    await c.client.aclose()


# --- happy path and idempotency ---------------------------------------------------


async def test_happy_path_books_once_and_logs_events(ctx):
    job_id = await ctx.write(1)
    job = await ctx.queue.wait_for(job_id, WAIT)
    assert job.status == "done" and job.attempts == 1
    assert job.idempotency_key == "NDRQ00001:reattempt"
    assert job.result["data"]["next_attempt"] == THU_MORNING
    assert ctx.fake.bookings("DLVQ000001") == 1
    async with ctx.sm() as s:
        types = (await s.scalars(select(Event.type).where(Event.ndr_pk == ctx.ndr_pks[1]).order_by(Event.id))).all()
    assert types == ["job_queued", "tms_request", "tms_response"]


async def test_second_confirm_returns_the_same_job(ctx):
    first = await ctx.write(1)
    second = await ctx.write(1)
    assert first == second
    await ctx.queue.wait_for(first, WAIT)
    assert ctx.fake.bookings("DLVQ000001") == 1


async def test_lost_response_still_exactly_one_booking(ctx):
    """The write lands, the answer is lost; the retry with the same key gets the original back."""
    ctx.fake.inject("lost")
    job = await ctx.queue.wait_for(await ctx.write(1), WAIT)
    assert job.status == "done" and job.attempts == 2
    assert ctx.fake.bookings("DLVQ000001") == 1
    posts = ctx.posts(1)
    assert [p.idempotency_key for p in posts] == ["NDRQ00001:reattempt"] * 2
    assert posts[1].replayed


async def test_500_500_200_books_once_with_the_same_key(ctx):
    ctx.fake.inject("500", "500")
    job = await ctx.queue.wait_for(await ctx.write(1), WAIT)
    assert job.status == "done" and job.attempts == 3
    assert {p.idempotency_key for p in ctx.posts(1)} == {"NDRQ00001:reattempt"}
    assert ctx.fake.bookings("DLVQ000001") == 1


async def test_429_pauses_and_resends_the_same_key(ctx):
    ctx.fake.inject("429", retry_after=20)  # capped to 0.05 s by the test config
    job = await ctx.queue.wait_for(await ctx.write(1), WAIT)
    assert job.status == "done"
    assert job.attempts == 1  # a 429 is not counted as an attempt at the write
    posts = ctx.posts(1)
    assert [p.status for p in posts] == [429, 200]
    assert posts[0].idempotency_key == posts[1].idempotency_key
    async with ctx.sm() as s:
        assert await s.scalar(select(Event.id).where(Event.type == "tms_rate_limited")) is not None


# --- rejections and verification ----------------------------------------------------


async def test_422_is_never_retried_and_can_be_rewritten_with_the_same_key(ctx):
    job_id = await ctx.write(1, payload={"date": "2026-12-27", "slot": "morning"})  # Sunday
    job = await ctx.queue.wait_for(job_id, WAIT)
    assert job.status == "failed" and job.last_error == "rejected"
    assert job.result["code"] == "BAD_DATE" and job.result["status"] == 422
    assert len(ctx.posts(1)) == 1  # never retried

    await ctx.queue.rewrite(job_id, THU_MORNING)  # the next working day, same key
    job = await ctx.queue.wait_for(job_id, WAIT)
    assert job.status == "done" and ctx.fake.bookings("DLVQ000001") == 1
    assert {p.idempotency_key for p in ctx.posts(1)} == {"NDRQ00001:reattempt"}


async def test_rewrite_refuses_jobs_that_did_not_get_a_422(ctx):
    job_id = await ctx.write(1)
    await ctx.queue.wait_for(job_id, WAIT)
    with pytest.raises(ValueError):
        await ctx.queue.rewrite(job_id, THU_MORNING)


async def test_200_with_an_old_booking_is_a_mismatch(ctx):
    """Same key, different body after a success: the TMS answers 200 with the OLD booking."""
    await ctx.client.reattempt("DLVQ000001", "2026-12-23", "evening", idempotency_key="NDRQ00001:reattempt")
    job = await ctx.queue.wait_for(await ctx.write(1), WAIT)
    assert job.status == "failed" and job.last_error == "tms_mismatch"
    assert job.result["data"]["next_attempt"] == {"date": "2026-12-23", "slot": "evening"}


async def test_retries_exhausted_but_the_write_landed_is_done_after_verification(ctx):
    ctx.fake.inject("lost", "500", "500", "500", "500", "500")  # 6 sends, never a readable answer
    job = await ctx.queue.wait_for(await ctx.write(1), WAIT)
    assert job.status == "done" and job.attempts == 6
    assert ctx.fake.bookings("DLVQ000001") == 1
    async with ctx.sm() as s:
        verified = await s.scalar(select(Event).where(Event.type == "tms_verified"))
    assert verified.data["change_present"] is True


async def test_retries_exhausted_and_nothing_landed_fails_as_write_failed(ctx):
    ctx.fake.inject(*["500"] * 6)
    job = await ctx.queue.wait_for(await ctx.write(1), WAIT)
    assert job.status == "failed" and job.last_error == "write_failed"
    assert ctx.fake.bookings("DLVQ000001") == 0


async def test_desk_retry_reuses_the_stored_key(ctx):
    ctx.fake.inject(*["500"] * 6)
    job_id = await ctx.write(1)
    assert (await ctx.queue.wait_for(job_id, WAIT)).status == "failed"
    await ctx.queue.retry_failed(job_id)
    job = await ctx.queue.wait_for(job_id, WAIT)
    assert job.status == "done"
    assert {p.idempotency_key for p in ctx.posts(1)} == {"NDRQ00001:reattempt"}
    assert ctx.fake.bookings("DLVQ000001") == 1


# --- ordering ------------------------------------------------------------------------


async def test_opt_out_waits_for_the_confirmed_booking_of_the_same_ndr(paused_ctx):
    """Decision A: 'haan' then 'STOP' -> the booking lands first, then the opt-out (no 409)."""
    c = paused_ctx
    booking = await c.write(1)
    opt_out = await c.write(1, action="opt-out")
    c.queue.ensure_worker(c.key_id)
    b = await c.queue.wait_for(booking, WAIT)
    o = await c.queue.wait_for(opt_out, WAIT)
    assert b.status == "done" and o.status == "done"
    assert o.depends_on == booking
    assert [p.path.rsplit("/", 1)[1] for p in c.posts(1)] == ["reattempt", "opt-out"]
    shipment = c.fake.shipments["DLVQ000001"]
    assert shipment["next_attempt"] == THU_MORNING and shipment["opted_out"] is True


async def test_opt_out_without_a_pending_write_jumps_ahead_of_other_bookings(paused_ctx):
    c = paused_ctx
    booking_other_ndr = await c.write(2)
    opt_out = await c.write(3, action="opt-out")
    c.queue.ensure_worker(c.key_id)
    await c.queue.wait_for(booking_other_ndr, WAIT)
    o = await c.queue.wait_for(opt_out, WAIT)
    assert o.depends_on is None
    order = [p.path for p in c.fake.writes()]
    assert order == ["/v1/shipments/DLVQ000003/opt-out", "/v1/shipments/DLVQ000002/reattempt"]


async def test_p1_sends_the_earliest_date_first(paused_ctx):
    c = paused_ctx
    later = await c.write(1, payload={"date": "2026-12-25", "slot": "morning"})
    sooner = await c.write(2, payload={"date": "2026-12-23", "slot": "evening"})
    c.queue.ensure_worker(c.key_id)
    await c.queue.wait_for(later, WAIT)
    await c.queue.wait_for(sooner, WAIT)
    assert [p.path for p in c.fake.writes()] == [
        "/v1/shipments/DLVQ000002/reattempt", "/v1/shipments/DLVQ000001/reattempt",
    ]


async def test_write_refused_after_opt_out_is_not_retried(ctx):
    await ctx.client.opt_out("DLVQ000004", idempotency_key="someone-else:opt-out")
    job = await ctx.queue.wait_for(await ctx.write(4), WAIT)
    assert job.status == "failed" and job.result["status"] == 409 and job.result["code"] == "OPTED_OUT"
    assert len(ctx.posts(4)) == 2  # the earlier opt-out + our one refused write


# --- crash recovery and callbacks --------------------------------------------------


async def test_restart_resends_a_sending_job_with_the_same_key(sessionmaker):
    c = await make_ctx(sessionmaker, autostart=False)
    try:
        # A previous process sent the write, the TMS applied it, then the process died.
        await c.client.reattempt("DLVQ000001", "2026-12-24", "morning", idempotency_key="NDRQ00001:reattempt")
        async with c.sm() as s, s.begin():
            s.add(Job(tms_key_id=c.key_id, kind="write", action="reattempt", ndr_pk=c.ndr_pks[1], awb="DLVQ000001",
                      payload=THU_MORNING, idempotency_key="NDRQ00001:reattempt", priority=1, status="sending",
                      attempts=1))
        await c.queue.recover()
        async with c.sm() as s:
            job_id = await s.scalar(select(Job.id).where(Job.idempotency_key == "NDRQ00001:reattempt"))
        job = await c.queue.wait_for(job_id, WAIT)
        assert job.status == "done"
        assert ctx_bookings(c) == 1
        assert {p.idempotency_key for p in c.posts(1)} == {"NDRQ00001:reattempt"}
    finally:
        await c.queue.stop()
        await c.client.aclose()


def ctx_bookings(c: Ctx) -> int:
    return c.fake.bookings("DLVQ000001")


async def test_on_finished_callback_gets_the_result(ctx):
    seen = []

    async def cb(view):
        seen.append((view.id, view.status))

    ctx.queue.on_finished.append(cb)
    job_id = await ctx.write(1)
    await ctx.queue.wait_for(job_id, WAIT)
    assert (job_id, "done") in seen


async def test_a_crashing_send_fails_the_job_instead_of_hanging(ctx):
    job_id = await ctx.write(1, payload={"slot": "morning"})  # no date: a bug in the caller
    job = await ctx.queue.wait_for(job_id, WAIT)
    assert job.status == "failed" and job.last_error == "internal_error"


async def test_wait_for_times_out_with_the_current_state(paused_ctx):
    job_id = await paused_ctx.write(1)  # worker not started
    job = await paused_ctx.queue.wait_for(job_id, 0.1)
    assert job.status == "queued"


async def test_an_idle_worker_stops_and_the_next_job_starts_a_new_one(ctx):
    """One worker per key, polling the database every second, slowed every request once test mode had
    made hundreds of keys. Now a worker with nothing queued stops; the next enqueue starts it again."""
    first = await ctx.write(1)
    assert (await ctx.queue.wait_for(first, WAIT)).status == "done"
    for _ in range(100):
        if ctx.key_id not in ctx.queue._workers:
            break
        await asyncio.sleep(0.02)
    assert ctx.key_id not in ctx.queue._workers, "the idle worker should have stopped"

    second = await ctx.write(2)
    assert (await ctx.queue.wait_for(second, WAIT)).status == "done"
    assert ctx.fake.bookings("DLVQ000001") == 1 and ctx.fake.bookings("DLVQ000002") == 1


# --- Phase 2: address / payment-mode before the re-attempt, RTO (TMS-07, TMS-09) -----------------

ADDRESS = {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM", "city": "Mumbai",
           "pincode": "560038"}


async def test_address_then_reattempt_lands_in_order(paused_ctx):
    c = paused_ctx
    parent, child = await c.chain(1, "address", ADDRESS)
    c.queue.ensure_worker(c.key_id)
    tail = await c.queue.wait_for(child, WAIT)
    head = await c.queue.get(parent)
    assert head.status == "done" and tail.status == "done" and tail.depends_on == parent
    assert head.idempotency_key == "NDRQ00001:address"
    assert c.fake.timeline("DLVQ000001") == ["DELIVERY_FAILED", "ADDRESS_UPDATED", "REATTEMPT_SCHEDULED"]
    assert c.fake.shipments["DLVQ000001"]["address"] == ADDRESS


async def test_lost_reply_on_the_address_still_one_update_and_the_reattempt_runs(ctx):
    ctx.fake.inject("lost", path_contains="/address")
    parent, child = await ctx.chain(1, "address", ADDRESS)
    tail = await ctx.queue.wait_for(child, WAIT)
    assert tail.status == "done" and (await ctx.queue.get(parent)).attempts == 2
    assert ctx.fake.timeline("DLVQ000001").count("ADDRESS_UPDATED") == 1
    assert ctx.fake.bookings("DLVQ000001") == 1


@pytest.mark.parametrize("pincode, code", [("999999", "NOT_SERVICEABLE"), ("56003", "BAD_PINCODE")])
async def test_a_refused_address_cancels_the_reattempt_which_is_never_sent(ctx, pincode, code):
    parent, child = await ctx.chain(1, "address", {**ADDRESS, "pincode": pincode})
    tail = await ctx.queue.wait_for(child, WAIT)
    head = await ctx.queue.get(parent)
    assert head.status == "failed" and head.result["code"] == code
    assert tail.status == "cancelled" and tail.last_error == "parent_failed"
    assert [p.path.rsplit("/", 1)[1] for p in ctx.posts(1)] == ["address"]
    assert ctx.fake.bookings("DLVQ000001") == 0
    async with ctx.sm() as s:
        types = (await s.scalars(select(Event.type).where(Event.ndr_pk == ctx.ndr_pks[1]))).all()
    assert "job_cancelled" in types


async def test_payment_mode_strictly_before_the_reattempt_even_with_a_500(ctx):
    ctx.fake.inject("500", path_contains="/payment-mode")
    parent, child = await ctx.chain(2, "payment-mode", {"mode": "prepaid"})
    tail = await ctx.queue.wait_for(child, WAIT)
    head = await ctx.queue.get(parent)
    assert head.status == "done" and tail.status == "done"
    assert head.result["data"]["payment_link"] == "https://pay.dellivery.example/DLVQ000002"
    assert [p.path.rsplit("/", 1)[1] for p in ctx.posts(2)] == ["payment-mode", "payment-mode", "reattempt"]


async def test_stop_mid_chain_lands_the_chain_then_the_opt_out(paused_ctx):
    c = paused_ctx
    parent, child = await c.chain(1, "address", ADDRESS)
    opt_out = await c.write(1, action="opt-out")
    c.queue.ensure_worker(c.key_id)
    o = await c.queue.wait_for(opt_out, WAIT)
    assert o.status == "done" and o.depends_on == child  # waits for the chain's last write
    assert [p.path.rsplit("/", 1)[1] for p in c.posts(1)] == ["address", "reattempt", "opt-out"]


async def test_an_opt_out_is_never_cancelled_when_the_chain_fails(paused_ctx):
    c = paused_ctx
    parent, child = await c.chain(1, "address", {**ADDRESS, "pincode": "999999"})
    opt_out = await c.write(1, action="opt-out")
    c.queue.ensure_worker(c.key_id)
    o = await c.queue.wait_for(opt_out, WAIT)
    assert o.status == "done" and (await c.queue.get(child)).status == "cancelled"
    assert [p.path.rsplit("/", 1)[1] for p in c.posts(1)] == ["address", "opt-out"]


async def test_rto_is_one_write_and_is_checked(ctx):
    job = await ctx.queue.wait_for(await ctx.write(3, "rto", {"reason": "never_ordered"}), WAIT)
    assert job.status == "done" and job.idempotency_key == "NDRQ00003:rto"
    assert ctx.fake.timeline("DLVQ000003") == ["DELIVERY_FAILED", "RTO_CONFIRMED"]


@pytest.mark.parametrize(
    "action, request_, data, ok",
    [
        ("address", ADDRESS, {"address": ADDRESS}, True),
        ("address", ADDRESS, {"address": {**ADDRESS, "pincode": "560037"}}, False),
        ("payment-mode", {"mode": "prepaid"}, {"payment_mode": "PREPAID_PENDING", "payment_link": "https://x"}, True),
        ("payment-mode", {"mode": "prepaid"}, {"payment_mode": "PREPAID_PENDING", "payment_link": None}, False),
        ("payment-mode", {"mode": "prepaid"}, {"payment_mode": "COD", "payment_link": "https://x"}, False),
        ("rto", {"reason": "x"}, {"status": "RTO_CONFIRMED"}, True),
        ("rto", {"reason": "x"}, {"status": "NDR"}, False),
    ],
)
def test_every_write_type_is_checked_against_its_request(action, request_, data, ok):
    from app.tms.queue import matches_request
    assert matches_request(action, request_, data) is ok


def test_a_shipment_read_without_the_link_still_verifies_a_payment_mode_write():
    from app.tms.queue import matches_request
    assert matches_request("payment-mode", {"mode": "prepaid"}, {"payment_mode": "PREPAID_PENDING"}, verifying=True)
