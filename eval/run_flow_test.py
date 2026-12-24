"""Flow test (EVAL-03; PHASE_03 T9): the whole pipeline on a throwaway sandbox tenant, with simulated customers.

    # from the repo root; Postgres running (docker compose up -d postgres), SARVAM_API_KEY in .env.
    # Nothing else may be using Sarvam meanwhile (the account allows 60 requests a minute).
    backend/.venv/Scripts/python eval/run_flow_test.py                    # 50 NDRs (PHASE_03 D12)
    backend/.venv/Scripts/python eval/run_flow_test.py --ndrs 200 --out flow.json

What it does:
1. makes a throwaway sandbox tenant (POST /v1/sandbox/tenants): the dev and prod tenants are never written to.
   Its key stays in memory and is never printed.
2. makes a fresh database `ndr_flow_test` (dropped and made again: its name ends in _test) and migrates it.
3. starts its own server (uvicorn on --port, default 8031) on that tenant and database, with the feed reader
   and the pacer on, PACER_MAX_OPENERS = --ndrs, the timers shortened to seconds (REMINDER_DELAY_S and
   HANDOFF_DELAY_S = --silence-s), no quiet hours (so it also runs at night: said in the report), eval
   hooks and test mode off.
4. simulated customers read the pacer's conversations (GET /api/conversations) and either answer with the
   turns of a sample conversation of the same reason (about 60%, chosen by a hash of the AWB, so a rerun
   picks the same) or stay silent (about 40%).
5. waits until every conversation has settled (booked, returned, opted out, desk) and every write job is
   finished, then stops the server.
6. reads every shipment from the sandbox (25 a minute) and checks:
   - at most one re-attempt per NDR, no write after an opt-out, no re-attempt on a closed day or outside
     the window
   - every outcome the customer was told is in the TMS (booked → next_attempt, returned → RTO_CONFIRMED,
     opted out → OPTED_OUT)
   - every silent customer got exactly one reminder, then the desk (no_reply), and nothing was written
   - high-value NDRs went to the desk with no message
   - openers were sent at the set pace, most urgent first; the feed read had no 429

Costs Sarvam calls for the answering customers only (a few rupees at most). Sends only sample text.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from sqlalchemy import func, select, text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.clock import now_ist  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import make_sessionmaker  # noqa: E402
from app.intake.pacer import PRIORITY  # noqa: E402
from app.models import Conversation, Cost, Event, Job, Ndr  # noqa: E402

SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
DB_NAME = "ndr_flow_test"
REPLY_ACTIONS = ("reattempt", "address_update", "prepaid", "rto", "opt_out")
SETTLED = ("booked", "returned", "opted_out", "desk", "closed")
WRITE_EVENTS = ("ADDRESS_UPDATED", "PAYMENT_LINK_SENT", "REATTEMPT_SCHEDULED", "RTO_CONFIRMED", "OPTED_OUT")


# --- setup ---------------------------------------------------------------------------------------


def new_tenant(base_url: str) -> str:
    with httpx.Client(timeout=60) as h:
        r = h.post(f"{base_url}/v1/sandbox/tenants", json={"name": f"flow-{int(time.time())}"})
        r.raise_for_status()
        return r.json()["api_key"]


def flow_db_url() -> str:
    base, _ = get_settings().database_url.rsplit("/", 1)
    url = f"{base}/{DB_NAME}"
    assert url.rsplit("/", 1)[1].endswith("_test"), "only a database whose name ends in _test is dropped"
    return url


async def recreate_db(url: str) -> None:
    base, name = url.rsplit("/", 1)
    admin = create_async_engine(base + "/postgres", isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()


def migrate(url: str) -> None:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True,
                   env={**os.environ, "DATABASE_URL": url}, stdout=subprocess.DEVNULL)


def start_server(args, key: str, url: str, log) -> subprocess.Popen:
    env = {**os.environ, "DATABASE_URL": url, "TMS_API_KEY": key, "INTERNAL_API_ENABLED": "true",
           "EVAL_HOOKS_ENABLED": "false", "TEST_MODE_ENABLED": "false", "INTAKE_ENABLED": "true",
           "PACER_ENABLED": "true", "PACER_MAX_OPENERS": str(args.ndrs), "PACER_INTERVAL_S": str(args.pace_s),
           "REMINDER_DELAY_S": str(args.silence_s), "HANDOFF_DELAY_S": str(args.silence_s), "TIMER_SCAN_S": "5",
           "QUIET_HOURS": "", "MAX_REMINDERS": "1"}
    return subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                             "--port", str(args.port)], cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT)


async def wait_healthy(c: httpx.AsyncClient, proc: subprocess.Popen, timeout: float = 60) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError("the server stopped during startup (see its log)")
        try:
            if (await c.get("/health")).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.5)
    raise RuntimeError("the server did not become healthy")


# --- simulated customers --------------------------------------------------------------------------


def load_samples() -> dict[str, list[dict]]:
    rows = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_reason: dict[str, list[dict]] = collections.defaultdict(list)
    for r in rows:
        if r["gold"]["action"] in REPLY_ACTIONS and r["customer_turns"]:
            by_reason[r["reason_code"]].append(r)
    return by_reason


def bucket(awb: str, seed: str) -> int:
    return int(hashlib.sha256(f"{seed}:{awb}".encode()).hexdigest(), 16) % 100


def pick_sample(samples: dict[str, list[dict]], reason: str, language: str, awb: str, seed: str) -> dict | None:
    pool = samples.get(reason) or []
    same = [s for s in pool if s["language"] == language] or pool
    return same[bucket(awb, seed + ":sample") % len(same)] if same else None


async def customer(c: httpx.AsyncClient, conv: dict, sample: dict, sem: asyncio.Semaphore, log: list) -> None:
    async with sem:
        await asyncio.sleep(1 + bucket(conv["awb"], "delay") % 4)
        for turn in sample["customer_turns"]:
            r = await c.post(f"/api/conversations/{conv['conversation_id']}/messages", json={"text": turn})
            log.append({"conversation_id": conv["conversation_id"], "status": r.status_code})
            if r.status_code != 200:
                return


async def simulate(c: httpx.AsyncClient, args, samples, plan: dict[str, dict], deadline: float) -> None:
    """Find the pacer's conversations, start the answering customers, wait until all have settled."""
    sem, tasks, http_log = asyncio.Semaphore(args.concurrency), [], []
    last_print = 0.0
    while time.monotonic() < deadline:
        convs = (await c.get("/api/conversations", params={"limit": 500})).json()["conversations"]
        for conv in convs:
            cid = conv["conversation_id"]
            if cid in plan or conv["source"] != "pacer":
                continue
            if conv["desk_reason"] == "high_value":
                plan[cid] = {"role": "high_value", "awb": conv["awb"]}
                continue
            one = (await c.get(f"/api/conversations/{cid}")).json()
            replies = bucket(conv["awb"], args.seed) < args.reply_pct
            sample = pick_sample(samples, one.get("reason_code") or "", one["language"], conv["awb"], args.seed) \
                if replies else None
            plan[cid] = {"role": "replies" if sample else "silent", "awb": conv["awb"],
                         "sample": sample["conversation_id"] if sample else None}
            if sample:
                tasks.append(asyncio.create_task(customer(c, conv, sample, sem, http_log)))
        states = collections.Counter(conv["state"] for conv in convs if conv["conversation_id"] in plan)
        opened = sum(1 for p in plan.values() if p["role"] != "high_value")
        if time.monotonic() - last_print > 15:
            print(f"  {opened}/{args.ndrs} opened · {dict(states)}")
            last_print = time.monotonic()
        all_done = opened >= args.ndrs and all(t.done() for t in tasks) and \
            all(conv["state"] in SETTLED for conv in convs if conv["conversation_id"] in plan)
        if all_done:
            break
        await asyncio.sleep(2)
    for t in tasks:
        if not t.done():
            t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    bad = [x for x in http_log if x["status"] != 200]
    if bad:
        print(f"  {len(bad)} customer messages were not answered with 200: {bad[:5]}")


