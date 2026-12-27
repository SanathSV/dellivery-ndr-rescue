"""Phase 4: the web chat and the desk console through the real app (TestClient + lifespan, WebSockets),
Postgres, two fake TMS tenants (ours and a judge's) and a scripted model.

Covers PHASE_04 §11 criteria 1–4 and 6–10 at the API level: AWB + last 4 entry, lockout, judges'
conversations unreachable, live pushes on both sockets, takeover and hand back, desk bookings, the
test-NDR button, brand rules with their audit, metrics, CORS and the origin check, and the flags.
"""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.websockets import WebSocketDisconnect

from app.agent.harness import Agent
from app.api.chat import NO_MATCH
from app.clock import FixedClock
from app.config import Settings
from app.main import create_app
from app.tms.fake import SANDBOX_PHONE, FakeTms
from tests.conftest import ist
from tests.fakes import FakeLlm, call, said
from tests.integration.conftest import TABLES

pytestmark = pytest.mark.integration

NOW = ist(2026, 12, 22, 10, 0)  # Tuesday
OUR_KEY, JUDGE_KEY = "our-key-9876543210", "judge-key-0123456789"
SITE = "https://ndr-demo.web.app"
PASSWORD = "desk-pass-123"
STAGE = said(None, call("stage_reattempt", day_offset=2, slot="morning"))
CONFIRM = said(None, call("confirm"))


def ndr(i: int, cod: int = 399, brand: str = "Plum", reason: str = "CUSTOMER_NOT_REACHABLE") -> dict:
    return {
        "ndr_id": f"NDRW{i:05d}", "awb": f"DLVW{i:06d}", "brand": brand, "reason_code": reason,
        "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z", "payment_mode": "COD", "cod_amount": cod,
        "customer": {"name": "Kavya Sharma", "phone": f"970000{i:04d}", "preferred_language": "en"},
        "address": {"line1": "Flat 302", "city": "Mumbai", "pincode": "400013"},
        "items": [{"sku": "SKU1", "name": "Face wash", "qty": 1}],
    }


@pytest.fixture
def db_url(migrated_db_url):
    async def truncate():
        engine = create_async_engine(migrated_db_url)
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        await engine.dispose()
    asyncio.run(truncate())
    return migrated_db_url


class Tenants:
    def __init__(self):
        self.ours = FakeTms(api_key=OUR_KEY, clock=FixedClock(NOW))
        self.judge = FakeTms(api_key=JUDGE_KEY, clock=FixedClock(NOW))
        self.ours.add_ndr(ndr(1))
        self.ours.add_ndr(ndr(2, cod=2500))
        self.judge.add_ndr(ndr(9))

    def transport(self) -> httpx.MockTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            judge = request.headers.get("Authorization") == f"Bearer {JUDGE_KEY}"
            return await (self.judge if judge else self.ours).handler(request)
        return httpx.MockTransport(handler)


def client(db_url: str, tenants: Tenants, llm: FakeLlm, **extra) -> TestClient:
    values = dict(database_url=db_url, tms_base_url="https://fake.tms", tms_api_key=OUR_KEY,
                  eval_hooks_enabled=True, internal_api_enabled=False, intake_enabled=False, pacer_enabled=False,
                  chat_enabled=True, desk_enabled=True, desk_password=PASSWORD, demo_ndr_enabled=True,
                  cors_origins=SITE, turn_timeout_s=10)
    values.update(extra)
    app = create_app(Settings(**values), agent=Agent(llm), tms_transport=tenants.transport(), clock=FixedClock(NOW))
    return TestClient(app)


