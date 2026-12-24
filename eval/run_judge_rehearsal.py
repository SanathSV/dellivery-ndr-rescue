"""Judge rehearsal (EVAL-04; Phase 1 T14, Phase 2 T10): what the graders will do, on the real TMS sandbox.

    backend/.venv/Scripts/python eval/run_judge_rehearsal.py                     # 5 reasons x 4 languages, local
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --reasons ADDRESS_ISSUE --languages en,ta
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url https://40-192-20-69.sslip.io
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --one --language hinglish   # demo: 1 NDR, drive it yourself
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --tms-key tms_...    # a tenant you already have

For each reason and language (en, hinglish, hi, ta):
1. creates a fresh NDR in the sandbox (`POST /v1/sandbox/ndr`), playing the courier;
2. starts a conversation through our eval hook with the tenant's key, playing the judge;
3. sends the customer turns of a matching sample conversation, playing the customer;
4. checks the shipment (`GET /v1/shipments/{awb}`) and that "✔" came only in the reply to the yes:
   - CUSTOMER_NOT_REACHABLE, FUTURE_DELIVERY_REQUESTED: exactly one REATTEMPT_SCHEDULED, on the date and
     slot the customer asked for
   - ADDRESS_ISSUE: ADDRESS_UPDATED then REATTEMPT_SCHEDULED, once each; the address is the sample's
     (line1, landmark, pincode); the delivery is a bookable slot
   - COD_NOT_READY: PAYMENT_LINK_SENT then REATTEMPT_SCHEDULED; payment_mode PREPAID_PENDING; the
     shipment's payment link is in the bot's last reply
   - CUSTOMER_REFUSED: RTO_CONFIRMED once, no REATTEMPT_SCHEDULED

The dates are real: a re-attempt sample is used only if its day ("kal", "parso", ...) is bookable right
now (today to 3 days ahead, not Sunday, 2 hours' notice). Samples naming a weekday or a digit date are
skipped, because their meaning depends on the day the sample was written for. Address and prepaid
samples name no day: the bot books the earliest bookable slot.

Uses a new sandbox tenant per run unless --tms-key is given, so the dev tenant is never touched.
Costs a few paise of Sarvam per conversation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.clock import SystemClock  # noqa: E402
from app.rules import slots  # noqa: E402
from app.rules.address import comparable  # noqa: E402

TMS = "https://d2fx6o52qv8n2b.cloudfront.net"
SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED", "ADDRESS_ISSUE", "COD_NOT_READY", "CUSTOMER_REFUSED")
GOLD_ACTION = {"CUSTOMER_NOT_REACHABLE": "reattempt", "FUTURE_DELIVERY_REQUESTED": "reattempt",
               "ADDRESS_ISSUE": "address_update", "COD_NOT_READY": "prepaid", "CUSTOMER_REFUSED": "rto"}
WRITE_EVENTS = ("ADDRESS_UPDATED", "PAYMENT_LINK_SENT", "REATTEMPT_SCHEDULED", "RTO_CONFIRMED", "OPTED_OUT")
LANGS = ("en", "hinglish", "hi", "ta")
TMS_LANGUAGE = {"en": "en", "hinglish": "hi", "hi": "hi", "ta": "ta"}  # the sandbox knows en / hi / ta
TAMIL = re.compile(r"[\u0B80-\u0BFF]")


def request(c: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    """The sandbox is flaky and rate-limited (30/min per key): retry 5xx and honour 429."""
    for attempt in range(6):
        r = c.request(method, url, **kw)
        if r.status_code == 429:
            time.sleep(min(60, int(r.headers.get("Retry-After", "5"))))
            continue
        if r.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        return r
    return r


def pick(rows: list[dict], reason: str, lang: str, now, offset: int = 0) -> dict | None:
    action = GOLD_ACTION[reason]
    matching = [r for r in rows if (r["reason_code"], r["language"], r["gold"]["action"]) == (reason, lang, action)]
    if action != "reattempt":
        # Rotate through the samples between runs (offset), so a rehearsal isn't always the same text.
        return {**matching[offset % len(matching)], "expected": None} if matching else None
    for r in matching:
        g = r["gold"]
        if "day_offset" not in g:
            continue
        text = " ".join(r["customer_turns"])
        if re.search(r"\d", text) or any(slots.extract_weekday(t) is not None for t in r["customer_turns"]):
            continue
        day = slots.today(now) + timedelta(days=g["day_offset"])
        if slots.is_valid(now, day, g["slot"]):
            return {**r, "expected": {"date": day.isoformat(), "slot": g["slot"]}}
    return None


def opener_ok(lang: str, text: str) -> bool:
    if lang == "ta":
        return bool(TAMIL.search(text))
    if lang in ("hi", "hinglish"):  # Hindi openers are in Roman script by design (spec §10 default)
        return text.startswith("Namaste")
    return text.startswith("Hi ")


def new_tenant(c: httpx.Client) -> str:
    r = request(c, "POST", f"{TMS}/v1/sandbox/tenants", json={"name": f"rehearsal-{int(time.time())}"})
    r.raise_for_status()
    return r.json()["api_key"]


def create_ndr(c: httpx.Client, key: str, reason: str, lang: str) -> str:
    r = request(c, "POST", f"{TMS}/v1/sandbox/ndr", headers={"Authorization": f"Bearer {key}"},
                json={"reason_code": reason, "language": TMS_LANGUAGE[lang], "customer_name": "Asha Verma"})
    r.raise_for_status()
    return r.json()["awb"]


def check_tms(sample: dict, ship: dict, replies: list[str], now) -> list[str]:
    """What the shipment must show for this sample's gold action."""
    action, gold = sample["gold"]["action"], sample["gold"]
    events = [e.get("event") for e in ship.get("timeline", []) if e.get("event") in WRITE_EVENTS]
    problems = []
    if action == "reattempt":
        if events != ["REATTEMPT_SCHEDULED"]:
            problems.append(f"write events {events} (want exactly one REATTEMPT_SCHEDULED)")
        if ship.get("next_attempt") != sample["expected"]:
            problems.append(f"booked {ship.get('next_attempt')}, customer asked for {sample['expected']}")
        return problems
    if action == "rto":
        if events != ["RTO_CONFIRMED"]:
            problems.append(f"write events {events} (want exactly one RTO_CONFIRMED, no re-attempt)")
        return problems
    first = "ADDRESS_UPDATED" if action == "address_update" else "PAYMENT_LINK_SENT"
    if events != [first, "REATTEMPT_SCHEDULED"]:
        problems.append(f"write events {events} (want {first} then REATTEMPT_SCHEDULED)")
    na = ship.get("next_attempt") or {}
    try:
        bookable = slots.is_valid(now, date.fromisoformat(na.get("date", "")), na.get("slot", ""))
    except ValueError:
        bookable = False
    if not bookable:
        problems.append(f"next_attempt {na} is not a bookable slot")
    if action == "address_update":
        a = ship.get("address") or {}
        wrong = [k for k in ("line1", "landmark", "pincode") if comparable(str(a.get(k) or "")) != comparable(str(gold[k]))]
        if wrong:
            problems.append(f"address {a} differs from the sample in {wrong}")
    else:
        link = ship.get("payment_link")
        if ship.get("payment_mode") != "PREPAID_PENDING" or not link:
            problems.append(f"payment_mode {ship.get('payment_mode')}, link {link}")
        elif not replies or link not in replies[-1]:
            problems.append("the shipment's payment link is not in the bot's last reply")
    return problems


