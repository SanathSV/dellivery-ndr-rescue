"""NDR reason codes: the five the bot handles, and the other spellings a TMS (or a person in Postman) uses.

The sandbox stores whatever `reason_code` it is given, so `customer_unreachable` arrived on 26 Dec and,
being none of the five, went to the desk. `normalize` maps clear variants to the official code:
any case, spaces or dashes instead of underscores, and the synonyms below. A code that is still
unknown is kept exactly as it came, so the desk shows what the TMS sent and the bot hands it over
(an unknown reason is never guessed). The original value always stays in `ndrs.raw`.
"""
from __future__ import annotations

import re

REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED", "ADDRESS_ISSUE", "COD_NOT_READY",
           "CUSTOMER_REFUSED")

_ALIASES = {
    "CUSTOMER_NOT_REACHABLE": ("CUSTOMER_UNREACHABLE", "UNREACHABLE", "NOT_REACHABLE", "CUSTOMER_NOT_REACHED",
                               "CUSTOMER_UNAVAILABLE", "CUSTOMER_NOT_AVAILABLE", "CNR"),
    "FUTURE_DELIVERY_REQUESTED": ("FUTURE_DELIVERY", "FUTURE_DELIVERY_REQUEST", "CUSTOMER_REQUESTED_FUTURE_DELIVERY",
                                  "RESCHEDULE_REQUESTED", "DELIVERY_RESCHEDULE_REQUESTED"),
    "ADDRESS_ISSUE": ("ADDRESS_PROBLEM", "INCOMPLETE_ADDRESS", "ADDRESS_INCOMPLETE", "WRONG_ADDRESS",
                      "INVALID_ADDRESS", "ADDRESS_NOT_FOUND", "BAD_ADDRESS"),
    "COD_NOT_READY": ("CASH_NOT_READY", "COD_NOT_AVAILABLE", "CASH_NOT_AVAILABLE", "NO_CASH"),
    "CUSTOMER_REFUSED": ("REFUSED", "CUSTOMER_REJECTED", "REJECTED", "DELIVERY_REFUSED", "ORDER_REFUSED"),
}
_LOOKUP = {code: code for code in REASONS} | {alias: code for code, aliases in _ALIASES.items() for alias in aliases}


def _shape(value: str) -> str:
    """`Customer-not reachable ` -> `CUSTOMER_NOT_REACHABLE`."""
    return re.sub(r"[^A-Z0-9]+", "_", value.upper()).strip("_")


def normalize(value: object) -> str:
    """The official reason code for `value`, or `value` unchanged when it is none of them."""
    raw = "" if value is None else str(value)
    return _LOOKUP.get(_shape(raw), raw)
