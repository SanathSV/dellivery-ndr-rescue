"""PII masking for anything sent to the LLM (CONV-05, R3) and for logs (SAFE-01).

Every digit sequence becomes a typed placeholder:
- [PHONE#]  10-digit numbers, with or without +91 / 91 / 0, spaces or a hyphen in the middle
- [PIN#]    5-6 digit runs (a 5-digit run is a mistyped pincode, still a PIN)
- [N#]      any other digit run (flat numbers, sector numbers, percentages ...)
- [DATE#]   a calendar date written with digits ("24th dec", "25 tarikh"), only when
            `today` is given. Code tells the model which day it is, in words (rules/dates.py).

The mapping {placeholder: original text} is kept per conversation and numbering
continues across turns; the same value always gets the same placeholder.
Known values (customer name, stored address) are replaced by fixed labels
before digit masking.
"""

from __future__ import annotations

import re
from datetime import date

from app.rules import dates as rules_dates

# A phone number: optional country/trunk prefix, then 10 digits, optionally split 5+5.
_PHONE = r"(?:\+91[\s-]?|91[\s-]?|0)?\d{5}[\s-]?\d{5}"
PHONE_PATTERN = _PHONE  # also used by the log masker (app/logs.py)
# Existing placeholders are matched first and left alone, so mask() is idempotent.
_SCAN = re.compile(rf"(?P<ph>\[(?:PHONE|PIN|N|DATE)\d+\])|(?<!\d)(?P<phone>{_PHONE})(?!\d)|(?P<digits>\d+)")
PLACEHOLDER = re.compile(r"\[(PHONE|PIN|N|DATE)(\d+)\]")
_ANY_DIGIT = re.compile(r"\d")


def _kind(match: re.Match[str]) -> str:
    if match.group("phone"):
        return "PHONE"
    n = len(match.group("digits"))
    if n in (5, 6):
        return "PIN"
    if n == 10:  # unreachable via _PHONE, kept for safety
        return "PHONE"
    return "N"


def _next_index(mapping: dict[str, str], kind: str) -> int:
    used = [int(m.group(2)) for k in mapping if (m := PLACEHOLDER.fullmatch(k)) and m.group(1) == kind]
    return max(used, default=0) + 1


def mask(text: str, mapping: dict[str, str] | None = None, today: date | None = None) -> tuple[str, dict[str, str]]:
    """Return (masked_text, updated_mapping). The input mapping is not modified.

    With `today`, dates written with digits become [DATE#] first (see rules/dates.py).
    """
    out_map = dict(mapping or {})
    reverse = {(PLACEHOLDER.fullmatch(k).group(1), v): k for k, v in out_map.items()  # type: ignore[union-attr]
               if PLACEHOLDER.fullmatch(k)}

    if today is not None:
        parts, last = [], 0
        for start, end, _ in rules_dates.find(text, today):
            value = text[start:end]
            key = reverse.get(("DATE", value))
            if key is None:
                key = f"[DATE{_next_index(out_map, 'DATE')}]"
                out_map[key] = value
                reverse[("DATE", value)] = key
            parts += [text[last:start], key]
            last = end
        text = "".join(parts) + text[last:]

    def repl(m: re.Match[str]) -> str:
        if m.group("ph"):
            return m.group(0)
        kind = _kind(m)
        value = m.group(0)
        key = reverse.get((kind, value))
        if key is None:
            key = f"[{kind}{_next_index(out_map, kind)}]"
            out_map[key] = value
            reverse[(kind, value)] = key
        return key

    return _SCAN.sub(repl, text), out_map


def unmask(text: str, mapping: dict[str, str]) -> str:
    """Put real values back. Placeholders not in the mapping are left untouched."""
    return PLACEHOLDER.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)


def unresolved_placeholders(text: str, mapping: dict[str, str]) -> list[str]:
    """Placeholders the model wrote that we never issued (it must not invent values)."""
    return [m.group(0) for m in PLACEHOLDER.finditer(text) if m.group(0) not in mapping]


def has_unmasked_digits(text: str) -> bool:
    """True if any digit remains outside our own placeholders (a leak)."""
    return bool(_ANY_DIGIT.search(PLACEHOLDER.sub("", text)))


def digits_only(value: str) -> str:
    """ASCII digits of a masked value, e.g. '४११०२१' -> '411021', '+91 98765 43210' -> '919876543210'."""
    return "".join(str(int(ch)) for ch in value if ch.isdecimal())


def redact_known(text: str, known: dict[str, str | None]) -> str:
    """Replace known PII values with fixed labels, e.g. {"[NAME]": "Kavya Sharma"}.

    Full values are replaced first; for names, each word of 3+ letters is also
    replaced on its own (customers write just their first name).
    """
    for label, value in known.items():
        if not value or not value.strip():
            continue
        text = re.sub(re.escape(value.strip()), label, text, flags=re.IGNORECASE)
        if label == "[NAME]":
            for part in value.split():
                if len(part) >= 3:
                    text = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", label, text, flags=re.IGNORECASE)
    return text


def describe_numbers(mapping: dict[str, str]) -> dict[str, str]:
    """What each number placeholder stands for, for the model: its kind and length, never its digits.
    Without this the model took "It's [PIN1]" for a placeholder rather than the customer's real
    pincode and kept asking for "the actual digits" (24 Dec, web chat)."""
    out = {}
    for key, value in mapping.items():
        m = PLACEHOLDER.fullmatch(key)
        if m is None or m.group(1) == "DATE":
            continue
        n = len(digits_only(value))
        if m.group(1) == "PHONE":
            out[key] = "a phone number"
        elif m.group(1) == "PIN":
            out[key] = "a 6-digit pincode" if n == 6 else f"a {n}-digit number (one digit short for a pincode)"
        else:
            out[key] = f"a {n}-digit number"
    order = {"PIN": 0, "N": 1, "PHONE": 2}
    return dict(sorted(out.items(), key=lambda kv: (order[PLACEHOLDER.fullmatch(kv[0]).group(1)],  # type: ignore[union-attr]
                                                     int(PLACEHOLDER.fullmatch(kv[0]).group(2)))))  # type: ignore[union-attr]


def resolve_dates(mapping: dict[str, str], today: date) -> dict[str, date]:
    """{"[DATE1]": date(2026, 12, 24), ...} for the date placeholders in a mapping."""
    out = {}
    for key, value in mapping.items():
        m = PLACEHOLDER.fullmatch(key)
        if m and m.group(1) == "DATE" and (d := rules_dates.parse(value, today)) is not None:
            out[key] = d
    return out
