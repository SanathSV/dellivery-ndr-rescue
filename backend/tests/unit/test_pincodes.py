"""Phase 2 T5: pincode checks through the key's limiter, with a TTL cache (PHASE_02 D2, D3)."""

import pytest

from app.clock import FixedClock
from app.limiter import SlidingWindowLimiter
from app.tms.client import TmsClient
from app.tms.fake import FakeTms, PincodeTable
from app.tms.pincodes import ForwardedPincodes, PincodeAnswer, PincodeService
from tests.conftest import ist

NOW = ist(2026, 12, 22, 10, 0)


@pytest.fixture
async def world():
    fake = FakeTms(clock=FixedClock(NOW))
    client = TmsClient("https://fake.tms", fake.api_key, transport=fake.transport())
    limiter = SlidingWindowLimiter(26)
    clock = FixedClock(NOW)

    def service(ttl_s: float = 3600.0) -> PincodeService:
        return PincodeService(lambda _k: client, lambda _k: limiter, ttl_s=ttl_s, clock=clock, retry_delay_s=0.0)

    yield fake, service, clock
    await client.aclose()


def pincode_reads(fake: FakeTms) -> int:
    return sum(1 for c in fake.calls if c.path.startswith("/v1/pincodes/"))


async def test_answers_come_from_the_tms(world):
    fake, service, _ = world
    svc = service()
    assert await svc.check(1, "560038") == PincodeAnswer(True, True)
    assert await svc.check(1, "999999") == PincodeAnswer(True, False)
    assert pincode_reads(fake) == 2


async def test_a_cached_pincode_makes_no_tms_call(world):
    fake, service, _ = world
    svc = service()
    await svc.check(1, "560038")
    again = await svc.check(1, "560038")
    assert again == PincodeAnswer(True, True, cached=True) and pincode_reads(fake) == 1


async def test_the_cache_is_per_tms_key(world):
    fake, service, _ = world
    svc = service()
    await svc.check(1, "560038")
    assert (await svc.check(2, "560038")).cached is False  # another tenant: asked again
    assert pincode_reads(fake) == 2


async def test_the_ttl_expires_and_the_tms_is_asked_again(world):
    fake, service, clock = world
    svc = service(ttl_s=600)
    await svc.check(1, "560038")
    clock.advance(seconds=599)
    assert (await svc.check(1, "560038")).cached
    clock.advance(seconds=2)
    assert not (await svc.check(1, "560038")).cached and pincode_reads(fake) == 2


async def test_ttl_zero_asks_the_tms_every_time(world):
    fake, service, _ = world
    svc = service(ttl_s=0)
    for _ in range(3):
        assert not (await svc.check(1, "560038")).cached
    assert pincode_reads(fake) == 3


async def test_a_bad_format_never_reaches_the_tms(world):
    fake, service, _ = world
    svc = service()
    for pin in ("56003", "5600381", "56O038", ""):
        assert await svc.check(1, pin) == PincodeAnswer(False, False)
    assert pincode_reads(fake) == 0


async def test_native_digits_are_checked_as_ascii(world):
    fake, service, _ = world
    assert await service().check(1, "५६००३८") == PincodeAnswer(True, True)
    assert fake.calls[-1].path == "/v1/pincodes/560038"


async def test_one_5xx_is_retried(world):
    fake, service, _ = world
    fake.inject("500", method="GET", path_contains="/pincodes/")
    assert await service().check(1, "560038") == PincodeAnswer(True, True)
    assert pincode_reads(fake) == 2


async def test_two_5xx_mean_unknown_and_nothing_is_cached(world):
    fake, service, _ = world
    fake.inject("500", "timeout", method="GET", path_contains="/pincodes/")
    svc = service()
    assert await svc.check(1, "560038") is None
    assert (await svc.check(1, "560038")) == PincodeAnswer(True, True)  # next time it asks again


async def test_a_rejected_key_is_unknown_not_an_invalid_pincode(world):
    fake, _, clock = world
    other = TmsClient("https://fake.tms", "not-this-tenants-key", transport=fake.transport())
    svc = PincodeService(lambda _k: other, lambda _k: SlidingWindowLimiter(26), clock=clock, retry_delay_s=0.0)
    assert await svc.check(1, "560038") is None  # 401: say nothing about the pincode
    await other.aclose()


async def test_a_404_from_the_pincode_route_means_invalid(world):
    """The sandbox answers 404 'No such route' for a malformed pincode."""
    from app.tms.client import Outcome, TmsResult

    class Stub:
        async def get_pincode(self, _pin):
            return TmsResult(Outcome.REJECTED, 404, code="NOT_FOUND")

    _, _, clock = world
    svc = PincodeService(lambda _k: Stub(), lambda _k: SlidingWindowLimiter(26), clock=clock, retry_delay_s=0.0)
    assert await svc.check(1, "560038") == PincodeAnswer(False, False)


async def test_a_refused_address_write_flips_a_stale_entry(world):
    """The TMS stopped serving a pincode within the TTL: the write's 422 corrects the cache at once."""
    fake, service, _ = world
    svc = service()
    assert (await svc.check(1, "560038")).serviceable
    svc.record_refusal(1, "560038", "NOT_SERVICEABLE")
    assert await svc.check(1, "560038") == PincodeAnswer(True, False, cached=True)
    svc.record_refusal(1, "411021", "BAD_PINCODE")
    assert await svc.check(1, "411021") == PincodeAnswer(False, False, cached=True)
    svc.record_refusal(1, "110016", "SOMETHING_ELSE")
    assert not (await svc.check(1, "110016")).cached


async def test_a_fake_tms_can_forward_pincode_reads_to_another_tms(world):
    """Test mode: each test conversation's fake TMS asks the real one (here: another fake) through our key."""
    real, service, _ = world
    svc = service()
    fake = FakeTms(clock=FixedClock(NOW), api_key="per-conversation", pincodes=ForwardedPincodes(svc, 1))
    async with TmsClient("https://fake.tms", fake.api_key, transport=fake.transport()) as c:
        r = await c.get_pincode("999999")
        assert r.ok and r.data == {"pincode": "999999", "valid": True, "serviceable": False}
        await c.get_pincode("999999")
    assert pincode_reads(real) == 1  # the second read came from the cache


async def test_the_offline_table_can_be_told_which_pincodes_are_not_served():
    table = PincodeTable(not_served={"560038"})
    assert (await table.lookup("560038"))["serviceable"] is False
    assert (await table.lookup("999999"))["serviceable"] is True
