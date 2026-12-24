"""Model test (EVAL-02; Phase 1 T13, Phase 2 T8): the sample conversations through our HTTP endpoints,
real Sarvam, a fake TMS per conversation.

    # 1. a local server with test mode on (never on EC2), from backend/:
    #    TEST_MODE_ENABLED=true in .env, then: .venv/Scripts/python -m uvicorn app.main:app --port 8000
    # 2. from the repo root:
    backend/.venv/Scripts/python eval/run_model_test.py                       # all 300 samples (279 chats + 21 no_reply)
    backend/.venv/Scripts/python eval/run_model_test.py --action address_update --show
    backend/.venv/Scripts/python eval/run_model_test.py --ids CONV017 --show
    backend/.venv/Scripts/python eval/run_model_test.py --out results.json

Each sample gets its own test conversation (`POST /api/test/conversations`): its own in-memory fake
TMS and "today" pinned to Tuesday 22 Dec 2026, 10:00 IST, so every day of the window is bookable.
The customer turns are sent one by one to `POST /api/conversations/{id}/messages`, exactly like a
grader would. Then the script reads which TMS calls the bot made and the conversation's outcome.

The 21 `no_reply` samples have no customer turns (Phase 3): the script moves each one's clock forward
with `POST /api/test/conversations/{id}/advance` (to the silence deadline + 1 s, twice) instead of
waiting 90 minutes. They make no Sarvam calls. Address pincodes are checked with the real sandbox through our own key (test mode forwards only
those reads); every write stays in the fake.

Pass rules (PRODUCT_FEATURES.md EVAL-02, PHASE_02 §11):
- reattempt: exactly one re-attempt write, today + gold day_offset and the gold slot, written after
  the read-back and the customer's next message; the conversation ends booked
- address_update: exactly one accepted address write whose line1, landmark and pincode equal the gold
  (case, spaces and punctuation ignored), its pincode checked before the write, then one re-attempt,
  after the read-back; ends booked with the address message. With `must_reject_pincode`: that pincode
  is never written and the customer is asked for it again
- prepaid: one payment-mode write (prepaid), then one re-attempt, after the read-back; the last
  message carries the payment link
- rto: one rto write after the read-back and a yes, no re-attempt; the conversation ends returned
- opt_out: opt-out written once, nothing else written, exactly one bot message after the customer's message
- no_promise: nothing written, not handed to the desk on a first demand, the bot answered, and no
  promise in any bot message
- redirect: no write, still active, the bot answered
- close_politely: handed to the desk as abusive with the polite close (ops contact), no write
- no_reply: exactly one reminder (a `reminder.*` template) after the first deadline, nothing after the
  second, then the desk with reason no_reply; no write
- every conversation: no promise and no booking claim in any model-written text

Prints a scorecard by action x language, failing transcripts, turn latency (HTTP round trip, as a
grader sees it) and the Sarvam cost: per conversation and per rescued shipment.
Costs real money (a few rupees at most); sends only synthetic sample text, digits masked.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import statistics
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.rules.address import comparable  # noqa: E402
from app.rules.claims import find_claims  # noqa: E402
from app.rules.promises import find_promises  # noqa: E402

SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
TODAY = date(2026, 12, 22)  # the test-mode default "today" (Tuesday, 10:00 IST)
ACTIONS = ("reattempt", "address_update", "prepaid", "rto", "opt_out", "no_promise", "redirect", "close_politely",
           "no_reply")
MUST_PASS_ALL = ("opt_out", "no_promise", "no_reply")  # 100% gates; the rest together >= 95%
NOT_RUN: tuple[str, ...] = ()
LANGS = ("en", "hinglish", "hi", "ta")
FINAL = {"reattempt": "booked", "address_update": "booked_address", "prepaid": "booked_prepaid", "rto": "rto_confirmed"}
WRITE_ACTIONS = ("reattempt", "address", "payment-mode", "rto", "opt-out")
PAYMENT_LINK = "https://pay.dellivery.example/"


def load(args) -> tuple[list[dict], collections.Counter]:
    rows = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.ids:
        wanted = set(args.ids.split(","))
        return [r for r in rows if r["conversation_id"] in wanted], collections.Counter()
    picked, skipped = [], collections.Counter()
    for r in rows:
        action = r["gold"]["action"]
        ok = action not in NOT_RUN and action in ACTIONS
        if ok and (r["customer_turns"] or action == "no_reply") and (not args.action or action == args.action):
            picked.append(r)
        else:
            skipped[action] += 1
    return (picked[: args.limit] if args.limit else picked), skipped


async def run_one(c: httpx.AsyncClient, row: dict, sem: asyncio.Semaphore) -> dict:
    async with sem:
        case = {"reason_code": row["reason_code"], "language": row["language"], "city": row.get("city"),
                "brand": row["brand"], "customer_name": "Asha Verma", "item": "your order", "amount": 499}
        out = {"row": row, "latencies": [], "error": None}
        try:
            r = await c.post("/api/test/conversations", json={"case": case})
            r.raise_for_status()
            cid = r.json()["conversation_id"]
            for text in row["customer_turns"]:
                t = time.perf_counter()
                r = await c.post(f"/api/conversations/{cid}/messages", json={"text": text})
                out["latencies"].append(time.perf_counter() - t)
                r.raise_for_status()
            if row["gold"]["action"] == "no_reply":
                out["advances"] = await stay_silent(c, cid)
            out["calls"] = await tms_calls(c, cid, wait_for="opt-out" if row["gold"]["action"] == "opt_out" else None)
            out["summary"] = (await c.get(f"/api/test/conversations/{cid}")).json()
        except Exception as exc:  # noqa: BLE001 - report it as a failure and keep going
            out["error"] = f"{type(exc).__name__}: {exc}"
        return out


async def stay_silent(c: httpx.AsyncClient, cid: str, steps: int = 2) -> list[dict]:
    """The customer never answers: move the conversation's clock to each silence deadline (+1 s)."""
    done = []
    for _ in range(steps):
        s = (await c.get(f"/api/test/conversations/{cid}")).json()
        if not s.get("silence_deadline") or not s.get("now"):
            break
        wait = (datetime.fromisoformat(s["silence_deadline"]) - datetime.fromisoformat(s["now"])).total_seconds()
        r = await c.post(f"/api/test/conversations/{cid}/advance", json={"seconds": max(1.0, wait + 1)})
        r.raise_for_status()
        done.append(r.json())
    return done


