"""T11: the HTTP adapters, through the real app (TestClient + lifespan), Postgres and a fake TMS.

Contract checks: exact JSON shapes, 404 when the flags are off, unknown AWB → 404, the
judge's key is used for every call of its conversation, and keys never appear in
responses or logs. The model is scripted (tests.fakes.FakeLlm).
"""

import asyncio
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.agent.harness import Agent
from app.clock import FixedClock
from app.config import Settings
from app.main import create_app
from app.tms.fake import FakeTms
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said
from tests.integration.conftest import TABLES

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
JUDGE_KEY, OUR_KEY = "judge-key-0123456789", "our-key-9876543210"
STAGE = said(None, call("stage_reattempt", day_offset=2, slot="morning"))
CONFIRM = said(None, call("confirm"))


def ndr(i: int) -> dict:
    return {
        "ndr_id": f"NDRA{i:05d}", "awb": f"DLVA{i:06d}", "brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z", "payment_mode": "COD", "cod_amount": 399,
        "customer": {"name": "Kavya Sharma", "phone": f"97000000{i:02d}", "preferred_language": "en"},
        "address": {"line1": "Flat 302", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Face wash", "qty": 1}],
    }


@pytest.fixture
def db_url(migrated_db_url):
    async def truncate():
        engine = create_async_engine(migrated_db_url)
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        await engine.dispose()
    asyncio.run(truncate())
    return migrated_db_url


def make_client(db_url: str, fake: FakeTms, llm: FakeLlm, *, eval_on: bool = True, test_on: bool = False,
                own_key: str | None = OUR_KEY, internal_on: bool = True, **extra) -> TestClient:
    # The feed reader and the pacer stay off here: they would read the fake's feed and add TMS calls.
    settings = Settings(database_url=db_url, tms_base_url="https://fake.tms", tms_api_key=own_key,
                        eval_hooks_enabled=eval_on, test_mode_enabled=test_on, internal_api_enabled=internal_on,
                        intake_enabled=False, pacer_enabled=False, turn_timeout_s=10, **extra)
    app = create_app(settings, agent=Agent(llm), tms_transport=fake.transport(), clock=FixedClock(NOW))
    return TestClient(app)


def judge_tms() -> FakeTms:
    fake = FakeTms(api_key=JUDGE_KEY, clock=FixedClock(NOW))
    fake.add_ndr(ndr(1))
    return fake


# --- eval hooks (CH-04) ---------------------------------------------------------------------


def test_eval_hooks_full_loop_with_the_exact_contract(db_url, caplog):
    caplog.set_level(logging.DEBUG)
    fake, llm = judge_tms(), FakeLlm(STAGE, CONFIRM)
    with make_client(db_url, fake, llm) as c:
        r = c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": JUDGE_KEY})
        assert r.status_code == 200
        body = r.json()
        assert set(body) == {"conversation_id", "messages"} and isinstance(body["conversation_id"], str)
        assert len(body["messages"]) == 1 and set(body["messages"][0]) == {"text"}
        cid = body["conversation_id"]

        r = c.post(f"/api/eval/conversations/{cid}/messages", json={"text": "day after tomorrow morning"})
        assert r.status_code == 200 and set(r.json()) == {"messages"}
        assert "Thu 24 Dec" in r.json()["messages"][0]["text"] and fake.writes() == []

        r = c.post(f"/api/eval/conversations/{cid}/messages", json={"text": "yes"})
        assert r.status_code == 200
        assert [set(m) for m in r.json()["messages"]] == [{"text"}] and "✔" in r.json()["messages"][0]["text"]
        all_responses = str(body) + r.text

    # The write went to the judge's tenant (the fake TMS answers 401 to any other key).
    assert fake.bookings("DLVA000001") == 1
    assert fake.shipments["DLVA000001"]["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
    assert [(x.method, x.path) for x in fake.calls] == [("GET", "/v1/ndr"),
                                                       ("POST", "/v1/shipments/DLVA000001/reattempt")]
    assert fake.writes()[0].idempotency_key == "NDRA00001:reattempt"
    # The key is never logged or echoed back.
    assert JUDGE_KEY not in caplog.text and JUDGE_KEY not in all_responses


def test_unknown_awb_is_404(db_url):
    with make_client(db_url, judge_tms(), FakeLlm()) as c:
        r = c.post("/api/eval/conversations", json={"awb": "NOPE", "tms_api_key": JUDGE_KEY})
    assert r.status_code == 404 and set(r.json()) == {"error"}


def test_a_tms_5xx_on_the_ndr_lookup_is_retried_before_the_judge_sees_an_error(db_url, monkeypatch):
    """Rehearsal 24 Dec: 3 of 33 sandbox NDR lookups answered 500, and the judge got a 502 at once."""
    monkeypatch.setattr("app.api.common.LOOKUP_RETRY_DELAYS_S", (0.0, 0.0))
    fake = judge_tms()
    fake.inject("500", "500", method="GET", path_contains="/v1/ndr")
    with make_client(db_url, fake, FakeLlm()) as c:
        r = c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": JUDGE_KEY})
        assert r.status_code == 200 and r.json()["messages"]
        assert [x.path for x in fake.calls] == ["/v1/ndr"] * 3
        # a TMS that keeps failing still gets a clear 502 after the retries, never a hang
        fake.inject("500", "500", "500", method="GET", path_contains="/v1/ndr")
        r = c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": JUDGE_KEY})
        assert r.status_code == 502 and set(r.json()) == {"error"}


def test_a_key_the_tms_rejects_is_401(db_url):
    with make_client(db_url, judge_tms(), FakeLlm()) as c:
        r = c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": "wrong-key"})
    assert r.status_code == 401 and set(r.json()) == {"error"}


def test_unknown_conversation_is_404(db_url):
    with make_client(db_url, judge_tms(), FakeLlm()) as c:
        r = c.post("/api/eval/conversations/c_nope/messages", json={"text": "hi"})
    assert r.status_code == 404 and r.json() == {"error": "unknown conversation"}


def test_invalid_body_is_422_with_an_error_field(db_url):
    with make_client(db_url, judge_tms(), FakeLlm()) as c:
        r = c.post("/api/eval/conversations", json={"awb": "DLVA000001"})
    assert r.status_code == 422 and r.json() == {"error": "invalid request: tms_api_key"}


def test_flags_off_means_404(db_url):
    with make_client(db_url, judge_tms(), FakeLlm(), eval_on=False, test_on=False) as c:
        assert c.post("/api/eval/conversations", json={"awb": "x", "tms_api_key": "y"}).status_code == 404
        assert c.post("/api/eval/conversations/c1/messages", json={"text": "hi"}).status_code == 404
        assert c.post("/api/test/conversations", json={"case": {}}).status_code == 404
        assert c.get("/api/test/conversations/c1/tms-calls").status_code == 404


def test_eval_and_internal_conversations_are_kept_apart(db_url):
    fake = FakeTms(api_key=OUR_KEY, clock=FixedClock(NOW))
    fake.add_ndr(ndr(2))
    with make_client(db_url, fake, FakeLlm(said("Which day suits you?"))) as c:
        cid = c.post("/api/conversations", json={"awb": "DLVA000002"}).json()["conversation_id"]
        assert c.post(f"/api/eval/conversations/{cid}/messages", json={"text": "hi"}).status_code == 404
        assert c.post(f"/api/conversations/{cid}/messages", json={"text": "hi"}).status_code == 200


# --- internal HTTP endpoint (CH-03) ------------------------------------------------------------


def test_internal_endpoint_uses_our_own_key(db_url):
    fake = FakeTms(api_key=OUR_KEY, clock=FixedClock(NOW))
    fake.add_ndr(ndr(3))
    with make_client(db_url, fake, FakeLlm(STAGE, CONFIRM), eval_on=False) as c:
        r = c.post("/api/conversations", json={"awb": "DLVA000003"})
        assert r.status_code == 200 and set(r.json()) == {"conversation_id", "messages"}
        cid = r.json()["conversation_id"]
        c.post(f"/api/conversations/{cid}/messages", json={"text": "day after tomorrow morning"})
        r = c.post(f"/api/conversations/{cid}/messages", json={"text": "yes"})
    assert "✔" in r.json()["messages"][0]["text"] and fake.bookings("DLVA000003") == 1


def test_internal_endpoint_without_our_key_is_503(db_url):
    with make_client(db_url, judge_tms(), FakeLlm(), own_key=None) as c:
        r = c.post("/api/conversations", json={"awb": "DLVA000001"})
    assert r.status_code == 503 and set(r.json()) == {"error"}


# --- test mode ---------------------------------------------------------------------------------


def test_test_mode_pins_today_and_records_the_tms_calls(db_url):
    llm = FakeLlm(STAGE, CONFIRM)  # Saturday + 2 days = Monday 28 Dec
    with make_client(db_url, judge_tms(), llm, eval_on=False, test_on=True) as c:
        r = c.post("/api/test/conversations",
                   json={"case": {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish",
                                  "today": "2026-12-26"}})
        assert r.status_code == 200 and set(r.json()) == {"conversation_id", "messages", "awb"}
        cid, awb = r.json()["conversation_id"], r.json()["awb"]
        assert "Namaste" in r.json()["messages"][0]["text"]
        readback = c.post(f"/api/conversations/{cid}/messages", json={"text": "parso subah"}).json()
        assert "Mon 28 Dec" in readback["messages"][0]["text"]
        booked = c.post(f"/api/conversations/{cid}/messages", json={"text": "haan"}).json()
        assert "✔" in booked["messages"][0]["text"]
        calls = c.get(f"/api/test/conversations/{cid}/tms-calls").json()["calls"]
        summary = c.get(f"/api/test/conversations/{cid}").json()
        unknown = c.get("/api/test/conversations/c_nope")
    assert unknown.status_code == 404
    assert summary["state"] == "booked" and summary["model_turns"] == 2 and summary["cost_inr"] > 0
    assert [(m["direction"], (m["template_id"] or "model").split(".")[0]) for m in summary["messages"]] == [
        ("out", "opener"), ("in", "model"), ("out", "readback"), ("in", "model"), ("out", "booked")]
    assert [(x["method"], x["path"], x["status"]) for x in calls] == [
        ("POST", f"/v1/shipments/{awb}/reattempt", 200)]
    assert calls[0]["body"] == {"date": "2026-12-28", "slot": "morning"}
    assert calls[0]["idempotency_key"].endswith(":reattempt")


def test_test_mode_checks_pincodes_with_the_real_tms_through_our_key(db_url):
    """PHASE_02 D7: each test conversation's fake TMS forwards pincode reads (only those) to the
    TMS behind our own key, cached; writes and dates stay in the fake."""
    from app.tms.fake import PincodeTable
    ours = FakeTms(api_key=OUR_KEY, clock=FixedClock(NOW), pincodes=PincodeTable(not_served={"560038"}))
    stage = said(None, call("stage_address", line1="Flat [N1], Sector [N2]", landmark="SBI ATM", pincode="[PIN1]"))
    llm = FakeLlm(stage, stage)
    case = {"case": {"reason_code": "ADDRESS_ISSUE", "city": "Bengaluru"}}
    text = "Flat 302, Sector 21, near SBI ATM, 560038"
    with make_client(db_url, ours, llm, eval_on=False, test_on=True) as c:
        replies = []
        for _ in range(2):
            cid = c.post("/api/test/conversations", json=case).json()["conversation_id"]
            replies.append(c.post(f"/api/conversations/{cid}/messages", json={"text": text}).json())
            summary = c.get(f"/api/test/conversations/{cid}").json()
            assert summary["messages"][-1]["template_id"] == "pincode_not_serviceable.en"
            assert c.get(f"/api/test/conversations/{cid}/tms-calls").json()["calls"][0]["path"] == \
                "/v1/pincodes/560038"
    assert "560038" in replies[0]["messages"][0]["text"]
    # our TMS was asked once (the second conversation was answered from the cache), and never written to
    assert [(x.method, x.path) for x in ours.calls] == [("GET", "/v1/pincodes/560038")]


def test_test_mode_rejects_a_bad_today(db_url):
    with make_client(db_url, judge_tms(), FakeLlm(), eval_on=False, test_on=True) as c:
        r = c.post("/api/test/conversations", json={"case": {"today": "next week"}})
    assert r.status_code == 422 and set(r.json()) == {"error"}


# --- Phase 3: the internal API flag, the read endpoints, the test clock (PHASE_03 D6, D14, D15) ---


def test_internal_api_off_means_404_but_test_conversations_can_still_be_answered(db_url):
    fake = FakeTms(api_key=OUR_KEY, clock=FixedClock(NOW))
    fake.add_ndr(ndr(4))
    with make_client(db_url, fake, FakeLlm(said("Which day suits you?")), eval_on=False, test_on=True,
                     internal_on=False) as c:
        assert c.post("/api/conversations", json={"awb": "DLVA000004"}).status_code == 404
        assert c.get("/api/conversations").status_code in (404, 405)
        assert c.get("/api/conversations/c_any").status_code in (404, 405)
        cid = c.post("/api/test/conversations", json={"case": {}}).json()["conversation_id"]
        assert c.post(f"/api/conversations/{cid}/messages", json={"text": "hi"}).status_code == 200
    assert fake.calls == []  # nothing reached our tenant


def test_internal_api_and_test_mode_both_off_is_404(db_url):
    with make_client(db_url, judge_tms(), FakeLlm(), test_on=False, internal_on=False) as c:
        assert c.post("/api/conversations/c1/messages", json={"text": "hi"}).status_code == 404
        # the eval hooks are not affected
        assert c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": JUDGE_KEY}).status_code == 200


def test_the_read_endpoints_show_a_conversation_and_find_it_by_awb(db_url):
    fake = FakeTms(api_key=OUR_KEY, clock=FixedClock(NOW))
    fake.add_ndr(ndr(5))
    with make_client(db_url, fake, FakeLlm(said("Which day suits you?")), eval_on=True) as c:
        cid = c.post("/api/conversations", json={"awb": "DLVA000005"}).json()["conversation_id"]
        c.post(f"/api/conversations/{cid}/messages", json={"text": "hello"})
        found = c.get("/api/conversations", params={"awb": "DLVA000005"}).json()["conversations"]
        one = c.get(f"/api/conversations/{cid}").json()
    assert [f["conversation_id"] for f in found] == [cid] and found[0]["source"] == "http"
    assert one["awb"] == "DLVA000005" and one["state"] == "active" and one["reminders_sent"] == 0
    assert one["silence_deadline"] is not None and one["silence_stage"] == "waiting"
    assert [(m["direction"], m["sender"]) for m in one["messages"]] == [("out", "bot"), ("in", "customer"), ("out", "bot")]
    assert one["messages"][0]["template_id"] == "opener.CUSTOMER_NOT_REACHABLE.en"


def test_eval_conversations_are_not_readable_on_the_internal_api(db_url):
    with make_client(db_url, judge_tms(), FakeLlm()) as c:
        cid = c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": JUDGE_KEY}).json()[
            "conversation_id"]
        assert c.get(f"/api/conversations/{cid}").status_code == 404
        assert c.get("/api/conversations").json()["conversations"] == []


def test_test_mode_advance_runs_one_reminder_then_the_desk(db_url):
    with make_client(db_url, judge_tms(), FakeLlm(), eval_on=False, test_on=True) as c:
        cid = c.post("/api/test/conversations", json={"case": {"language": "hinglish"}}).json()["conversation_id"]
        s = c.get(f"/api/test/conversations/{cid}").json()
        assert s["now"] == "2026-12-22T10:00:00+05:30" and s["silence_stage"] == "waiting"
        early = c.post(f"/api/test/conversations/{cid}/advance", json={"seconds": 60}).json()
        first = c.post(f"/api/test/conversations/{cid}/advance", json={"seconds": 2700}).json()
        second = c.post(f"/api/test/conversations/{cid}/advance", json={"seconds": 2701}).json()
        calls = c.get(f"/api/test/conversations/{cid}/tms-calls").json()["calls"]
        bad = c.post(f"/api/test/conversations/{cid}/advance", json={"seconds": 0})
        unknown = c.post("/api/test/conversations/c_nope/advance", json={"seconds": 5})
    assert early["messages"] == [] and early["state"] == "active"
    assert [m["template_id"] for m in first["messages"]] == ["reminder.CUSTOMER_NOT_REACHABLE.hinglish"]
    assert first["reminders_sent"] == 1 and first["silence_stage"] == "reminded"
    assert second["messages"] == [] and (second["state"], second["desk_reason"]) == ("desk", "no_reply")
    assert second["silence_deadline"] is None and second["now"].startswith("2026-12-22T11:31")
    assert calls == [] and bad.status_code == 422 and unknown.status_code == 404
