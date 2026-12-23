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
    "tms_keys", "ndrs", "conversations", "messages", "jobs", "opt_outs", "events", "costs", "alembic_version",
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
