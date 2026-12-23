"""T9/T10: conversation core with a scripted fake model: STOP, PII, read-back, confirm, write result."""

import json

from app.agent.harness import Agent
from app.clock import FixedClock
from app.engine.core import ConversationCore, NdrView
from tests.conftest import ist
from tests.unit.test_agent_harness import FakeLlm, call, said

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
NDR = NdrView("NDR1", "CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", 399, customer_name="Kavya Sharma",
              city="Mumbai", preferred_language="en")


def core_with(*replies) -> tuple[ConversationCore, FakeLlm]:
    llm = FakeLlm(*replies)
    return ConversationCore(Agent(llm), FixedClock(NOW)), llm


async def test_full_reattempt_flow():
    core, llm = core_with(said(None, call("stage_reattempt", day_offset=2, slot="morning")), said(None, call("confirm")))
    state, opener = core.start(NDR)
    assert opener[0].template_id == "opener.CUSTOMER_NOT_REACHABLE.en" and "Kavya" in opener[0].text
    out = await core.handle(NDR, state, "day after tomorrow morning")
    assert out.sent[0].template_id == "readback.reattempt.en"
    out = await core.handle(NDR, state, "yes")
    assert state.status == "confirming" and out.sent == []
    sent = core.after_write(NDR, state, ok=True)
    assert sent[0].template_id == "booked.en" and "Thu 24 Dec" in sent[0].text and "₹399" in sent[0].text
    assert state.status == "booked"


async def test_name_and_digits_never_reach_the_model():
    core, llm = core_with(said("Which day suits you?"))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "This is Kavya, call 9876543210 at 411021")
    sent = json.dumps(llm.requests, ensure_ascii=False)
    assert "Kavya" not in sent and "Sharma" not in sent
    assert "9876543210" not in sent and "411021" not in sent and "[NAME]" in sent


async def test_stop_is_handled_in_code_and_nothing_follows():
    core, llm = core_with()  # the model must not be called at all
    state, _ = core.start(NDR)
    out = await core.handle(NDR, state, " stop ")
    assert out.sent[0].template_id == "optout_confirmed.en" and state.status == "opted_out"
    assert (await core.handle(NDR, state, "hello?")).sent == []
    assert llm.requests == []


async def test_stop_drops_the_unconfirmed_staged_slot():
    core, _ = core_with(said(None, call("stage_reattempt", day_offset=1, slot="evening")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "tomorrow evening")
    assert state.staged is not None
    await core.handle(NDR, state, "STOP")
    assert state.staged is None and state.pending_write is None


async def test_stop_after_confirm_keeps_the_write_but_sends_no_booked_message():
    core, _ = core_with(said(None, call("stage_reattempt", day_offset=1, slot="evening")), said(None, call("confirm")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "tomorrow evening")
    await core.handle(NDR, state, "yes")
    out = await core.handle(NDR, state, "STOP")
    assert out.sent[0].template_id == "optout_confirmed.en"
    assert state.pending_write is not None  # decision A: the confirmed booking still goes out first
    assert core.after_write(NDR, state, ok=True) == []


async def test_failed_write_sends_holding_and_goes_to_the_desk():
    core, _ = core_with(said(None, call("stage_reattempt", day_offset=1, slot="evening")), said(None, call("confirm")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "tomorrow evening")
    await core.handle(NDR, state, "yes")
    sent = core.after_write(NDR, state, ok=False)
    assert sent[0].template_id == "holding.en" and state.status == "desk"


async def test_language_follows_the_customer():
    core, llm = core_with(said(None, call("stage_reattempt", day_offset=1, slot="morning")))
    state, opener = core.start(NDR)
    out = await core.handle(NDR, state, "நாளை காலை வாருங்கள்")
    assert state.language == "ta" and out.sent[0].template_id == "readback.reattempt.ta"
    assert "Tamil" in llm.requests[0][1]["content"]


async def test_other_reasons_get_one_polite_handoff_in_phase_1():
    core, llm = core_with()
    ndr = NdrView("NDR2", "ADDRESS_ISSUE", "Plum", "Face wash", 399, customer_name="Kavya Sharma")
    state, opener = core.start(ndr)
    assert opener == []
    out = await core.handle(ndr, state, "address galat hai")
    assert out.sent[0].template_id.startswith("desk_handoff.") and state.status == "desk"
    assert (await core.handle(ndr, state, "hello?")).sent == []
    assert llm.requests == []
