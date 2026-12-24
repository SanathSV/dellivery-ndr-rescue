"""Phase 2 T6: the address, prepaid and return playbooks in the agent harness (scripted model).

The model only ever passes placeholders; code checks the pincode (through an injected lookup),
asks again, reads the change back with real values for the customer and a masked copy for
the model.
"""

import json
from dataclasses import dataclass
from datetime import date

from app.agent.harness import Agent, HistoryItem, TurnInput
from app.agent.prompt import SYSTEM_PROMPT, Facts, context_message
from app.agent.tools import AskAgain, Confirm, Desk, Stage
from app.rules.masking import mask
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday 10:00: earliest bookable slot is Tue evening
TUE = date(2026, 12, 22)
THU = date(2026, 12, 24)
ADDRESS = Facts("ADDRESS_ISSUE", "Wakefit", "Mattress", "8,999", 1)
COD = Facts("COD_NOT_READY", "Plum", "Face wash", "1,299", 1)
REFUSED = Facts("CUSTOMER_REFUSED", "Mamaearth", "Shampoo", "449", 1)
GOLD = "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, 560038"
LINE1 = "Flat [N1], Shanti Apartments, Sector [N2]"


@dataclass(frozen=True)
class Answer:
    valid: bool
    serviceable: bool
    cached: bool = False


class Lookup:
    def __init__(self, table: dict[str, Answer | None] | None = None):
        self.table = table or {}
        self.asked: list[str] = []

    async def __call__(self, pincode: str):
        self.asked.append(pincode)
        return self.table.get(pincode, Answer(True, True))


def turn(text, facts=ADDRESS, lang="en", history=(), staged=None, mapping=None, lookup=None) -> TurnInput:
    masked, m = mask(text, dict(mapping or {}))
    return TurnInput(facts, NOW, lang, list(history), masked, m, staged, city="Bengaluru",
                     pincode_lookup=lookup if lookup is not None else Lookup())


async def run(llm, inp):
    return await Agent(llm, max_rounds=4).run_turn(inp)


def address_call(**over):
    args = {"line1": LINE1, "landmark": "SBI ATM", "pincode": "[PIN1]", **over}
    return call("stage_address", **args)


# --- address --------------------------------------------------------------------------


async def test_a_full_address_is_checked_and_read_back_with_real_values():
    lookup = Lookup()
    r = await run(FakeLlm(said("Updated!", address_call())), turn(GOLD, lookup=lookup))
    assert lookup.asked == ["560038"]
    assert isinstance(r.effect, Stage) and r.effect.action == "address"
    a = r.effect.address
    assert (a.line1, a.landmark, a.pincode, a.city) == ("Flat 302, Shanti Apartments, Sector 21", "SBI ATM",
                                                        "560038", "Bengaluru")
    assert (r.effect.date, r.effect.slot) == (TUE, "evening")  # no time named: the earliest slot
    assert r.reply.template_id == "readback.address.en"
    assert "Flat 302" in r.reply.text and "560038" in r.reply.text and "Bengaluru" in r.reply.text
    assert "Updated" not in r.reply.text
    # the model's copy keeps placeholders only
    assert "302" not in r.reply.safe_text and "560038" not in r.reply.safe_text and "Bengaluru" not in r.reply.safe_text
    assert "[PIN1]" in r.reply.safe_text and "[CITY]" in r.reply.safe_text


async def test_the_model_never_sees_the_address_digits_or_the_city():
    llm = FakeLlm(said(None, address_call()))
    r = await run(llm, turn(GOLD))
    sent = json.dumps(llm.requests, ensure_ascii=False)
    assert "302" not in sent and "560038" not in sent and "Bengaluru" not in sent
    # and the next turn's facts describe the staged address with placeholders only
    facts = context_message(ADDRESS, NOW, "en", r.effect, True)
    assert "[PIN1]" in facts and "560038" not in facts and "302" not in facts


