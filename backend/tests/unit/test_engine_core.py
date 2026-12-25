"""T9/T10: conversation core with a scripted fake model: STOP, PII, read-back, confirm, write result."""

import json
from datetime import date

from app.agent.harness import Agent
from app.agent.tools import Desk, Stage
from app.clock import FixedClock
from app.engine.core import PHASE_1_REASONS, ConversationCore, NdrView
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
NDR = NdrView("NDR1", "CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", 399, customer_name="Kavya Sharma",
              city="Mumbai", preferred_language="en")


def core_with(*replies, bot_reasons=None) -> tuple[ConversationCore, FakeLlm]:
    llm = FakeLlm(*replies)
    extra = {"bot_reasons": bot_reasons} if bot_reasons is not None else {}
    return ConversationCore(Agent(llm), FixedClock(NOW), **extra), llm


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


async def test_a_reason_switched_off_gets_one_polite_handoff():
    """BOT_REASONS without ADDRESS_ISSUE: the Phase 1 behaviour, as an off switch per playbook."""
    core, llm = core_with(bot_reasons=PHASE_1_REASONS)
    ndr = NdrView("NDR2", "ADDRESS_ISSUE", "Plum", "Face wash", 399, customer_name="Kavya Sharma")
    state, opener = core.start(ndr)
    assert opener == []
    out = await core.handle(ndr, state, "address galat hai")
    assert out.sent[0].template_id.startswith("desk_handoff.") and state.status == "desk"
    assert (await core.handle(ndr, state, "hello?")).sent == []
    assert llm.requests == []


async def test_after_booking_a_new_slot_goes_to_the_desk_and_the_same_slot_is_already_booked():
    core, _ = core_with(said(None, call("stage_reattempt", day_offset=2, slot="morning")),
                        said(None, call("stage_reattempt", day_offset=3, slot="evening")))
    state, _ = core.start(NDR)
    state.status, state.booked = "booked", Stage("reattempt", date(2026, 12, 24), "morning")
    same = await core.handle(NDR, state, "day after tomorrow morning, right?")
    assert same.sent[0].template_id == "already_booked.en" and same.effect is None and state.status == "booked"
    change = await core.handle(NDR, state, "make it Friday evening")
    assert change.effect == Desk("change_after_write") and state.status == "desk" and state.staged is None


def test_failure_after_the_holding_message_adds_no_second_message():
    core, _ = core_with()
    state, _ = core.start(NDR)
    state.status, state.pending_write = "confirming", Stage("reattempt", date(2026, 12, 24), "morning")
    assert core.after_write(NDR, state, ok=False, desk_reason="tms_mismatch", holding_sent=True) == []
    assert (state.status, state.desk_reason) == ("desk", "tms_mismatch")


def test_a_different_landed_slot_is_a_date_move_only_when_the_tms_moved_it():
    for moved, template, status in ((True, "date_moved.en", "booked"), (False, "desk_handoff.en", "desk")):
        core, _ = core_with()
        state, _ = core.start(NDR)
        state.status, state.pending_write = "confirming", Stage("reattempt", date(2026, 12, 24), "morning")
        sent = core.after_write(NDR, state, ok=True, landed=Stage("reattempt", date(2026, 12, 25), "morning"),
                                moved_by_tms=moved)
        assert sent[0].template_id == template and state.status == status
        assert state.booked == Stage("reattempt", date(2026, 12, 25), "morning")


async def test_a_reworded_opt_out_works_where_the_model_does_not_run():
    """A switched-off reason (no model runs): 'stop bhejna band karo' must opt out, before or after the hand-off."""
    from app.agent.tools import OptOut
    for first in (None, "address galat hai"):
        core, llm = core_with(bot_reasons=PHASE_1_REASONS)
        ndr = NdrView("NDR3", "ADDRESS_ISSUE", "Plum", "Face wash", 399, customer_name="Kavya Sharma")
        state, _ = core.start(ndr)
        if first:
            await core.handle(ndr, state, first)
            assert state.status == "desk"
        out = await core.handle(ndr, state, "stop bhejna band karo")
        assert state.status == "opted_out" and isinstance(out.effect, OptOut)
        assert [m.template_id for m in out.sent] == ["optout_confirmed.hinglish"]
        assert llm.requests == []


# --- Phase 2: results of chained writes, the return, the final-outcome guard ----------------------

from app.agent.tools import StagedAddress  # noqa: E402

ADDR = StagedAddress("Flat 302, Sector 21", "SBI ATM", "560038", "Bengaluru",
                     "Flat [N1], Sector [N2]", "SBI ATM", "[PIN1]")
ADDR_STAGE = Stage("address", date(2026, 12, 22), "evening", address=ADDR)
COD = NdrView("NDR4", "COD_NOT_READY", "Plum", "Face wash", 1299, customer_name="Kavya Sharma", city="Pune")
LINK = "https://pay.dellivery.example/DLV1"


