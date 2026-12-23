"""T6: the fake TMS reproduces the sandbox behaviour in spec Appendix A, plus fault injection."""

import pytest

from app.clock import FixedClock
from app.tms.client import Outcome, TmsClient
from app.tms.fake import FakeTms
from tests.conftest import ist

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday; window 22..25 Dec, Sunday 27 closed
KEY = "NDRT00001:reattempt"


def ndr(i: int = 1) -> dict:
    return {
        "ndr_id": f"NDRT{i:05d}",
        "awb": f"DLVT{i:06d}",
        "brand": "Wakefit",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "Phone switched off, no answer at door",
        "attempt_no": 1,
        "attempted_at": "2026-12-21T10:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 399,
        "customer": {"name": "Test Person", "phone": "9000000001", "preferred_language": None},
        "address": {"line1": "1, Test Road", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
    }


@pytest.fixture
def fake() -> FakeTms:
    f = FakeTms(clock=FixedClock(NOW))
    for i in range(1, 4):
        f.add_ndr(ndr(i))
    return f


@pytest.fixture
async def client(fake):
    c = TmsClient("https://fake.tms", fake.api_key, transport=fake.transport())
    yield c
    await c.aclose()


async def test_reattempt_books_once_and_closes_the_ndr(fake, client):
    r = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert r.ok and r.data["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
    assert r.data["status"] == "REATTEMPT_SCHEDULED"
    assert fake.bookings("DLVT000001") == 1
    open_ids = [n["ndr_id"] for n in (await client.list_ndrs("open")).data["data"]]
    assert "NDRT00001" not in open_ids
    closed = (await client.list_ndrs("closed")).data
    assert closed["total"] == 1


async def test_same_key_replays_the_original(fake, client):
    first = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    again = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert again.data == first.data
    assert fake.bookings("DLVT000001") == 1
    assert fake.calls[-1].replayed


async def test_same_key_different_body_returns_old_booking_and_ignores_the_change(fake, client):
    await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    changed = await client.reattempt("DLVT000001", "2026-12-25", "evening", idempotency_key=KEY)
    assert changed.ok  # a 200 ...
    assert changed.data["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}  # ... with the OLD booking
    shipment = (await client.get_shipment("DLVT000001")).data
    assert shipment["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
    assert fake.bookings("DLVT000001") == 1


async def test_new_key_books_a_second_time(fake, client):
    await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    await client.reattempt("DLVT000001", "2026-12-25", "evening", idempotency_key="another-key")
    assert fake.bookings("DLVT000001") == 2  # the double booking R1 exists to prevent
    shipment = (await client.get_shipment("DLVT000001")).data
    assert shipment["next_attempt"] == {"date": "2026-12-25", "slot": "evening"}


async def test_422_is_not_stored_under_the_key(fake, client):
    sunday = await client.reattempt("DLVT000001", "2026-12-27", "morning", idempotency_key=KEY)
    assert sunday.outcome is Outcome.REJECTED and sunday.code == "BAD_DATE"
    assert sunday.message == "date must be between 2026-12-22 and 2026-12-25"
    fixed = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert fixed.ok and fake.bookings("DLVT000001") == 1


@pytest.mark.parametrize(
    "date_, slot, code",
    [("2026-12-21", "morning", "BAD_DATE"), ("2026-12-26", "morning", "BAD_DATE"),
     ("not-a-date", "morning", "BAD_DATE"), ("2026-12-24", "night", "BAD_SLOT")],
)
async def test_rejections(client, date_, slot, code):
    r = await client.reattempt("DLVT000001", date_, slot, idempotency_key=KEY)
    assert r.outcome is Outcome.REJECTED and r.code == code


async def test_opt_out_marks_shipment_but_keeps_ndr_open(fake, client):
    r = await client.opt_out("DLVT000002", idempotency_key="NDRT00002:opt-out")
    assert r.ok and r.data["opted_out"] is True and r.data["status"] == "NDR"
    open_ids = [n["ndr_id"] for n in (await client.list_ndrs("open")).data["data"]]
    assert "NDRT00002" in open_ids


async def test_writes_after_opt_out_are_refused_with_409(fake, client):
    await client.opt_out("DLVT000002", idempotency_key="NDRT00002:opt-out")
    r = await client.reattempt("DLVT000002", "2026-12-24", "morning", idempotency_key="NDRT00002:reattempt")
    assert r.outcome is Outcome.REJECTED and r.status == 409 and r.code == "OPTED_OUT"
    assert fake.bookings("DLVT000002") == 0
    again = await client.opt_out("DLVT000002", idempotency_key="another-opt-out-key")
    assert again.ok and again.data["opted_out"] is True


async def test_unknown_awb_and_bad_key(fake):
    async with TmsClient("https://fake.tms", fake.api_key, transport=fake.transport()) as c:
        r = await c.reattempt("NOPE", "2026-12-24", "morning", idempotency_key="k")
        assert r.outcome is Outcome.REJECTED and r.code == "NOT_FOUND"
    async with TmsClient("https://fake.tms", "wrong", transport=fake.transport()) as c:
        r = await c.get_shipment("DLVT000001")
        assert r.outcome is Outcome.REJECTED and r.code == "UNAUTHORIZED"


async def test_feed_pagination_and_awb_lookup(fake, client):
    page1 = (await client.list_ndrs("open", page=1, per_page=2)).data
    assert page1["total"] == 3 and page1["next_page"] == 2 and len(page1["data"]) == 2
    page2 = (await client.list_ndrs("open", page=2, per_page=2)).data
    assert page2["next_page"] is None and [n["ndr_id"] for n in page2["data"]] == ["NDRT00003"]
    one = (await client.get_ndr_by_awb("DLVT000002")).data
    assert one["total"] == 1 and one["data"][0]["ndr_id"] == "NDRT00002"
    none = (await client.get_ndr_by_awb("NOPE")).data
    assert none["data"] == [] and none["total"] == 0


async def test_unimplemented_endpoint_is_loud(client):
    with pytest.raises(NotImplementedError):
        await client.rto("DLVT000001", "refused", idempotency_key="NDRT00001:rto")


# --- fault injection (EVAL-05) ---------------------------------------------------


async def test_fault_500_applies_nothing(fake, client):
    fake.inject("500")
    r = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert r.outcome is Outcome.TRANSIENT and fake.bookings("DLVT000001") == 0


async def test_fault_timeout_applies_nothing(fake, client):
    fake.inject("timeout")
    r = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert r.outcome is Outcome.TRANSIENT and fake.bookings("DLVT000001") == 0


async def test_fault_lost_applies_the_write_and_a_same_key_retry_is_safe(fake, client):
    fake.inject("lost")
    r = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert r.outcome is Outcome.TRANSIENT  # we never saw the answer ...
    assert fake.bookings("DLVT000001") == 1  # ... but the booking happened
    retry = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert retry.ok and retry.data["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
    assert fake.bookings("DLVT000001") == 1  # still exactly one


async def test_fault_429_has_retry_after_and_applies_nothing(fake, client):
    fake.inject("429", retry_after=7)
    r = await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)
    assert r.outcome is Outcome.RATE_LIMITED and r.retry_after_s == 7.0
    assert fake.bookings("DLVT000001") == 0


async def test_faults_are_consumed_in_order_and_filtered(fake, client):
    fake.inject("500", "connect", path_contains="/reattempt")
    assert (await client.get_shipment("DLVT000001")).ok  # GET not matched
    assert (await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)).status == 500
    assert (await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)).status is None
    assert (await client.reattempt("DLVT000001", "2026-12-24", "morning", idempotency_key=KEY)).ok
    assert fake.faults == []


async def test_calls_are_recorded_without_the_api_key(fake, client):
    await client.reattempt("DLVT000001", "2026-12-24", "morning", "n", idempotency_key=KEY)
    rec = fake.writes()[-1]
    assert rec.idempotency_key == KEY and rec.body == {"date": "2026-12-24", "slot": "morning", "note": "n"}
    assert fake.api_key not in repr(rec)
