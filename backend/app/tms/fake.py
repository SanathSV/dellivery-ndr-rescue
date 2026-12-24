"""In-memory fake TMS that mirrors the real sandbox's verified behaviour (spec Appendix A).

Used through `httpx.MockTransport(fake.handler)`, so the real TmsClient runs against it.

Mirrored semantics:
- Bearer auth; 401 UNAUTHORIZED otherwise.
- Same Idempotency-Key -> the stored original response, even if the body changed.
- A new key on the same AWB books again (second REATTEMPT_SCHEDULED, next_attempt overwritten).
- A 422 is not stored under the key (the same key can succeed afterwards).
- Re-attempt dates: today..today+3 (IST), not Sunday -> else 422 BAD_DATE; bad slot -> 422 BAD_SLOT.
- A re-attempt closes the NDR in the feed; an opt-out does not.
- After an opt-out, every other write is refused: 409 OPTED_OUT (verified 23 Dec 2026).
  A second opt-out still succeeds.
- Phase 2 (probed 24 Dec 2026, spec Appendix A):
  - GET /v1/pincodes/{pin}: {pincode, valid, serviceable}; valid = exactly six digits; letters -> 404.
    Serviceability comes from a pluggable source (`PincodeTable` offline, or forwarded to the real TMS).
  - POST .../address {line1, landmark, city, pincode}: 422 BAD_PINCODE unless six digits, 422
    NOT_SERVICEABLE if not served; else the address is echoed, status stays NDR, NDR stays open.
  - POST .../payment-mode {mode: prepaid}: payment_mode PREPAID_PENDING + payment_link
    https://pay.dellivery.example/<AWB>; status stays NDR, NDR stays open.
  - POST .../rto {reason}: status RTO_CONFIRMED. The real TMS still accepts a re-attempt
    afterwards (24 Dec), so the fake does too: blocking that is our job (TMS-10).
  - Assumed, not probed: a payment mode other than "prepaid" -> 422 BAD_MODE; an RTO closes the NDR.

Endpoints not listed raise NotImplementedError, so a missing feature fails loudly in tests.

Fault injection (EVAL-05), consumed in order by matching requests:
- "500"      return 500, nothing applied
- "timeout"  raise ReadTimeout, nothing applied
- "lost"     apply the request, then raise ReadTimeout (the response is lost)
- "429"      return 429 with Retry-After, nothing applied
- "connect"  raise ConnectError, nothing applied
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import unquote

import httpx

from app.clock import Clock, SystemClock, to_ist

FAULT_KINDS = {"500", "timeout", "lost", "429", "connect"}
# Every NDR the real sandbox makes with POST /v1/sandbox/ndr has the same phone (verified 23-24 Dec).
SANDBOX_PHONE = "9876500042"
SANDBOX_LANGUAGES = ("en", "hi", "ta")
_SLOTS = {"morning", "afternoon", "evening"}
_WRITE = re.compile(r"^/v1/shipments/(?P<awb>[^/]+)/(?P<action>[a-z-]+)$")
_SHIPMENT = re.compile(r"^/v1/shipments/(?P<awb>[^/]+)$")
_PINCODE = re.compile(r"^/v1/pincodes/(?P<pin>[^/]+)$")
PAYMENT_LINK = "https://pay.dellivery.example/{awb}"


class PincodeSource(Protocol):
    async def lookup(self, pincode: str) -> dict[str, Any] | None:
        """{pincode, valid, serviceable}, or None when the answer is unavailable (the fake answers 500)."""
        ...


class PincodeTable:
    """Offline pincode answers for tests: valid = six digits; a few valid pincodes are not served.

    The real list is the TMS's own (24 Dec: 999999, 000000, 012345, 123456, 100000 are valid but
    not served; all nine gold pincodes are served). Test mode forwards to the real TMS instead.
    """

    NOT_SERVED = frozenset({"999999", "000000", "012345", "123456", "100000"})

    def __init__(self, not_served: set[str] | frozenset[str] | None = None):
        self.not_served = frozenset(not_served) if not_served is not None else self.NOT_SERVED

    async def lookup(self, pincode: str) -> dict[str, Any] | None:
        valid = len(pincode) == 6 and pincode.isascii() and pincode.isdigit()
        return {"pincode": pincode, "valid": valid, "serviceable": valid and pincode not in self.not_served}


@dataclass
class Fault:
    kind: str
    method: str | None
    path_contains: str | None
    retry_after: int = 20


@dataclass
class CallRecord:
    at: datetime
    method: str
    path: str
    idempotency_key: str | None
    body: Any
    status: int | None  # None when the client saw no response (timeout, lost, connect)
    fault: str | None = None
    replayed: bool = False


def _error(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}}, headers=headers)


@dataclass
class FakeTms:
    api_key: str = "fake-tms-key"
    clock: Clock = field(default_factory=SystemClock)
    window_days: int = 3
    closed_weekdays: frozenset[int] = frozenset({6})
    # Days the courier can't deliver that our rules don't know about (holidays): they surface as BAD_DATE.
    closed_dates: set[date] = field(default_factory=set)
    pincodes: PincodeSource = field(default_factory=PincodeTable)

    def __post_init__(self) -> None:
        self.feed: list[dict[str, Any]] = []  # NDRs in insertion order
        self.closed: set[str] = set()  # ndr_ids no longer open
        self.shipments: dict[str, dict[str, Any]] = {}
        self.idempotency: dict[str, tuple[int, dict[str, Any]]] = {}
        self.calls: list[CallRecord] = []
        self.faults: list[Fault] = []

    # --- setup -----------------------------------------------------------------

    def add_ndr(self, ndr: dict[str, Any]) -> None:
        """Add an NDR in the data-file / feed format; creates its shipment."""
        ndr = copy.deepcopy(ndr)
        self.feed.append(ndr)
        self.shipments[ndr["awb"]] = {
            "awb": ndr["awb"],
            "brand": ndr.get("brand"),
            "status": "NDR",
            "payment_mode": ndr.get("payment_mode", "COD"),
            "cod_amount": ndr.get("cod_amount"),
            "address": copy.deepcopy(ndr.get("address")),
            "next_attempt": None,
            "opted_out": False,
            "payment_link": None,
            "timeline": [
                {"at": ndr.get("attempted_at"), "event": "DELIVERY_FAILED", "detail": ndr.get("reason_code")}
            ],
        }

    def inject(self, *kinds: str, method: str | None = "POST", path_contains: str | None = None,
               retry_after: int = 20) -> None:
        for kind in kinds:
            if kind not in FAULT_KINDS:
                raise ValueError(f"unknown fault {kind!r}")
            self.faults.append(Fault(kind, method, path_contains, retry_after))

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    # --- inspection ------------------------------------------------------------

    def bookings(self, awb: str) -> int:
        return sum(1 for e in self.shipments[awb]["timeline"] if e["event"] == "REATTEMPT_SCHEDULED")

    def writes(self) -> list[CallRecord]:
        return [c for c in self.calls if c.method == "POST"]

    def timeline(self, awb: str) -> list[str]:
        return [e["event"] for e in self.shipments[awb]["timeline"]]

    # --- request handling --------------------------------------------------------

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        try:
            body = json.loads(request.content) if request.content else None
        except ValueError:
            body = None
        record = CallRecord(
            at=self.clock.now(),
            method=request.method,
            path=path,
            idempotency_key=request.headers.get("Idempotency-Key"),
            body=body,
            status=None,
        )
        self.calls.append(record)

        fault = self._take_fault(request.method, path)
        if fault:
            record.fault = fault.kind
            if fault.kind == "500":
                record.status = 500
                return _error(500, "INTERNAL", "Upstream timeout")
            if fault.kind == "429":
                record.status = 429
                return _error(429, "RATE_LIMITED", "Too many requests", {"Retry-After": str(fault.retry_after)})
            if fault.kind == "timeout":
                raise httpx.ReadTimeout("injected timeout", request=request)
            if fault.kind == "connect":
                raise httpx.ConnectError("injected connect error", request=request)

        response = await self._route(request, path, body, record)
        if fault and fault.kind == "lost":
            raise httpx.ReadTimeout("injected: applied, response lost", request=request)
        record.status = response.status_code
        return response

    def _take_fault(self, method: str, path: str) -> Fault | None:
        for i, f in enumerate(self.faults):
            if (f.method is None or f.method == method) and (f.path_contains is None or f.path_contains in path):
                return self.faults.pop(i)
        return None

    async def _route(self, request: httpx.Request, path: str, body: Any, record: CallRecord) -> httpx.Response:
        if request.headers.get("Authorization") != f"Bearer {self.api_key}":
            return _error(401, "UNAUTHORIZED", "Missing or invalid API key")
        if request.method == "GET" and path == "/v1/ndr":
            return self._list_ndrs(request.url.params)
        if request.method == "GET" and (m := _SHIPMENT.match(path)):
            return self._get_shipment(unquote(m["awb"]))
        if request.method == "GET" and (m := _PINCODE.match(path)):
            return await self._get_pincode(unquote(m["pin"]))
        if request.method == "POST" and path == "/v1/sandbox/ndr":
            return self._sandbox_ndr(body or {})
        if request.method == "POST" and (m := _WRITE.match(path)):
            return await self._write(unquote(m["awb"]), m["action"], body or {}, record)
        raise NotImplementedError(f"fake TMS does not implement {request.method} {path}")

    def _sandbox_ndr(self, body: dict[str, Any]) -> httpx.Response:
        """POST /v1/sandbox/ndr: a new NDR in the feed format, 201 (shape checked 24 Dec, Phase 4)."""
        reason, lang = body.get("reason_code"), body.get("language", "en")
        if not reason or lang not in SANDBOX_LANGUAGES:
            return _error(422, "BAD_REQUEST", "reason_code and language (en, hi, ta) are required")
        n = len(self.feed) + 1
        ndr = {"ndr_id": f"NDRS{n:08X}", "awb": f"DLVS{n:08X}", "brand": "Wakefit", "reason_code": reason,
               "courier_remark": "Phone switched off, no answer at door", "attempt_no": 2,
               "attempted_at": self.clock.now().isoformat(), "payment_mode": "COD", "cod_amount": 399,
               "customer": {"name": body.get("customer_name") or "Asha Verma", "phone": SANDBOX_PHONE,
                            "preferred_language": lang},
               "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
               "items": [{"sku": "SKU8413", "name": "Kurta", "qty": 1}]}
        self.add_ndr(ndr)
        return httpx.Response(201, json=copy.deepcopy(ndr))

    # --- reads -------------------------------------------------------------------

    def _list_ndrs(self, params: httpx.QueryParams) -> httpx.Response:
        if "awb" in params:
            rows = [n for n in self.feed if n["awb"] == params["awb"]]
            return httpx.Response(200, json={"data": rows, "page": 1, "per_page": 1, "total": len(rows), "next_page": None})
        status = params.get("status", "open")
        page = max(1, int(params.get("page", 1)))
        per_page = max(1, min(100, int(params.get("per_page", 50))))
        rows = [n for n in self.feed if (n["ndr_id"] in self.closed) == (status == "closed")]
        chunk = rows[(page - 1) * per_page : page * per_page]
        next_page = page + 1 if page * per_page < len(rows) else None
        return httpx.Response(
            200, json={"data": chunk, "page": page, "per_page": per_page, "total": len(rows), "next_page": next_page}
        )

    def _get_shipment(self, awb: str) -> httpx.Response:
        s = self.shipments.get(awb)
        if s is None:
            return _error(404, "NOT_FOUND", "No such shipment")
        out = {k: v for k, v in s.items() if k != "payment_link" or v is not None}
        return httpx.Response(200, json=copy.deepcopy(out))

    async def _get_pincode(self, pin: str) -> httpx.Response:
        if not (pin.isascii() and pin.isdigit()):
            return _error(404, "NOT_FOUND", "No such route")  # the sandbox's own answer for letters
        answer = await self.pincodes.lookup(pin)
        if answer is None:
            return _error(500, "INTERNAL", "Upstream timeout")
        return httpx.Response(200, json={"pincode": pin, "valid": bool(answer["valid"]),
                                         "serviceable": bool(answer["serviceable"])})

    # --- writes ------------------------------------------------------------------

    async def _write(self, awb: str, action: str, body: dict[str, Any], record: CallRecord) -> httpx.Response:
        key = record.idempotency_key
        if key and key in self.idempotency:
            record.replayed = True
            status, stored = self.idempotency[key]
            return httpx.Response(status, json=copy.deepcopy(stored))
        s = self.shipments.get(awb)
        if s is None:
            return _error(404, "NOT_FOUND", "No such shipment")
        if action != "opt-out" and s["opted_out"]:
            return _error(409, "OPTED_OUT", "Customer opted out of messages")
        if action == "reattempt":
            response = self._reattempt(s, body)
        elif action == "opt-out":
            response = self._opt_out(s)
        elif action == "address":
            response = await self._address(s, body)
        elif action == "payment-mode":
            response = self._payment_mode(s, body)
        elif action == "rto":
            response = self._rto(s, body)
        else:
            raise NotImplementedError(f"fake TMS does not implement POST .../{action}")
        if key and 200 <= response.status_code < 300:
            self.idempotency[key] = (response.status_code, json.loads(response.content))
        return response

    def _write_view(self, s: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(
            {
                "awb": s["awb"],
                "status": s["status"],
                "next_attempt": s["next_attempt"],
                "address": s["address"],
                "payment_mode": s["payment_mode"],
                "payment_link": s["payment_link"],
                "opted_out": s["opted_out"],
            }
        )

    def _reattempt(self, s: dict[str, Any], body: dict[str, Any]) -> httpx.Response:
        slot = body.get("slot")
        if slot not in _SLOTS:
            return _error(422, "BAD_SLOT", "slot must be morning, afternoon or evening")
        today = to_ist(self.clock.now()).date()
        last = today + timedelta(days=self.window_days)
        try:
            d = date.fromisoformat(str(body.get("date")))
        except ValueError:
            d = None
        if d is None or not (today <= d <= last) or d.weekday() in self.closed_weekdays or d in self.closed_dates:
            return _error(422, "BAD_DATE", f"date must be between {today.isoformat()} and {last.isoformat()}")
        s["status"] = "REATTEMPT_SCHEDULED"
        s["next_attempt"] = {"date": d.isoformat(), "slot": slot}
        detail = f"{d.isoformat()} {slot}" + (f": {body['note']}" if body.get("note") else "")
        s["timeline"].append({"at": self.clock.now().isoformat(), "event": "REATTEMPT_SCHEDULED", "detail": detail})
        for n in self.feed:
            if n["awb"] == s["awb"]:
                self.closed.add(n["ndr_id"])
        return httpx.Response(200, json=self._write_view(s))

    def _opt_out(self, s: dict[str, Any]) -> httpx.Response:
        s["opted_out"] = True
        s["timeline"].append({"at": self.clock.now().isoformat(), "event": "OPTED_OUT", "detail": None})
        return httpx.Response(200, json=self._write_view(s))

    async def _address(self, s: dict[str, Any], body: dict[str, Any]) -> httpx.Response:
        pincode = str(body.get("pincode") or "")
        if not (len(pincode) == 6 and pincode.isascii() and pincode.isdigit()):
            return _error(422, "BAD_PINCODE", "pincode must be 6 digits")
        answer = await self.pincodes.lookup(pincode)
        if answer is None:
            return _error(500, "INTERNAL", "Upstream timeout")
        if not answer["serviceable"]:
            return _error(422, "NOT_SERVICEABLE", "We do not deliver to this pincode")
        s["address"] = {"line1": body.get("line1"), "landmark": body.get("landmark"), "city": body.get("city"),
                        "pincode": pincode}
        s["timeline"].append({"at": self.clock.now().isoformat(), "event": "ADDRESS_UPDATED", "detail": pincode})
        return httpx.Response(200, json=self._write_view(s))

    def _payment_mode(self, s: dict[str, Any], body: dict[str, Any]) -> httpx.Response:
        if body.get("mode") != "prepaid":
            return _error(422, "BAD_MODE", "mode must be prepaid")
        s["payment_mode"] = "PREPAID_PENDING"
        s["payment_link"] = PAYMENT_LINK.format(awb=s["awb"])
        s["timeline"].append({"at": self.clock.now().isoformat(), "event": "PAYMENT_LINK_SENT",
                              "detail": s["payment_link"]})
        return httpx.Response(200, json=self._write_view(s))

    def _rto(self, s: dict[str, Any], body: dict[str, Any]) -> httpx.Response:
        s["status"] = "RTO_CONFIRMED"
        s["timeline"].append({"at": self.clock.now().isoformat(), "event": "RTO_CONFIRMED",
                              "detail": body.get("reason")})
        for n in self.feed:
            if n["awb"] == s["awb"]:
                self.closed.add(n["ndr_id"])
        return httpx.Response(200, json=self._write_view(s))
