"""Environment settings (DEP-03).

Values come from the process environment, then from the repo-root `.env`.
Secrets are `SecretStr` so they never appear in reprs or logs.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+asyncpg://ndr:ndr@127.0.0.1:5433/ndr"
    test_database_url: str | None = None

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: SecretStr | None = None
    tms_http_timeout_s: float = 10.0

    sarvam_api_key: SecretStr | None = None
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_model: str = "sarvam-105b"
    # Reasoning off (null) measured fastest with correct tool calls in the T0 smoke test (23 Dec).
    # Set to low/medium/high to turn it on; reasoning tokens are billed as output.
    sarvam_reasoning_effort: str | None = None
    sarvam_temperature: float = 0.2
    sarvam_max_tokens: int = 512
    sarvam_timeout_s: float = 30.0
    # Sarvam pay-as-you-go allows 60 chat requests/min per ACCOUNT (docs, 23 Dec 2026).
    # 50 leaves room for timing drift and for a second process (e.g. an eval script).
    sarvam_rate_per_min: int = 50
    # INR per 1M tokens. Sarvam's pricing page (checked 23 Dec 2026) lists these as
    # introductory prices "through the end of 2026"; update when they change.
    sarvam_price_input_per_m: float = 10.0
    sarvam_price_cached_per_m: float = 0.25
    sarvam_price_output_per_m: float = 25.0
    agent_max_rounds: int = 4

    # CH-03 / CH-04: a turn answers within this many seconds, else with the holding message.
    turn_timeout_s: float = 60.0

    # Shown to the customer in the polite close (abuse, PHASE_02 D8). No real contact exists yet
    # (24 Dec 2026); `.example` matches the sandbox's own payment-link domain. Replace in .env.
    ops_contact: str = "support@dellivery.example"
    # Pincode answers from the TMS are cached this long per (TMS key, pincode); 0 = no cache.
    # A stale "serviceable" is caught by the address write itself (PHASE_02 D2). Production: 600.
    pincode_cache_ttl_s: float = 3600.0
    # NDR reasons the bot handles (comma-separated). A reason left out gets the polite hand-off
    # to the desk on the customer's first message: an off switch per playbook (PHASE_02 D9).
    bot_reasons: str = "CUSTOMER_NOT_REACHABLE,FUTURE_DELIVERY_REQUESTED,ADDRESS_ISSUE,COD_NOT_READY,CUSTOMER_REFUSED"

    @property
    def bot_reason_list(self) -> tuple[str, ...]:
        return tuple(r.strip().upper() for r in self.bot_reasons.split(",") if r.strip())

    # --- Phase 3: silence timers (TIME-01..05). Every timing is in SECONDS (PHASE_03 D1), so a test
    # can run the whole flow in under a minute (e.g. REMINDER_DELAY_S=20, HANDOFF_DELAY_S=20).
    reminder_delay_s: float = 2700.0  # the customer's silence before the one reminder (45 min)
    handoff_delay_s: float = 2700.0  # silence after the reminder before the no-reply step (45 min)
    max_reminders: int = 1  # Ritu: "One reminder. Then it comes to my team. We don't spam."
    timer_scan_s: float = 30.0  # the longest the timer loop sleeps; it wakes at the earliest deadline
    # IST, "HH:MM-HH:MM". Reminders and paced openers wait until it ends; a desk handoff never waits.
    # Empty = no quiet hours.
    quiet_hours: str = "21:00-08:00"
    no_reply_escalation: str = "desk"  # what happens after the reminder: desk today, voice later (Phase 7)

    # --- Phase 3: reading the NDR feed of our own key (INT-01, INT-02) and paced openers (INT-03..06)
    intake_enabled: bool = True  # full read at startup, then tail polls
    poll_interval_s: float = 60.0  # tail poll of the feed's last pages
    full_read_interval_s: float = 3600.0  # a full re-read catches NDRs a page shift skipped
    feed_per_page: int = 50
    pacer_enabled: bool = False  # off until customers have a way to answer (Phase 4 web chat, D9)
    pacer_interval_s: float = 3.0  # one opener every 3 s = 20 a minute
    pacer_max_queue: int = 50  # pause openers while our key has more queued writes than this
    pacer_max_openers: int = 0  # stop after this many openers; 0 = no cap
    pacer_new_only: bool = False  # only NDRs that arrive after the first full read; the backlog is left alone
    high_value_threshold: float = 1500.0  # COD at or above this goes to the desk, no bot contact (INT-05)

    # /api/conversations (start, message, read): off on EC2 until the Phase 4 console has a login (D15).
    internal_api_enabled: bool = False

    # --- Phase 4: the web chat and the desk console (PHASE_04 D14). Both pages are static files on
    # Firebase Hosting; they call this API across sites, so their origins must be listed here.
    chat_enabled: bool = False  # /api/chat/* and /ws/chat: the customer page (AWB + last 4 digits)
    desk_enabled: bool = False  # /api/desk/* and /ws/desk: the console; stays off without DESK_PASSWORD
    desk_password: SecretStr | None = None  # one shared password; the agent types their own name (OPS-01)
    # Signs desk and chat tokens. Empty: a random one per start (everyone logs in again after a restart).
    desk_token_secret: SecretStr | None = None
    desk_token_ttl_s: float = 43200.0  # 12 h
    chat_session_ttl_s: float = 86400.0  # 24 h
    # Comma-separated origins allowed to call the API and open a socket (no "*"): the Firebase site
    # (https://<project>.web.app, https://<project>.firebaseapp.com) and local page servers.
    cors_origins: str = "http://localhost:5000,http://127.0.0.1:5000,http://localhost:8080,http://127.0.0.1:8080"
    chat_max_misses: int = 5  # wrong AWB / last-4 pairs before that AWB is locked (D4)
    chat_lockout_s: float = 900.0  # 15 min
    login_max_misses: int = 10  # wrong desk passwords per client address before a lockout
    demo_ndr_enabled: bool = False  # the console's "+ Test NDR" button (POST /v1/sandbox/ndr on our key, D11)
    # Voice notes in the web chat (27 Dec): Sarvam speech-to-text (SARVAM_API_KEY); the text goes to the bot
    # as the customer's message. This is only the starting value: the desk's switch turns them on or off and
    # wins. Off by default: the audio reaches Sarvam unmasked, so set the Sarvam workspace to keep no data
    # (0-day retention) and get the client's OK before switching it on.
    voice_notes_enabled: bool = False
    stt_model: str = "saaras:v4"
    stt_mode: str = "transcribe"  # native script; "translit" = Latin script, "codemix" = mixed
    stt_timeout_s: float = 20.0
    voice_note_max_bytes: int = 1_500_000  # 25 s of browser audio is ~0.1-0.4 MB
    # Metrics (spec §8, PHASE_04 D12): the brief's RTO cost per return, and an ASSUMED share of re-attempts
    # that deliver. 0.70 is Ritu's target ("re-attempt success above 70%"), not a measured number.
    rto_cost_min_inr: float = 150.0
    rto_cost_max_inr: float = 200.0
    assumed_delivery_success: float = 0.70

    @property
    def cors_origin_list(self) -> tuple[str, ...]:
        return tuple(o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip() and o.strip() != "*")
    eval_hooks_enabled: bool = False
    test_mode_enabled: bool = False

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
