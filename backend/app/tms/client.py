"""TMS sandbox client (TMS-01).

One method per sandbox endpoint. Every response is mapped to one of four outcomes:

- OK            2xx with a JSON body
- REJECTED      4xx other than 429 (e.g. 422 BAD_DATE, 404 NOT_FOUND). Never retried.
- RATE_LIMITED  429; `retry_after_s` from the Retry-After header (seconds or HTTP date)
- TRANSIENT     5xx, timeouts, connection errors, or a 2xx we could not read.
                The outcome is unknown: the write may or may not have happened.

Retries, priorities and idempotency policy live in the queue (TMS-02..05), not here.
Writes require an Idempotency-Key (R1). The API key is never logged or shown.
"""

from __future__ import annotations

import email.utils
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from urllib.parse import quote

import httpx


class Outcome(str, Enum):
    OK = "ok"
    REJECTED = "rejected"
    RATE_LIMITED = "rate_limited"
    TRANSIENT = "transient"


@dataclass(frozen=True)
class TmsResult:
    outcome: Outcome
    status: int | None = None
    data: Any = None
    code: str | None = None
    message: str | None = None
    retry_after_s: float | None = None

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.OK


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After as seconds. Accepts delta-seconds or an HTTP date; None if absent or unreadable."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


def classify(response: httpx.Response) -> TmsResult:
    status = response.status_code
    try:
        body = response.json()
    except ValueError:
        body = None
    if 200 <= status < 300:
        if body is None:
            return TmsResult(Outcome.TRANSIENT, status, message="unreadable 2xx body")
        return TmsResult(Outcome.OK, status, data=body)

    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if status == 429:
        return TmsResult(
            Outcome.RATE_LIMITED,
            status,
            code=code or "RATE_LIMITED",
            message=message,
            retry_after_s=parse_retry_after(response.headers.get("Retry-After")),
        )
    if 400 <= status < 500:
        return TmsResult(Outcome.REJECTED, status, code=code or f"HTTP_{status}", message=message)
    return TmsResult(Outcome.TRANSIENT, status, code=code, message=message)


def _awb(awb: str) -> str:
    return quote(awb, safe="")


class TmsClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout_s: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_s,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    def __repr__(self) -> str:
        return f"TmsClient(base_url={str(self._http.base_url)!r})"

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> TmsClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> TmsResult:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        try:
            response = await self._http.request(method, path, json=json, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            return TmsResult(Outcome.TRANSIENT, message=f"timeout ({type(exc).__name__})")
        except httpx.TransportError as exc:
            return TmsResult(Outcome.TRANSIENT, message=f"transport error ({type(exc).__name__})")
        return classify(response)

    # --- reads ---------------------------------------------------------------

    async def list_ndrs(self, status: str = "open", page: int = 1, per_page: int = 50) -> TmsResult:
        return await self._call("GET", "/v1/ndr", params={"status": status, "page": page, "per_page": per_page})

    async def get_ndr_by_awb(self, awb: str) -> TmsResult:
        return await self._call("GET", "/v1/ndr", params={"awb": awb})

    async def get_shipment(self, awb: str) -> TmsResult:
        return await self._call("GET", f"/v1/shipments/{_awb(awb)}")

    async def get_pincode(self, pincode: str) -> TmsResult:
        return await self._call("GET", f"/v1/pincodes/{quote(pincode, safe='')}")

    # --- writes (Idempotency-Key required) -----------------------------------

    async def reattempt(
        self, awb: str, date: str, slot: str, note: str | None = None, *, idempotency_key: str
    ) -> TmsResult:
        body: dict[str, Any] = {"date": date, "slot": slot}
        if note:
            body["note"] = note
        return await self._call(
            "POST", f"/v1/shipments/{_awb(awb)}/reattempt", json=body, idempotency_key=idempotency_key
        )

    async def update_address(
        self, awb: str, line1: str, landmark: str | None, city: str, pincode: str, *, idempotency_key: str
    ) -> TmsResult:
        body = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        return await self._call(
            "POST", f"/v1/shipments/{_awb(awb)}/address", json=body, idempotency_key=idempotency_key
        )

    async def set_payment_mode(self, awb: str, mode: str = "prepaid", *, idempotency_key: str) -> TmsResult:
        return await self._call(
            "POST", f"/v1/shipments/{_awb(awb)}/payment-mode", json={"mode": mode}, idempotency_key=idempotency_key
        )

    async def rto(self, awb: str, reason: str, *, idempotency_key: str) -> TmsResult:
        return await self._call(
            "POST", f"/v1/shipments/{_awb(awb)}/rto", json={"reason": reason}, idempotency_key=idempotency_key
        )

    async def opt_out(self, awb: str, *, idempotency_key: str) -> TmsResult:
        return await self._call(
            "POST", f"/v1/shipments/{_awb(awb)}/opt-out", json={}, idempotency_key=idempotency_key
        )

    # --- setup / testing -----------------------------------------------------

    async def register_webhook(self, url: str) -> TmsResult:
        return await self._call("POST", "/v1/webhooks", json={"url": url})

    async def create_sandbox_ndr(self, reason_code: str, language: str, customer_name: str) -> TmsResult:
        body = {"reason_code": reason_code, "language": language, "customer_name": customer_name}
        return await self._call("POST", "/v1/sandbox/ndr", json=body)
