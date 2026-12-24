"""FastAPI application factory.

Startup wires one of each: TMS key registry → job queue (one worker per key) → pincode
checks (through each key's limiter, cached) → engine → silence timer loop (Phase 3).
With our own key (TMS_API_KEY): the feed reader (INTAKE_ENABLED) and the pacer (PACER_ENABLED).
Routers: every one is mounted only when its env flag is set (otherwise its paths are 404):
INTERNAL_API_ENABLED (/api/conversations), EVAL_HOOKS_ENABLED, TEST_MODE_ENABLED. With test mode
on and the internal API off, only test conversations can be answered at /api/conversations/{id}/messages.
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
from app.engine.escalation import make_escalation
from app.engine.timers import SilenceTimers
from app.intake.feed import FeedReader
from app.intake.pacer import Pacer
from app.rules.silence import SilenceConfig, parse_quiet_hours
from app.tms.pincodes import PincodeService
from app.tms.queue import JobQueue
from app.tms.registry import TmsRegistry

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *, agent: Agent | None = None,
               tms_transport: httpx.AsyncBaseTransport | None = None, clock: Clock | None = None) -> FastAPI:
    """`agent`, `tms_transport` and `clock` are for tests (a scripted model, a fake TMS, a pinned time)."""
    settings = settings or get_settings()
    # Fail at startup, not at the first silent customer: bad timer settings raise here.
    quiet = parse_quiet_hours(settings.quiet_hours)
    silence = SilenceConfig(reminder_delay_s=settings.reminder_delay_s, handoff_delay_s=settings.handoff_delay_s,
                            max_reminders=settings.max_reminders, quiet=quiet)
    escalation = make_escalation(settings.no_reply_escalation)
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
                              ops_contact=settings.ops_contact, silence=silence)
        engine = Engine(sm, queue, model, config, clock=clock, pincodes=pincodes,
                        escalation=escalation) if model is not None else None
        svc = Services(sm, registry, queue, engine, pincodes=pincodes)
        app.state.services = svc
        timers = feed = pacer = None
        try:
            await registry.load()
            if settings.tms_api_key and settings.tms_api_key.get_secret_value().strip():
                svc.own_key_id = await registry.register(settings.tms_api_key.get_secret_value().strip(), "own",
                                                         label="own")
            await queue.recover()
            if engine is not None:
                await engine.recover()
                timers = SilenceTimers(sm, engine.on_silence, scan_s=settings.timer_scan_s, clock=clock)
                engine.on_deadline = timers.poke
                timers.start()  # overdue deadlines from before a restart are handled on its first pass
            own = svc.own_key_id
            if own is not None and settings.intake_enabled:
                feed = FeedReader(sm, own, registry.client_for(own), queue.limiter(own),
                                  lambda: queue.pending_writes(own), per_page=settings.feed_per_page,
                                  poll_interval_s=settings.poll_interval_s,
                                  full_read_interval_s=settings.full_read_interval_s, clock=clock)
                feed.start()
                svc.feed = feed
            if feed is not None and engine is not None and settings.pacer_enabled:
                pacer = Pacer(sm, own, open_conversation=lambda pk: engine.start_conversation(pk, source="pacer"),
                              to_desk=lambda pk, why: engine.start_at_desk(pk, source="pacer", reason=why),
                              pending_writes=lambda: queue.pending_writes(own), feed_ready=feed.first_read_done,
                              open_since=lambda: feed.last_full_read_started_at,
                              interval_s=settings.pacer_interval_s, max_queue=settings.pacer_max_queue,
                              max_openers=settings.pacer_max_openers,
                              high_value_threshold=settings.high_value_threshold, quiet=quiet, clock=clock)
                pacer.start()
                svc.pacer = pacer
        except Exception as exc:  # noqa: BLE001 - keep serving /health, which reports the problem
            log.warning("startup could not reach the database (%s); conversations are unavailable",
                        type(exc).__name__)
        if engine is None:
            log.warning("SARVAM_API_KEY is not set: conversation endpoints answer 503")
        try:
            yield
        finally:
            for loop in (pacer, feed, timers):
                if loop is not None:
                    await loop.stop()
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

    if settings.internal_api_enabled:
        app.include_router(conversations.router)
    elif settings.test_mode_enabled:
        app.include_router(conversations.test_router)  # the model test answers test conversations here
    if settings.eval_hooks_enabled:
        app.include_router(eval_api.router)
    if settings.test_mode_enabled:
        app.include_router(test_mode.router)
    return app


app = create_app()
