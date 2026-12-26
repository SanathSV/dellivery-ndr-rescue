"""Shared helpers for tests that need the Postgres container.

The test database (TEST_DATABASE_URL, name must end in `_test`) is dropped and
recreated once per session, migrated to head, and truncated before each test.
"""

import asyncio
import hashlib
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.db import make_sessionmaker
from app.models import Ndr, TmsKey

BACKEND_DIR = Path(__file__).resolve().parents[2]
TABLES = "costs, events, messages, jobs, conversations, ndrs, opt_outs, tms_keys, brands, settings"


def get_test_url() -> str:
    url = get_settings().test_database_url
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    if not url.rsplit("/", 1)[1].endswith("_test"):
        pytest.fail("refusing to drop a database whose name does not end in _test")
    return url


async def recreate_database(url: str) -> None:
    base, name = url.rsplit("/", 1)
    admin = create_async_engine(base + "/postgres", isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    except OSError as exc:  # connection refused
        pytest.skip(f"Postgres not reachable ({exc}); run docker compose up -d postgres")
    finally:
        await admin.dispose()


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture(scope="session")
def migrated_db_url() -> str:
    url = get_test_url()
    asyncio.run(recreate_database(url))
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
async def sessionmaker(migrated_db_url):
    engine = create_async_engine(migrated_db_url)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    yield make_sessionmaker(engine)
    await engine.dispose()


async def add_tms_key(sm, secret: str, kind: str = "fake") -> int:
    async with sm() as s, s.begin():
        key = TmsKey(kind=kind, secret=secret, fingerprint=hashlib.sha256(secret.encode()).hexdigest())
        s.add(key)
        await s.flush()
        return key.id


async def add_ndr(sm, tms_key_id: int, ndr: dict) -> int:
    async with sm() as s, s.begin():
        row = Ndr(
            tms_key_id=tms_key_id, ndr_id=ndr["ndr_id"], awb=ndr["awb"], brand=ndr.get("brand"),
            reason_code=ndr["reason_code"], courier_remark=ndr.get("courier_remark"),
            attempt_no=ndr.get("attempt_no"), cod_amount=ndr.get("cod_amount"),
            payment_mode=ndr.get("payment_mode"), customer_name=ndr["customer"]["name"],
            phone=ndr["customer"]["phone"], preferred_language=ndr["customer"]["preferred_language"],
            line1=ndr["address"]["line1"], city=ndr["address"]["city"], pincode=ndr["address"]["pincode"],
            items=ndr.get("items"), raw=ndr,
        )
        s.add(row)
        await s.flush()
        return row.id
