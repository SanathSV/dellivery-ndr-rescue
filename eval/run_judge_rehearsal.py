"""Judge rehearsal (T14, EVAL-04): what the graders will do, on the real TMS sandbox.

    backend/.venv/Scripts/python eval/run_judge_rehearsal.py                     # 2 reasons x 4 languages, local
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --base-url https://40-192-20-69.sslip.io
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --one --language hinglish   # demo: 1 NDR, drive it yourself
    backend/.venv/Scripts/python eval/run_judge_rehearsal.py --tms-key tms_...    # a tenant you already have

For each reason (CUSTOMER_NOT_REACHABLE, FUTURE_DELIVERY_REQUESTED) and language (en, hinglish, hi, ta):
1. creates a fresh NDR in the sandbox (`POST /v1/sandbox/ndr`), playing the courier;
2. starts a conversation through our eval hook with the tenant's key, playing the judge;
3. sends the customer turns of a matching sample conversation, playing the customer;
4. checks the shipment (`GET /v1/shipments/{awb}`): exactly one REATTEMPT_SCHEDULED, on the date and slot
   the customer asked for, and "Booked ✔" only in the reply to the confirmation.

The dates are real: a sample is used only if its day ("kal", "parso", ...) is bookable right now
(today to 3 days ahead, not Sunday, 2 hours' notice). Samples naming a weekday or a digit date are
skipped, because their meaning depends on the day the sample was written for.

Uses a new sandbox tenant per run unless --tms-key is given, so the dev tenant is never touched.
Costs a few paise of Sarvam per conversation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.clock import SystemClock  # noqa: E402
from app.rules import slots  # noqa: E402

TMS = "https://d2fx6o52qv8n2b.cloudfront.net"
SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED")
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


def pick(rows: list[dict], reason: str, lang: str, now) -> dict | None:
    for r in rows:
        g = r["gold"]
        if (r["reason_code"], r["language"], g["action"]) != (reason, lang, "reattempt") or "day_offset" not in g:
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


def run_case(c: httpx.Client, base: str, key: str, sample: dict) -> dict:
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
    ship = request(c, "GET", f"{TMS}/v1/shipments/{awb}", headers={"Authorization": f"Bearer {key}"}).json()
    booked_events = [e for e in ship.get("timeline", []) if e.get("event") == "REATTEMPT_SCHEDULED"]
    out["tms"] = {"status": ship.get("status"), "next_attempt": ship.get("next_attempt"),
                  "reattempt_events": len(booked_events)}
    if len(booked_events) != 1:
        out["problems"].append(f"{len(booked_events)} REATTEMPT_SCHEDULED events (want exactly 1)")
    if ship.get("next_attempt") != sample["expected"]:
        out["problems"].append(f"booked {ship.get('next_attempt')}, customer asked for {sample['expected']}")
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
                sample = pick(rows, reason, lang, now)
                if sample is None:
                    skipped.append(f"{reason}/{lang}")
                    continue
                if results:
                    time.sleep(args.gap)
                o = run_case(c, args.base_url, key, sample)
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
