"""Check that the real TMS sandbox still behaves the way our fake TMS assumes (spec Appendix A).

Runs the real TmsClient and checks each rule. The same checks run against the fake TMS
(`--fake`): if both pass, the fake the model test uses can be trusted (PHASE_02 D11).
Against the sandbox it WRITES to five open NDRs (re-attempt, opt-out, address then re-attempt,
payment-mode, rto then re-attempt), so use a throwaway tenant, never the dev or prod one.

    python scripts/tms_contract_check.py --fake                               # the fake TMS, no network
    python scripts/tms_contract_check.py --allow-writes --new-tenant          # a new sandbox tenant (recommended)
    TMS_API_KEY=... python scripts/tms_contract_check.py --allow-writes       # a tenant you already have

Transient failures (the sandbox is flaky) are retried with the same key, which is safe.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.clock import now_ist  # noqa: E402
from app.config import REPO_ROOT, get_settings  # noqa: E402
from app.tms.client import Outcome, TmsClient, TmsResult  # noqa: E402
from app.tms.fake import FakeTms  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


async def retry(call, attempts: int = 6) -> TmsResult:
    """Retry 5xx/timeouts (same key: safe) and wait out a 429 (the sandbox allows 30 requests/min per key)."""
    r = await call()
    for i in range(attempts - 1):
        if r.outcome is Outcome.RATE_LIMITED:
            await asyncio.sleep(min(60.0, r.retry_after_s or 5.0))
        elif r.outcome is Outcome.TRANSIENT:
            await asyncio.sleep(2 ** (i + 1))
        else:
            break
        r = await call()
    return r


def next_working_day(d, skip):
    while d.weekday() == 6 or d in skip:
        d += timedelta(days=1)
    return d


WRITE_EVENTS = ("ADDRESS_UPDATED", "PAYMENT_LINK_SENT", "REATTEMPT_SCHEDULED", "RTO_CONFIRMED", "OPTED_OUT")


def timeline(ship: TmsResult) -> list[str]:
    """The shipment's write events in order (whatever the TMS logs before the failed delivery is left out)."""
    return [e.get("event") for e in ship.data.get("timeline", []) if e.get("event") in WRITE_EVENTS] if ship.ok else []


def new_tenant(base_url: str) -> str:
    """A throwaway sandbox tenant, so the dev and prod tenants are never written to."""
    with httpx.Client(timeout=60) as h:
        r = h.post(f"{base_url}/v1/sandbox/tenants", json={"name": f"contract-{int(time.time())}"})
        r.raise_for_status()
        return r.json()["api_key"]


