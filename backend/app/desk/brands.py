"""The brand rules store (PHASE_04 D15): the `brands` table with a small in-process cache.

Read when used (a conversation starts, a turn runs, the pacer picks an NDR), so a change in the
console applies at once with no restart. Every change is an event `brand_rule_changed` by
`agent:<name>` with the old and new value (the audit). A brand with no row uses the defaults.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.engine.events as events
from app.models import Brand, Ndr
from app.rules.brands import BrandRules, defaults

MAX_THRESHOLD = Decimal("10000000")


class BrandRuleError(ValueError):
    pass


class BrandBook:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], default_threshold: float):
        self._sm = sessionmaker
        self.default = defaults(default_threshold)
        self._cache: dict[str, BrandRules] | None = None

    async def rules(self, brand: str | None) -> BrandRules:
        if not brand:
            return self.default
        if self._cache is None:
            async with self._sm() as s:
                rows = (await s.scalars(select(Brand))).all()
            self._cache = {r.name: self._of(r) for r in rows}
        return self._cache.get(brand, self.default)

    def _of(self, row: Brand) -> BrandRules:
        threshold = row.high_value_threshold if row.high_value_threshold is not None \
            else self.default.high_value_threshold
        return BrandRules(Decimal(threshold), bool(row.prepaid_allowed), True,
                          high_value_check=bool(row.high_value_check))

    async def listing(self) -> list[dict[str, Any]]:
        """Every brand we have NDRs for, plus any with a row, with its rules and NDR count."""
        async with self._sm() as s:
            counts = dict((await s.execute(select(Ndr.brand, func.count(Ndr.id))
                                           .where(Ndr.brand.is_not(None)).group_by(Ndr.brand))).all())
            rows = {r.name: r for r in (await s.scalars(select(Brand))).all()}
        out = []
        for name in sorted(set(counts) | set(rows), key=str.lower):
            row = rows.get(name)
            rules = self._of(row) if row is not None else self.default
            out.append({"brand": name, "high_value_threshold": float(rules.high_value_threshold),
                        "threshold_is_default": row is None or row.high_value_threshold is None,
                        "high_value_check": rules.high_value_check,
                        "prepaid_allowed": rules.prepaid_allowed, "ndrs": int(counts.get(name, 0)),
                        "updated_by": row.updated_by if row else None,
                        "updated_at": row.updated_at.isoformat() if row and row.updated_at else None})
        return out

    async def update(self, brand: str, agent: str, now: datetime, *, threshold: Any = ...,
                     prepaid_allowed: Any = ..., high_value_check: Any = ...) -> dict[str, Any]:
        """Change one brand's rules. `threshold=None` goes back to the default. Unset arguments stay."""
        brand = (brand or "").strip()
        if not brand or len(brand) > 100:
            raise BrandRuleError("unknown brand")
        new_threshold: Decimal | None = None
        if threshold is not ... and threshold is not None:
            try:
                new_threshold = Decimal(str(threshold)).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                raise BrandRuleError("the threshold must be an amount in rupees") from None
            if not (Decimal(0) <= new_threshold <= MAX_THRESHOLD):
                raise BrandRuleError("the threshold must be between 0 and 1,00,00,000")
        if prepaid_allowed is not ... and not isinstance(prepaid_allowed, bool):
            raise BrandRuleError("prepaid_allowed must be true or false")
        if high_value_check is not ... and not isinstance(high_value_check, bool):
            raise BrandRuleError("high_value_check must be true or false")
        changes: list[dict[str, Any]] = []
        async with self._sm() as s, s.begin():
            known = await s.scalar(select(func.count(Ndr.id)).where(Ndr.brand == brand))
            row = await s.get(Brand, brand, with_for_update=True)
            if row is None and not known:
                raise BrandRuleError("unknown brand")
            if row is None:
                row = Brand(name=brand, high_value_threshold=None, prepaid_allowed=True, high_value_check=True)
                s.add(row)
            if threshold is not ...:
                old = row.high_value_threshold
                if (old is None) != (new_threshold is None) or (old is not None and Decimal(old) != new_threshold):
                    changes.append({"field": "high_value_threshold",
                                    "old": float(old) if old is not None else None,
                                    "new": float(new_threshold) if new_threshold is not None else None})
                    row.high_value_threshold = new_threshold
            if prepaid_allowed is not ... and bool(row.prepaid_allowed) != prepaid_allowed:
                changes.append({"field": "prepaid_allowed", "old": bool(row.prepaid_allowed), "new": prepaid_allowed})
                row.prepaid_allowed = prepaid_allowed
            if high_value_check is not ... and bool(row.high_value_check) != high_value_check:
                changes.append({"field": "high_value_check", "old": bool(row.high_value_check), "new": high_value_check})
                row.high_value_check = high_value_check
            if changes:
                row.updated_by, row.updated_at = agent, now
                for c in changes:
                    events.add(s, "brand_rule_changed", actor=f"agent:{agent}", at=now, data={"brand": brand, **c})
        self._cache = None
        return {"brand": brand, "changes": changes}
