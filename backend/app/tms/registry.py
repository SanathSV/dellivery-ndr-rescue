"""TMS keys and their clients (TMS-01, CH-04).

Every TMS key is its own tenant: our own key, each judge's eval key, and one fake key
per test-mode conversation. A key is stored once in `tms_keys` (found again by the
sha256 fingerprint of the secret) and gets one TmsClient. The queue asks
`client_for(key_id)` for every job, so a conversation's writes always go to the tenant
it was started with.

Secrets are never logged or returned; `masked()` gives the display form (`tms_f72b…`).
"""

from __future__ import annotations

import hashlib

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import logs
from app.models import TmsKey
from app.tms.client import TmsClient


def fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def masked(secret: str) -> str:
    return logs.display(secret)


class TmsRegistry:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], base_url: str, timeout_s: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        """`transport` replaces the network for real keys (tests point it at a fake TMS)."""
        self._sm = sessionmaker
        self._base_url = base_url
        self._timeout_s = timeout_s
        self._transport = transport
        self._secrets: dict[int, str] = {}
        self._transports: dict[int, httpx.AsyncBaseTransport | None] = {}
        self._clients: dict[int, TmsClient] = {}

    async def load(self) -> None:
        """At startup: know every stored key again, so queued jobs can be sent after a restart.

        Fake keys are skipped: their fake TMS lived in memory and is gone.
        """
        async with self._sm() as s:
            for key in (await s.scalars(select(TmsKey).where(TmsKey.kind != "fake"))).all():
                self._secrets[key.id] = key.secret
                logs.add_secret(key.secret)
                self._transports.setdefault(key.id, self._transport)

    async def register(self, secret: str, kind: str, label: str | None = None,
                       transport: httpx.AsyncBaseTransport | None = None) -> int:
        """Store the key if it is new; return its id either way."""
        logs.add_secret(secret)  # before anything else can log it
        fp = fingerprint(secret)
        async with self._sm() as s, s.begin():
            key_id = await s.scalar(
                pg_insert(TmsKey).values(kind=kind, secret=secret, fingerprint=fp, label=label)
                .on_conflict_do_nothing(index_elements=[TmsKey.fingerprint]).returning(TmsKey.id))
            if key_id is None:
                key_id = await s.scalar(select(TmsKey.id).where(TmsKey.fingerprint == fp))
        self._secrets[key_id] = secret
        self._transports[key_id] = transport if transport is not None else self._transport
        return key_id

    def client_for(self, key_id: int) -> TmsClient:
        if key_id not in self._clients:
            if key_id not in self._secrets:
                raise KeyError(f"TMS key {key_id} is not loaded")
            self._clients[key_id] = TmsClient(self._base_url, self._secrets[key_id], self._timeout_s,
                                              transport=self._transports.get(key_id))
        return self._clients[key_id]

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
