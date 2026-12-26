"""Per-brand rules (PHASE_04 D15–D18): pure values and decisions, no database.

Three rules for now (BRAND-01 in part): the COD amount at or above which an NDR goes straight to the
desk, whether that high-value check applies to the brand at all (26 Dec), and whether paying online
is offered. The store (`app.desk.brands`) reads them from the
`brands` table; a brand without a row gets `defaults(...)`. Eval conversations always use the
defaults (D16): a judge's hidden test must not depend on what someone set in our console.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class BrandRules:
    high_value_threshold: Decimal  # COD at or above this: the desk, no bot contact (INT-05)
    prepaid_allowed: bool = True  # paying online offered (stage_prepaid, the COD opener, the desk action)
    custom: bool = False  # True when a brands row set something (shown in the console)
    high_value_check: bool = True  # False: no amount sends this brand's NDRs to the desk


def defaults(threshold: float | Decimal) -> BrandRules:
    return BrandRules(Decimal(str(threshold)), True, False)


def is_high_value(cod_amount: Decimal | float | int | None, payment_mode: str | None, rules: BrandRules) -> bool:
    """INT-05: a cash-on-delivery amount at or above the brand's threshold, when the brand has the check on."""
    if not rules.high_value_check:
        return False
    cod = (payment_mode or "COD").upper() == "COD"
    return cod and cod_amount is not None and Decimal(str(cod_amount)) >= rules.high_value_threshold
