"""T2: the migrations build the schema on a fresh database and undo cleanly.

Needs the Postgres container: `docker compose up -d postgres` (repo root).
Uses TEST_DATABASE_URL, whose database name must end in `_test` (it is dropped).
"""

import asyncio

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.conftest import alembic_config, recreate_database, get_test_url

pytestmark = pytest.mark.integration

EXPECTED_TABLES = {
    "tms_keys", "ndrs", "conversations", "messages", "jobs", "opt_outs", "events", "costs", "brands", "alembic_version",
}


async def _tables(url: str) -> set[str]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
            )
            return {r[0] for r in rows}
    finally:
        await engine.dispose()


async def _duplicate_idempotency_key_rejected(url: str) -> bool:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            key_id = (
                await conn.execute(
                    text(
                        "INSERT INTO tms_keys (kind, secret, fingerprint) "
                        "VALUES ('fake', 'x', 'fp-test') RETURNING id"
                    )
                )
            ).scalar_one()
            insert = text(
                "INSERT INTO jobs (tms_key_id, kind, action, awb, idempotency_key, priority) "
                "VALUES (:k, 'write', 'reattempt', 'AWB1', 'NDR1:reattempt', 1)"
            )
            await conn.execute(insert, {"k": key_id})
            try:
                async with conn.begin_nested():
                    await conn.execute(insert, {"k": key_id})
            except IntegrityError:
                return True
            return False
    finally:
        await engine.dispose()


def test_upgrade_creates_schema_and_downgrade_removes_it():
    url = get_test_url()
    asyncio.run(recreate_database(url))
    cfg = alembic_config(url)

    command.upgrade(cfg, "head")
    assert EXPECTED_TABLES <= asyncio.run(_tables(url))

    # The database itself refuses a second job with the same idempotency key.
    assert asyncio.run(_duplicate_idempotency_key_rejected(url))

    command.downgrade(cfg, "base")
    assert asyncio.run(_tables(url)) <= {"alembic_version"}

    command.upgrade(cfg, "head")  # leave the test DB ready for other integration tests


async def _seed_0003_opt_outs(url: str) -> tuple[int, int]:
    """Two tenants share phone P2 (as sandbox-made NDRs do); P1 opted out in a known conversation,
    P2 through a TMS 409 (no conversation), P3 has no NDR at all."""
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            k1, k2 = [(await conn.execute(text(
                "INSERT INTO tms_keys (kind, secret, fingerprint) VALUES ('fake', :s, :f) RETURNING id"),
                {"s": s, "f": "fp-" + s})).scalar_one() for s in ("k-one", "k-two")]
            ndr = text("INSERT INTO ndrs (tms_key_id, ndr_id, awb, reason_code, phone) "
                       "VALUES (:k, :n, :n, 'CUSTOMER_NOT_REACHABLE', :p) RETURNING id")
            n1 = (await conn.execute(ndr, {"k": k1, "n": "N1", "p": "P1"})).scalar_one()
            await conn.execute(ndr, {"k": k2, "n": "N1", "p": "P1"})  # P1 on tenant 2 too, never opted out there
            await conn.execute(ndr, {"k": k1, "n": "N2", "p": "P2"})
            await conn.execute(ndr, {"k": k2, "n": "N2", "p": "P2"})
            await conn.execute(text("INSERT INTO conversations (id, ndr_pk, tms_key_id, source, language, script) "
                                    "VALUES ('c1', :n, :k, 'eval', 'en', 'latin')"), {"n": n1, "k": k1})
            await conn.execute(text("INSERT INTO opt_outs (phone, source) VALUES "
                                    "('P1', 'conversation:c1'), ('P2', 'tms:opted_out'), ('P3', 'tms:opted_out')"))
            return k1, k2
    finally:
        await engine.dispose()


async def _opt_out_rows(url: str, with_key: bool = True) -> list[tuple]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            cols = "tms_key_id, phone, source" if with_key else "phone, source"
            return [tuple(r) for r in await conn.execute(text(f"SELECT {cols} FROM opt_outs ORDER BY {cols}"))]
    finally:
        await engine.dispose()


def test_0004_keeps_each_old_opt_out_on_the_tenant_it_was_said_on():
    url = get_test_url()
    asyncio.run(recreate_database(url))
    cfg = alembic_config(url)
    command.upgrade(cfg, "0003")
    k1, k2 = asyncio.run(_seed_0003_opt_outs(url))

    command.upgrade(cfg, "0004")
    assert asyncio.run(_opt_out_rows(url)) == [
        (k1, "P1", "conversation:c1"),  # where it was said, not on tenant 2
        (k1, "P2", "tms:opted_out"),    # unknown conversation: every tenant with that phone stays blocked
        (k2, "P2", "tms:opted_out"),
    ]

    command.downgrade(cfg, "0003")
    assert asyncio.run(_opt_out_rows(url, with_key=False)) == [("P1", "conversation:c1"), ("P2", "tms:opted_out")]

    command.upgrade(cfg, "head")  # leave the test DB ready for other integration tests
