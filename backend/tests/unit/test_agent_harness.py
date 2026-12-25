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
from tests.fakes import FakeLlm, call, said

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
FACTS = Facts("CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", "399", 1)
THU = date(2026, 12, 24)
READBACK = HistoryItem("bot", "Just to confirm: ...", "readback.reattempt.en")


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


async def test_abuse_goes_to_the_desk_with_a_polite_close_and_the_ops_contact():
    r = await run(FakeLlm(said(None, call("hand_to_desk", reason="abusive"))), turn("you people are useless"))
    assert r.effect == Desk("abusive") and r.reply.template_id == "close_polite.en"
    assert "support@dellivery.example" in r.reply.text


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


async def test_sunday_is_refused_and_code_offers_monday_as_a_read_back():
    """The tool refuses Sunday; code stages the nearest slot and asks for a yes with its own template."""
    llm = FakeLlm(said(None, call("stage_reattempt", date="2026-12-27", slot="morning")))
    inp = turn("Sunday morning")
    inp.now = ist(2026, 12, 26, 10, 0)  # Saturday: Sunday is inside the window but closed
    r = await run(llm, inp)
    assert r.effect == Stage("reattempt", date(2026, 12, 28), "morning") and r.effect.offered_instead
    assert r.reply.template_id == "readback.alternative.en" and "Mon 28 Dec" in r.reply.text
    assert r.rounds == 1


async def test_yes_to_the_offered_slot_confirms_it():
    staged = Stage("reattempt", date(2026, 12, 28), "morning", offered_instead=True)
    offer = HistoryItem("bot", "That slot isn't available ...", "readback.alternative.en")
    inp = turn("ok", history=[offer], staged=staged)
    inp.now = ist(2026, 12, 26, 10, 0)  # the Saturday of the offer above: Mon 28 is bookable
    r = await run(FakeLlm(said(None, call("confirm"))), inp)
    assert r.effect == Confirm(staged)


async def test_model_cannot_stage_another_day_than_the_weekday_asked_for():
    """'Sunday' on a Tuesday is outside the window; staging Thursday instead is refused (X05)."""
    llm = FakeLlm(
        said(None, call("stage_reattempt", day_offset=2, slot="morning")),
        said("We can only deliver up to Friday 25 Dec. Which day until then suits you?"),
    )
    r = await run(llm, turn("Sunday morning please"))
    assert r.effect is None
    assert json.loads(llm.requests[1][-1]["content"])["problem"] == "day does not match the customer's words"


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


async def test_a_written_date_reaches_the_model_as_a_weekday_and_is_cross_checked():
    llm = FakeLlm(
        said(None, call("stage_reattempt", day_offset=3, slot="afternoon")),  # wrong: 24th is Thursday (+2)
        said(None, call("stage_reattempt", day_offset=2, slot="afternoon")),
    )
    masked, m = mask("24th dec afternoon", {}, today=NOW.date())
    r = await run(llm, TurnInput(FACTS, NOW, "en", [], masked, m))
    facts = llm.requests[0][1]["content"]
    assert "[DATE1] = Thursday, day_offset 2" in facts
    assert "24th" not in json.dumps(llm.requests[0])
    assert r.effect == Stage("reattempt", THU, "afternoon")


async def test_the_same_reply_twice_is_not_sent():
    same = "Which day and time works for you?"
    llm = FakeLlm(said(same), said(None, call("hand_to_desk", reason="unclear")))
    hist = [HistoryItem("customer", "[N1] baje"), HistoryItem("bot", same)]
    r = await run(llm, turn("[N1] baje please", history=hist))
    assert r.guards == ["repeated_reply"] and r.effect == Desk("unclear")


async def test_reworded_opt_out_is_enforced_even_if_the_model_keeps_chatting():
    """Live eval 23 Dec: 'stop bhejna band karo' got 'Theek hai... lekin kaunsa din?' and no opt-out."""
    chatty = said("Theek hai, main ab message nahi bhejunga. Lekin kaunsa din theek rahega?")
    r = await run(FakeLlm(chatty, chatty), turn("stop bhejna band karo", "hinglish"))
    assert r.guards == ["missed_opt_out", "opt_out_by_rule"]
    assert isinstance(r.effect, OptOut) and r.reply.template_id == "optout_confirmed.hinglish"


async def test_one_nudge_is_usually_enough_for_opt_out():
    llm = FakeLlm(said("Ok, which day?"), said(None, call("opt_out")))
    r = await run(llm, turn("please stop messaging me"))
    assert r.guards == ["missed_opt_out"] and isinstance(r.effect, OptOut)