# --- checks ----------------------------------------------------------------------------------------


async def read_shipments(base_url: str, key: str, awbs: list[str]) -> dict[str, dict | None]:
    """Each shipment from the sandbox, at most 25 a minute (the key allows 30), retrying 5xx and 429."""
    out: dict[str, dict | None] = {}
    async with httpx.AsyncClient(base_url=base_url, timeout=30,
                                 headers={"Authorization": f"Bearer {key}"}) as h:
        for awb in awbs:
            for attempt in range(6):
                t = time.monotonic()
                r = await h.get(f"/v1/shipments/{awb}")
                if r.status_code == 200:
                    out[awb] = r.json()
                    break
                if r.status_code == 429:
                    await asyncio.sleep(float(r.headers.get("Retry-After", "5")))
                elif r.status_code >= 500:
                    await asyncio.sleep(1 + attempt)
                else:
                    out[awb] = None
                    break
            await asyncio.sleep(max(0.0, 2.4 - (time.monotonic() - t)))
    return out


def writes_of(ship: dict | None) -> list[dict]:
    return [e for e in (ship or {}).get("timeline", []) if e.get("event") in WRITE_EVENTS]


def priority(opener: tuple[datetime, str, int | None, bool]) -> tuple[int, int, int]:
    """INT-03 order as a sort key: new arrivals, then the reason, then attempt 2 before 1."""
    _, reason, attempt, new = opener
    return (0 if new else 1, PRIORITY.index(reason) if reason in PRIORITY else len(PRIORITY), -(attempt or 0))