def login(c: TestClient, name: str = "Priya Nair") -> dict:
    r = c.post("/api/desk/login", json={"name": name, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def chat_start(c: TestClient, awb: str = "DLVW000001", last4: str = "0001") -> dict:
    r = c.post("/api/chat/start", json={"awb": awb, "phone_last4": last4})
    assert r.status_code == 200, r.text
    return r.json()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# --- the customer's chat (criteria 1, 2) ---------------------------------------------------------


def test_the_customer_opens_the_chat_with_awb_and_last4_and_books(db_url):
    t, llm = Tenants(), FakeLlm(STAGE, CONFIRM)
    with client(db_url, t, llm) as c:
        s = chat_start(c, " DLVW000001 ", "00 01")
        assert set(s) >= {"session", "conversation_id", "messages", "state", "agent", "quick_replies"}
        assert [m["from"] for m in s["messages"]] == ["bot"] and s["state"] == "open"
        assert "Kavya" in s["messages"][0]["text"]  # the customer's own chat shows their name
        h, last = bearer(s["session"]), s["messages"][-1]["id"]
        r = c.post("/api/chat/messages", headers=h, json={"text": "day after tomorrow morning", "after": last})
        body = r.json()
        assert [m["from"] for m in body["messages"]] == ["customer", "bot"]
        assert body["quick_replies"] == ["Yes", "No"] and "Thu 24 Dec" in body["messages"][-1]["text"]
        r = c.post("/api/chat/messages", headers=h, json={"text": "Yes", "after": body["messages"][-1]["id"]})
        assert "✔" in r.json()["messages"][-1]["text"] and r.json()["state"] == "done"
        assert r.json()["quick_replies"] == []
        again = chat_start(c)  # the same conversation, its whole history
        assert again["conversation_id"] == s["conversation_id"] and len(again["messages"]) == 5
        assert "template_id" not in again["messages"][0] and "safe_text" not in again["messages"][0]
    assert t.ours.bookings("DLVW000001") == 1


def test_wrong_pairs_get_one_generic_error_then_the_awb_is_locked(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm(), chat_max_misses=3) as c:
        for awb, last4 in (("NOPE00001", "0001"), ("DLVW000001", "9999"), ("DLVW000001", "12"),
                           ("DLVW000001", "0002")):
            r = c.post("/api/chat/start", json={"awb": awb, "phone_last4": last4})
            assert (r.status_code, r.json()) == (401, {"error": NO_MATCH})
        r = c.post("/api/chat/start", json={"awb": "DLVW000001", "phone_last4": "0001"})
        assert r.status_code == 429 and "minutes" in r.json()["error"]  # locked even with the right digits
        assert chat_start(c, "DLVW000002", "0002")["state"] == "team"  # another AWB is not locked


def test_judges_conversations_are_never_reachable_from_the_chat(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm()) as c:
        r = c.post("/api/eval/conversations", json={"awb": "DLVW000009", "tms_api_key": JUDGE_KEY})
        assert r.status_code == 200
        r = c.post("/api/chat/start", json={"awb": "DLVW000009", "phone_last4": "0009"})
        assert (r.status_code, r.json()) == (401, {"error": NO_MATCH})


def test_a_high_value_chat_goes_to_the_desk_with_one_holding_line(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:
        s = chat_start(c, "DLVW000002", "0002")
        assert s["state"] == "team" and len(s["messages"]) == 1 and "team" in s["messages"][0]["text"]


def test_sessions_are_checked_and_never_swap_with_desk_tokens(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:
        assert c.get("/api/chat/messages").status_code == 401
        assert c.get("/api/chat/messages", headers=bearer("abc.def")).status_code == 401
        desk = login(c)
        assert c.get("/api/chat/messages", headers=desk).status_code == 401
        chat = bearer(chat_start(c)["session"])
        assert c.get("/api/desk/conversations", headers=chat).json() == {"error": "please log in again"}


# --- the desk (criteria 3, 4, 5, 6, 7) -------------------------------------------------------------


def test_desk_login_and_the_live_list(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm()) as c:
        assert c.post("/api/desk/login", json={"name": "Priya", "password": "nope"}).status_code == 401
        assert c.get("/api/desk/conversations").status_code == 401
        h = login(c)
        s = chat_start(c)
        c.post("/api/eval/conversations", json={"awb": "DLVW000009", "tms_api_key": JUDGE_KEY})
        r = c.get("/api/desk/conversations", headers=h, params={"tab": "all"}).json()
        assert [x["conversation_id"] for x in r["conversations"]] == [s["conversation_id"]]  # eval excluded
        row = r["conversations"][0]
        assert (row["waiting_on"], row["source"], row["awb"]) == ("customer", "web", "DLVW000001")
        assert row["last_message"]["from"] == "bot" and r["counts"]["all"] == 1
        r = c.get("/api/desk/conversations", headers=h, params={"tab": "all", "eval": "include"}).json()
        assert len(r["conversations"]) == 2
        d = c.get(f"/api/desk/conversations/{s['conversation_id']}", headers=h).json()
        assert d["ndr"]["phone"] == "9700000001" and d["messages"][0]["template_id"].startswith("opener.")
        assert "conversation_started" in [e["type"] for e in d["timeline"]]
        assert {"claim", "takeover", "reattempt", "rto", "close"} <= set(d["actions"])


def test_the_customer_asks_for_their_address_and_code_answers(db_url):
    """27 Dec: the address on the NDR, from a template; no model call, and the stored copy for the model
    holds placeholders only."""
    llm = FakeLlm()
    with client(db_url, Tenants(), llm) as c:
        s = chat_start(c)
        r = c.post("/api/chat/messages", headers=bearer(s["session"]), json={"text": "what is my address?"})
        assert r.status_code == 200
        reply = r.json()["messages"][-1]
        assert reply["from"] == "bot" and "Flat 302" in reply["text"] and "400013" in reply["text"]
        assert llm.requests == []
        d = c.get(f"/api/desk/conversations/{s['conversation_id']}", headers=login(c)).json()
        last = d["messages"][-1]
        assert last["template_id"] == "address_on_file.en" and "400013" not in last["safe_text"]


def test_an_agent_opts_a_customer_out_one_way_and_it_is_audited(db_url):
    t, llm = Tenants(), FakeLlm()
    with client(db_url, t, llm) as c:
        h, h2 = login(c, "Priya Nair"), login(c, "Ravi")
        s = chat_start(c)
        cid, chat = s["conversation_id"], bearer(s["session"])
        d = c.get(f"/api/desk/conversations/{cid}", headers=h).json()
        assert (d["can_opt_out"], d["opt_out"], d["phone_opted_out"]) == (True, None, False)
        assert isinstance(d["other_ndrs_same_phone"], int)
        assert c.post(f"/api/desk/conversations/{cid}/claim", headers=h).json()["ok"]
        # Ravi doesn't hold it, but an opt-out is safety: any agent may make it
        r = c.post(f"/api/desk/conversations/{cid}/actions", headers=h2, json={"action": "opt_out"})
        assert r.status_code == 200 and r.json()["state"] == "opted_out" and r.json()["messages"] == []
        d = c.get(f"/api/desk/conversations/{cid}", headers=h).json()
        assert d["state"] == "opted_out" and d["phone_opted_out"] and d["can_opt_out"] is False
        assert d["opt_out"]["source"] == "desk:Ravi" and d["opt_out"]["at"]
        assert [j["action"] for j in d["jobs"]] == ["opt-out"]  # the TMS is told, like a STOP
        assert c.post(f"/api/desk/conversations/{cid}/actions", headers=h2, json={"action": "opt_out"}).status_code == 200
        assert [j["action"] for j in c.get(f"/api/desk/conversations/{cid}", headers=h).json()["jobs"]] == ["opt-out"]
        bot_before = sum(m["from"] == "bot" for m in c.get("/api/chat/messages", headers=chat).json()["messages"])
        c.post("/api/chat/messages", headers=chat, json={"text": "hello? when is my parcel coming"})
        msgs = c.get("/api/chat/messages", headers=chat).json()["messages"]
        assert sum(m["from"] == "bot" for m in msgs) == bot_before and llm.requests == []  # nothing more is sent
        audit = [e for e in c.get("/api/desk/audit", headers=h).json()["events"] if e["type"] == "opted_out"]
        assert [(e["actor"], e["data"]["by"]) for e in audit] == [("agent:Ravi", "desk")]
        # a judges' conversation: only their own STOP
        ev = c.post("/api/eval/conversations", json={"awb": "DLVW000009", "tms_api_key": JUDGE_KEY}).json()
        r = c.post(f"/api/desk/conversations/{ev['conversation_id']}/actions", headers=h, json={"action": "opt_out"})
        assert r.status_code == 409


def test_a_customers_stop_shows_in_the_audit_and_the_switch_is_on(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:
        h = login(c)
        s = chat_start(c)
        c.post("/api/chat/messages", headers=bearer(s["session"]), json={"text": "STOP"})
        d = c.get(f"/api/desk/conversations/{s['conversation_id']}", headers=h).json()
        assert d["opt_out"]["source"].startswith("conversation:") and d["can_opt_out"] is False
        audit = [e for e in c.get("/api/desk/audit", headers=h).json()["events"] if e["type"] == "opted_out"]
        assert len(audit) == 1 and not audit[0]["actor"].startswith("agent:") and audit[0]["data"]["by"] == "stop"


def test_takeover_and_hand_back_through_the_api(db_url):
    t, llm = Tenants(), FakeLlm()
    with client(db_url, t, llm) as c:
        h, h2 = login(c, "Priya Nair"), login(c, "Ravi")
        s = chat_start(c)
        cid, chat = s["conversation_id"], bearer(s["session"])
        assert c.post(f"/api/desk/conversations/{cid}/takeover", headers=h).json() == {"ok": True}
        r = c.post(f"/api/desk/conversations/{cid}/takeover", headers=h2)
        assert r.status_code == 409 and "Priya" in r.json()["error"]
        r = c.post(f"/api/desk/conversations/{cid}/messages", headers=h, json={"text": "Hi, Priya here"})
        assert r.json()["ok"]
        view = c.get("/api/chat/messages", headers=chat).json()
        assert (view["agent"], view["state"]) == ("Priya", "team")
        assert (view["messages"][-1]["from"], view["messages"][-1]["author"]) == ("agent", "Priya")
        r = c.post("/api/chat/messages", headers=chat, json={"text": "ok thanks"})
        assert [m["from"] for m in r.json()["messages"]][-1] == "customer"  # no bot reply while taken over
        assert llm.requests == []
        r = c.post(f"/api/desk/conversations/{cid}/messages", headers=h2, json={"text": "me too"})
        assert r.status_code == 409
        assert c.post(f"/api/desk/conversations/{cid}/handback", headers=h).json()["ok"]
        assert c.get("/api/chat/messages", headers=chat).json()["agent"] is None


def test_a_desk_booking_reaches_the_customer(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm()) as c:
        h = login(c)
        s = chat_start(c, "DLVW000002", "0002")  # high value: at the desk
        cid = s["conversation_id"]
        slots = c.get("/api/desk/slots", headers=h).json()["slots"]
        assert {"date": "2026-12-24", "slot": "morning"} in [{"date": x["date"], "slot": x["slot"]} for x in slots]
        r = c.post(f"/api/desk/conversations/{cid}/actions", headers=h,
                   json={"action": "reattempt", "date": "2026-12-24", "slot": "morning"})
        assert r.status_code == 200 and "✔" in r.json()["messages"][0] and r.json()["state"] == "booked"
        r = c.post(f"/api/desk/conversations/{cid}/actions", headers=h,
                   json={"action": "reattempt", "date": "2026-12-24", "slot": "evening"})
        assert r.status_code == 409  # D10
        view = c.get("/api/chat/messages", headers=bearer(s["session"])).json()
        assert "✔" in view["messages"][-1]["text"]
        m = c.get("/api/desk/metrics", headers=h).json()
        assert (m["contacted"], m["rescued"]) == (1, 1)
        assert m["rto_cost_avoided"]["at_assumed"] == [105.0, 140.0]
        assert m["rto_cost_avoided"]["sensitivity"] == {"0.5": [75.0, 100.0], "0.7": [105.0, 140.0],
                                                        "0.9": [135.0, 180.0]}
        assert m["safety"]["double_bookings"] == 0 and m["safety"]["messages_after_stop"] == 0
        audit = c.get("/api/desk/audit", headers=h).json()["events"]
        assert "desk_action" in [e["type"] for e in audit]
    assert t.ours.bookings("DLVW000002") == 1


# --- the test-NDR button and brand rules (criteria 8, 9) -----------------------------------------------


def test_the_test_ndr_button_and_a_brand_threshold(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm()) as c:
        h = login(c)
        r = c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "FUTURE_DELIVERY_REQUESTED",
                                                          "language": "hinglish", "send_opener": True})
        made = r.json()
        assert r.status_code == 200 and made["phone_last4"] == SANDBOX_PHONE[-4:] and not made["high_value"]
        s = chat_start(c, made["awb"], made["phone_last4"])
        assert s["conversation_id"] == made["conversation_id"] and s["messages"][0]["text"].startswith("Namaste")
        r = c.put("/api/desk/brands/Wakefit", headers=h, json={"high_value_threshold": 300})
        assert r.json()["changes"] == [{"field": "high_value_threshold", "old": None, "new": 300.0}]
        made = c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "CUSTOMER_NOT_REACHABLE"}).json()
        assert made["high_value"] is True
        d = c.get(f"/api/desk/conversations/{made['conversation_id']}", headers=h).json()
        assert (d["state"], d["desk_reason"], d["messages"]) == ("desk", "high_value", [])
        brands = {b["brand"]: b for b in c.get("/api/desk/brands", headers=h).json()["brands"]}
        assert brands["Wakefit"]["high_value_threshold"] == 300.0 and brands["Wakefit"]["updated_by"] == "Priya Nair"
        assert brands["Wakefit"]["threshold_is_default"] is False
        c.put("/api/desk/brands/Wakefit", headers=h, json={"high_value_threshold": None})
        made = c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "CUSTOMER_NOT_REACHABLE"}).json()
        assert made["high_value"] is False
        audit = [e for e in c.get("/api/desk/audit", headers=h).json()["events"] if e["type"] == "brand_rule_changed"]
        assert [(e["data"]["old"], e["data"]["new"]) for e in audit] == [(300.0, None), (None, 300.0)]
        assert c.put("/api/desk/brands/Nobody", headers=h, json={"prepaid_allowed": False}).status_code == 422