def fake_tms() -> FakeTms:
    """The fake, seeded with the first NDRs of the data file, on real time (the checks use real dates)."""
    fake = FakeTms(api_key="contract-check-fake-key")
    rows = (REPO_ROOT / "data" / "ndr_events.jsonl").read_text(encoding="utf-8").splitlines()[:12]
    for line in rows:
        fake.add_ndr(json.loads(line))
    return fake


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-writes", action="store_true", help="required for the sandbox: this writes to 5 NDRs")
    parser.add_argument("--new-tenant", action="store_true", help="create a throwaway sandbox tenant for this run")
    parser.add_argument("--fake", action="store_true", help="run the same checks against the fake TMS")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    s = get_settings()
    transport, fake = None, None
    if args.fake:
        fake = fake_tms()
        base_url, key, transport = "https://fake.tms", fake.api_key, fake.transport()
        print("against the FAKE TMS")
    else:
        if not args.allow_writes:
            print("refusing to run without --allow-writes (it writes to 5 NDRs; use a throwaway tenant)")
            return 2
        base_url = s.tms_base_url
        if args.new_tenant:
            key = new_tenant(base_url)
            print(f"against the REAL sandbox, new tenant {key[:8]}…")
        elif s.tms_api_key:
            key = s.tms_api_key.get_secret_value()
            print("against the REAL sandbox, TMS_API_KEY's tenant")
        else:
            print("TMS_API_KEY is not set (or use --new-tenant)")
            return 2
    run = uuid.uuid4().hex[:8]
    today = now_ist().date()
    d1 = next_working_day(today + timedelta(days=1), set())
    d2 = next_working_day(d1 + timedelta(days=1), set())
    if (d2 - today).days > 3:
        d2 = d1

    async with TmsClient(base_url, key, transport=transport) as c:
        first = await retry(lambda: c.list_ndrs("open", page=1, per_page=1))
        check("feed page has data/total/next_page", first.ok and {"data", "total", "next_page"} <= set(first.data))
        if not first.ok:
            return 1
        last_page = max(1, (first.data["total"] + 49) // 50)
        page = await retry(lambda: c.list_ndrs("open", page=last_page, per_page=50))
        rows = page.data["data"] if page.ok else []
        # Opted-out NDRs stay in the open feed, so check each candidate's shipment first.
        fresh = []
        for row in reversed(rows):
            ship = await retry(lambda: c.get_shipment(row["awb"]))
            if ship.ok and ship.data.get("status") == "NDR" and not ship.data.get("opted_out") \
                    and timeline(ship) == []:
                fresh.append(row)
            if len(fresh) == 5:
                break
        if len(fresh) < 5:
            print("need 5 untouched open NDRs on the last page")
            return 1
        a, b, e, f, g = fresh
        ka, kb = f"contract-{run}:{a['ndr_id']}:reattempt", f"contract-{run}:{b['ndr_id']}:opt-out"

        bad = await retry(lambda: c.reattempt(a["awb"], (today + timedelta(days=5)).isoformat(), "morning",
                                              idempotency_key=ka))
        check("out-of-window date -> 422 BAD_DATE", bad.outcome is Outcome.REJECTED and bad.code == "BAD_DATE",
              f"{bad.outcome} {bad.code}")

        ok = await retry(lambda: c.reattempt(a["awb"], d1.isoformat(), "evening", "contract check", idempotency_key=ka))
        want = {"date": d1.isoformat(), "slot": "evening"}
        check("same key after a 422 books (422 not stored)", ok.ok and ok.data.get("next_attempt") == want,
              f"{ok.outcome} {ok.data}")

        changed = await retry(lambda: c.reattempt(a["awb"], d2.isoformat(), "morning", idempotency_key=ka))
        check("same key + different body -> 200 with the ORIGINAL booking",
              changed.ok and changed.data.get("next_attempt") == want, f"{changed.outcome} {changed.data}")

        ship = await retry(lambda: c.get_shipment(a["awb"]))
        n = sum(1 for e in ship.data.get("timeline", []) if e.get("event") == "REATTEMPT_SCHEDULED") if ship.ok else -1
        check("exactly one REATTEMPT_SCHEDULED in the timeline", n == 1, f"count={n}")

        closed = await retry(lambda: c.get_ndr_by_awb(a["awb"]))
        check("awb lookup still returns the NDR after the write", closed.ok and closed.data["total"] == 1)

        oo = await retry(lambda: c.opt_out(b["awb"], idempotency_key=kb))
        check("opt-out -> opted_out true, status stays NDR",
              oo.ok and oo.data.get("opted_out") is True and oo.data.get("status") == "NDR", f"{oo.data}")

        blocked = await retry(lambda: c.reattempt(b["awb"], d1.isoformat(), "morning", idempotency_key=f"{kb}:after"))
        check("write after opt-out -> 409 OPTED_OUT",
              blocked.outcome is Outcome.REJECTED and blocked.status == 409 and blocked.code == "OPTED_OUT",
              f"{blocked.status} {blocked.code}")

        slot = await retry(lambda: c.reattempt(a["awb"], d1.isoformat(), "night", idempotency_key=f"{ka}:slot"))
        check("bad slot -> 422 BAD_SLOT", slot.outcome is Outcome.REJECTED and slot.code == "BAD_SLOT", f"{slot.code}")

        nf = await retry(lambda: c.get_shipment("NO-SUCH-AWB-" + run))
        check("unknown awb -> 404 NOT_FOUND", nf.outcome is Outcome.REJECTED and nf.code == "NOT_FOUND", f"{nf.code}")

        # --- Phase 2: pincodes ------------------------------------------------------------
        served = await retry(lambda: c.get_pincode("560038"))
        check("pincode 560038 -> valid and serviceable",
              served.ok and served.data.get("valid") is True and served.data.get("serviceable") is True, f"{served.data}")
        not_served = await retry(lambda: c.get_pincode("999999"))
        check("pincode 999999 -> valid, not serviceable",
              not_served.ok and not_served.data.get("valid") is True and not_served.data.get("serviceable") is False,
              f"{not_served.data}")
        short = await retry(lambda: c.get_pincode("56003"))
        check("pincode 56003 -> 200, valid false", short.ok and short.data.get("valid") is False, f"{short.data}")
        letters = await retry(lambda: c.get_pincode("56O03A"))
        check("pincode with letters -> 404", letters.status == 404, f"{letters.status} {letters.code}")

        # --- Phase 2: address, then the re-attempt (TMS-09) ----------------------------------
        city = (e.get("address") or {}).get("city") or "Mumbai"
        ke = f"contract-{run}:{e['ndr_id']}"
        new = {"line1": "Flat 302, Contract Check Road", "landmark": "SBI ATM", "city": city, "pincode": "560038"}
        bad_pin = await retry(lambda: c.update_address(e["awb"], new["line1"], new["landmark"], city, "56003",
                                                       idempotency_key=f"{ke}:address"))
        check("address with a 5-digit pincode -> 422 BAD_PINCODE",
              bad_pin.outcome is Outcome.REJECTED and bad_pin.code == "BAD_PINCODE", f"{bad_pin.status} {bad_pin.code}")
        unserved = await retry(lambda: c.update_address(e["awb"], new["line1"], new["landmark"], city, "999999",
                                                        idempotency_key=f"{ke}:address"))
        check("address with pincode 999999 -> 422 NOT_SERVICEABLE",
              unserved.outcome is Outcome.REJECTED and unserved.code == "NOT_SERVICEABLE",
              f"{unserved.status} {unserved.code}")
        addr = await retry(lambda: c.update_address(e["awb"], new["line1"], new["landmark"], city, new["pincode"],
                                                    idempotency_key=f"{ke}:address"))
        check("same key after the 422s -> 200, address echoed, status stays NDR",
              addr.ok and addr.data.get("address") == new and addr.data.get("status") == "NDR", f"{addr.data}")
        again = await retry(lambda: c.update_address(e["awb"], "Somewhere else", None, city, "110016",
                                                     idempotency_key=f"{ke}:address"))
        check("same key + different address -> the ORIGINAL address", again.ok and again.data.get("address") == new,
              f"{again.data}")
        then = await retry(lambda: c.reattempt(e["awb"], d1.isoformat(), "morning", idempotency_key=f"{ke}:reattempt"))
        check("re-attempt after the address -> 200", then.ok and then.data.get("status") == "REATTEMPT_SCHEDULED",
              f"{then.outcome} {then.data}")
        events = timeline(await retry(lambda: c.get_shipment(e["awb"])))
        check("timeline: ADDRESS_UPDATED once, then REATTEMPT_SCHEDULED",
              events == ["ADDRESS_UPDATED", "REATTEMPT_SCHEDULED"], f"{events}")

        # --- Phase 2: payment mode --------------------------------------------------------
        kf = f"contract-{run}:{f['ndr_id']}:payment-mode"
        pm = await retry(lambda: c.set_payment_mode(f["awb"], "prepaid", idempotency_key=kf))
        link = pm.data.get("payment_link") if pm.ok else None
        check("payment-mode prepaid -> PREPAID_PENDING + an https payment link",
              pm.ok and pm.data.get("payment_mode") == "PREPAID_PENDING" and str(link).startswith("https://"),
              f"{pm.data}")
        pm2 = await retry(lambda: c.set_payment_mode(f["awb"], "prepaid", idempotency_key=kf))
        check("same key -> the same link", pm2.ok and pm2.data.get("payment_link") == link, f"{pm2.data}")
        events = timeline(await retry(lambda: c.get_shipment(f["awb"])))
        check("timeline: PAYMENT_LINK_SENT once", events == ["PAYMENT_LINK_SENT"], f"{events}")

        # --- Phase 2: return to origin ------------------------------------------------------
        kg = f"contract-{run}:{g['ndr_id']}"
        rto = await retry(lambda: c.rto(g["awb"], "never_ordered", idempotency_key=f"{kg}:rto"))
        check("rto -> status RTO_CONFIRMED", rto.ok and rto.data.get("status") == "RTO_CONFIRMED", f"{rto.data}")
        after = await retry(lambda: c.reattempt(g["awb"], d1.isoformat(), "morning", idempotency_key=f"{kg}:reattempt"))
        check("re-attempt after an RTO is ACCEPTED by the TMS (so blocking it is our job, TMS-10)", after.ok,
              f"{after.status} {after.code}")
        events = timeline(await retry(lambda: c.get_shipment(g["awb"])))
        check("timeline: RTO_CONFIRMED once", events.count("RTO_CONFIRMED") == 1, f"{events}")

    async with TmsClient(base_url, "not-a-key", transport=transport) as bad_client:
        unauth = await retry(lambda: bad_client.list_ndrs("open", 1, 1))
        check("bad key -> 401 UNAUTHORIZED", unauth.outcome is Outcome.REJECTED and unauth.code == "UNAUTHORIZED",
              f"{unauth.code}")

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
