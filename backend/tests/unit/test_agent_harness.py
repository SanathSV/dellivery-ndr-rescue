"""T9: the agent harness with a scripted fake model (no network).

Each test scripts what the model "says" and checks what the harness lets through.
"""

import json
from datetime import date

import pytest

from app.agent.harness import Agent, HistoryItem, TurnInput
from app.agent.prompt import SYSTEM_PROMPT, Facts
from app.agent.sarvam import LlmError, LlmReply, ToolCall, Usage
from app.agent.tools import Confirm, Desk, OptOut, Stage
from app.rules.claims import find_claims
from app.rules.masking import mask
from tests.conftest import ist

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
FACTS = Facts("CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", "399", 1)
THU = date(2026, 12, 24)
READBACK = HistoryItem("bot", "Just to confirm: ...", "readback.reattempt.en")


def call(name: str, **args) -> ToolCall:
    return ToolCall(f"call-{name}", name, args, json.dumps(args))


def said(text: str | None = None, *calls: ToolCall) -> LlmReply:
    return LlmReply(text, list(calls), "tool_calls" if calls else "stop", Usage(1000, 800, 50), 0.5, "fake")


class FakeLlm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[list[dict]] = []

    async def chat(self, messages, tools, tool_choice="auto"):
        self.requests.append(json.loads(json.dumps(messages)))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def turn(text: str, lang: str = "en", history=(), staged=None, mapping=None) -> TurnInput:
    masked, m = mask(text, mapping or {})
    return TurnInput(FACTS, NOW, lang, list(history), masked, m, staged)


async def run(llm, inp):
    return await Agent(llm, max_rounds=4).run_turn(inp)


# --- happy path -------------------------------------------------------------------


async def test_stage_is_read_back_by_template_and_model_text_is_dropped():
    llm = FakeLlm(said("Slot stage kar diya gaya hai", call("stage_reattempt", day_offset=2, slot="morning")))
    r = await run(llm, turn("parso subah theek hai", "hinglish"))
    assert r.effect == Stage("reattempt", THU, "morning")
    assert r.reply.template_id == "readback.reattempt.hinglish"
    assert "Thu 24 Dec" in r.reply.text and "kar diya" not in r.reply.text


async def test_yes_after_readback_confirms_and_lets_the_engine_speak():
    staged = Stage("reattempt", THU, "morning")
    llm = FakeLlm(said(None, call("confirm")))
    r = await run(llm, turn("Yes, correct", history=[READBACK], staged=staged))
    assert r.effect == Confirm(staged) and r.reply is None


async def test_reworded_opt_out_gets_the_confirmation_template():
    r = await run(FakeLlm(said(None, call("opt_out"))), turn("messages bhejna band karo", "hinglish"))
    assert isinstance(r.effect, OptOut) and r.reply.template_id == "optout_confirmed.hinglish"


async def test_abuse_goes_to_the_desk_politely():
    r = await run(FakeLlm(said(None, call("hand_to_desk", reason="abusive"))), turn("you people are useless"))
    assert r.effect == Desk("abusive") and r.reply.template_id == "desk_handoff.en"


async def test_off_topic_text_reply_is_sent():
    r = await run(FakeLlm(said("I can only help with this delivery. Which day suits you?")), turn("who won the match?"))
    assert r.effect is None and r.reply.template_id is None and "delivery" in r.reply.text


# --- guards -------------------------------------------------------------------------


async def test_confirm_without_readback_is_refused():
    llm = FakeLlm(said(None, call("stage_reattempt", day_offset=2, slot="morning"), call("confirm")))
    r = await run(llm, turn("day after tomorrow morning, yes confirm it"))
    assert isinstance(r.effect, Stage)  # read back first; confirm comes next turn


async def test_false_booking_claim_is_never_sent():
    llm = FakeLlm(
        said("ठीक है, मैंने परसों सुबह का slot reschedule कर दिया है।"),
        said(None, call("stage_reattempt", day_offset=2, slot="morning")),
    )
    r = await run(llm, turn("परसों सुबह आ जाइए", "hi"))
    assert "false_claim" in r.guards and isinstance(r.effect, Stage)
    assert r.reply.template_id == "readback.reattempt.hi"
    assert llm.requests[1][-1]["role"] == "system"  # the nudge


