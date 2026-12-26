"""Store an NDR from the TMS feed format (`GET /v1/ndr`) in `ndrs` (INT-01, CH-04).

The same NDR read again (same key, same ndr_id) updates the stored row instead of
adding a second one.

`store_seen` is the feed reader's version (Phase 3): it also records when the NDR was last in the
open feed, marks NDRs first seen after the first full read as new arrivals, and says which were new.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import literal_column
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Ndr
from app.rules import reasons


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def row_values(tms_key_id: int, ndr: dict[str, Any]) -> dict[str, Any]:
    customer = ndr.get("customer") or {}
    address = ndr.get("address") or {}
    return {
        "tms_key_id": tms_key_id, "ndr_id": str(ndr["ndr_id"]), "awb": str(ndr["awb"]),
        "brand": ndr.get("brand"), "reason_code": reasons.normalize(ndr["reason_code"]),  # `raw` keeps the original
        "courier_remark": ndr.get("courier_remark"), "attempt_no": ndr.get("attempt_no"),
        "attempted_at": _when(ndr.get("attempted_at")), "cod_amount": ndr.get("cod_amount"),
        "payment_mode": ndr.get("payment_mode"), "customer_name": customer.get("name"),
        "phone": customer.get("phone"), "preferred_language": customer.get("preferred_language"),
        "line1": address.get("line1"), "city": address.get("city"), "pincode": address.get("pincode"),
        "items": ndr.get("items"), "raw": ndr,
    }


async def upsert_ndr(session: AsyncSession, tms_key_id: int, ndr: dict[str, Any]) -> int:
    values = row_values(tms_key_id, ndr)
    update = {k: v for k, v in values.items() if k not in ("tms_key_id", "ndr_id")}
    stmt = (pg_insert(Ndr).values(**values)
            .on_conflict_do_update(constraint="uq_ndrs_key_ndr", set_=update).returning(Ndr.id))
    return int(await session.scalar(stmt))


async def store_seen(session: AsyncSession, tms_key_id: int, ndrs: list[dict[str, Any]], seen_at: datetime,
                     new_arrival: bool) -> int:
    """Store NDRs read from the open feed (INT-01/02). Returns how many were not stored before.

    `new_arrival` only applies to an NDR stored for the first time; a known NDR keeps its mark."""
    new = 0
    for ndr in ndrs:
        if not isinstance(ndr, dict) or not ndr.get("ndr_id") or not ndr.get("awb") or not ndr.get("reason_code"):
            continue  # not an NDR row; never guess its fields
        values = {**row_values(tms_key_id, ndr), "last_seen_open_at": seen_at, "new_arrival": new_arrival}
        update = {k: v for k, v in values.items() if k not in ("tms_key_id", "ndr_id", "new_arrival")}
        stmt = (pg_insert(Ndr).values(**values)
                .on_conflict_do_update(constraint="uq_ndrs_key_ndr", set_=update)
                .returning(literal_column("(xmax = 0)")))  # true when this statement inserted the row
        new += bool(await session.scalar(stmt))
    return new
