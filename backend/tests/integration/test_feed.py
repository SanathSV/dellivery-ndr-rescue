"""Phase 3 T7: reading the NDR feed page by page (INT-01, INT-02) with the fake TMS and Postgres.

The live check (every page of a real sandbox tenant, no 429) is a separate manual step (PHASE_03 §11.5).
"""

import httpx
import pytest
from sqlalchemy import func, select

from app.clock import FixedClock
from app.intake.feed import FeedReader, FeedUnavailable
from app.limiter import SlidingWindowLimiter
from app.models import Event, Ndr
from app.tms.client import TmsClient
from app.tms.fake import FakeTms
from tests.conftest import ist
from tests.integration.conftest import add_tms_key

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)


def ndr(i: int) -> dict:
    return {
        "ndr_id": f"NDRF{i:05d}", "awb": f"DLVF{i:06d}", "brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z", "payment_mode": "COD", "cod_amount": 399,
        "customer": {"name": "Test", "phone": f"97{i:08d}", "preferred_language": "en"},
        "address": {"line1": "Flat 1", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "S", "name": "Face wash", "qty": 1}],
    }


class Sleeps:
    def __init__(self):
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


async def reader(sm, fake: FakeTms, *, transport=None, pending=None, **kw):
    key_id = await add_tms_key(sm, fake.api_key)
    client = TmsClient("https://fake.tms", fake.api_key, transport=transport or fake.transport())
    sleeps = Sleeps()

    async def no_writes() -> int:
        return 0

    r = FeedReader(sm, key_id, client, SlidingWindowLimiter(1000), pending or no_writes, per_page=50,
                   clock=FixedClock(NOW), sleep=sleeps, **kw)
    return r, client, sleeps


async def stored(sm, **where) -> int:
    async with sm() as s:
        q = select(func.count(Ndr.id))
        for k, v in where.items():
            q = q.where(getattr(Ndr, k) == v)
        return int(await s.scalar(q))


async def test_full_read_follows_every_page_then_the_tail_finds_new_arrivals(sessionmaker):
    fake = FakeTms(clock=FixedClock(NOW), api_key="feed-key-1")
    for i in range(120):
        fake.add_ndr(ndr(i))
    r, client, _ = await reader(sessionmaker, fake)
    try:
        assert await r.full_read() == (3, 120, 120)
        assert r.first_read_done.is_set() and r.last_full_read_started_at == NOW
        assert await stored(sessionmaker) == 120 and await stored(sessionmaker, new_arrival=True) == 0
        assert [c.path for c in fake.calls] == ["/v1/ndr"] * 3

        told: list[int] = []
        r.on_new = told.append  # the desk's live list
        fake.add_ndr(ndr(500))  # a new NDR is added at the end of the feed
        assert await r.tail_poll() == 1 and told == [1]
        assert await stored(sessionmaker, new_arrival=True) == 1
        assert await r.tail_poll() == 0 and told == [1]  # stored once, by ndr_id; nothing new to tell
        assert await stored(sessionmaker) == 121
        async with sessionmaker() as s:
            done = (await s.scalars(select(Event).where(Event.type == "feed_read_done"))).all()
        assert [e.data["kind"] for e in done] == ["full", "tail"] and r.stats.rate_limited == 0
    finally:
        await client.aclose()


async def test_ndrs_a_page_shift_skipped_are_caught_by_the_next_full_read(sessionmaker):
    fake = FakeTms(clock=FixedClock(NOW), api_key="feed-key-2")
    for i in range(120):
        fake.add_ndr(ndr(i))

    async def shifting(request: httpx.Request) -> httpx.Response:
        response = await fake.handler(request)
        if request.url.params.get("page") == "1" and not fake.closed:
            fake.closed.update(n["ndr_id"] for n in fake.feed[:10])  # 10 writes land mid-read
        return response

    r, client, _ = await reader(sessionmaker, fake, transport=httpx.MockTransport(shifting))
    try:
        pages, rows, _ = await r.full_read()
        assert rows == 110 and await stored(sessionmaker) == 110  # rows 50..59 moved to page 1 after it was read
        await r.full_read()
        assert await stored(sessionmaker) == 120  # nothing lost
        assert await stored(sessionmaker, new_arrival=True) == 0  # skipped by a shift: backlog, not new
    finally:
        await client.aclose()


async def test_a_429_pauses_the_key_and_a_5xx_is_tried_again(sessionmaker):
    fake = FakeTms(clock=FixedClock(NOW), api_key="feed-key-3")
    for i in range(60):
        fake.add_ndr(ndr(i))
    fake.inject("429", method="GET", path_contains="/v1/ndr", retry_after=1)
    fake.inject("500", method="GET", path_contains="/v1/ndr")
    r, client, sleeps = await reader(sessionmaker, fake)
    try:
        assert (await r.full_read())[1] == 60
        assert r.stats.rate_limited == 1 and r.stats.retries == 2
        assert r.limiter.wait_time() == 0  # the pause is over
    finally:
        await client.aclose()


async def test_a_page_that_keeps_failing_stops_the_read_without_marking_it_done(sessionmaker):
    fake = FakeTms(clock=FixedClock(NOW), api_key="feed-key-4")
    fake.add_ndr(ndr(1))
    fake.inject("500", "500", "500", "500", method="GET", path_contains="/v1/ndr")
    r, client, _ = await reader(sessionmaker, fake)
    try:
        with pytest.raises(FeedUnavailable):
            await r.full_read()
        assert not r.first_read_done.is_set() and r.last_full_read_started_at is None
    finally:
        await client.aclose()


async def test_reads_wait_while_the_key_has_queued_writes(sessionmaker):
    fake = FakeTms(clock=FixedClock(NOW), api_key="feed-key-5")
    fake.add_ndr(ndr(1))
    queued = [2, 1, 0]

    async def pending() -> int:
        return queued.pop(0) if queued else 0

    r, client, sleeps = await reader(sessionmaker, fake, pending=pending)
    try:
        await r.full_read()
        assert sleeps.calls == [1.0, 1.0]  # waited twice, then read
    finally:
        await client.aclose()


async def test_a_wrong_key_is_not_retried(sessionmaker):
    fake = FakeTms(clock=FixedClock(NOW), api_key="feed-key-6")
    key_id = await add_tms_key(sessionmaker, "some-other-key")
    client = TmsClient("https://fake.tms", "some-other-key", transport=fake.transport())

    async def none() -> int:
        return 0

    r = FeedReader(sessionmaker, key_id, client, SlidingWindowLimiter(1000), none, clock=FixedClock(NOW))
    try:
        with pytest.raises(FeedUnavailable, match="401"):
            await r.full_read()
        assert len(fake.calls) == 1
    finally:
        await client.aclose()