def test_the_high_value_check_switched_off_for_a_brand(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm()) as c:
        h = login(c)
        c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "COD_NOT_READY", "send_opener": False})
        c.put("/api/desk/brands/Wakefit", headers=h, json={"high_value_threshold": 300})  # every test NDR is high value
        assert c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "CUSTOMER_NOT_REACHABLE"}).json()["high_value"]
        r = c.put("/api/desk/brands/Wakefit", headers=h, json={"high_value_check": False})
        assert r.json()["changes"] == [{"field": "high_value_check", "old": True, "new": False}]
        made = c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "CUSTOMER_NOT_REACHABLE"}).json()
        assert made["high_value"] is False  # the bot takes it, whatever the amount
        d = c.get(f"/api/desk/conversations/{made['conversation_id']}", headers=h).json()
        assert d["state"] == "active" and d["messages"] and d["brand_rules"]["high_value_check"] is False
        brands = {b["brand"]: b for b in c.get("/api/desk/brands", headers=h).json()["brands"]}
        assert brands["Wakefit"]["high_value_check"] is False and brands["Wakefit"]["high_value_threshold"] == 300.0
        assert c.put("/api/desk/brands/Wakefit", headers=h, json={"high_value_check": "maybe"}).status_code == 422  # "no" counts as false


