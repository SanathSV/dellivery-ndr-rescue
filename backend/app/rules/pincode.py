"""Pincode rules for the address playbook (CONV-05, CONV-06, TMS-08).

The model never sees the customer's digits: it passes the pincode back as the
placeholder the masker gave it ("[PIN2]"). Code turns that into the real value
and checks the format before anything reaches the TMS.

What the sandbox says (probed 24 Dec 2026, spec Appendix A):
- `valid` means exactly six digits. A leading 0 is still valid ("012345").
- `serviceable` comes from the TMS's own list ("999999", "000000", "123456" are
  valid but not served), so only the TMS can answer it (tms/pincodes.py).
- A 5-digit pincode is the common mistake: 11 of the 55 address samples.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.rules.masking import PLACEHOLDER, digits_only

LENGTH = 6

# Problems with the model's pincode argument. Each one makes the tool ask again;
# none of them is ever written to the TMS.
NOT_GIVEN = "not_given"            # no placeholder: the customer has not said a pincode yet
INVENTED = "invented"              # raw digits or a placeholder we never issued
AMBIGUOUS = "ambiguous"            # two different pincodes, or a phone/date placeholder
WRONG_LENGTH = "wrong_length"      # not exactly six digits (TMS: valid=false / BAD_PINCODE)

_USABLE_KINDS = ("PIN", "N")  # a pincode split as "560 038" masks to two [N#]


@dataclass(frozen=True)
class PincodeArg:
    """The model's pincode argument after code has checked it."""

    placeholders: tuple[str, ...]  # as the model wrote them, e.g. ("[PIN2]",)
    value: str                     # ASCII digits, '' if it could not be resolved
    problem: str | None            # None when the format is right

    @property
    def ok(self) -> bool:
        return self.problem is None


def normalize(value: str) -> str:
    """ASCII digits only: '४११०२१' -> '411021', '௫௬௦௦௩௮' -> '560038', '560 038' -> '560038'."""
    return digits_only(value)


_SEPARATORS = re.compile(r"[\s\-]+")


def is_valid_format(value: str) -> bool:
    """Exactly six digits, spaces and hyphens allowed between them (the sandbox's `valid`)."""
    compact = _SEPARATORS.sub("", value)
    return len(compact) == LENGTH and all(ch.isdecimal() for ch in compact)


def resolve(arg: str | None, mapping: dict[str, str]) -> PincodeArg:
    """Check the model's pincode argument against what the customer actually wrote.

    `mapping` is the conversation's mask map: it only holds values the customer
    typed, so a placeholder outside it was invented by the model.
    """
    text = (arg or "").strip()
    found = [m.group(0) for m in PLACEHOLDER.finditer(text)]
    if any(ch.isdecimal() for ch in PLACEHOLDER.sub("", text)):
        return PincodeArg(tuple(found), "", INVENTED)
    if not found:
        return PincodeArg((), "", NOT_GIVEN)
    if any(p not in mapping for p in found):
        return PincodeArg(tuple(found), "", INVENTED)
    unique = list(dict.fromkeys(found))
    kinds = {PLACEHOLDER.fullmatch(p).group(1) for p in unique}  # type: ignore[union-attr]
    if not kinds <= set(_USABLE_KINDS) or (len(unique) > 1 and "PIN" in kinds):
        return PincodeArg(tuple(unique), "", AMBIGUOUS)
    value = normalize("".join(mapping[p] for p in unique))
    if len(value) != LENGTH:
        return PincodeArg(tuple(unique), value, WRONG_LENGTH)
    return PincodeArg(tuple(unique), value, None)


_CUE = re.compile(r"(?:pin\s*-?\s*code|pincode|pin|zip|पिन\s*कोड|पिनकोड|பின்\s*கோடு|பின்கோடு|పిన్\s*కోడ్|ಪಿನ್\s*ಕೋಡ್)"
                  r"\s*(?:no\.?|number)?\s*[:\-]?\s*",
                  re.IGNORECASE)


def strip_from(text: str, placeholders: tuple[str, ...]) -> str:
    """Remove the pincode (and a 'pincode' / 'पिनकोड' / 'பின்கோடு' cue before it) from address text."""
    for p in placeholders:
        text = re.sub(rf"(?:{_CUE.pattern})?{re.escape(p)}", "", text, flags=re.IGNORECASE)
    return text
