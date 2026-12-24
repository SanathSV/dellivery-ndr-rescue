"""Who may open a web chat (PHASE_04 D4): the AWB plus the last 4 digits of the NDR's phone.

An AWB is printed on the parcel label, so on its own it proves nothing. The phone's last 4 digits are
what a customer knows and a passer-by doesn't. Digits only: "98 76", "9876" and "+91…9876" all count.
"""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\D")
AWB = re.compile(r"^[A-Za-z0-9-]{4,64}$")


def digits(text: str | None) -> str:
    return _DIGITS.sub("", text or "")


def last4(phone: str | None) -> str | None:
    d = digits(phone)
    return d[-4:] if len(d) >= 4 else None


def matches(phone: str | None, given: str | None) -> bool:
    """Exactly the last 4 digits of the phone. A phone with fewer than 4 digits never matches."""
    want, got = last4(phone), digits(given)
    return want is not None and len(got) == 4 and got == want


def clean_awb(text: str | None) -> str | None:
    awb = (text or "").strip()
    return awb if AWB.match(awb) else None