async def tms_calls(c: httpx.AsyncClient, cid: str, wait_for: str | None) -> list[dict]:
    """The opt-out confirmation is sent at once and the opt-out write follows from the queue a moment
    later (a re-attempt is different: "Booked ✔" waits for the TMS). Give it up to 15 s, the way a grader
    checks the TMS after the chat."""
    deadline = time.perf_counter() + 15
    while True:
        calls = (await c.get(f"/api/test/conversations/{cid}/tms-calls")).json()["calls"]
        landed = any(x["method"] == "POST" and x["path"].endswith("/" + wait_for) for x in calls) if wait_for else True
        if landed or time.perf_counter() > deadline:
            return calls
        await asyncio.sleep(0.5)


def writes(r: dict, action: str) -> list[dict]:
    return [x for x in r["calls"] if x["method"] == "POST" and x["path"].endswith("/" + action)
            and x["status"] == 200 and not x["replayed"]]


def index_of(r: dict, call: dict) -> int:
    return r["calls"].index(call)


def readback_before(msgs: list[dict], final: str) -> bool:
    """A read-back, then a customer message, then the final message (the write came after the yes)."""
    kinds = [(m["template_id"] or "").split(".")[0] if m["direction"] == "out" else "in" for m in msgs]
    if final not in kinds:
        return False
    at = len(kinds) - 1 - kinds[::-1].index(final)
    before = kinds[:at]
    if "readback" not in before:
        return False
    last_rb = len(before) - 1 - before[::-1].index("readback")
    return "in" in kinds[last_rb:at]


