"""Chat with the agent in the terminal (real Sarvam, simulated TMS write).

    python scripts/chat.py                                   # English, customer not reachable
    python scripts/chat.py --lang hinglish --reason FUTURE_DELIVERY_REQUESTED
    python scripts/chat.py --reason ADDRESS_ISSUE --city Bengaluru   # also COD_NOT_READY, CUSTOMER_REFUSED
    python scripts/chat.py --debug                           # show tool calls, guards, tokens, ₹, latency
    python scripts/chat.py --today 2026-12-26T10:00          # pretend it is Saturday 10:00 IST
    printf "kal subah\\nhaan\\n" | python scripts/chat.py      # scripted

You play the customer. The bot runs the same ConversationCore the engine will use:
STOP guard, masking, language mirroring, the Sarvam harness, read-back, confirm. A
confirmed change is "written" by a stand-in that always succeeds (no TMS call). Pincodes
are checked against the offline table (999999, 000000, 012345, 123456, 100000 not served).
Type /quit to leave. Don't type real phone numbers or addresses: this sends to Sarvam.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.factory import make_agent, make_sarvam  # noqa: E402
from app.clock import IST, FixedClock, SystemClock  # noqa: E402
from app.engine.core import ConversationCore, NdrView  # noqa: E402
from app.tms.fake import PincodeTable  # noqa: E402
from app.tms.pincodes import PincodeAnswer  # noqa: E402

_PINCODES = PincodeTable()


async def offline_pincode(pin: str) -> PincodeAnswer:
    d = await _PINCODES.lookup(pin)
    return PincodeAnswer(d["valid"], d["serviceable"])


def say(prefix: str, text: str) -> None:
    print(f"{prefix} {text}", flush=True)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="en", choices=["en", "hinglish", "hi", "ta"])
    ap.add_argument("--reason", default="CUSTOMER_NOT_REACHABLE")
    ap.add_argument("--brand", default="Plum")
    ap.add_argument("--city", default="Mumbai")
    ap.add_argument("--item", default="Face wash")
    ap.add_argument("--amount", type=float, default=399)
    ap.add_argument("--today", help="fixed IST time, e.g. 2026-12-22T10:00")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")

    clock = FixedClock(datetime.fromisoformat(args.today).replace(tzinfo=IST)) if args.today else SystemClock()
    client = make_sarvam()
    core = ConversationCore(make_agent(client), clock)
    ndr = NdrView("NDR-CHAT", args.reason, args.brand, args.item, args.amount, customer_name="Test Customer",
                  city=args.city, preferred_language=args.lang, attempt_no=1)
    state, opener = core.start(ndr)
    print(f"[{clock.now():%a %d %b %H:%M} IST · model {client.model} · /quit to leave]")
    for m in opener:
        say("bot:", m.text)
    try:
        while True:
            try:
                text = input("you: ").strip()
            except EOFError:
                break
            if not text:
                continue
            if text == "/quit":
                break
            if not sys.stdin.isatty():
                print(text)
            out = await core.handle(ndr, state, text, pincode_lookup=offline_pincode)
            sent = list(out.sent)
            if state.status == "confirming":
                w = state.pending_write
                link = None
                if w.action == "rto":
                    say("  [tms]", f"WRITE rto {w.reason} (simulated: accepted)")
                else:
                    head = {"address": "address → ", "prepaid": "payment-mode → "}.get(w.action, "")
                    say("  [tms]", f"WRITE {head}reattempt {w.date.isoformat()} {w.slot} (simulated: accepted)")
                    link = "https://pay.dellivery.example/SIMULATED" if w.action == "prepaid" else None
                sent += core.after_write(ndr, state, ok=True, payment_link=link)
            for m in sent:
                say(f"bot[{m.template_id or 'model'}]:" if args.debug else "bot:", m.text)
            if args.debug and out.agent:
                a = out.agent
                for t in a.tool_log:
                    say("  [tool]", f"{t['name']}({json.dumps(t['args'], ensure_ascii=False)}) -> "
                                    f"{json.dumps(t['result'], ensure_ascii=False)}")
                lat = ", ".join(f"{c.latency_s:.2f}s" for c in a.calls)
                say("  [agent]", f"rounds {a.rounds} ({lat}) · in {a.usage.prompt_tokens} (cached "
                                 f"{a.usage.cached_tokens}) out {a.usage.completion_tokens} · ₹{a.cost_inr} · "
                                 f"guards {a.guards or 'none'} · effect {type(a.effect).__name__ if a.effect else '-'}")
                say("  [model saw]", state.messages[-1 - len(sent)].safe_text)
            if state.status in ("opted_out", "booked", "returned", "desk") and not args.debug:
                say("  [state]", state.status)
            clock.advance(minutes=1) if isinstance(clock, FixedClock) else None
    finally:
        await client.aclose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
