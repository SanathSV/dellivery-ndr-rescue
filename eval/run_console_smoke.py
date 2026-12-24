"""Console smoke test (Phase 4 T12): the web chat and the desk console through a running server, over
real HTTP and WebSockets, the real TMS sandbox (the server's own key) and the real model.

    # a server with the Phase 4 flags (CHAT_ENABLED, DESK_ENABLED, DESK_PASSWORD, DEMO_NDR_ENABLED), then:
    DESK_PASSWORD=... backend/.venv/Scripts/python eval/run_console_smoke.py --base-url http://127.0.0.1:8000
    DESK_PASSWORD=... backend/.venv/Scripts/python eval/run_console_smoke.py --origin http://localhost:5000

Run it against a server whose TMS_API_KEY is a throwaway sandbox tenant: it creates sandbox NDRs and
books one re-attempt on that key. Steps (each prints PASS or FAIL):
1. desk login; a wrong password is refused
2. "Create test NDR" (FUTURE_DELIVERY_REQUESTED, en): the NDR exists, the opener was sent
3. the customer opens the chat with the AWB + last 4; a wrong last 4 gets the generic error
4. both sockets connect (the page's origin); the customer asks for a day: the read-back arrives on
   the chat socket, the desk socket says the conversation changed, Yes / No quick replies show
5. the customer says yes: "Booked ✔" after the TMS write; the shipment has exactly one re-attempt
6. a second test NDR: the agent takes over, writes, the chat shows the agent; the bot stays quiet;
   hand back
7. brand rules: a threshold below the sandbox's ₹399 sends the next test NDR to the desk queue with no
   message; the threshold goes back to the default and the change is in the audit
8. the numbers: at least one rescue, no double bookings, no messages after STOP
Costs a few paise of Sarvam.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import date, timedelta
from typing import Any

import httpx
from websockets.asyncio.client import connect

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail and not ok else ''}")
    return ok


def ws_url(base: str, path: str) -> str:
    return base.replace("https://", "wss://").replace("http://", "ws://") + path


async def recv_until(ws: Any, predicate: Any, timeout: float = 60.0) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        msg = json.loads(raw)
        got.append(msg)
        if predicate(got):
            return got
    return got


def bookable_day_phrase() -> tuple[str, date]:
    """A day the bot can book now: tomorrow, or the day after if tomorrow is Sunday."""
    today = date.today()
    day = today + timedelta(days=1)
    if day.weekday() == 6:
        return "day after tomorrow", today + timedelta(days=2)
    return "tomorrow", day


async def run(base: str, origin: str, password: str) -> None:
    async with httpx.AsyncClient(base_url=base, timeout=120) as c:
        print("1. desk login")
        r = await c.post("/api/desk/login", json={"name": "Smoke Test", "password": password + "x"})
        check("a wrong password is refused", r.status_code == 401, r.text)
        r = await c.post("/api/desk/login", json={"name": "Smoke Test", "password": password})
        if not check("the agent signs in", r.status_code == 200, r.text):
            return
        desk = {"Authorization": f"Bearer {r.json()['token']}"}
        token = r.json()["token"]

        print("2. create a test NDR")
        r = await c.post("/api/desk/test-ndr", headers=desk,
                         json={"reason_code": "FUTURE_DELIVERY_REQUESTED", "language": "en", "send_opener": True})
        if not check("the sandbox NDR is created and opened", r.status_code == 200 and r.json().get("conversation_id"), r.text):
            return
        made = r.json()
        if made.get("phone_opted_out"):
            check("the sandbox phone is not opted out on this key", False, "use a fresh tenant: the shared phone said STOP")
            return

        print("3. the customer opens the chat")
        r = await c.post("/api/chat/start", json={"awb": made["awb"], "phone_last4": "0000" if made["phone_last4"] != "0000" else "1111"})
        check("a wrong last 4 gets the generic error", r.status_code == 401, r.text)
        r = await c.post("/api/chat/start", json={"awb": made["awb"].lower(), "phone_last4": made["phone_last4"]})
        if not check("AWB + last 4 open the chat with the opener", r.status_code == 200 and len(r.json().get("messages", [])) == 1, r.text):
            return
        chat = r.json()
        session = {"Authorization": f"Bearer {chat['session']}"}
        check("it is the same conversation the desk opened", chat["conversation_id"] == made["conversation_id"])

        print("4. live updates over both sockets")
        phrase, day = bookable_day_phrase()
        async with connect(ws_url(base, "/ws/chat"), origin=origin) as chat_ws, \
                connect(ws_url(base, "/ws/desk"), origin=origin) as desk_ws:
            await chat_ws.send(json.dumps({"type": "auth", "session": chat["session"], "after": chat["messages"][-1]["id"]}))
            await desk_ws.send(json.dumps({"type": "auth", "token": token}))
            hello = await recv_until(desk_ws, lambda g: any(m.get("type") == "hello" for m in g), 10)
            check("the desk socket accepts the agent token", any(m.get("type") == "hello" for m in hello))
            await recv_until(chat_ws, lambda g: len(g) >= 1, 5)  # the first snapshot
            send = asyncio.create_task(c.post("/api/chat/messages", headers=session,
                                              json={"text": f"please deliver {phrase} evening", "after": chat["messages"][-1]["id"]}))
            pushed = await recv_until(chat_ws, lambda g: any(m["from"] == "bot" for u in g for m in u.get("messages", [])), 90)
            reply = await send
            bot = [m for u in pushed for m in u.get("messages", []) if m["from"] == "bot"]
            check("the bot's read-back is pushed on the chat socket", bool(bot), json.dumps(pushed)[:300])
            check("Yes / No quick replies are offered", reply.json().get("quick_replies") == ["Yes", "No"], reply.text[:300])
            notices = await recv_until(desk_ws, lambda g: any(m.get("conversation_id") == made["conversation_id"] for m in g), 10)
            check("the desk socket says the conversation changed",
                  any(m.get("type") == "changed" and m.get("conversation_id") == made["conversation_id"] for m in notices))
            await chat_ws.send("ping")
            pong = await recv_until(chat_ws, lambda g: any(m.get("type") == "pong" for m in g), 10)
            check("ping gets pong", any(m.get("type") == "pong" for m in pong))

        print("5. the customer confirms")
        last = reply.json()["messages"][-1]["id"]
        r = await c.post("/api/chat/messages", headers=session, json={"text": "Yes", "after": last})
        texts = [m["text"] for m in r.json().get("messages", [])]
        check("Booked ✔ comes after the TMS write", any("✔" in t for t in texts) and r.json().get("state") == "done", r.text[:400])
        d = (await c.get(f"/api/desk/conversations/{made['conversation_id']}", headers=desk)).json()
        writes = [j for j in d["jobs"] if j["kind"] == "write"]
        check("exactly one re-attempt write, done", [(j["action"], j["status"]) for j in writes] == [("reattempt", "done")],
              json.dumps(writes)[:300])
        check("the desk view has the transcript and the timeline", len(d["messages"]) >= 4 and len(d["timeline"]) >= 4)

        print("6. takeover and hand back")
        r = await c.post("/api/desk/test-ndr", headers=desk, json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish"})
        two = r.json()
        cid = two.get("conversation_id")
        r = await c.post("/api/chat/start", json={"awb": two["awb"], "phone_last4": two["phone_last4"]})
        s2 = {"Authorization": f"Bearer {r.json()['session']}"}
        r = await c.post(f"/api/desk/conversations/{cid}/takeover", headers=desk)
        check("the agent takes over", r.status_code == 200, r.text)
        r = await c.post(f"/api/desk/conversations/{cid}/messages", headers=desk, json={"text": "Namaste, main Smoke, Dellivery team se."})
        check("the agent's message is sent", r.status_code == 200, r.text)
        view = (await c.get("/api/chat/messages", headers=s2)).json()
        check("the chat shows the agent", view.get("agent") == "Smoke" and view["messages"][-1]["from"] == "agent", json.dumps(view)[:300])
        r = await c.post("/api/chat/messages", headers=s2, json={"text": "theek hai", "after": view["messages"][-1]["id"]})
        check("the bot stays quiet while the agent has the chat", [m["from"] for m in r.json()["messages"]] == ["customer"], r.text[:300])
        r = await c.post(f"/api/desk/conversations/{cid}/handback", headers=desk)
        check("hand back", r.status_code == 200 and (await c.get("/api/chat/messages", headers=s2)).json().get("agent") is None, r.text)

        print("7. brand rules")
        brand = made["brand"]
        r = await c.put(f"/api/desk/brands/{brand}", headers=desk, json={"high_value_threshold": 100})
        check("the brand's threshold is saved", r.status_code == 200, r.text)
        r = await c.post("/api/desk/test-ndr", headers=desk, json={"reason_code": "CUSTOMER_NOT_REACHABLE"})
        hv = r.json()
        d = (await c.get(f"/api/desk/conversations/{hv['conversation_id']}", headers=desk)).json()
        check("an NDR above it goes to the desk with no message",
              hv.get("high_value") is True and d["state"] == "desk" and d["messages"] == [], json.dumps(hv))
        q = (await c.get("/api/desk/conversations", headers=desk, params={"tab": "queue"})).json()
        check("it is in the queue", hv["conversation_id"] in [x["conversation_id"] for x in q["conversations"]])
        r = await c.put(f"/api/desk/brands/{brand}", headers=desk, json={"high_value_threshold": None})
        audit = (await c.get("/api/desk/audit", headers=desk)).json()["events"]
        check("back to the default, and both changes are in the audit",
              r.status_code == 200 and sum(e["type"] == "brand_rule_changed" for e in audit) >= 2)
        await c.post(f"/api/desk/conversations/{hv['conversation_id']}/actions", headers=desk, json={"action": "close"})

        print("8. the numbers")
        m = (await c.get("/api/desk/metrics", headers=desk)).json()
        check("at least one rescue is counted", m.get("rescued", 0) >= 1, json.dumps(m)[:300])
        check("no double bookings, no messages after STOP",
              m["safety"]["double_bookings"] == 0 and m["safety"]["messages_after_stop"] == 0, json.dumps(m["safety"]))
        print(f"     rescued {m['rescued']} · RTO cost avoided (estimate) ₹{m['rto_cost_avoided']['at_assumed']} · "
              f"AI cost ₹{m['cost_inr']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--origin", default="http://localhost:5000", help="the page's origin (must be in CORS_ORIGINS)")
    args = ap.parse_args()
    password = os.environ.get("DESK_PASSWORD")
    if not password:
        print("set DESK_PASSWORD (the server's desk password) in the environment")
        return 2
    asyncio.run(run(args.base_url.rstrip("/"), args.origin, password))
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