def run_case(c: httpx.Client, base: str, key: str, sample: dict, now) -> dict:
    lang, reason = sample["language"], sample["reason_code"]
    out = {"reason": reason, "language": lang, "sample": sample["conversation_id"], "expected": sample["expected"],
           "turns": [], "problems": []}
    awb = out["awb"] = create_ndr(c, key, reason, lang)
    r = c.post(f"{base}/api/eval/conversations", json={"awb": awb, "tms_api_key": key})
    if r.status_code != 200:
        out["problems"].append(f"start {r.status_code} {r.text[:120]}")
        return out
    cid, opener = r.json()["conversation_id"], [m["text"] for m in r.json()["messages"]]
    out["turns"].append({"bot": opener})
    if not opener or not opener_ok(lang, opener[0]):
        out["problems"].append("opener missing or in the wrong language")
    for text in sample["customer_turns"]:
        t = time.perf_counter()
        r = c.post(f"{base}/api/eval/conversations/{cid}/messages", json={"text": text})
        replies = [m["text"] for m in r.json().get("messages", [])] if r.status_code == 200 else []
        out["turns"].append({"customer": text, "bot": replies, "seconds": round(time.perf_counter() - t, 2)})
        if r.status_code != 200:
            out["problems"].append(f"message {r.status_code} {r.text[:120]}")
            return out
    time.sleep(1.0)  # the reply comes after the write; give the sandbox a moment before reading it back
    ship = request(c, "GET", f"{TMS}/v1/shipments/{awb}", headers={"Authorization": f"Bearer {key}"}).json()
    out["tms"] = {"status": ship.get("status"), "next_attempt": ship.get("next_attempt"),
                  "payment_mode": ship.get("payment_mode"),
                  "events": [e.get("event") for e in ship.get("timeline", []) if e.get("event") in WRITE_EVENTS]}
    out["problems"] += check_tms(sample, ship, out["turns"][-1]["bot"], now)
    ticks = [i for i, t in enumerate(out["turns"]) if any("✔" in b for b in t["bot"])]
    if ticks != [len(out["turns"]) - 1] or len(out["turns"]) < 3:
        out["problems"].append("'Booked ✔' was not the reply to the confirmation (no read-back first?)")
    return out