async def test_a_named_time_is_used_for_the_delivery():
    r = await run(FakeLlm(said(None, address_call(day_offset=2, slot="morning"))),
                  turn(GOLD + ", deliver day after tomorrow morning"))
    assert (r.effect.date, r.effect.slot) == (THU, "morning")


async def test_a_time_the_customer_named_is_used_even_if_the_model_leaves_it_out():
    r = await run(FakeLlm(said(None, address_call())), turn(GOLD + ", deliver day after tomorrow morning"))
    assert (r.effect.date, r.effect.slot) == (THU, "morning")
    r = await run(FakeLlm(said(None, call("stage_prepaid"))), turn("UPI link, kal shaam", facts=COD, lang="hinglish"))
    assert (r.effect.date, r.effect.slot) == (date(2026, 12, 23), "evening")


async def test_digits_the_customer_never_wrote_are_refused():
    llm = FakeLlm(said(None, address_call(line1="Flat 302, Shanti Apartments")), said("Could you send the address again?"))
    r = await run(llm, turn(GOLD))
    assert r.effect is None
    assert "never wrote" in json.dumps(r.tool_log[0]["result"])


async def test_a_missing_landmark_is_asked_for_by_the_model():
    lookup = Lookup()
    llm = FakeLlm(said(None, address_call(landmark="")), said("Is there a landmark near your home?"))
    r = await run(llm, turn("Flat 302, Shanti Apartments, Sector 21, 560038", lookup=lookup))
    assert r.effect is None and r.tool_log[0]["result"]["missing"] == ["landmark"]
    assert lookup.asked == ["560038"]  # the pincode was still checked
    assert r.reply.text == "Is there a landmark near your home?"


async def test_no_landmark_is_accepted_when_the_customer_says_there_is_none():
    r = await run(FakeLlm(said(None, address_call(landmark="none"))), turn("no landmark, Flat 302, Sector 21, 560038"))
    assert isinstance(r.effect, Stage) and r.effect.address.landmark == ""


async def test_a_five_digit_pincode_is_asked_again_by_code_without_a_tms_call():
    lookup = Lookup()
    r = await run(FakeLlm(said(None, address_call())),
                  turn("Flat 302, Shanti Apartments, Sector 21, near SBI ATM, 56003", lookup=lookup))
    assert r.effect == AskAgain("pincode_invalid", "56003", "[PIN1]")
    assert r.reply.template_id == "ask_pincode_again.en" and "56003" in r.reply.text
    assert "56003" not in r.reply.safe_text and "[PIN1]" in r.reply.safe_text
    assert lookup.asked == []


async def test_a_pincode_the_tms_calls_invalid_is_asked_again():
    lookup = Lookup({"560038": Answer(False, False)})
    r = await run(FakeLlm(said(None, address_call())), turn(GOLD, lookup=lookup))
    assert isinstance(r.effect, AskAgain) and r.reply.template_id == "ask_pincode_again.en"


async def test_an_unserviceable_pincode_is_explained_then_a_second_one_goes_to_the_desk():
    lookup = Lookup({"560038": Answer(True, False), "411021": Answer(True, False)})
    first = await run(FakeLlm(said(None, address_call())), turn(GOLD, lookup=lookup))
    assert first.effect == AskAgain("pincode_not_serviceable", "560038", "[PIN1]")
    assert first.reply.template_id == "pincode_not_serviceable.en"

    history = [HistoryItem("customer", "..."), HistoryItem("bot", first.reply.safe_text, first.reply.template_id)]
    _, m = mask(GOLD, {})
    second = await run(FakeLlm(said(None, address_call(pincode="[PIN2]"))),
                       turn("411021 then", history=history, mapping=m, lookup=lookup))
    assert second.effect == Desk("not_serviceable")
    assert second.reply.template_id == "pincode_not_serviceable_desk.en" and "411021" in second.reply.text