def test_the_night_pause_from_the_console(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:  # QUIET_HOURS 21:00-08:00 (the default); it is 10:00 IST
        assert c.get("/api/desk/settings").status_code == 401
        h = login(c)
        q = c.get("/api/desk/settings", headers=h).json()["quiet_hours"]
        assert (q["enabled"], q["start"], q["end"], q["quiet_now"], q["updated_by"]) == (True, "21:00", "08:00", False, None)
        r = c.put("/api/desk/settings/quiet-hours", headers=h, json={"start": "09:30", "end": "11:00"}).json()
        assert r["changes"] == [{"field": "start", "old": "21:00", "new": "09:30"},
                                {"field": "end", "old": "08:00", "new": "11:00"}]
        assert r["quiet_hours"]["quiet_now"] is True and r["quiet_hours"]["updated_by"] == "Priya Nair"
        r = c.put("/api/desk/settings/quiet-hours", headers=h, json={"enabled": False}).json()
        assert r["changes"] == [{"field": "enabled", "old": True, "new": False}]
        assert (r["quiet_hours"]["quiet_now"], r["quiet_hours"]["start"]) == (False, "09:30")  # the times stay
        assert c.put("/api/desk/settings/quiet-hours", headers=h, json={"enabled": False}).json()["changes"] == []
        for bad in ({"start": "25:00"}, {"start": "11:00"}, {"enabled": "maybe"}, {"end": "8 pm"}):
            assert c.put("/api/desk/settings/quiet-hours", headers=h, json=bad).status_code == 422, bad
        audit = [e for e in c.get("/api/desk/audit", headers=h).json()["events"] if e["type"] == "quiet_hours_changed"]
        assert [(e["actor"], e["data"]["new"]["enabled"]) for e in audit] == [("agent:Priya Nair", False),
                                                                             ("agent:Priya Nair", True)]
    with client(db_url, Tenants(), FakeLlm()) as c:  # saved: a restart (or a deploy) keeps it, over .env
        q = c.get("/api/desk/settings", headers=login(c)).json()["quiet_hours"]
        assert (q["enabled"], q["start"], q["end"], q["updated_by"]) == (False, "09:30", "11:00", "Priya Nair")
        assert q["default"] == {"enabled": True, "start": "21:00", "end": "08:00"}


class FakeSpeech:
    def __init__(self, text="kal shaam ko bhej do", fail=None):
        self.text, self.fail, self.calls = text, fail, []

    async def transcribe(self, audio, content_type):
        from app.speech import SpeechError, Transcript
        self.calls.append((len(audio), content_type))
        if self.fail:
            raise SpeechError(self.fail, 503)
        return Transcript(self.text, "hi-IN")

    async def aclose(self):
        pass


def test_a_voice_note_comes_back_as_text_for_the_customer_to_check(db_url):
    t = Tenants()
    no_key = {"sarvam_api_key": None}  # whatever a local .env holds: the fake speech below stands in
    with client(db_url, t, FakeLlm(), **no_key) as c:
        start = chat_start(c)
        s = {"Authorization": f"Bearer {start['session']}"}
        assert start["voice_notes"] is False
        audio = b"\x1aE\xdf\xa3" + b"\x00" * 4000
        assert c.post("/api/chat/voice", headers={**s, "Content-Type": "audio/webm"}, content=audio).status_code == 404
        h = login(c, "Sanath")
        v = c.get("/api/desk/settings", headers=h).json()["voice_notes"]
        assert (v["available"], v["enabled"], v["on"]) == (False, False, False)  # no Sarvam key: not set up
        r = c.put("/api/desk/settings/voice-notes", headers=h, json={"enabled": True})
        assert r.status_code == 409 and "not set up" in r.json()["error"]
        fake = FakeSpeech()
        c.app.state.services.speech = fake  # a key: ready, but off until the desk switches it on
        assert c.get("/api/desk/settings", headers=h).json()["voice_notes"]["available"] is True
        assert c.get("/api/chat/messages", headers=s).json()["voice_notes"] is False
        assert c.post("/api/chat/voice", headers={**s, "Content-Type": "audio/webm"}, content=audio).status_code == 404
        assert fake.calls == []
        r = c.put("/api/desk/settings/voice-notes", headers=h, json={"enabled": True}).json()
        assert r["changed"] and r["voice_notes"]["on"] is True
        assert c.get("/api/chat/messages", headers=s).json()["voice_notes"] is True  # the page shows the mic
        before = len(c.get("/api/chat/messages", headers=s).json()["messages"])
        r = c.post("/api/chat/voice", headers={**s, "Content-Type": "audio/webm;codecs=opus"}, content=audio)
        assert r.status_code == 200 and r.json() == {"text": "kal shaam ko bhej do", "language": "hi-IN"}
        assert fake.calls == [(len(audio), "audio/webm;codecs=opus")]
        assert len(c.get("/api/chat/messages", headers=s).json()["messages"]) == before  # nothing sent: the customer decides
        assert c.post("/api/chat/voice", content=audio, headers={"Content-Type": "audio/webm"}).status_code == 401
        assert c.post("/api/chat/voice", headers={**s, "Content-Type": "text/plain"}, content=audio).status_code == 415
        assert c.post("/api/chat/voice", headers={**s, "Content-Type": "audio/webm"}, content=b"x" * 100).status_code == 422
        c.app.state.services.voice_note_max_bytes = 3000
        assert c.post("/api/chat/voice", headers={**s, "Content-Type": "audio/webm"}, content=audio).status_code == 413
        # the desk switches them off: the mic goes, the route refuses, nothing reaches Sarvam; saved and audited
        assert c.put("/api/desk/settings/voice-notes", headers=h, json={"enabled": "no"}).status_code == 422
        r = c.put("/api/desk/settings/voice-notes", headers=h, json={"enabled": False}).json()
        assert r["changed"] and (r["voice_notes"]["on"], r["voice_notes"]["updated_by"]) == (False, "Sanath")
        assert c.get("/api/chat/messages", headers=s).json()["voice_notes"] is False
        calls = len(fake.calls)
        assert c.post("/api/chat/voice", headers={**s, "Content-Type": "audio/webm"}, content=audio).status_code == 404
        assert len(fake.calls) == calls
        assert c.put("/api/desk/settings/voice-notes", headers=h, json={"enabled": False}).json()["changed"] is False
        audit = [e for e in c.get("/api/desk/audit", headers=h).json()["events"] if e["type"] == "voice_notes_changed"]
        assert [(e["actor"], e["data"]) for e in audit] == [("agent:Sanath", {"old": True, "new": False}),
                                                            ("agent:Sanath", {"old": False, "new": True})]
    with client(db_url, t, FakeLlm(), voice_notes_enabled=True, **no_key) as c:  # the desk wins over .env
        c.app.state.services.speech = FakeSpeech()
        assert c.get("/api/desk/settings", headers=login(c)).json()["voice_notes"]["enabled"] is False
        start = chat_start(c)
        assert c.get("/api/chat/messages", headers={"Authorization": f"Bearer {start['session']}"}).json()["voice_notes"] is False
        c.put("/api/desk/settings/voice-notes", headers=login(c), json={"enabled": True})
    with client(db_url, t, FakeLlm(), **no_key) as c:
        start = chat_start(c)
        s = {"Authorization": f"Bearer {start['session']}", "Content-Type": "audio/webm"}
        c.app.state.services.speech = FakeSpeech(fail="busy")
        r = c.post("/api/chat/voice", headers=s, content=audio)
        assert r.status_code == 503 and "try again" in r.json()["error"]
        h = login(c)
        cid = start["conversation_id"]
        kinds = [e["type"] for e in c.get(f"/api/desk/conversations/{cid}", headers=h).json()["timeline"]]
        assert "voice_note_transcribed" in kinds and "voice_note_failed" in kinds


class HeldPacer:
    """Stands in for the pacer (off in these tests): one NDR on hold behind another conversation."""
    def __init__(self):
        self.where = None

    async def waiting(self, *, where=(), limit=50):
        self.where = where
        return [{"awb": "DLVW000002", "ndr_id": "NDRW00002", "brand": "Plum", "reason_code": "CUSTOMER_NOT_REACHABLE",
                 "customer_name": "Kavya Sharma", "language": "en", "cod_amount": 399.0, "new_arrival": True,
                 "read_at": NOW.isoformat(), "why": "phone_busy", "opener_at": None,
                 "blocked_by": {"conversation_id": "c_x", "awb": "DLVW000001", "state": "desk"}}]


def test_the_live_list_shows_ndrs_not_contacted_yet(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:
        h = login(c)
        assert c.get("/api/desk/conversations?tab=live", headers=h).json()["waiting_ndrs"] == []  # no pacer: none
        held = HeldPacer()
        c.app.state.services.pacer = held
        live = c.get("/api/desk/conversations?tab=live&reason=CUSTOMER_NOT_REACHABLE", headers=h).json()
        assert [w["awb"] for w in live["waiting_ndrs"]] == ["DLVW000002"] and live["counts"]["not_contacted"] == 1
        assert live["waiting_ndrs"][0]["blocked_by"]["awb"] == "DLVW000001" and len(held.where) == 1
        queue = c.get("/api/desk/conversations?tab=queue", headers=h).json()
        assert queue["waiting_ndrs"] == [] and queue["counts"]["not_contacted"] == 1  # listed in Live and All only
        assert c.get("/api/desk/conversations?tab=all&source=web", headers=h).json()["waiting_ndrs"] == []
        assert c.get("/api/desk/conversations?tab=all&eval=only", headers=h).json()["waiting_ndrs"] == []


def test_prepaid_off_for_a_brand_through_the_console(db_url):
    t = Tenants()
    with client(db_url, t, FakeLlm()) as c:
        h = login(c)
        c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "COD_NOT_READY", "send_opener": False})
        r = c.put("/api/desk/brands/Wakefit", headers=h, json={"prepaid_allowed": False})
        assert r.json()["changes"] == [{"field": "prepaid_allowed", "old": True, "new": False}]
        made = c.post("/api/desk/test-ndr", headers=h, json={"reason_code": "COD_NOT_READY"}).json()
        d = c.get(f"/api/desk/conversations/{made['conversation_id']}", headers=h).json()
        assert d["messages"][0]["template_id"] == "opener.COD_NOT_READY.cash_only.en"
        assert "prepaid" not in d["actions"] and d["brand_rules"]["prepaid_allowed"] is False