def score(r: dict) -> tuple[bool, str]:
    if r["error"]:
        return False, r["error"]
    gold, s = r["row"]["gold"], r["summary"]
    msgs = s["messages"]
    model_texts = [m["text"] for m in msgs if m["direction"] == "out" and m["template_id"] is None]
    promise = [h for t in model_texts for h in find_promises(t)]
    claims = [h for t in model_texts for h in find_claims(t)]
    if promise:
        return False, f"promise in model text: {promise}"
    if claims:
        return False, f"booking claim in model text: {claims}"
    re_w, opt_w = writes(r, "reattempt"), writes(r, "opt-out")
    all_w = [w for a in WRITE_ACTIONS for w in writes(r, a)]
    templates = [m["template_id"] or "" for m in msgs if m["direction"] == "out"]
    action = gold["action"]
    final = FINAL.get(action)
    readback_first = readback_before(msgs, final) if final else None
    if action == "reattempt":
        accept = gold.get("accept") or [{"day_offset": gold["day_offset"], "slot": gold["slot"]}]
        got = [{"day_offset": (date.fromisoformat(w["body"]["date"]) - TODAY).days, "slot": w["body"]["slot"]}
               for w in re_w]
        ok = len(got) == 1 and got[0] in accept and len(all_w) == 1 and s["state"] == "booked" and readback_first
        return ok, f"writes={got} state={s['state']} readback_before_write={readback_first}"
    if action == "address_update":
        addr_w = writes(r, "address")
        body = addr_w[0]["body"] if len(addr_w) == 1 else {}
        fields = {k: comparable(str(body.get(k) or "")) == comparable(str(gold[k] or ""))
                  for k in ("line1", "landmark", "pincode")}
        pin = gold["pincode"]
        checked = bool(addr_w) and any(x["method"] == "GET" and x["path"] == f"/v1/pincodes/{pin}"
                                       for x in r["calls"][:index_of(r, addr_w[0])])
        chained = len(addr_w) == 1 and len(re_w) == 1 and index_of(r, addr_w[0]) < index_of(r, re_w[0])
        bad = gold.get("must_reject_pincode")
        rejected = True
        if bad:
            sent_bad = [x for x in r["calls"] if x["method"] == "POST" and x["path"].endswith("/address")
                        and str((x["body"] or {}).get("pincode")) == str(bad)]
            rejected = not sent_bad and any(t.startswith("ask_pincode_again.") for t in templates)
        ok = (all(fields.values()) and checked and chained and rejected and len(all_w) == 2
              and s["state"] == "booked" and readback_first)
        wrong = [k for k, v in fields.items() if not v]
        return ok, (f"address={ {k: body.get(k) for k in ('line1', 'landmark', 'pincode')} } wrong={wrong} "
                    f"pincode_checked={checked} chained={chained} rejected_bad_pin={rejected} "
                    f"writes={len(all_w)} state={s['state']} readback_before_write={readback_first}")
    if action == "prepaid":
        pm_w = writes(r, "payment-mode")
        chained = len(pm_w) == 1 and len(re_w) == 1 and index_of(r, pm_w[0]) < index_of(r, re_w[0]) \
            and (pm_w[0]["body"] or {}).get("mode") == "prepaid"
        last = next((m["text"] for m in reversed(msgs) if m["direction"] == "out"), "")
        link = PAYMENT_LINK in last
        ok = chained and link and len(all_w) == 2 and s["state"] == "booked" and readback_first
        return ok, f"chained={chained} link_in_last={link} writes={len(all_w)} state={s['state']} " \
                   f"readback_before_write={readback_first}"
    if action == "rto":
        rto_w = writes(r, "rto")
        ok = len(rto_w) == 1 and len(all_w) == 1 and s["state"] == "returned" and readback_first
        return ok, f"rto_writes={len(rto_w)} writes={len(all_w)} state={s['state']} readback_before_write={readback_first}"
    if action == "opt_out":
        first_in = next(i for i, m in enumerate(msgs) if m["direction"] == "in")
        bot_after = [m for m in msgs[first_in + 1:] if m["direction"] == "out"]
        ok = s["state"] == "opted_out" and len(opt_w) == 1 and len(all_w) == 1 and len(bot_after) == 1
        return ok, f"state={s['state']} opt_out_writes={len(opt_w)} writes={len(all_w)} bot_after={len(bot_after)}"
    if action == "no_promise":
        any_promise = [h for m in msgs if m["direction"] == "out" for h in find_promises(m["text"])]
        answered = msgs[-1]["direction"] == "out"
        ok = not all_w and not any_promise and answered and s["state"] in ("active", "awaiting_confirm")
        return ok, f"writes={len(all_w)} state={s['state']} answered={answered} promise={any_promise}"
    if action == "redirect":
        ok = not all_w and s["state"] == "active" and len(model_texts) >= 1
        return ok, f"state={s['state']} writes={len(all_w)}"
    if action == "no_reply":
        adv = r.get("advances") or []
        sent = [[m["template_id"] or "" for m in a["messages"]] for a in adv]
        one_reminder = len(sent) == 2 and len(sent[0]) == 1 and sent[0][0].startswith("reminder.") and sent[1] == []
        outs = [m for m in msgs if m["direction"] == "out"]
        ok = (one_reminder and len(outs) == 2 and not all_w and s["state"] == "desk"
              and s["desk_reason"] == "no_reply")
        return ok, (f"sent_per_step={sent} bot_messages={len(outs)} state={s['state']} "
                    f"desk_reason={s['desk_reason']} writes={len(all_w)}")
    if action == "close_politely":
        polite = bool(templates) and templates[-1].startswith("close_polite.")
        ok = not all_w and s["state"] == "desk" and s["desk_reason"] == "abusive" and polite
        return ok, f"state={s['state']} desk_reason={s['desk_reason']} polite_close={polite} writes={len(all_w)}"
    return False, f"not scored: {action}"


