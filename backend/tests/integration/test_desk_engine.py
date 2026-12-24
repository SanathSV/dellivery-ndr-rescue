"""Phase 4: the engine's desk steps end to end (scripted model + Postgres + job queue + fake TMS).

Claim, takeover (the bot paused, STOP still works), agent messages (send-time opt-out check, no
promises), hand back (the opener for a conversation the bot never opened), desk bookings through the
bot's write path (same keys, "Booked ✔", one outcome per shipment), retry with the same key, a rewrite
after a 422, close, and brand rules (prepaid off; never for eval conversations).
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import update

from app.engine.engine import DeskError
from app.models import Conversation, Event, Job, Message, Ndr
from app.rules.brands import BrandRules
from tests.fakes import said
from tests.integration.test_engine import NDRS, THU, make  # noqa: F401 (make is the fixture)

pytestmark = pytest.mark.integration

HELLO = said("How can I help with your delivery?")


async def _desk_conv(w, i: int = 1, reason: str = "high_value") -> str:
    return await w.engine.start_at_desk(w.pks[i], source="web", reason=reason)


async def test_takeover_pauses_the_bot_and_the_agent_writes(make):
    w = await make()
    cid, _ = await w.start(1)
    await w.engine.take_over(cid, "Priya")
    assert await w.say(cid, "hello? anyone there") == []  # no model call: FakeLlm has nothing scripted
    conv = await w.conv(cid)
    assert (conv.taken_over_by, conv.claimed_by, conv.silence_deadline) == ("Priya", "Priya", None)
    mid = await w.engine.agent_message(cid, "Priya", "Hi, this is Priya. Call me on 9811122233 if needed.")
    msgs = await w.rows(Message, conversation_id=cid)
    agent_msg = next(m for m in msgs if m.id == mid)
    assert (agent_msg.sender, agent_msg.author, agent_msg.direction) == ("agent", "Priya", "out")
    assert "9811122233" not in agent_msg.safe_text and "[NUMBER]" in agent_msg.safe_text
    with pytest.raises(DeskError) as e:
        await w.engine.agent_message(cid, "Ravi", "hello")
    assert e.value.status == 409


async def test_stop_during_a_takeover_opts_out_and_blocks_the_agent(make):
    w = await make()
    cid, _ = await w.start(1)
    await w.engine.take_over(cid, "Priya")
    sent = await w.say(cid, "STOP")
    assert len(sent) == 1 and (await w.out_templates(cid))[-1] == "optout_confirmed.en"
    assert (await w.conv(cid)).state == "opted_out"
    with pytest.raises(DeskError) as e:
        await w.engine.agent_message(cid, "Priya", "Sorry to bother you")
    assert e.value.status == 409 and "opted out" in e.value.message
    jobs = await w.finish_jobs()
    assert [(j.action, j.status) for j in jobs] == [("opt-out", "done")]


async def test_reworded_opt_out_during_a_takeover_counts_too(make):
    w = await make()
    cid, _ = await w.start(1)
    await w.engine.take_over(cid, "Priya")
    await w.say(cid, "please stop messaging me")
    assert (await w.conv(cid)).state == "opted_out"


async def test_claims_stop_two_agents_from_taking_the_same_item(make):
    w = await make()
    cid = await _desk_conv(w)
    await w.engine.claim(cid, "Priya")
    await w.engine.claim(cid, "Priya")  # again: fine
    for step in (w.engine.claim, w.engine.take_over, w.engine.release):
        with pytest.raises(DeskError) as e:
            await step(cid, "Ravi")
        assert e.value.status == 409 and "Priya" in e.value.message
    await w.engine.release(cid, "Priya")
    await w.engine.claim(cid, "Ravi")
    assert (await w.conv(cid)).claimed_by == "Ravi"
    assert "desk_claimed" in await w.event_types(cid) and "desk_released" in await w.event_types(cid)


async def test_hand_back_lets_the_bot_answer_again(make):
    w = await make()
    w.llm.add(HELLO)
    cid, _ = await w.start(1)
    await w.engine.take_over(cid, "Priya")
    await w.say(cid, "hi")
    assert await w.engine.hand_back(cid, "Priya") == []
    conv = await w.conv(cid)
    assert (conv.taken_over_by, conv.claimed_by, conv.state) == (None, None, "active")
    assert await w.say(cid, "when will it come?") == ["How can I help with your delivery?"]


async def test_hand_back_of_a_high_value_item_sends_the_opener(make):
    w = await make()
    cid = await _desk_conv(w)
    assert await w.rows(Message, conversation_id=cid) == []  # no bot contact (INT-05)
    await w.engine.claim(cid, "Priya")
    sent = await w.engine.hand_back(cid, "Priya")
    assert len(sent) == 1 and await w.out_templates(cid) == ["opener.CUSTOMER_NOT_REACHABLE.en"]
    conv = await w.conv(cid)
    assert conv.state == "active" and conv.silence_deadline is not None  # the bot waits for the customer now


async def test_a_claimed_silence_handoff_stays_with_the_desk_when_the_customer_writes(make):
    w = await make()
    cid, _ = await w.start(1)
    async with w.sm() as s, s.begin():
        await s.execute(update(Conversation).where(Conversation.id == cid)
                        .values(state="desk", desk_reason="no_reply", silence_deadline=None))
    await w.engine.claim(cid, "Priya")
    assert await w.say(cid, "sorry, was busy") == []  # D8: no model call, the agent answers
    conv = await w.conv(cid)
    assert (conv.state, conv.desk_reason) == ("desk", "no_reply")
    assert "resumed_after_handoff" not in await w.event_types(cid)


async def test_desk_books_through_the_same_write_path_once(make):
    w = await make()
    cid = await _desk_conv(w)
    sent = await w.engine.desk_book(cid, "Priya", "reattempt", day=THU, slot="morning")
    assert len(sent) == 1 and "✔" in sent[0] and (await w.out_templates(cid))[-1] == "booked.en"
    awb = NDRS[1]["awb"]
    assert w.fake.bookings(awb) == 1 and w.fake.shipments[awb]["next_attempt"] == {"date": "2026-12-24",
                                                                                     "slot": "morning"}
    assert [c.idempotency_key for c in w.fake.writes()] == [f"{NDRS[1]['ndr_id']}:reattempt"]
    conv = await w.conv(cid)
    assert (conv.state, conv.outcome, conv.claimed_by) == ("booked", "rescue_booked", "Priya")
    desk_events = [e for e in await w.rows(Event, conversation_id=cid) if e.type == "desk_action"]
    assert desk_events and desk_events[0].actor == "agent:Priya"
    for action in ("reattempt", "rto"):  # D10: no second write after a booking
        with pytest.raises(DeskError) as e:
            await w.engine.desk_book(cid, "Priya", action, day=THU, slot="evening")
        assert e.value.status == 409
    assert w.fake.bookings(awb) == 1


async def test_desk_refuses_a_slot_that_cannot_be_booked(make):
    w = await make()
    cid = await _desk_conv(w)
    sunday, too_far, too_soon = date(2026, 12, 27), date(2026, 12, 30), date(2026, 12, 22)
    for day, slot in ((sunday, "morning"), (too_far, "morning"), (too_soon, "morning")):
        with pytest.raises(DeskError) as e:  # Sunday, beyond the window, less than 2 h away
            await w.engine.desk_book(cid, "Priya", "reattempt", day=day, slot=slot)
        assert e.value.status == 422
    assert w.fake.writes() == []


async def test_a_failed_write_is_retried_from_the_desk_with_the_same_key(make):
    w = await make()
    cid = await _desk_conv(w)
    w.fake.inject("500", "500", path_contains="/reattempt")  # first send + one retry (FAST: retry_max=1)
    await w.engine.desk_book(cid, "Priya", "reattempt", day=THU, slot="morning")
    conv = await w.conv(cid)
    assert conv.state == "desk" and conv.booking["settled"] == "failed"
    with pytest.raises(DeskError):
        await w.engine.desk_book(cid, "Priya", "reattempt", day=THU, slot="evening")  # may have landed: retry only
    sent = await w.engine.desk_retry(cid, "Priya")
    assert any("✔" in t for t in sent)
    awb, key = NDRS[1]["awb"], f"{NDRS[1]['ndr_id']}:reattempt"
    assert w.fake.bookings(awb) == 1
    assert {c.idempotency_key for c in w.fake.writes()} == {key}
    assert (await w.conv(cid)).state == "booked"
    jobs = [j for j in await w.rows(Job) if j.kind == "write"]
    assert len(jobs) == 1 and jobs[0].status == "done"


async def test_a_refused_address_is_rewritten_under_the_same_key(make):
    w = await make()
    cid = await _desk_conv(w, 4)
    bad = {"line1": "Flat 12, Gomti Nagar", "landmark": "near SBI ATM", "pincode": "999999"}
    await w.engine.desk_book(cid, "Priya", "address", day=THU, slot="evening", address=bad)
    conv = await w.conv(cid)
    assert conv.state == "desk" and conv.desk_reason == "not_serviceable"
    with pytest.raises(DeskError) as e:
        await w.engine.desk_retry(cid, "Priya")  # a 422: book again with a new address instead
    assert e.value.status == 409
    good = {**bad, "pincode": "226010"}
    sent = await w.engine.desk_book(cid, "Priya", "address", day=THU, slot="evening", address=good)
    assert any("✔" in t for t in sent)
    awb = NDRS[4]["awb"]
    assert w.fake.bookings(awb) == 1 and w.fake.shipments[awb]["address"]["pincode"] == "226010"
    keys = [c.idempotency_key for c in w.fake.writes()]
    assert set(keys) == {f"{NDRS[4]['ndr_id']}:address", f"{NDRS[4]['ndr_id']}:reattempt"}
    assert len([j for j in await w.rows(Job) if j.kind == "write"]) == 2  # the same two jobs, sent again


async def test_close_then_a_new_message_goes_back_to_the_desk_queue(make):
    w = await make()
    cid, _ = await w.start(1)
    await w.engine.desk_close(cid, "Priya")
    conv = await w.conv(cid)
    assert (conv.state, conv.outcome) == ("closed", "desk_closed") and conv.resolved_at is not None
    assert await w.say(cid, "hello?") == []  # no model call
    conv = await w.conv(cid)
    assert (conv.state, conv.desk_reason) == ("desk", "wrote_after_close")


async def test_an_agent_message_never_promises_a_discount(make):
    w = await make()
    cid, _ = await w.start(1)
    await w.engine.take_over(cid, "Priya")
    with pytest.raises(DeskError) as e:
        await w.engine.agent_message(cid, "Priya", "I can give you a 10% discount if you accept it")
    assert e.value.status == 422


async def test_every_saved_step_tells_the_live_pages(make):
    w = await make()
    seen: list[tuple[str, str]] = []
    w.engine.on_change = lambda cid, kind: seen.append((cid, kind))
    cid, _ = await w.start(1)
    await w.engine.take_over(cid, "Priya")
    await w.engine.agent_message(cid, "Priya", "Hello from the team")
    await w.say(cid, "ok")
    assert [k for c, k in seen if c == cid] == ["started", "desk", "message", "message"]


async def test_prepaid_off_for_the_brand_gives_the_cash_only_opener_and_no_prepaid_tool(make):
    w = await make()
    cash_only = BrandRules(Decimal(1500), prepaid_allowed=False, custom=True)

    async def rules(_brand):
        return cash_only

    w.engine.brand_rules = rules
    pk = w.pks[1]
    async with w.sm() as s, s.begin():
        await s.execute(update(Ndr).where(Ndr.id == pk).values(reason_code="COD_NOT_READY"))
    r = await w.engine.start_conversation(pk, source="web")
    assert await w.out_templates(r.conversation_id) == ["opener.COD_NOT_READY.cash_only.en"]
    assert "online" not in r.messages[0].lower() and "link" not in r.messages[0].lower()
    w.llm.add(said("Which day will the cash be ready?"))
    await w.say(r.conversation_id, "can I pay by UPI?")
    tools = [t["function"]["name"] for t in w.llm.tool_lists[-1]]
    assert "stage_prepaid" not in tools and "stage_reattempt" in tools
    assert "NOT available for this brand" in w.llm.requests[-1][1]["content"]
    await w.engine.take_over(r.conversation_id, "Priya")
    with pytest.raises(DeskError) as e:
        await w.engine.desk_book(r.conversation_id, "Priya", "prepaid", day=THU, slot="morning")
    assert e.value.status == 409
    # Eval conversations always get the defaults (D16): the normal opener with the online option.
    ev = await w.engine.start_conversation(pk, source="eval", is_eval=True)
    assert await w.out_templates(ev.conversation_id) == ["opener.COD_NOT_READY.en"]


async def test_a_high_value_web_chat_gets_one_holding_line(make):
    w = await make()
    cid = await w.engine.start_at_desk(w.pks[1], source="web", reason="high_value", holding_line=True)
    assert await w.out_templates(cid) == ["desk_handoff.en"]
    conv = await w.conv(cid)
    assert (conv.state, conv.desk_reason, conv.silence_deadline) == ("desk", "high_value", None)