async def test_the_corrected_pincode_is_read_back_after_a_wrong_one():
    """Gold must_reject_pincode: 5 digits, then 'Sorry, 411021 hai', then yes."""
    _, m = mask("Flat 302, Shanti Apartments, Sector 21, near SBI ATM, 56003", {})
    history = [HistoryItem("customer", "..."), HistoryItem("bot", "...", "ask_pincode_again.hinglish")]
    r = await run(FakeLlm(said(None, address_call(pincode="[PIN2]"))),
                  turn("Sorry, 411021 hai", lang="hinglish", history=history, mapping=m))
    assert r.effect.address.pincode == "411021" and r.reply.template_id == "readback.address.hinglish"
    assert "411021" in r.reply.text and "56003" not in r.reply.text


async def test_a_stale_pincode_from_the_model_is_swapped_for_the_one_the_customer_just_sent():
    """Seen in the model test (CONV055, CONV143): after "Sorry, 411021 hai" the model passed the old [PIN1]
    again, so the customer was asked about 56003 twice and never got a read-back."""
    _, m = mask("Flat 302, Shanti Apartments, Sector 21, near SBI ATM, 56003", {})
    history = [HistoryItem("customer", "..."), HistoryItem("bot", "...", "ask_pincode_again.hinglish")]
    llm = FakeLlm(said(None, address_call(pincode="[PIN1]")), said(None, address_call(pincode="[PIN2]")))
    r = await run(llm, turn("Sorry, 411021 hai", lang="hinglish", history=history, mapping=m))
    assert "[PIN2]" in json.dumps(r.tool_log[0]["result"])  # told which pincode is the new one
    assert r.effect.address.pincode == "411021" and r.reply.template_id == "readback.address.hinglish"


async def test_an_unserviceable_old_pincode_is_swapped_too_and_a_good_old_one_is_kept():
    _, m = mask(GOLD, {})
    lookup = Lookup({"560038": Answer(True, False)})
    llm = FakeLlm(said(None, address_call(pincode="[PIN1]")), said(None, address_call(pincode="[PIN2]")))
    r = await run(llm, turn("try 411021", mapping=m, lookup=lookup))
    assert r.effect.address.pincode == "411021"
    # an old pincode that is fine is not second-guessed (a new six digits may be something else)
    r = await run(FakeLlm(said(None, address_call(pincode="[PIN1]"))), turn("my flat is 411021", mapping=m))
    assert r.effect.address.pincode == "560038"


async def test_when_the_tms_cannot_answer_the_address_is_read_back_anyway():
    r = await run(FakeLlm(said(None, address_call())), turn(GOLD, lookup=Lookup({"560038": None})))
    assert isinstance(r.effect, Stage) and r.reply.template_id == "readback.address.en"


async def test_a_yes_to_the_address_readback_confirms_it():
    staged = Stage("address", TUE, "evening")
    r = await run(FakeLlm(said(None, call("confirm"))),
                  turn("Yes", history=[HistoryItem("bot", "...", "readback.address.en")], staged=staged))
    assert r.effect == Confirm(staged)


async def test_an_address_answered_in_text_gets_one_nudge():
    llm = FakeLlm(said("Thanks, noted your address."), said(None, address_call()))
    r = await run(llm, turn(GOLD))
    assert "missed_address" in r.guards and isinstance(r.effect, Stage)


async def test_the_rest_of_an_address_after_an_earlier_pincode_gets_the_nudge_too():
    """X30: "Pincode 226010 hai", then "Flat 12, Gomti Nagar, Hanuman Mandir ke paas" answered in text."""
    _, m = mask("Pincode 226010 hai", {})
    llm = FakeLlm(said("Ab pincode bhejiye."),
                  said(None, address_call(line1="Flat [N1], Gomti Nagar", landmark="Hanuman Mandir")))
    r = await run(llm, turn("Flat 12, Gomti Nagar, Hanuman Mandir ke paas", lang="hinglish", mapping=m))
    assert "missed_address" in r.guards
    assert r.effect.address.pincode == "226010" and r.effect.address.line1 == "Flat 12, Gomti Nagar"
    # a house number with no pincode anywhere yet: no nudge (the model rightly asks for it)
    r = await run(FakeLlm(said("Pincode kya hai?")), turn("Flat 12, Gomti Nagar", lang="hinglish"))
    assert "missed_address" not in r.guards


