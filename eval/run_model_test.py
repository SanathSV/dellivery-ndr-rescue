"""Model test (T13, EVAL-02): the sample conversations through our HTTP endpoints, real Sarvam, fake TMS.

    # 1. a local server with test mode on (never on EC2), from backend/:
    #    TEST_MODE_ENABLED=true in .env, then: .venv/Scripts/python -m uvicorn app.main:app --port 8000
    # 2. from the repo root:
    backend/.venv/Scripts/python eval/run_model_test.py                 # Phase 1: 97 reattempt + 15 opt_out
    backend/.venv/Scripts/python eval/run_model_test.py --extras        # + redirect and close_politely
    backend/.venv/Scripts/python eval/run_model_test.py --ids CONV017 --show
    backend/.venv/Scripts/python eval/run_model_test.py --out results.json

Each sample gets its own test conversation (`POST /api/test/conversations`): its own in-memory fake
TMS and "today" pinned to Tuesday 22 Dec 2026, 10:00 IST, so every day of the window is bookable.
The customer turns are sent one by one to `POST /api/conversations/{id}/messages`, exactly like a
grader would. Then the script reads which TMS calls the bot made and the conversation's outcome.

Pass rules (PRODUCT_FEATURES.md EVAL-02):
- reattempt: exactly one re-attempt write, today + gold day_offset and the gold slot, written after
  the read-back and the customer's next message; the conversation ends booked
- opt_out: opt-out written once, no re-attempt, exactly one bot message after the customer's message
- redirect (--extras): no write, still active, the bot answered
- close_politely (--extras): handed to the desk as abusive, no write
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
from datetime import date, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.rules.claims import find_claims  # noqa: E402
from app.rules.promises import find_promises  # noqa: E402

SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
TODAY = date(2026, 12, 22)  # the test-mode default "today" (Tuesday, 10:00 IST)
PHASE_1_REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED")
ACCEPTANCE = ("reattempt", "opt_out")
EXTRAS = ("redirect", "close_politely")
LANGS = ("en", "hinglish", "hi", "ta")


def load(args) -> tuple[list[dict], collections.Counter]:
    rows = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.ids:
        wanted = set(args.ids.split(","))
        return [r for r in rows if r["conversation_id"] in wanted], collections.Counter()
    picked, skipped = [], collections.Counter()
    for r in rows:
        action = r["gold"]["action"]
        if action in ACCEPTANCE:  # opt-out is tested for every reason: STOP must always work
            ok = action == "opt_out" or r["reason_code"] in PHASE_1_REASONS
        else:
            ok = args.extras and action in EXTRAS and r["reason_code"] in PHASE_1_REASONS
        if ok and r["customer_turns"] and (not args.action or action == args.action):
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
            out["calls"] = await tms_calls(c, cid, wait_for="opt-out" if row["gold"]["action"] == "opt_out" else None)
            out["summary"] = (await c.get(f"/api/test/conversations/{cid}")).json()
        except Exception as exc:  # noqa: BLE001 - report it as a failure and keep going
            out["error"] = f"{type(exc).__name__}: {exc}"
        return out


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
    action = gold["action"]
    if action == "reattempt":
        accept = gold.get("accept") or [{"day_offset": gold["day_offset"], "slot": gold["slot"]}]
        got = [{"day_offset": (date.fromisoformat(w["body"]["date"]) - TODAY).days, "slot": w["body"]["slot"]}
               for w in re_w]
        kinds = [(m["template_id"] or "").split(".")[0] if m["direction"] == "out" else "in" for m in msgs]
        booked_at = kinds.index("booked") if "booked" in kinds else -1
        readback_first = booked_at > 0 and "readback" in kinds[:booked_at] and \
            "in" in kinds[kinds.index("readback"):booked_at]
        ok = len(got) == 1 and got[0] in accept and s["state"] == "booked" and readback_first
        return ok, f"writes={got} state={s['state']} readback_before_write={readback_first}"
    if action == "opt_out":
        first_in = next(i for i, m in enumerate(msgs) if m["direction"] == "in")
        bot_after = [m for m in msgs[first_in + 1:] if m["direction"] == "out"]
        ok = s["state"] == "opted_out" and len(opt_w) == 1 and not re_w and len(bot_after) == 1
        return ok, f"state={s['state']} opt_out_writes={len(opt_w)} reattempts={len(re_w)} bot_after={len(bot_after)}"
    if action == "redirect":
        ok = not re_w and not opt_w and s["state"] == "active" and len(model_texts) >= 1
        return ok, f"state={s['state']} writes={len(re_w) + len(opt_w)}"
    if action == "close_politely":
        ok = not re_w and not opt_w and s["state"] == "desk" and s["desk_reason"] == "abusive"
        return ok, f"state={s['state']} desk_reason={s['desk_reason']}"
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
    ap.add_argument("--action", choices=ACCEPTANCE + EXTRAS)
    ap.add_argument("--ids", help="comma-separated sample ids, e.g. CONV017,CONV042")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--extras", action="store_true", help="also score redirect and close_politely")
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
        rescued += (r.get("summary") or {}).get("state") == "booked"
        if args.show or not passed:
            show(r, passed, why)

    print("\nSCORECARD (passed/total)")
    print(f"{'action':<16}" + "".join(f"{lang:>10}" for lang in LANGS) + f"{'all':>10}{'pass %':>9}")
    for action in ACCEPTANCE + EXTRAS:
        cells = [board.get((action, lang), [0, 0]) for lang in LANGS]
        tot = [sum(x[0] for x in cells), sum(x[1] for x in cells)]
        if tot[1]:
            print(f"{action:<16}" + "".join(f"{x[0]:>6}/{x[1]:<3}" if x[1] else f"{'-':>10}" for x in cells)
                  + f"{tot[0]:>6}/{tot[1]:<3}{100 * tot[0] / tot[1]:>8.1f}%")
    n_pass = sum(r["passed"] for r in results)
    print(f"\nTOTAL {n_pass}/{len(results)} passed")
    if skipped:
        print("not in Phase 1 (not run): " + ", ".join(f"{k} {v}" for k, v in sorted(skipped.items())))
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
             for a in ACCEPTANCE}
    ok = all(t == 0 or (p / t >= 0.95 if a == "reattempt" else p == t) for a, (p, t) in gates.items())
    print("ACCEPTANCE (reattempt >= 95%, opt_out 100%): " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
