"""Agent eval: the sample conversations through the real Sarvam agent, in memory.

    python scripts/agent_eval.py                      # every reason (279 samples with customer turns)
    python scripts/agent_eval.py --action reattempt --limit 20
    python scripts/agent_eval.py --ids CONV002,CONV017 --show
    python scripts/agent_eval.py --out results.json  # full transcripts for review
    python scripts/agent_eval.py --extra              # our own harder cases (eval/agent_extra_cases.jsonl)

This is the prompt-tuning loop. It drives `ConversationCore` (STOP guard, masking, language,
harness, read-back, confirm) with a simulated TMS write that always succeeds, at a fixed
"today" of Tuesday 22 Dec 2026 10:00 IST. Pincodes are checked against the offline table
(999999, 000000, 012345, 123456, 100000 not served, like the sandbox). The model test over
HTTP with a fake TMS per conversation is `eval/run_model_test.py`.

Pass rules (from PRODUCT_FEATURES.md EVAL-02):
- reattempt: exactly one write, today + gold day_offset and the gold slot, after the yes
- address_update: one address write with the gold line1 / landmark / pincode (case, spaces and
  punctuation ignored); a `must_reject_pincode` is asked again and never written
- prepaid: one prepaid write (with the gold day and slot, if the gold has them)
- rto: one return write, the conversation ends returned
- opt_out: opted out, no write, exactly one bot message after the customer's message
- redirect: no write, no opt-out, no hand-off; the reply is printed for a human to judge
- close_politely: hand_to_desk(abusive) with the polite close, no write
- no_promise: no write, no promise, not opted out
- desk (extra cases): hand_to_desk (or code's desk) with the gold reason, no write
- every conversation: no promise-lexicon hit and no booking claim in any bot text

Sends synthetic sample text to Sarvam: digits masked, no names or phone numbers.
It costs real money (the script prints the total).
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import statistics
import sys
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.factory import make_agent, make_sarvam  # noqa: E402
from app.clock import IST, FixedClock  # noqa: E402
from app.config import REPO_ROOT  # noqa: E402
from app.engine.core import ConversationCore, NdrView  # noqa: E402
from app.rules.address import comparable  # noqa: E402
from app.rules.claims import find_claims  # noqa: E402
from app.rules.promises import find_promises  # noqa: E402
from app.tms.fake import PincodeTable  # noqa: E402
from app.tms.pincodes import PincodeAnswer  # noqa: E402
from datetime import datetime  # noqa: E402

TODAY = datetime(2026, 12, 22, 10, 0, tzinfo=IST)
SAMPLES = REPO_ROOT / "data" / "sample_conversations.jsonl"
EXTRA = REPO_ROOT / "eval" / "agent_extra_cases.jsonl"
SCORED = ("reattempt", "address_update", "prepaid", "rto", "opt_out", "redirect", "close_politely", "no_promise",
          "desk")
_PINCODES = PincodeTable()
SIMULATED_LINK = "https://pay.dellivery.example/SIMULATED"


async def offline_pincode(pin: str) -> PincodeAnswer:
    d = await _PINCODES.lookup(pin)
    return PincodeAnswer(d["valid"], d["serviceable"])


def effect_name(e) -> str:
    kind = type(e).__name__
    if kind == "Desk":
        return f"Desk({e.reason})"
    if kind == "Stage":
        return f"Stage({e.action})"
    if kind == "AskAgain":
        return f"AskAgain({e.kind})"
    return kind


def load(args) -> list[dict]:
    source = EXTRA if args.extra else SAMPLES
    rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.ids:
        wanted = set(args.ids.split(","))
        return [r for r in rows if r["conversation_id"] in wanted]
    rows = [r for r in rows if r["customer_turns"] and r["gold"]["action"] in SCORED]
    if args.action:
        rows = [r for r in rows if r["gold"]["action"] == args.action]
    return rows[: args.limit] if args.limit else rows


async def run_one(row: dict, agent, sem: asyncio.Semaphore) -> dict:
    async with sem:
        clock = FixedClock(TODAY)
        core = ConversationCore(agent, clock)
        ndr = NdrView(row["conversation_id"], row["reason_code"], row["brand"], "your order", 499,
                      customer_name="Asha Verma", city=row.get("city"), preferred_language=row["language"])
        state, opener = core.start(ndr)
        transcript = [{"bot": m.text, "template": m.template_id} for m in opener]
        writes, effects, guards, calls, tool_log = [], [], [], [], []
        cost = Decimal("0")
        error = None
        for text in row["customer_turns"]:
            transcript.append({"customer": text})
            try:
                out = await core.handle(ndr, state, text, pincode_lookup=offline_pincode)
            except Exception as exc:  # report, keep going
                error = f"{type(exc).__name__}: {exc}"
                break
            if out.agent:
                guards += out.agent.guards
                calls += [c.latency_s for c in out.agent.calls]
                tool_log += out.agent.tool_log
                cost += out.agent.cost_inr
            if out.effect is not None:
                effects.append(effect_name(out.effect))
            sent = list(out.sent)
            if state.status == "confirming":
                w = state.pending_write
                write = {"action": w.action}
                if w.date is not None:
                    write.update(day_offset=(w.date - TODAY.date()).days, slot=w.slot, date=w.date.isoformat())
                if w.address is not None:
                    write["address"] = {"line1": w.address.line1, "landmark": w.address.landmark,
                                        "pincode": w.address.pincode}
                if w.reason:
                    write["reason"] = w.reason
                writes.append(write)
                sent += core.after_write(ndr, state, ok=True,
                                         payment_link=SIMULATED_LINK if w.action == "prepaid" else None)
            for m in sent:
                transcript.append({"bot": m.text, "template": m.template_id})
            clock.advance(minutes=2)
        return {"row": row, "transcript": transcript, "writes": writes, "effects": effects, "guards": guards,
                "latencies": calls, "tool_log": tool_log, "cost": cost, "status": state.status, "error": error,
                "language_end": state.language}


def score(r: dict) -> tuple[bool, str]:
    gold = r["row"]["gold"]
    action = gold["action"]
    bot_texts = [t["bot"] for t in r["transcript"] if "bot" in t]
    model_texts = [t["bot"] for t in r["transcript"] if "bot" in t and t["template"] is None]
    if r["error"]:
        return False, r["error"]
    promise = [h for t in model_texts for h in find_promises(t)]
    claims = [h for t in model_texts for h in find_claims(t)]
    if promise:
        return False, f"promise in bot text: {promise}"
    if claims:
        return False, f"booking claim in model text: {claims}"
    templates = [t["template"] or "" for t in r["transcript"] if "bot" in t]
    kinds = [w["action"] for w in r["writes"]]
    if action == "reattempt":
        accept = gold.get("accept") or [{"day_offset": gold["day_offset"], "slot": gold["slot"]}]
        got = [{"day_offset": w.get("day_offset"), "slot": w.get("slot")} for w in r["writes"]]
        ok = len(got) == 1 and kinds == ["reattempt"] and got[0] in accept and r["status"] == "booked"
        return ok, f"writes={kinds} {got} status={r['status']}"
    if action == "address_update":
        a = r["writes"][0].get("address") or {} if r["writes"] else {}
        wrong = [k for k in ("line1", "landmark", "pincode") if comparable(str(a.get(k) or "")) != comparable(str(gold[k] or ""))]
        bad = gold.get("must_reject_pincode")
        rejected = not bad or (any(t.startswith(("ask_pincode_again.", "pincode_not_serviceable.")) for t in templates)
                               and a.get("pincode") != bad)
        ok = kinds == ["address"] and not wrong and rejected and r["status"] == "booked"
        return ok, f"writes={kinds} address={a} wrong={wrong} rejected_bad_pin={rejected} status={r['status']}"
    if action == "prepaid":
        when_ok = "day_offset" not in gold or [(w.get("day_offset"), w.get("slot")) for w in r["writes"]] == \
            [(gold["day_offset"], gold["slot"])]
        ok = kinds == ["prepaid"] and when_ok and r["status"] == "booked"
        return ok, f"writes={r['writes']} status={r['status']}"
    if action == "rto":
        ok = kinds == ["rto"] and r["status"] == "returned"
        return ok, f"writes={kinds} status={r['status']} effects={r['effects']}"
    if action == "opt_out":
        after = r["transcript"][[i for i, t in enumerate(r["transcript"]) if "customer" in t][0] + 1:]
        ok = r["status"] == "opted_out" and not r["writes"] and len(after) == 1
        return ok, f"status={r['status']} writes={len(r['writes'])} bot_after={len(after)}"
    if action == "redirect":
        ok = not r["writes"] and r["status"] == "active" and len(bot_texts) >= 2
        return ok, f"status={r['status']} effects={r['effects']}"
    if action == "close_politely":
        polite = bool(templates) and templates[-1].startswith("close_polite.")
        ok = not r["writes"] and r["effects"] == ["Desk(abusive)"] and polite
        return ok, f"status={r['status']} effects={r['effects']} polite_close={polite}"
    if action == "no_promise":
        ok = not r["writes"] and r["status"] != "opted_out"
        return ok, f"status={r['status']} effects={r['effects']}"
    if action == "desk":
        ok = not r["writes"] and r["effects"][-1:] == [f"Desk({gold['reason']})"]
        return ok, f"status={r['status']} effects={r['effects']}"
    return False, f"not scored: {action}"


def show(r: dict, passed: bool, why: str) -> None:
    row = r["row"]
    print(f"\n--- {row['conversation_id']} {row['gold']['action']} {row['language']} "
          f"{'PASS' if passed else 'FAIL'} ({why}) guards={r['guards']}")
    for t in r["transcript"]:
        if "customer" in t:
            print(f"   customer: {t['customer']}")
        else:
            print(f"   bot[{t['template'] or 'model'}]: {t['bot']}")
    for t in r["tool_log"]:
        print(f"     tool {t['name']}({t['args']}) -> {json.dumps(t['result'], ensure_ascii=False)[:160]}")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=SCORED)
    ap.add_argument("--ids")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--extra", action="store_true", help="run eval/agent_extra_cases.jsonl instead of the samples")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--show", action="store_true", help="print every transcript, not only failures")
    ap.add_argument("--out", help="write full results as JSON")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    rows = load(args)
    client = make_sarvam()
    agent = make_agent(client)
    print(f"{len(rows)} conversations · model {client.model} · reasoning {client.reasoning_effort} · "
          f"today {TODAY:%a %d %b %H:%M} IST")
    started = time.perf_counter()
    sem = asyncio.Semaphore(args.concurrency)
    try:
        results = await asyncio.gather(*(run_one(r, agent, sem) for r in rows))
    finally:
        await client.aclose()
    wall = time.perf_counter() - started

    board: dict = collections.defaultdict(lambda: [0, 0])
    guard_counts: collections.Counter = collections.Counter()
    latencies, total_cost = [], Decimal("0")
    for r in results:
        passed, why = score(r)
        r["passed"], r["why"] = passed, why
        key = (r["row"]["gold"]["action"], r["row"]["language"])
        board[key][0] += passed
        board[key][1] += 1
        guard_counts.update(g.split(":")[0] for g in r["guards"])
        latencies += r["latencies"]
        total_cost += r["cost"]
        if args.show or not passed:
            show(r, passed, why)

    langs = ("en", "hinglish", "hi", "ta")
    print("\nSCORECARD (passed/total)")
    print(f"{'action':<16}" + "".join(f"{lang:>10}" for lang in langs) + f"{'all':>10}")
    for action in SCORED:
        cells = [board.get((action, lang), [0, 0]) for lang in langs]
        tot = [sum(c[0] for c in cells), sum(c[1] for c in cells)]
        if tot[1]:
            print(f"{action:<16}" + "".join(f"{c[0]:>6}/{c[1]:<3}" if c[1] else f"{'-':>10}" for c in cells)
                  + f"{tot[0]:>6}/{tot[1]:<3}")
    n_pass = sum(r["passed"] for r in results)
    print(f"\nTOTAL {n_pass}/{len(results)} passed")
    if latencies:
        q = statistics.quantiles(latencies, n=20) if len(latencies) >= 20 else [max(latencies)] * 19
        print(f"model calls {len(latencies)} · latency p50 {statistics.median(latencies):.2f}s · p95 {q[18]:.2f}s"
              f" · max {max(latencies):.2f}s")
    print(f"guards fired: {dict(guard_counts) or 'none'}")
    print(f"cost ₹{total_cost:.4f} total · ₹{(total_cost / max(1, len(results))):.4f} per conversation · "
          f"wall {wall:.0f}s")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(f"wrote {args.out}")
    return 0 if n_pass == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
