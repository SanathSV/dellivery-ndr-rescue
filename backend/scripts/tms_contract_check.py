"""Check that the real TMS sandbox still behaves the way our fake TMS assumes.

Runs the real TmsClient against the live sandbox and checks each Appendix A rule.
It WRITES to two open NDRs (one re-attempt, one opt-out), so point it at a test
tenant, not at the key the flow test uses.

    python scripts/tms_contract_check.py --allow-writes          # uses TMS_API_KEY
    TMS_API_KEY=... python scripts/tms_contract_check.py --allow-writes

Transient failures (the sandbox is flaky) are retried with the same key, which is safe.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.clock import now_ist  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.tms.client import Outcome, TmsClient, TmsResult  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


async def retry(call, attempts: int = 4) -> TmsResult:
    r = await call()
    for i in range(attempts - 1):
        if r.outcome is not Outcome.TRANSIENT:
            break
        await asyncio.sleep(2 ** (i + 1))
        r = await call()
    return r


def next_working_day(d, skip):
    while d.weekday() == 6 or d in skip:
        d += timedelta(days=1)
    return d


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-writes", action="store_true", help="required: this writes to 2 NDRs")
    args = parser.parse_args()
    if not args.allow_writes:
        print("refusing to run without --allow-writes (it books one re-attempt and one opt-out)")
        return 2

    s = get_settings()
    if not s.tms_api_key:
        print("TMS_API_KEY is not set")
        return 2
    run = uuid.uuid4().hex[:8]
    today = now_ist().date()
    d1 = next_working_day(today + timedelta(days=1), set())
    d2 = next_working_day(d1 + timedelta(days=1), set())
    if (d2 - today).days > 3:
        d2 = d1

    async with TmsClient(s.tms_base_url, s.tms_api_key.get_secret_value()) as c:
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
            if ship.ok and ship.data.get("status") == "NDR" and not ship.data.get("opted_out"):
                fresh.append(row)
            if len(fresh) == 2:
                break
        if len(fresh) < 2:
            print("need 2 untouched open NDRs on the last page")
            return 1
        a, b = fresh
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

    async with TmsClient(s.tms_base_url, "not-a-key") as bad_client:
        unauth = await retry(lambda: bad_client.list_ndrs("open", 1, 1))
        check("bad key -> 401 UNAUTHORIZED", unauth.outcome is Outcome.REJECTED and unauth.code == "UNAUTHORIZED",
              f"{unauth.code}")

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