async def test_first_ask_for_a_later_day_is_answered_not_handed_over():
    llm = FakeLlm(
        said(None, call("hand_to_desk", reason="beyond_window")),
        said(None, call("stage_reattempt", day_offset=6, slot="evening")),
        said("We can deliver up to Friday 25 Dec. Which day until then suits you?"),
    )
    r = await run(llm, turn("next Monday evening"))
    assert r.effect is None and "Friday" in r.reply.text
    assert [json.loads(m["content"])["ok"] for m in llm.requests[-1] if m["role"] == "tool"] == [False, False]


async def test_insisting_on_a_later_day_goes_to_the_desk():
    hist = [HistoryItem("customer", "next Monday evening"), HistoryItem("bot", "We can deliver up to Friday 25 Dec.")]
    r = await run(FakeLlm(said(None, call("hand_to_desk", reason="beyond_window"))),
                  turn("no, only Monday", history=hist))
    assert r.effect == Desk("beyond_window")


# --- numbers the model types itself (24 Dec web chat: a pincode said in Telugu words) ----------------


async def test_a_number_the_model_typed_itself_is_sent_back():
    llm = FakeLlm(said("Got it: PIN 560 100. What is your flat number?"),
                  said("Please type your pincode in digits."))
    r = await run(llm, turn("new pin code is five six zero one zero zero"))
    assert r.guards == ["typed_number"] and r.reply.text == "Please type your pincode in digits."


async def test_placeholders_and_the_order_amount_are_not_typed_numbers():
    inp = turn("my pincode is 560100")
    inp.facts = Facts("CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", "12,499", 1)
    for text in ("Thanks, I have pincode [PIN1]. What is your flat number?",
                 "Your Plum order of Rs 12,499 (Rs 12499 cash) is waiting. Which day suits you?"):
        r = await run(FakeLlm(said(text)), inp)
        assert r.guards == [] and r.reply.text == text


async def test_the_model_is_told_what_each_customer_number_is_never_its_digits():
    inp = turn("It's 560100, flat 12")
    context = Agent.messages_for(inp)[1]["content"]
    assert "- [PIN1] = a 6-digit pincode" in context and "- [N1] = a 2-digit number" in context
    assert "560100" not in context and "12" not in context.split("numbers the customer typed")[1]


def test_the_last_attempt_is_in_the_facts_for_parcel_questions():
    from datetime import datetime, timezone

    inp = turn("when did your courier come?")
    inp.facts = Facts("CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", "399", 2,
                      attempted_at=datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc))
    context = Agent.messages_for(inp)[1]["content"]
    assert "- last delivery attempt: Monday 21 Dec, 18:30 IST" in context
    assert "when the courier came" in SYSTEM_PROMPT


# --- 25 Dec: paying online answered in text (model test CONV144) ----------------------------------


def cod_turn(text: str, lang: str = "hinglish", prepaid_allowed: bool = True, staged=None, history=()) -> TurnInput:
    masked, m = mask(text, {})
    facts = Facts("COD_NOT_READY", "Bewakoof", "your order", "499", 1, prepaid_allowed=prepaid_allowed)
    return TurnInput(facts, NOW, lang, list(history), masked, m, staged)


async def test_asking_to_pay_online_answered_in_text_is_nudged_to_stage_prepaid():
    llm = FakeLlm(said("Theek hai, delivery ke liye kaunsa din chahiye?"), said(None, call("stage_prepaid")))
    r = await run(llm, cod_turn("Cash nahi tha. Online pay kar sakta hoon kya?"))
    assert r.guards == ["missed_prepaid"] and r.effect.action == "prepaid"
    assert r.reply.template_id == "readback.prepaid.hinglish"


async def test_the_online_nudge_happens_once_and_never_when_prepaid_is_off_or_already_read_back():
    llm = FakeLlm(said("Kaunsa din?"), said("Kaunsa din theek rahega?"))
    r = await run(llm, cod_turn("online pay karna hai"))
    assert r.guards == ["missed_prepaid"] and r.effect is None  # the model kept to text: it goes out
    r = await run(FakeLlm(said("Sirf cash chalega. Kaunsa din?")), cod_turn("online pay karna hai", prepaid_allowed=False))
    assert r.guards == []
    staged = Stage("prepaid", THU, "morning")
    readback = HistoryItem("bot", "Confirm kar dein: ...", "readback.prepaid.hinglish")
    r = await run(FakeLlm(said("Haan, link aapko booking ke baad milega.")),
                  cod_turn("link kab aayega online wala?", staged=staged, history=[readback]))
    assert "missed_prepaid" not in r.guards


async def test_ordinary_slot_replies_are_not_read_as_paying_online():
    r = await run(FakeLlm(said("Kaunsa samay?")), cod_turn("kal aa jana, cash ready rahega"))
    assert "missed_prepaid" not in r.guards