async def test_missed_stage_is_nudged():
    llm = FakeLlm(said("Sure, see you then!"), said(None, call("stage_reattempt", day_offset=1, slot="evening")))
    r = await run(llm, turn("tomorrow evening please"))
    assert r.guards == ["missed_stage"] and r.effect == Stage("reattempt", date(2026, 12, 23), "evening")


async def test_promise_text_is_replaced_by_the_safe_template():
    r = await run(FakeLlm(said("OK, we will give you a 10% discount")), turn("give me discount"))
    assert r.guards == ["promise_blocked"] and r.reply.template_id == "promise_safe.en"


async def test_invented_placeholder_is_not_sent():
    llm = FakeLlm(said("Is your pincode [PIN7]?"), said("Which day and time suits you?"))
    r = await run(llm, turn("deliver soon"))
    assert r.guards == ["invented_placeholder"] and "[PIN7]" not in r.reply.text


async def test_model_day_that_contradicts_the_customer_is_sent_back():
    llm = FakeLlm(
        said(None, call("stage_reattempt", day_offset=1, slot="morning")),  # customer said parso (+2)
        said(None, call("stage_reattempt", day_offset=2, slot="morning")),
    )
    r = await run(llm, turn("parso subah", "hinglish"))
    assert r.effect == Stage("reattempt", THU, "morning")
    tool_msg = json.loads(llm.requests[1][-1]["content"])
    assert tool_msg["ok"] is False and tool_msg["customer_day_offset"] == 2


async def test_sunday_gets_an_alternative_and_no_stage():
    """The tool refuses Sunday and suggests Monday; the model offers it (no stage until they agree)."""
    llm = FakeLlm(
        said(None, call("stage_reattempt", date="2026-12-27", slot="morning")),
        said("We don't deliver on Sunday. Is Monday 28 Dec morning OK?"),
    )
    inp = turn("Sunday morning")
    inp.now = ist(2026, 12, 26, 10, 0)  # Saturday: Sunday is inside the window but closed
    r = await run(llm, inp)
    assert r.effect is None and r.guards == [] and "Monday" in r.reply.text
    assert json.loads(llm.requests[1][-1]["content"])["suggest"]["date"] == "2026-12-28"


async def test_rounds_exhausted_falls_back_to_a_template():
    llm = FakeLlm(*[said("Done, rescheduled!")] * 4)
    r = await run(llm, turn("whenever"))
    assert r.guards[-1] == "rounds_exhausted" and r.reply.template_id == "rephrase_slot.en"
    assert r.rounds == 4


async def test_model_failure_means_holding_message_and_desk():
    r = await run(FakeLlm(LlmError("transient", 503, "down")), turn("tomorrow morning"))
    assert r.effect == Desk("llm_error") and r.reply.template_id == "holding.en"


# --- PII ----------------------------------------------------------------------------------


async def test_unmasked_customer_digits_never_reach_the_model():
    llm = FakeLlm(said("ok"))
    inp = TurnInput(FACTS, NOW, "en", [], "call me on 9876543210", {})
    with pytest.raises(ValueError):
        await run(llm, inp)
    assert llm.requests == []


async def test_request_contains_masked_text_and_no_name():
    llm = FakeLlm(said("Which day suits you?"))
    await run(llm, turn("my number is 9876543210, pincode 411021"))
    sent = json.dumps(llm.requests[0], ensure_ascii=False)
    assert "9876543210" not in sent and "411021" not in sent and "[PHONE1]" in sent and "[PIN1]" in sent
    assert llm.requests[0][0]["content"] == SYSTEM_PROMPT  # identical first message: cacheable


def test_claims_lexicon_examples():
    assert find_claims("Your delivery has been rescheduled")
    assert find_claims("Kal shaam ka slot book kar diya")
    assert find_claims("பதிவு செய்யப்பட்டது")
    assert not find_claims("Which day and time suits you?")
    assert not find_claims("Kaunsa din aur samay theek rahega?")