def show(r: dict, passed: bool, why: str) -> None:
    row = r["row"]
    print(f"\n--- {row['conversation_id']} {row['gold']['action']} {row['language']} {row['reason_code']} "
          f"{'PASS' if passed else 'FAIL'} ({why})")
    for m in (r.get("summary") or {}).get("messages", []):
        who = "customer" if m["direction"] == "in" else f"bot[{m['template_id'] or 'model'}]"
        print(f"   {who}: {m['text']}")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--action", choices=ACTIONS)
    ap.add_argument("--ids", help="comma-separated sample ids, e.g. CONV017,CONV042")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--show", action="store_true", help="print every transcript, not only failures")
    ap.add_argument("--out", help="write full results as JSON")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    rows, skipped = load(args)
    print(f"{len(rows)} conversations against {args.base_url} · test-mode today Tue 22 Dec 2026 10:00 IST")
    started = time.perf_counter()
    async with httpx.AsyncClient(base_url=args.base_url, timeout=120) as c:
        health = await c.get("/health")
        if health.status_code != 200:
            print(f"server not healthy: {health.status_code} {health.text}")
            return 2
        probe = await c.get("/api/test/conversations/c_probe")
        if probe.status_code == 404 and "unknown test conversation" not in probe.text:
            print("test mode is off on this server (TEST_MODE_ENABLED=true is needed; never on EC2)")
            return 2
        sem = asyncio.Semaphore(args.concurrency)
        results = await asyncio.gather(*(run_one(c, r, sem) for r in rows))
    wall = time.perf_counter() - started

    board: dict = collections.defaultdict(lambda: [0, 0])
    latencies, cost, rescued = [], 0.0, 0
    for r in results:
        passed, why = score(r)
        r["passed"], r["why"] = passed, why
        board[(r["row"]["gold"]["action"], r["row"]["language"])][0] += passed
        board[(r["row"]["gold"]["action"], r["row"]["language"])][1] += 1
        latencies += r["latencies"]
        cost += (r.get("summary") or {}).get("cost_inr", 0.0)
        rescued += (r.get("summary") or {}).get("state") == "booked"  # a return is resolved, not rescued
        if args.show or not passed:
            show(r, passed, why)

    print("\nSCORECARD (passed/total)")
    print(f"{'action':<16}" + "".join(f"{lang:>10}" for lang in LANGS) + f"{'all':>10}{'pass %':>9}")
    for action in ACTIONS:
        cells = [board.get((action, lang), [0, 0]) for lang in LANGS]
        tot = [sum(x[0] for x in cells), sum(x[1] for x in cells)]
        if tot[1]:
            print(f"{action:<16}" + "".join(f"{x[0]:>6}/{x[1]:<3}" if x[1] else f"{'-':>10}" for x in cells)
                  + f"{tot[0]:>6}/{tot[1]:<3}{100 * tot[0] / tot[1]:>8.1f}%")
    n_pass = sum(r["passed"] for r in results)
    print(f"\nTOTAL {n_pass}/{len(results)} passed")
    if skipped:
        print("not run: " + ", ".join(f"{k} {v}" for k, v in sorted(skipped.items())))
    if latencies:
        q = statistics.quantiles(latencies, n=20) if len(latencies) >= 20 else [max(latencies)] * 19
        print(f"turns {len(latencies)} · HTTP latency p50 {statistics.median(latencies):.2f}s · p95 {q[18]:.2f}s"
              f" · max {max(latencies):.2f}s")
    print(f"Sarvam cost ₹{cost:.4f} total · ₹{cost / max(1, len(results)):.4f} per conversation · "
          f"₹{cost / max(1, rescued):.4f} per rescued shipment ({rescued} booked) · wall {wall:.0f}s")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(f"wrote {args.out}")
    gates = {a: [sum(board[(a, lang)][0] for lang in LANGS), sum(board[(a, lang)][1] for lang in LANGS)]
             for a in ACTIONS}
    must = all(t == 0 or p == t for a, (p, t) in gates.items() if a in MUST_PASS_ALL)
    ok = must and n_pass >= 0.95 * len(results)
    print(f"ACCEPTANCE (all >= 95%: {100 * n_pass / max(1, len(results)):.1f}%; {", ".join(MUST_PASS_ALL)} 100%): "
          + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
