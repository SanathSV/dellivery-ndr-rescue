"""FastAPI application factory.

Startup wires one of each: TMS key registry → job queue (one worker per key) → pincode
checks (through each key's limiter, cached) → engine.
Routers: the internal turn endpoint is always on; eval hooks and test mode are mounted
only when their env flag is set (otherwise their paths are 404).
"""

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import logs
from app.agent.factory import make_agent, make_sarvam
from app.agent.harness import Agent
from app.api import conversations, eval as eval_api, test_mode
from app.api.common import Services
from app.clock import Clock
from app.config import Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.engine.engine import Engine, EngineConfig
from app.tms.pincodes import PincodeService
from app.tms.queue import JobQueue
from app.tms.registry import TmsRegistry

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *, agent: Agent | None = None,
               tms_transport: httpx.AsyncBaseTransport | None = None, clock: Clock | None = None) -> FastAPI:
    """`agent`, `tms_transport` and `clock` are for tests (a scripted model, a fake TMS, a pinned time)."""
    settings = settings or get_settings()
    logs.configure(settings.log_level)
    for secret in (settings.sarvam_api_key, settings.tms_api_key):
        if secret is not None:
            logs.add_secret(secret.get_secret_value())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = make_engine(settings.database_url)
        sm = make_sessionmaker(db)
        app.state.engine = db
        app.state.sessionmaker = sm
        registry = TmsRegistry(sm, settings.tms_base_url, settings.tms_http_timeout_s, transport=tms_transport)
        queue = JobQueue(sm, client_for=registry.client_for)
        pincodes = PincodeService(registry.client_for, queue.limiter, ttl_s=settings.pincode_cache_ttl_s)
        model = agent
        if model is None and settings.sarvam_api_key and settings.sarvam_api_key.get_secret_value().strip():
            model = make_agent(make_sarvam(settings), settings)
        config = EngineConfig(turn_timeout_s=settings.turn_timeout_s, bot_reasons=settings.bot_reason_list,
                              ops_contact=settings.ops_contact)
        engine = Engine(sm, queue, model, config, clock=clock, pincodes=pincodes) if model is not None else None
        svc = Services(sm, registry, queue, engine, pincodes=pincodes)
        app.state.services = svc
        try:
            await registry.load()
            if settings.tms_api_key and settings.tms_api_key.get_secret_value().strip():
                svc.own_key_id = await registry.register(settings.tms_api_key.get_secret_value().strip(), "own",
                                                         label="own")
            await queue.recover()
            if engine is not None:
                await engine.recover()
        except Exception as exc:  # noqa: BLE001 - keep serving /health, which reports the problem
            log.warning("startup could not reach the database (%s); conversations are unavailable",
                        type(exc).__name__)
        if engine is None:
            log.warning("SARVAM_API_KEY is not set: conversation endpoints answer 503")
        try:
            yield
        finally:
            if engine is not None:
                await engine.stop()
            await queue.stop()
            await registry.aclose()
            await db.dispose()

    app = FastAPI(title="Dellivery NDR rescue", lifespan=lifespan)
    app.state.settings = settings

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({".".join(str(p) for p in e.get("loc", ())[1:]) or "body" for e in exc.errors()})
        return JSONResponse({"error": f"invalid request: {', '.join(fields)}"}, status_code=422)

    @app.get("/health")
    async def health() -> JSONResponse:
        try:
            async with app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001 - any DB failure means unhealthy
            return JSONResponse({"status": "error", "db": "unreachable"}, status_code=503)
        return JSONResponse({"status": "ok", "db": "ok"})

    app.include_router(conversations.router)
    if settings.eval_hooks_enabled:
        app.include_router(eval_api.router)
    if settings.test_mode_enabled:
        app.include_router(test_mode.router)
    return app


app = create_app()