def writing(stage: Stage, ndr: NdrView = NDR):
    core, _ = core_with()
    state, _ = core.start(ndr)
    state.status, state.pending_write = "confirming", stage
    return core, state


def test_address_booked_names_the_address_and_keeps_a_masked_copy():
    core, state = writing(ADDR_STAGE)
    sent = core.after_write(NDR, state, ok=True, landed=Stage("reattempt", date(2026, 12, 22), "evening"))
    assert sent[0].template_id == "booked_address.en" and "560038" in sent[0].text and "Bengaluru" in sent[0].text
    assert "560038" not in sent[0].safe_text and "[PIN1]" in sent[0].safe_text
    assert state.status == "booked" and state.booked == ADDR_STAGE


def test_a_refused_pincode_at_write_time_tells_the_customer_and_goes_to_the_desk():
    core, state = writing(ADDR_STAGE)
    sent = core.after_write(NDR, state, ok=False, desk_reason="tms_rejected:NOT_SERVICEABLE", pincode_refused=True)
    assert sent[0].template_id == "pincode_not_serviceable_desk.en" and "560038" in sent[0].text
    assert "[PIN1]" in sent[0].safe_text and state.desk_reason == "not_serviceable"


def test_prepaid_booked_sends_the_link_and_hides_it_from_the_model():
    core, state = writing(Stage("prepaid", date(2026, 12, 22), "evening"), COD)
    sent = core.after_write(COD, state, ok=True, landed=Stage("reattempt", date(2026, 12, 22), "evening"),
                            payment_link=LINK)
    assert sent[0].template_id == "booked_prepaid.en" and LINK in sent[0].text and LINK not in sent[0].safe_text


def test_prepaid_without_a_link_is_never_invented():
    core, state = writing(Stage("prepaid", date(2026, 12, 22), "evening"), COD)
    sent = core.after_write(COD, state, ok=True, landed=Stage("reattempt", date(2026, 12, 22), "evening"))
    assert sent[0].template_id == "holding.en" and state.desk_reason == "payment_link_missing"


def test_the_link_goes_out_even_after_the_holding_message_when_the_reattempt_failed():
    core, state = writing(Stage("prepaid", date(2026, 12, 22), "evening"), COD)
    sent = core.after_write(COD, state, ok=False, holding_sent=True, link_only=True, payment_link=LINK)
    assert sent[0].template_id == "payment_link_holding.en" and LINK in sent[0].text and state.status == "desk"


def test_nothing_is_sent_after_stop_whatever_the_write():
    for stage in (ADDR_STAGE, Stage("rto", reason="never_ordered")):
        core, state = writing(stage)
        state.status = "opted_out"
        assert core.after_write(NDR, state, ok=True, payment_link=LINK) == [] and state.booked == stage


async def test_after_a_return_asking_again_is_answered_and_anything_else_goes_to_the_desk():
    core, _ = core_with(said(None, call("stage_rto", reason="other")),
                        said(None, call("stage_reattempt", day_offset=1, slot="morning")))
    state, _ = core.start(NDR)
    state.status, state.booked = "returned", Stage("rto", reason="never_ordered")
    again = await core.handle(NDR, state, "cancel it")
    assert again.sent[0].template_id == "rto_confirmed.en" and state.status == "returned"
    other = await core.handle(NDR, state, "no wait, deliver tomorrow morning")
    assert isinstance(other.effect, Desk) and state.desk_reason == "change_after_write"


def test_a_shipment_returned_earlier_opens_with_the_return():
    core, _ = core_with()
    state, opener = core.start(NDR, booked=Stage("rto", reason="not_wanted"))
    assert state.status == "returned" and opener[0].template_id == "rto_confirmed.en"


def test_every_reason_has_its_own_opener():
    for reason in ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED", "ADDRESS_ISSUE", "COD_NOT_READY",
                   "CUSTOMER_REFUSED"):
        core, _ = core_with()
        ndr = NdrView("NDR9", reason, "Plum", "Face wash", 399, customer_name="Kavya Sharma")
        state, opener = core.start(ndr)
        assert state.status == "active" and opener[0].template_id == f"opener.{reason}.en"


# --- Phase 3: the one reminder and stale read-backs (PHASE_03 D3, D4) ---------------------------


def core_and_clock(*replies) -> tuple[ConversationCore, FixedClock]:
    clock = FixedClock(NOW)
    return ConversationCore(Agent(FakeLlm(*replies)), clock), clock


def test_a_customer_who_never_wrote_is_asked_the_openers_question_again():
    core, clock = core_and_clock()
    state, _ = core.start(NDR)
    clock.advance(minutes=45)
    sent, stale = core.reminder(NDR, state)
    assert stale is None and len(sent) == 1
    assert sent[0].template_id == "reminder.CUSTOMER_NOT_REACHABLE.en"
    assert "Fri 25 Dec" in sent[0].text and "STOP" in sent[0].text and "Kavya" not in sent[0].text


