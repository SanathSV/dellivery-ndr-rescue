"""27 Dec: "which address do you have?" is answered by code from the NDR; the model never sees the address."""

import json
from dataclasses import replace

import pytest

from app.config import REPO_ROOT
from app.rules.address_ask import asks_for_address
from tests.fakes import call, said
from tests.unit.test_engine_core import NDR, core_with

HOME = replace(NDR, line1="Flat 302, Shanti Apartments, Sector 21", pincode="400053")


@pytest.mark.parametrize("text", [
    "what is my address?", "What's my current address", "which address do you have?", "is my address correct?",
    "mera address kya hai", "konsa address hai aapke paas", "address batao", "kis address pe bhejoge",
    "मेरा पता क्या है?", "என் முகவரி என்ன?", "నా చిరునామా ఏమిటి?", "ನನ್ನ ವಿಳಾಸ ಏನು?",
])
def test_address_questions(text):
    assert asks_for_address(text)


@pytest.mark.parametrize("text", [
    "my address is Flat 302, Shanti Apartments", "The address is wrong. It is Flat 302", "address change karna hai",
    "the address you have is old, new one: Sector 21 near SBI ATM", "is my address wrong?", "deliver tomorrow evening",
    "Haan sahi hai", "naya address: Shanti Apartments ke paas",
])
def test_not_address_questions(text):
    assert not asks_for_address(text)


def test_never_fires_in_the_300_samples():
    rows = [json.loads(line) for line in (REPO_ROOT / "data" / "sample_conversations.jsonl").read_text(
        encoding="utf-8").splitlines() if line.strip()]
    assert [t for r in rows for t in r["customer_turns"] if asks_for_address(t)] == []


async def test_the_address_comes_from_code_and_never_reaches_the_model():
    core, llm = core_with()  # the model must not be called
    state, _ = core.start(HOME)
    out = await core.handle(HOME, state, "what is my address?")
    m = out.sent[0]
    assert m.template_id == "address_on_file.en" and "Flat 302, Shanti Apartments, Sector 21, Mumbai 400053" in m.text
    assert "302" not in m.safe_text and "400053" not in m.safe_text and "[ADDRESS]" in m.safe_text
    assert llm.requests == [] and out.effect is None


async def test_the_model_sees_only_placeholders_afterwards():
    core, llm = core_with(said("Which day suits you?"))
    state, _ = core.start(HOME)
    await core.handle(HOME, state, "mera address kya hai")
    await core.handle(HOME, state, "ok thanks")
    sent = json.dumps(llm.requests, ensure_ascii=False)
    assert "Shanti" not in sent and "400053" not in sent and "[ADDRESS]" in sent


async def test_a_waiting_read_back_is_asked_again():
    core, _ = core_with(said(None, call("stage_reattempt", day_offset=1, slot="evening")))
    state, _ = core.start(HOME)
    await core.handle(HOME, state, "tomorrow evening")
    out = await core.handle(HOME, state, "which address do you have?")
    assert [m.template_id for m in out.sent] == ["address_on_file.en", "readback.reattempt.en"]
    assert state.staged is not None  # still waiting for the yes


async def test_no_address_on_the_ndr_leaves_it_to_the_model():
    core, llm = core_with(said("I can't see the address here. Which day suits you?"))
    state, _ = core.start(NDR)  # no line1 or pincode
    out = await core.handle(NDR, state, "what is my address?")
    assert out.sent[0].template_id is None and len(llm.requests) == 1


async def test_the_model_never_sends_a_word_placeholder():
    core, llm = core_with(said("We'll come to [ADDRESS]."), said("Which day suits you?"))
    state, _ = core.start(HOME)
    out = await core.handle(HOME, state, "ok")
    assert "[ADDRESS]" not in out.sent[0].text and len(llm.requests) == 2  # nudged once, then rewritten
