"""T9: Sarvam client against recorded real responses (23 Dec 2026) and injected failures."""

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.agent.sarvam import LlmError, Prices, SarvamClient, Usage, parse_reply

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def client_with(handler, **kw) -> SarvamClient:
    return SarvamClient(api_key="sk_test_key", transport=httpx.MockTransport(handler), retry_delay_s=0, **kw)


def test_parses_a_recorded_tool_call():
    r = parse_reply(fixture("sarvam_tool_call.json"), 1.5)
    assert r.finish_reason == "tool_calls"
    assert [(c.name, c.arguments) for c in r.tool_calls] == [("stage_reattempt", {"slot": "evening", "day_offset": 1})]
    assert r.tool_calls[0].id.startswith("call-")
    assert r.usage == Usage(prompt_tokens=143, cached_tokens=32, completion_tokens=42, reasoning_tokens=0)


def test_parses_a_recorded_text_reply():
    r = parse_reply(fixture("sarvam_text_reply.json"), 1.0)
    assert r.tool_calls == [] and r.finish_reason == "stop" and r.text


def test_bad_tool_arguments_become_none_not_a_crash():
    body = fixture("sarvam_tool_call.json")
    body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{not json"
    assert parse_reply(body, 0).tool_calls[0].arguments is None


async def test_request_shape_and_auth_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("api-subscription-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=fixture("sarvam_tool_call.json"))

    async with client_with(handler) as c:
        await c.chat([{"role": "user", "content": "hi"}], [{"type": "function", "function": {"name": "x"}}])
    assert seen["url"] == "https://api.sarvam.ai/v1/chat/completions"
    assert seen["key"] == "sk_test_key"
    body = seen["body"]
    assert body["model"] == "sarvam-105b" and body["tool_choice"] == "auto"
    assert "reasoning_effort" in body and body["reasoning_effort"] is None  # sent explicitly: off


@pytest.mark.parametrize("value,expected", [("", None), ("none", None), ("off", None), ("low", "low")])
def test_reasoning_effort_setting(value, expected):
    assert SarvamClient(api_key="k", reasoning_effort=value).reasoning_effort == expected


async def test_one_retry_on_5xx_then_success():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, json={"error": {"code": "gateway_timeout_error"}}) if len(calls) == 1 \
            else httpx.Response(200, json=fixture("sarvam_text_reply.json"))

    async with client_with(handler) as c:
        r = await c.chat([], [])
    assert len(calls) == 2 and r.attempts == 2


async def test_gives_up_after_one_retry():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    async with client_with(handler) as c:
        with pytest.raises(LlmError) as e:
            await c.chat([], [])
    assert e.value.kind == "transient"


@pytest.mark.parametrize("status,kind", [(401, "auth"), (402, "quota"), (400, "rejected")])
async def test_non_retryable_errors_are_not_retried(status, kind):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, json={"error": {"code": "x"}})

    async with client_with(handler) as c:
        with pytest.raises(LlmError) as e:
            await c.chat([], [])
    assert e.value.kind == kind and len(calls) == 1


def test_key_never_in_repr():
    assert "sk_test_key" not in repr(SarvamClient(api_key="sk_test_key"))


def test_missing_key_fails_fast():
    with pytest.raises(ValueError):
        SarvamClient(api_key="")


def test_cost_uses_cached_rate_for_cached_tokens():
    # 1,000 prompt tokens of which 800 cached, 100 output: 200*10 + 800*0.25 + 100*25 = 4,700 / 1M
    assert Prices(10, 0.25, 25).cost_inr(Usage(1000, 800, 100, 0)) == Decimal("0.004700")


async def test_429_pauses_the_shared_limiter_then_retries():
    from app.limiter import SlidingWindowLimiter

    t = {"now": 0.0}
    lim = SlidingWindowLimiter(50, now=lambda: t["now"])
    calls = []

    def handler(request):
        calls.append(t["now"])
        if len(calls) == 1:
            t["now"] += 0.1
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded_error"}})
        return httpx.Response(200, json=fixture("sarvam_text_reply.json"))

    async def fake_sleep(seconds):
        t["now"] += seconds

    c = client_with(handler, limiter=lim, rate_limit_pause_s=5.0)
    original = lim.acquire
    lim.acquire = lambda sleep=None: original(sleep=fake_sleep)  # type: ignore[method-assign]
    r = await c.chat([], [])
    assert r.attempts == 2 and calls[1] >= 5.0  # waited out the pause before retrying
    await c.aclose()
