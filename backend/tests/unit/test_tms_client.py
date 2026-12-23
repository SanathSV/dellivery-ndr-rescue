"""T7: TMS client outcome mapping (TMS-01)."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.tms.client import Outcome, TmsClient, parse_retry_after

BASE = "https://tms.example"
SECRET = "tms_secret_value_123"


def client_for(handler) -> TmsClient:
    return TmsClient(BASE, SECRET, transport=httpx.MockTransport(handler))


def respond(status: int, body=None, headers=None, text=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if text is not None:
            return httpx.Response(status, text=text, headers=headers)
        return httpx.Response(status, json=body, headers=headers)

    return handler


def raises(exc_type):
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_type("boom", request=request)

    return handler


async def test_ok_with_json():
    async with client_for(respond(200, {"awb": "A1", "status": "REATTEMPT_SCHEDULED"})) as c:
        r = await c.reattempt("A1", "2026-12-24", "morning", idempotency_key="N1:reattempt")
    assert r.outcome is Outcome.OK and r.ok and r.data["awb"] == "A1"


async def test_unreadable_2xx_is_transient():
    async with client_for(respond(200, text="<html>oops</html>")) as c:
        r = await c.get_shipment("A1")
    assert r.outcome is Outcome.TRANSIENT


@pytest.mark.parametrize(
    "status, code",
    [(422, "BAD_DATE"), (422, "NOT_SERVICEABLE"), (404, "NOT_FOUND"), (401, "UNAUTHORIZED")],
)
async def test_4xx_is_rejected_with_code(status, code):
    body = {"error": {"code": code, "message": "nope"}}
    async with client_for(respond(status, body)) as c:
        r = await c.reattempt("A1", "2026-12-27", "morning", idempotency_key="k")
    assert r.outcome is Outcome.REJECTED and r.code == code and r.message == "nope" and r.status == status


async def test_4xx_without_body_still_has_a_code():
    async with client_for(respond(400, text="bad")) as c:
        r = await c.get_shipment("A1")
    assert r.outcome is Outcome.REJECTED and r.code == "HTTP_400"


async def test_429_with_seconds():
    async with client_for(respond(429, {"error": {"code": "RATE_LIMITED"}}, {"Retry-After": "20"})) as c:
        r = await c.get_shipment("A1")
    assert r.outcome is Outcome.RATE_LIMITED and r.retry_after_s == 20.0


async def test_429_without_header():
    async with client_for(respond(429, {})) as c:
        r = await c.get_shipment("A1")
    assert r.outcome is Outcome.RATE_LIMITED and r.retry_after_s is None


def test_retry_after_http_date():
    now = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)
    header = format_datetime(now + timedelta(seconds=30), usegmt=True)
    assert parse_retry_after(header, now=now) == pytest.approx(30.0)
    assert parse_retry_after("garbage") is None
    assert parse_retry_after("-5") == 0.0


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_is_transient(status):
    async with client_for(respond(status, {"error": {"code": "INTERNAL", "message": "Upstream timeout"}})) as c:
        r = await c.reattempt("A1", "2026-12-24", "morning", idempotency_key="k")
    assert r.outcome is Outcome.TRANSIENT and r.status == status


@pytest.mark.parametrize("exc", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError])
async def test_network_failures_are_transient(exc):
    async with client_for(raises(exc)) as c:
        r = await c.opt_out("A1", idempotency_key="N1:opt-out")
    assert r.outcome is Outcome.TRANSIENT and r.status is None


async def test_headers_paths_and_bodies():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    async with client_for(handler) as c:
        await c.reattempt("DLV/1 2", "2026-12-24", "evening", "note", idempotency_key="NDR1:reattempt")
        await c.get_ndr_by_awb("DLV1")
        await c.list_ndrs(status="closed", page=3, per_page=50)

    write, read, page = seen
    assert write.method == "POST"
    assert write.url.raw_path == b"/v1/shipments/DLV%2F1%202/reattempt"
    assert write.headers["Authorization"] == f"Bearer {SECRET}"
    assert write.headers["Idempotency-Key"] == "NDR1:reattempt"
    assert write.read() == b'{"date":"2026-12-24","slot":"evening","note":"note"}'
    assert "Idempotency-Key" not in read.headers
    assert read.url.params["awb"] == "DLV1"
    assert dict(page.url.params) == {"status": "closed", "page": "3", "per_page": "50"}


async def test_writes_require_an_idempotency_key():
    async with client_for(respond(200, {})) as c:
        with pytest.raises(TypeError):
            await c.reattempt("A1", "2026-12-24", "morning")  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            await c.opt_out("A1")  # type: ignore[call-arg]


async def test_repr_hides_the_key():
    c = client_for(respond(200, {}))
    assert SECRET not in repr(c)
    await c.aclose()