def test_the_reminders_last_day_is_computed_when_it_is_sent():
    core, clock = core_and_clock()
    state, _ = core.start(NDR)  # Tue: the window ends Fri 25 Dec
    clock.advance(days=1)  # Wed: the window now ends Sat 26 Dec
    sent, _ = core.reminder(NDR, state)
    assert "Sat 26 Dec" in sent[0].text


async def test_a_waiting_readback_gets_the_readback_reminder_and_a_yes_still_confirms():
    core, clock = core_and_clock(said(None, call("stage_reattempt", day_offset=2, slot="morning")),
                                 said(None, call("confirm")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "day after tomorrow morning")
    clock.advance(minutes=45)
    sent, stale = core.reminder(NDR, state)
    assert stale is None and sent[0].template_id == "reminder.readback.en"
    await core.handle(NDR, state, "yes")
    assert state.status == "confirming" and state.pending_write == Stage("reattempt", date(2026, 12, 24), "morning")


async def test_a_readback_whose_slot_passed_is_offered_again_at_the_next_slot():
    core, clock = core_and_clock(said(None, call("stage_reattempt", day_offset=0, slot="evening")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "today evening")
    clock.advance(hours=4, minutes=30)  # 14:30: today 16:00 is now within the 2 h buffer
    sent, stale = core.reminder(NDR, state)
    assert stale == Stage("reattempt", date(2026, 12, 22), "evening")
    assert state.staged == Stage("reattempt", date(2026, 12, 23), "morning")
    assert sent[0].template_id == "readback.alternative.en" and "Wed 23 Dec" in sent[0].text


async def test_a_late_yes_to_a_slot_that_passed_is_never_written_as_it_is():
    core, clock = core_and_clock(said(None, call("stage_reattempt", day_offset=0, slot="evening")),
                                 said(None, call("confirm")), said(None, call("confirm")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "today evening")
    clock.advance(hours=4, minutes=30)
    out = await core.handle(NDR, state, "yes")
    assert state.status == "active" and out.effect == Stage("reattempt", date(2026, 12, 23), "morning")
    assert out.sent[0].template_id == "readback.alternative.en"
    await core.handle(NDR, state, "yes")  # a yes to the new slot books that one
    assert state.status == "confirming" and state.pending_write == Stage("reattempt", date(2026, 12, 23), "morning")


async def test_a_customer_who_went_quiet_mid_chat_gets_the_general_reminder():
    core, clock = core_and_clock(said("Which day suits you?"))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "hello?")
    sent, _ = core.reminder(NDR, state)
    assert sent[0].template_id == "reminder.general.en"


# --- the last attempt, for "when did you come?" (25 Dec) --------------------------------------------


def test_the_model_gets_the_time_of_the_last_attempt_and_nothing_else_about_it():
    from datetime import datetime, timezone

    from app.agent.prompt import attempt_text, context_message

    at = datetime(2026, 12, 19, 8, 35, tzinfo=timezone.utc)  # 14:05 IST
    view = NdrView("NDR5", "CUSTOMER_NOT_REACHABLE", "Plum", "Face wash", 399, customer_name="Kavya Sharma",
                   city="Pune", attempted_at=at)
    facts = view.facts()
    assert attempt_text(facts) == "Saturday 19 Dec, 14:05 IST"
    context = context_message(facts, at, "en", None, False)
    assert "- last delivery attempt: Saturday 19 Dec, 14:05 IST" in context
    assert "Kavya" not in context and "Pune" not in context  # no name, no city
    assert attempt_text(NDR.facts()) is None  # nothing known: no line at all


async def test_a_language_asked_for_by_name_is_used_and_sticks():
    """25 Dec (user): Telugu and Kannada, and any of our languages asked for by name. A request
    stays in force while the customer types in Roman letters."""
    core, llm = core_with(said("సరే, ఏ రోజు రావాలి?"), said(None, call("stage_reattempt", day_offset=1, slot="evening")))
    state, _ = core.start(NDR)
    await core.handle(NDR, state, "Telugu lo cheppandi")
    assert state.language == "te" and "Telugu" in llm.requests[0][1]["content"]
    out = await core.handle(NDR, state, "repu evening")
    assert state.language == "te" and out.sent[0].template_id == "readback.reattempt.te"
    assert "సాయంత్రం" in out.sent[0].text and "అవును లేదా కాదు" in out.sent[0].text


async def test_kannada_script_gets_kannada_templates():
    core, _ = core_with(said(None, call("stage_reattempt", day_offset=1, slot="morning")))
    state, _ = core.start(NDR)
    out = await core.handle(NDR, state, "ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಬನ್ನಿ")
    assert state.language == "kn" and out.sent[0].template_id == "readback.reattempt.kn"
    assert "ಬೆಳಿಗ್ಗೆ" in out.sent[0].text