async def test_no_address_nudge_for_a_pincode_in_another_playbook():
    r = await run(FakeLlm(said("Which day suits you?")), turn("I live in 560038", facts=COD))
    assert "missed_address" not in r.guards


async def test_each_playbook_that_loops_rephrases_in_its_own_words():
    bad = address_call(line1="Flat 999")  # digits the customer never wrote: refused every round
    for facts, kind in ((ADDRESS, "rephrase_address"), (COD, "rephrase_cod"), (REFUSED, "rephrase_refused")):
        r = await Agent(FakeLlm(said(None, bad), said(None, bad)), max_rounds=2).run_turn(turn("hmm", facts=facts))
        assert "rounds_exhausted" in r.guards and r.reply.template_id == f"{kind}.en"


# --- prepaid --------------------------------------------------------------------------


async def test_pay_online_is_read_back_with_the_amount_and_slot():
    r = await run(FakeLlm(said(None, call("stage_prepaid"))), turn("Send me a UPI link", facts=COD))
    assert r.effect == Stage("prepaid", TUE, "evening")
    assert r.reply.template_id == "readback.prepaid.en" and "1,299" in r.reply.text


async def test_pay_online_with_a_day_named():
    r = await run(FakeLlm(said(None, call("stage_prepaid", day_offset=2, slot="morning"))),
                  turn("UPI link please, deliver day after tomorrow morning", facts=COD))
    assert r.effect == Stage("prepaid", THU, "morning")


# --- return to origin ------------------------------------------------------------------


async def test_a_refusal_is_read_back_as_a_return():
    r = await run(FakeLlm(said(None, call("stage_rto", reason="never_ordered"))),
                  turn("I never ordered this. Cancel it.", facts=REFUSED))
    assert r.effect == Stage("rto", reason="never_ordered")
    assert r.reply.template_id == "readback.rto.en" and "Shampoo" in r.reply.text


async def test_the_return_is_not_a_desk_case_any_more():
    llm = FakeLlm(said(None, call("hand_to_desk", reason="wants_return")), said(None, call("stage_rto", reason="not_wanted")))
    r = await run(llm, turn("I don't want it", facts=REFUSED))
    assert r.effect == Stage("rto", reason="not_wanted")
    assert "stage_rto" in json.dumps(r.tool_log[0]["result"])


async def test_a_yes_to_the_return_confirms_it():
    staged = Stage("rto", reason="never_ordered")
    r = await run(FakeLlm(said(None, call("confirm"))),
                  turn("Yes, correct", facts=REFUSED, history=[HistoryItem("bot", "...", "readback.rto.en")],
                       staged=staged))
    assert r.effect == Confirm(staged)


async def test_a_return_promise_written_by_the_model_is_blocked():
    llm = FakeLlm(said("Ok, your order will be returned."), said(None, call("stage_rto", reason="other")))
    r = await run(llm, turn("cancel it", facts=REFUSED))
    assert "false_claim" in r.guards and r.effect == Stage("rto", reason="other")


# --- same prompt for every playbook (prompt caching) ------------------------------------


async def test_every_playbook_sends_the_same_system_prompt_and_tool_list():
    seen = []
    for facts in (ADDRESS, COD, REFUSED, Facts("CUSTOMER_NOT_REACHABLE", "Plum", "x", "1", 1)):
        llm = FakeLlm(said("Which day suits you?"))
        await run(llm, turn("hello", facts=facts))
        seen.append((llm.requests[0][0]["content"], json.dumps(llm.tool_lists[0], sort_keys=True)))
    assert len(set(seen)) == 1 and seen[0][0] == SYSTEM_PROMPT


def test_each_reason_has_its_own_aim_in_the_facts():
    for facts, word in ((ADDRESS, "stage_address"), (COD, "stage_prepaid"), (REFUSED, "stage_rto")):
        assert word in context_message(facts, NOW, "en", None, False)
