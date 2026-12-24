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

    eval_hooks_enabled: bool = False
    test_mode_enabled: bool = False

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
