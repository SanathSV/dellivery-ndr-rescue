"""Sarvam chat-completions client (CONV-06, T9).

`POST {base}/v1/chat/completions`, header `api-subscription-key`, OpenAI-style
`tools`. Verified live in the T0 smoke test (23 Dec 2026): tool calls come back
as `message.tool_calls[].function.arguments` (a JSON string), `content` may be
null or "\\n" next to them, and `reasoning_effort: null` turns reasoning off.

This module only talks HTTP and counts tokens and rupees. It never logs message
text (it may contain street names); it logs model, latency and token counts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

import httpx

from app.limiter import SlidingWindowLimiter

log = logging.getLogger(__name__)


class LlmError(Exception):
    """kind: transient (429/5xx/timeout/network), auth (401/403), quota (402), rejected (other 4xx)."""

    def __init__(self, kind: str, status: int | None, message: str):
        super().__init__(f"{kind} ({status}): {message}")
        self.kind = kind
        self.status = status
        self.message = message


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None when the model sent arguments that are not a JSON object
    raw_arguments: str

    def as_message(self) -> dict[str, Any]:
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.raw_arguments}}


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.prompt_tokens + other.prompt_tokens,
            self.cached_tokens + other.cached_tokens,
            self.completion_tokens + other.completion_tokens,
            self.reasoning_tokens + other.reasoning_tokens,
        )


@dataclass(frozen=True)
class Prices:
    """INR per 1M tokens."""

    input_per_m: float = 10.0
    cached_per_m: float = 0.25
    output_per_m: float = 25.0

    def cost_inr(self, u: Usage) -> Decimal:
        uncached = max(0, u.prompt_tokens - u.cached_tokens)
        total = (
            Decimal(str(self.input_per_m)) * uncached
            + Decimal(str(self.cached_per_m)) * u.cached_tokens
            + Decimal(str(self.output_per_m)) * u.completion_tokens  # includes reasoning tokens
        ) / Decimal(1_000_000)
        return total.quantize(Decimal("0.000001"))


@dataclass(frozen=True)
class LlmReply:
    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str | None
    usage: Usage
    latency_s: float
    model: str
    attempts: int = 1

    @property
    def text(self) -> str:
        return (self.content or "").strip()


class Llm(Protocol):
    """What the agent needs from a model. The real client and test fakes both satisfy it."""

    async def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tool_choice: str = "auto"
    ) -> LlmReply: ...


def parse_reply(body: dict[str, Any], latency_s: float, attempts: int = 1) -> LlmReply:
    choice = body["choices"][0]
    msg = choice.get("message") or {}
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        raw = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw)
            if not isinstance(args, dict):
                args = None
        except (TypeError, ValueError):
            args = None
        calls.append(ToolCall(tc.get("id") or "", fn.get("name") or "", args, raw if isinstance(raw, str) else json.dumps(raw)))
    u = body.get("usage") or {}
    details = u.get("prompt_tokens_details") or {}
    cdetails = u.get("completion_tokens_details") or {}
    usage = Usage(
        prompt_tokens=int(u.get("prompt_tokens") or 0),
        cached_tokens=int(details.get("cached_tokens") or 0),
        completion_tokens=int(u.get("completion_tokens") or 0),
        reasoning_tokens=int(cdetails.get("reasoning_tokens") or 0),
    )
    return LlmReply(msg.get("content"), calls, choice.get("finish_reason"), usage, latency_s,
                    body.get("model") or "", attempts)


def _classify(status: int) -> str:
    if status == 429 or status >= 500:
        return "transient"
    if status in (401, 403):
        return "auth"
    if status == 402:
        return "quota"
    return "rejected"


@dataclass
class SarvamClient:
    api_key: str = field(repr=False)
    model: str = "sarvam-105b"
    base_url: str = "https://api.sarvam.ai"
    timeout_s: float = 30.0
    reasoning_effort: str | None = None
    temperature: float | None = 0.2
    max_tokens: int = 512
    retries: int = 1  # spec: one retry, then the engine sends the holding message
    retry_delay_s: float = 1.0
    rate_limit_pause_s: float = 5.0  # after a 429 (Sarvam sends no Retry-After on chat 429s)
    # Sarvam limits the whole account (pay-as-you-go: 60 req/min, all keys share it). One
    # limiter per process; a second process on the same account is not seen by it.
    limiter: SlidingWindowLimiter | None = field(default=None, repr=False)
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False)
    _http: httpx.AsyncClient | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.api_key:
            raise ValueError("SARVAM_API_KEY is not set")
        effort = (self.reasoning_effort or "").strip().lower()
        self.reasoning_effort = None if effort in ("", "none", "null", "off") else effort

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout_s,
                transport=self.transport,
                headers={"api-subscription-key": self.api_key, "Content-Type": "application/json"},
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def __aenter__(self) -> SarvamClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def body(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tool_choice: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_tokens,
            # Sent explicitly: leaving it out means the server default (reasoning on).
            "reasoning_effort": self.reasoning_effort,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        if self.temperature is not None:
            body["temperature"] = self.temperature
        return body

    async def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tool_choice: str = "auto"
    ) -> LlmReply:
        body = self.body(messages, tools, tool_choice)
        last: LlmError | None = None
        for attempt in range(1, self.retries + 2):
            if self.limiter is not None:
                await self.limiter.acquire()
            started = time.perf_counter()
            try:
                r = await self._client().post("/v1/chat/completions", json=body)
            except httpx.TimeoutException:
                last = LlmError("transient", None, "timeout")
            except httpx.TransportError as exc:
                last = LlmError("transient", None, type(exc).__name__)
            else:
                latency = time.perf_counter() - started
                if r.status_code == 200:
                    try:
                        reply = parse_reply(r.json(), latency, attempt)
                    except (ValueError, KeyError, IndexError, TypeError) as exc:
                        last = LlmError("transient", 200, f"unreadable response ({type(exc).__name__})")
                    else:
                        log.info("sarvam %s %.2fs in=%d cached=%d out=%d tools=%d", reply.model or self.model,
                                 latency, reply.usage.prompt_tokens, reply.usage.cached_tokens,
                                 reply.usage.completion_tokens, len(reply.tool_calls))
                        return reply
                else:
                    last = LlmError(_classify(r.status_code), r.status_code, _error_message(r))
            log.warning("sarvam call failed (attempt %d): %s", attempt, last)
            if last.kind != "transient" or attempt > self.retries:
                break
            if last.status == 429 and self.limiter is not None:
                self.limiter.pause(self.rate_limit_pause_s)  # every caller in this process waits
            else:
                await asyncio.sleep(self.rate_limit_pause_s if last.status == 429 else self.retry_delay_s)
        assert last is not None
        raise last


def _error_message(r: httpx.Response) -> str:
    try:
        data = r.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            return str(err.get("code") or err.get("message") or "")[:200]
        return str(data)[:200]
    except ValueError:
        return r.text[:200]
