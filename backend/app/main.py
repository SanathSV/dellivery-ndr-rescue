"""FastAPI application factory.

Startup wires one of each: TMS key registry → job queue (one worker per key) → pincode
checks (through each key's limiter, cached) → engine → silence timer loop (Phase 3).
With our own key (TMS_API_KEY): the feed reader (INTAKE_ENABLED) and the pacer (PACER_ENABLED).
Routers: every one is mounted only when its env flag is set (otherwise its paths are 404):
INTERNAL_API_ENABLED (/api/conversations), EVAL_HOOKS_ENABLED, TEST_MODE_ENABLED. With test mode
on and the internal API off, only test conversations can be answered at /api/conversations/{id}/messages.

Phase 4: CHAT_ENABLED (/api/chat, /ws/chat: the customer page) and DESK_ENABLED + DESK_PASSWORD
(/api/desk, /ws/desk: the console). Both pages are static files on Firebase, so CORS allows the
origins in CORS_ORIGINS (no "*"). The live hub is told about every saved step (engine.on_change),
and the brand rules store feeds the engine and the pacer (read at use time).
"""

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import logs
from app.agent.factory import make_agent, make_sarvam
from app.agent.harness import Agent
from app.api import chat, conversations, desk, eval as eval_api, test_mode
from app.api.common import Services, WebState
from app.auth import Signer, TryLimiter
from app.clock import Clock
from app.config import Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.desk.brands import BrandBook
from app.desk.quiet_hours import QuietHoursSwitch
from app.desk.voice_notes import VoiceNotesSwitch
from app.speech import SarvamSpeech
from app.engine.engine import Engine, EngineConfig
from app.engine.escalation import make_escalation
from app.engine.timers import SilenceTimers
from app.intake.feed import FeedReader
from app.intake.pacer import Pacer
from app.live.hub import DESK as DESK_TOPIC, Hub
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
    for secret in (settings.sarvam_api_key, settings.tms_api_key, settings.desk_password, settings.desk_token_secret):
        if secret is not None and secret.get_secret_value():
            logs.add_secret(secret.get_secret_value())
    desk_password = settings.desk_password.get_secret_value() if settings.desk_password else ""
    webstate = WebState(
        signer=Signer(settings.desk_token_secret.get_secret_value() if settings.desk_token_secret else None),
        hub=Hub(),
        chat_awb=TryLimiter(settings.chat_max_misses, settings.chat_lockout_s),
        chat_ip=TryLimiter(settings.chat_max_misses * 4, settings.chat_lockout_s),
        login_ip=TryLimiter(settings.login_max_misses, settings.chat_lockout_s),
        origins=settings.cors_origin_list, chat_ttl_s=settings.chat_session_ttl_s,
        desk_ttl_s=settings.desk_token_ttl_s, desk_password=desk_password or None,
        demo_ndr=settings.demo_ndr_enabled,
        rto_cost=(settings.rto_cost_min_inr, settings.rto_cost_max_inr),
        assumed_success=settings.assumed_delivery_success)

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
        brands = BrandBook(sm, settings.high_value_threshold)
        night = QuietHoursSwitch(sm, quiet)  # QUIET_HOURS, until the desk changes it
        engine = Engine(sm, queue, model, config, clock=clock, pincodes=pincodes, escalation=escalation,
                        brand_rules=brands.rules) if model is not None else None
        if engine is not None:
            engine.on_change = webstate.hub.changed  # the live pages (CH-01)
            engine.quiet_hours = night.current
        svc = Services(sm, registry, queue, engine, pincodes=pincodes, brands=brands, quiet_hours=night,
                       voice_notes=VoiceNotesSwitch(sm, settings.voice_notes_enabled),
                       voice_note_max_bytes=settings.voice_note_max_bytes)
        key = settings.sarvam_api_key.get_secret_value().strip() if settings.sarvam_api_key else ""
        if settings.chat_enabled and key:  # ready; the desk switch (VOICE_NOTES_ENABLED to start) turns it on
            svc.speech = SarvamSpeech(settings.sarvam_base_url, key, model=settings.stt_model, mode=settings.stt_mode,
                                      timeout_s=settings.stt_timeout_s)
        app.state.services = svc
        timers = feed = pacer = None
        try:
            await registry.load()
            await night.load()  # a pause saved from the desk wins over .env
            await svc.voice_notes.load()  # voice notes switched off from the desk stay off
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
                feed.on_new = lambda n: webstate.hub.publish(DESK_TOPIC, {"type": "ndrs_arrived", "new": n})
                feed.start()
                svc.feed = feed
            if feed is not None and engine is not None and settings.pacer_enabled:
                pacer = Pacer(sm, own, open_conversation=lambda pk: engine.start_conversation(pk, source="pacer"),
                              to_desk=lambda pk, why: engine.start_at_desk(pk, source="pacer", reason=why),
                              pending_writes=lambda: queue.pending_writes(own), feed_ready=feed.first_read_done,
                              open_since=lambda: feed.last_full_read_started_at,
                              interval_s=settings.pacer_interval_s, max_queue=settings.pacer_max_queue,
                              max_openers=settings.pacer_max_openers, new_only=settings.pacer_new_only,
                              high_value_threshold=settings.high_value_threshold, quiet=night.current, clock=clock,
                              brand_rules=brands.rules)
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
            if svc.speech is not None:
                await svc.speech.aclose()
            await registry.aclose()
            await db.dispose()

    app = FastAPI(title="Dellivery NDR rescue", lifespan=lifespan)
    app.state.settings = settings
    app.state.web = webstate
    if settings.cors_origin_list:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origin_list), allow_credentials=False,
                           allow_methods=["GET", "POST", "PUT", "OPTIONS"],
                           allow_headers=["Authorization", "Content-Type"], max_age=600)
    app.add_exception_handler(desk.NotLoggedIn, desk.not_logged_in)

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
    if settings.chat_enabled:
        app.include_router(chat.router)
        app.include_router(chat.socket_router)
    if settings.desk_enabled and desk_password:
        app.include_router(desk.router)
        app.include_router(desk.socket_router)
    elif settings.desk_enabled:
        log.warning("DESK_ENABLED is set but DESK_PASSWORD is empty: the desk console stays off")
    return app


app = create_app()
