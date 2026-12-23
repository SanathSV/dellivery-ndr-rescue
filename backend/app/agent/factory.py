"""Build the Sarvam client and the agent from settings (one place for the wiring)."""

from __future__ import annotations

from app.agent.harness import Agent
from app.agent.sarvam import Prices, SarvamClient
from app.config import Settings, get_settings
from app.limiter import SlidingWindowLimiter


def make_sarvam(settings: Settings | None = None) -> SarvamClient:
    s = settings or get_settings()
    if s.sarvam_api_key is None or not s.sarvam_api_key.get_secret_value().strip():
        raise RuntimeError("SARVAM_API_KEY is not set in .env")
    return SarvamClient(
        api_key=s.sarvam_api_key.get_secret_value().strip(),
        model=s.sarvam_model,
        base_url=s.sarvam_base_url,
        timeout_s=s.sarvam_timeout_s,
        reasoning_effort=s.sarvam_reasoning_effort,
        temperature=s.sarvam_temperature,
        max_tokens=s.sarvam_max_tokens,
        # Even spacing: Sarvam refills continuously; in the 23 Dec eval a 50-call burst still drew 429s.
        limiter=SlidingWindowLimiter(s.sarvam_rate_per_min, min_interval_s=60 / s.sarvam_rate_per_min),
    )


def make_prices(settings: Settings | None = None) -> Prices:
    s = settings or get_settings()
    return Prices(s.sarvam_price_input_per_m, s.sarvam_price_cached_per_m, s.sarvam_price_output_per_m)


def make_agent(client: SarvamClient, settings: Settings | None = None) -> Agent:
    s = settings or get_settings()
    return Agent(client, make_prices(s), max_rounds=s.agent_max_rounds)