def check(plan: dict[str, dict], convs: dict[str, dict], ships: dict[str, dict | None], started: date,
          ended: date, openers: list[tuple[datetime, str, int | None, bool]], pace_s: float,
          feed_429: int) -> list[tuple]:
    """Each invariant: (name, passed, details)."""
    results = []
    multi_booked, after_optout, bad_dates, missing, silent_bad, hv_bad = [], [], [], [], [], []
    last_day = ended + timedelta(days=3)  # today to today + 3 (a run can cross midnight)
    for cid, p in plan.items():
        conv, ship = convs.get(cid) or {}, ships.get(p["awb"])
        w = writes_of(ship)
        kinds = [e["event"] for e in w]
        if kinds.count("REATTEMPT_SCHEDULED") > 1:
            multi_booked.append(p["awb"])
        if "OPTED_OUT" in kinds and kinds[kinds.index("OPTED_OUT") + 1:]:
            after_optout.append(p["awb"])
        nxt = (ship or {}).get("next_attempt")
        if nxt:
            d = date.fromisoformat(nxt["date"])
            if d.weekday() == 6 or not (started <= d <= last_day):
                bad_dates.append(p["awb"])
        state = conv.get("state")
        if state == "booked" and not nxt:
            missing.append((p["awb"], "booked, no next_attempt"))
        if state == "returned" and "RTO_CONFIRMED" not in kinds:
            missing.append((p["awb"], "returned, no RTO_CONFIRMED"))
        if state == "opted_out" and "OPTED_OUT" not in kinds:
            missing.append((p["awb"], "opted out, no OPTED_OUT"))
        msgs = conv.get("messages", [])
        reminders = [m for m in msgs if (m.get("template_id") or "").startswith("reminder.")]
        if p["role"] == "silent":
            if not (len(reminders) == 1 and state == "desk" and conv.get("desk_reason") == "no_reply" and not w
                    and len([m for m in msgs if m["direction"] == "out"]) == 2):
                silent_bad.append((p["awb"], state, conv.get("desk_reason"), len(reminders), kinds))
        if p["role"] == "high_value" and (msgs or w):
            hv_bad.append(p["awb"])
    results.append(("at most one re-attempt per NDR", not multi_booked, multi_booked))
    results.append(("no write after an opt-out", not after_optout, after_optout))
    results.append(("no re-attempt on a closed day or outside the window", not bad_dates, bad_dates))
    results.append(("every outcome told to the customer is in the TMS", not missing, missing))
    results.append(("every silent customer: one reminder, then the desk (no_reply), no write", not silent_bad,
                    silent_bad))
    results.append(("high value: the desk, no message", not hv_bad, hv_bad))
    gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(openers, openers[1:])]
    too_fast = [g for g in gaps if g < pace_s - 0.5]
    results.append((f"openers at most one per {pace_s:g} s", not too_fast,
                    f"min gap {min(gaps):.2f} s" if gaps else "one opener"))
    ranks = [priority(o) for o in openers]
    out_of_order = sum(1 for a, b in zip(ranks, ranks[1:]) if b < a)
    results.append(("most urgent first (new arrivals, reason, attempt 2 before 1)", out_of_order == 0,
                    f"{out_of_order} out of order"))
    results.append(("no 429 from the TMS on the feed read", feed_429 == 0, f"{feed_429} × 429"))
    return results


async def db_facts(url: str) -> dict:
    engine = create_async_engine(url)
    sm = make_sessionmaker(engine)
    try:
        async with sm() as s:
            openers = (await s.execute(
                select(Conversation.created_at, Ndr.reason_code, Ndr.attempt_no, Ndr.new_arrival)
                .join(Ndr, Ndr.id == Conversation.ndr_pk)
                .where(Conversation.source == "pacer", Conversation.desk_reason.is_distinct_from("high_value"))
                .order_by(Conversation.created_at))).all()
            pending = await s.scalar(select(func.count(Job.id)).where(Job.status.in_(("queued", "sending",
                                                                                         "verifying"))))
            feed = (await s.scalars(select(Event).where(Event.type == "feed_read_done"))).all()
            cost = await s.scalar(select(func.coalesce(func.sum(Cost.amount_inr), 0)))
            jobs = collections.Counter((await s.execute(select(Job.action, Job.status))).all())
        return {"openers": [tuple(o) for o in openers], "pending_jobs": int(pending or 0),
                "feed_429": max([int((e.data or {}).get("rate_limited") or 0) for e in feed] or [0]),
                "feed_reads": [{k: (e.data or {}).get(k) for k in ("kind", "pages", "ndrs", "total", "new")}
                               for e in feed],
                "cost_inr": float(cost or 0), "jobs": {f"{a}:{st}": n for (a, st), n in jobs.items()}}
    finally:
        await engine.dispose()


