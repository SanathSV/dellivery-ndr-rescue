"""T12 / SAFE-01: a full conversation through the real app, with every logger at DEBUG.

The output must hold no customer digits, no name, phone or address from the NDR, no customer
text and no TMS key. Injected TMS faults make the retry and error paths log too.
"""

import asyncio
import io
import logging

import pytest
from sqlalchemy import text

from app import logs
from app.db import make_engine
from tests.fakes import FakeLlm
from tests.integration.test_api import CONFIRM, JUDGE_KEY, OUR_KEY, STAGE, db_url, judge_tms, make_client  # noqa: F401 (db_url is a fixture)

pytestmark = pytest.mark.integration

CUSTOMER = "main ghar pe nahi tha. call me on 98765 43210, flat 12B, pin 560038. day after tomorrow morning"


def test_a_full_conversation_logs_no_customer_data_and_no_keys(db_url):
    buf = io.StringIO()
    handler = logs.make_handler(buf)
    root, sa = logging.getLogger(), logging.getLogger("sqlalchemy")
    old_levels = root.level, sa.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    sa.setLevel(logging.DEBUG)  # as if someone turned SQL logging on: our config must still keep rows out
    try:
        fake, llm = judge_tms(), FakeLlm(STAGE, CONFIRM)
        fake.inject("500", "lost")  # the write fails once, then its response is lost: retries log
        with make_client(db_url, fake, llm) as c:
            r = c.post("/api/eval/conversations", json={"awb": "DLVA000001", "tms_api_key": JUDGE_KEY})
            cid = r.json()["conversation_id"]
            c.post(f"/api/eval/conversations/{cid}/messages", json={"text": CUSTOMER})
            r = c.post(f"/api/eval/conversations/{cid}/messages", json={"text": "yes"})
            assert "✔" in r.json()["messages"][0]["text"]
            c.post("/api/eval/conversations", json={"awb": "DLVA000001"})  # 422 path
    finally:
        root.removeHandler(handler)
        root.setLevel(old_levels[0])
        sa.setLevel(old_levels[1])
    out = buf.getvalue()

    assert fake.bookings("DLVA000001") == 1
    assert "job 1" in out, "expected the queue to log its attempts"  # the logs were really captured
    # NDR fields (tests.integration.test_api.ndr): name, phone, address, pincode
    for leak in ("Kavya", "Sharma", "9700000001", "Flat 302", "400013",
                 # what the customer typed
                 "98765", "43210", "560038", "12B", "ghar pe nahi",
                 # keys
                 JUDGE_KEY, OUR_KEY):
        assert leak not in out, f"{leak!r} reached the logs"
    # The registry told the masker about the judge's key, so it can never be logged in full.
    assert logs.redact(f"key {JUDGE_KEY}") == f"key {logs.display(JUDGE_KEY)}"


def test_database_errors_never_carry_query_values(migrated_db_url):
    """Exceptions get logged (log.exception); SQLAlchemy must not append the query values to them.

    (A value the driver itself can't convert is quoted by the driver; the log masker still removes
    its digits. Our code passes typed values, so that only happens on a bug.)"""
    async def run() -> str:
        engine = make_engine(migrated_db_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT CAST(:v AS text), 1/0"), {"v": "Kavya Sharma 9700000001"})
        except Exception as exc:  # noqa: BLE001 - the error text is what we check
            return str(exc)
        finally:
            await engine.dispose()
        return ""
    message = asyncio.run(run())
    assert "division by zero" in message and "parameters hidden" in message
    assert "Kavya" not in message and "9700000001" not in message