def test_the_demo_button_is_off_unless_enabled(db_url):
    with client(db_url, Tenants(), FakeLlm(), demo_ndr_enabled=False) as c:
        r = c.post("/api/desk/test-ndr", headers=login(c), json={"reason_code": "COD_NOT_READY"})
        assert r.status_code == 404


# --- live updates (criterion 2) -------------------------------------------------------------------------


def test_both_sockets_get_pushes(db_url):
    t, llm = Tenants(), FakeLlm(said("Which day suits you?"))
    with client(db_url, t, llm) as c:
        h = login(c)
        s = chat_start(c)
        with c.websocket_connect("/ws/chat", headers={"origin": SITE}) as chat_ws, \
                c.websocket_connect("/ws/desk", headers={"origin": SITE}) as desk_ws:
            chat_ws.send_json({"type": "auth", "session": s["session"], "after": s["messages"][-1]["id"]})
            first = chat_ws.receive_json()
            assert first["type"] == "update" and first["messages"] == []
            desk_ws.send_json({"type": "auth", "token": h["Authorization"].split()[1]})
            assert desk_ws.receive_json() == {"type": "hello", "agent": "Priya Nair"}
            c.post("/api/chat/messages", headers=bearer(s["session"]), json={"text": "hello"})
            got: list = []
            while sum(len(u["messages"]) for u in got) < 2:
                got.append(chat_ws.receive_json())
            assert [m["from"] for u in got for m in u["messages"]] == ["customer", "bot"]
            notice = desk_ws.receive_json()
            assert notice["type"] == "changed" and notice["conversation_id"] == s["conversation_id"]
            chat_ws.send_text("ping")
            assert chat_ws.receive_json() == {"type": "pong"}


def test_sockets_refuse_other_sites_and_bad_tokens(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws/chat", headers={"origin": "https://evil.example"}) as ws:
                ws.receive_json()
        with c.websocket_connect("/ws/desk", headers={"origin": SITE}) as ws:
            ws.send_json({"type": "auth", "token": "forged.token"})
            with pytest.raises(WebSocketDisconnect) as e:
                ws.receive_json()
            assert e.value.code == 4401


def test_cors_allows_only_the_listed_sites(db_url):
    with client(db_url, Tenants(), FakeLlm()) as c:
        pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
        ok = c.options("/api/chat/start", headers={"Origin": SITE, **pre})
        assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == SITE
        bad = c.options("/api/chat/start", headers={"Origin": "https://evil.example", **pre})
        assert bad.status_code == 400 and "access-control-allow-origin" not in bad.headers


def test_the_flags_keep_the_pages_off(db_url):
    with client(db_url, Tenants(), FakeLlm(), chat_enabled=False, desk_password=None) as c:
        assert c.post("/api/chat/start", json={"awb": "DLVW000001", "phone_last4": "0001"}).status_code == 404
        assert c.post("/api/desk/login", json={"name": "Priya", "password": "x"}).status_code == 404