def show(o: dict) -> None:
    mark = "PASS" if not o["problems"] else "FAIL"
    print(f"\n--- {o['reason']} {o['language']} ({o['sample']}) AWB {o.get('awb')} {mark}")
    for t in o["turns"]:
        if "customer" in t:
            print(f"   customer: {t['customer']}   [{t['seconds']}s]")
        for b in t["bot"]:
            print(f"   bot: {b}")
    if "tms" in o:
        print(f"   TMS: {o['tms']}")
    for p in o["problems"]:
        print(f"   PROBLEM: {p}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--tms-key", help="sandbox tenant key to use (default: create a new tenant)")
    ap.add_argument("--reasons", default=",".join(REASONS))
    ap.add_argument("--languages", default=",".join(LANGS))
    ap.add_argument("--one", action="store_true", help="only create one NDR and print how to drive it by hand")
    ap.add_argument("--language", default="hinglish", choices=LANGS, help="for --one")
    ap.add_argument("--gap", type=float, default=8.0, help="seconds between cases (sandbox: 30 requests/min/key)")
    ap.add_argument("--offset", type=int, default=0, help="which address / prepaid / rto sample to use (rotates)")
    ap.add_argument("--out", help="write the results as JSON")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    with httpx.Client(timeout=120) as c:
        key = args.tms_key or new_tenant(c)
        if args.one:
            awb = create_ndr(c, key, REASONS[0], args.language)
            print(f"New sandbox NDR: AWB {awb} ({REASONS[0]}, {args.language})")
            print(f"Tenant key (the judge's tms_api_key): {key}")
            print(f"Start:  POST {args.base_url}/api/eval/conversations  {json.dumps({'awb': awb, 'tms_api_key': key})}")
            print(f"Chat:   POST {args.base_url}/api/eval/conversations/<conversation_id>/messages  {{\"text\": \"...\"}}")
            print(f"Check:  GET {TMS}/v1/shipments/{awb}  (Authorization: Bearer <tenant key>)")
            return 0

        now = SystemClock().now()
        rows = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines() if line.strip()]
        print(f"Rehearsal against {args.base_url} · now {now:%a %d %b %H:%M} IST · tenant {key[:8]}…")
        results, skipped = [], []
        for reason in args.reasons.split(","):
            for lang in args.languages.split(","):
                sample = pick(rows, reason, lang, now, args.offset)
                if sample is None:
                    skipped.append(f"{reason}/{lang}")
                    continue
                if results:
                    time.sleep(args.gap)
                o = run_case(c, args.base_url, key, sample, now)
                results.append(o)
                show(o)

    passed = sum(not o["problems"] for o in results)
    print(f"\nREHEARSAL {passed}/{len(results)} passed" + (f" · no bookable sample right now: {', '.join(skipped)}"
                                                         if skipped else ""))
    secs = [t["seconds"] for o in results for t in o["turns"] if "seconds" in t]
    if secs:
        print(f"turn latency: max {max(secs):.2f}s, mean {sum(secs) / len(secs):.2f}s")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