# --- main --------------------------------------------------------------------------------------------


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ndrs", type=int, default=50, help="openers to send (PACER_MAX_OPENERS)")
    ap.add_argument("--reply-pct", type=int, default=60, help="percent of customers who answer")
    ap.add_argument("--silence-s", type=float, default=20, help="REMINDER_DELAY_S and HANDOFF_DELAY_S")
    ap.add_argument("--pace-s", type=float, default=3, help="PACER_INTERVAL_S")
    ap.add_argument("--port", type=int, default=8031)
    ap.add_argument("--concurrency", type=int, default=4, help="customers answering at the same time")
    ap.add_argument("--timeout-min", type=float, default=20)
    ap.add_argument("--seed", default="flow-1")
    ap.add_argument("--out", help="write the full results as JSON")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    settings = get_settings()
    if not (settings.sarvam_api_key and settings.sarvam_api_key.get_secret_value().strip()):
        print("SARVAM_API_KEY is not set in .env")
        return 2

    t0, started = time.monotonic(), now_ist().date()
    print(f"flow test: {args.ndrs} NDRs, {args.reply_pct}% answer, silence {args.silence_s:g} s, "
          f"pace {args.pace_s:g} s, no quiet hours")
    key = new_tenant(settings.tms_base_url)
    print("  new throwaway sandbox tenant made (key kept in memory)")
    url = flow_db_url()
    await recreate_db(url)
    migrate(url)
    print(f"  fresh database {DB_NAME}")
    log_path = Path(tempfile.gettempdir()) / "ndr_flow_server.log"
    log_file = open(log_path, "w", encoding="utf-8")  # noqa: SIM115 - closed below
    proc = start_server(args, key, url, log_file)
    plan: dict[str, dict] = {}
    convs: dict[str, dict] = {}
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}", timeout=120) as c:
            await wait_healthy(c, proc)
            print(f"  server up on port {args.port} (log: {log_path}); reading the feed, then openers")
            await simulate(c, args, load_samples(), plan, t0 + args.timeout_min * 60)
            for _ in range(30):  # the last writes (an opt-out is sent after its confirmation)
                if (await db_facts(url))["pending_jobs"] == 0:
                    break
                await asyncio.sleep(2)
            for cid in plan:
                convs[cid] = (await c.get(f"/api/conversations/{cid}")).json()
    finally:
        proc.terminate()  # only the server this script started
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()
    facts = await db_facts(url)
    awbs = sorted({p["awb"] for p in plan.values()})
    print(f"  reading {len(awbs)} shipments from the sandbox (about {len(awbs) * 2.4 / 60:.0f} min)")
    ships = await read_shipments(settings.tms_base_url, key, awbs)
    results = check(plan, convs, ships, started, now_ist().date(), facts["openers"], args.pace_s,
                    facts["feed_429"])

    roles = collections.Counter(p["role"] for p in plan.values())
    outcomes = collections.Counter((p["role"], (convs.get(cid) or {}).get("state"),
                                    (convs.get(cid) or {}).get("desk_reason")) for cid, p in plan.items())
    print(f"\nconversations: {dict(roles)}")
    for (role, state, reason), n in sorted(outcomes.items(), key=lambda x: (x[0][0], str(x[0][1]), str(x[0][2]))):
        print(f"  {role:<11} {state or '?':<10} {reason or '':<26} {n}")
    print(f"feed reads: {facts['feed_reads']}")
    print(f"write jobs: {facts['jobs']}")
    print("\nCHECKS")
    for name, passed, details in results:
        print(f"  {'PASS' if passed else 'FAIL'}  {name}" + ("" if passed and not details else f"  ({details})"))
    ok = all(r[1] for r in results) and roles.get("silent", 0) + roles.get("replies", 0) >= args.ndrs
    print(f"\nSarvam ₹{facts['cost_inr']:.4f} · wall {time.monotonic() - t0:.0f} s · quiet hours were off for this run")
    print("FLOW TEST: " + ("PASS" if ok else "FAIL"))
    if args.out:
        Path(args.out).write_text(json.dumps({"plan": plan, "conversations": convs, "shipments": ships,
                                              "facts": facts, "checks": results}, ensure_ascii=False, indent=1,
                                             default=str), encoding="utf-8")
        print(f"wrote {args.out}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
