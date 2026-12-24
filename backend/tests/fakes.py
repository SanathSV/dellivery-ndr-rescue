"""Scripted fake model shared by unit and integration tests (no network)."""

import asyncio
import json

from app.agent.sarvam import LlmReply, ToolCall, Usage


def call(name: str, **args) -> ToolCall:
    return ToolCall(f"call-{name}", name, args, json.dumps(args))


def said(text: str | None = None, *calls: ToolCall) -> LlmReply:
    return LlmReply(text, list(calls), "tool_calls" if calls else "stop", Usage(1000, 800, 50), 0.5, "fake")


class FakeLlm:
    """Returns the scripted replies in order; records every request. `delay_s` simulates latency."""

    def __init__(self, *replies, delay_s: float = 0.0):
        self.replies = list(replies)
        self.requests: list[list[dict]] = []
        self.tool_lists: list[list[dict]] = []
        self.delay_s = delay_s

    def add(self, *replies) -> None:
        self.replies.extend(replies)

    async def chat(self, messages, tools, tool_choice="auto"):
        self.requests.append(json.loads(json.dumps(messages)))
        self.tool_lists.append(json.loads(json.dumps(tools)))
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if not self.replies:
            raise AssertionError("the fake model was called more often than scripted")
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
