"""Address rules for stage_address (CONV-05, CONV-06).

The model passes the new address back with placeholders, never digits:
line1 "Flat [N1], Shanti Apartments, Sector [N2]", landmark "SBI ATM", pincode "[PIN1]".
Code then:
- rejects any value the customer did not write (raw digits, unknown placeholders),
- trims landmark cue words ("near", "ke paas", "के पास", "அருகில்") so the TMS gets
  the place itself, as Fatima asked ("the house number, a landmark and the pincode"),
- drops the landmark or the pincode if the model also left them inside line1,
- puts the real values back for the TMS write.

Directions such as "opposite" or "behind" are kept: they tell the courier where to look.
The city is not taken from the model: it comes from the NDR (PHASE_02 §7).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.rules import pincode as rules_pincode
from app.rules.masking import PLACEHOLDER, unmask

# Problems that make stage_address ask again. Nothing with a problem is written.
INVENTED = "invented"  # raw digits or a placeholder we never issued, in line1 or landmark
# What is still missing; the tool asks the customer for it.
HOUSE_NUMBER, LANDMARK, PINCODE = "house_number", "landmark", "pincode"

_NEAR_BEFORE = re.compile(r"^(?:landmark\s*(?:is\s*)?[:\-]?|near(?:\s*by)?|close\s+to)\s+", re.IGNORECASE)
_NEAR_AFTER = re.compile(
    r"\s*(?:\bke\s+(?:paas|pass|pas|nazdeek|najdeek|nazdik|najdik)(?:\s+(?:mein|me|hai))?"
    r"|के\s+(?:पास|नज़दीक|नजदीक)(?:\s+(?:में|है))?"
    r"|அருகில்|அருகே|பக்கத்தில்|கிட்ட|దగ్గర|పక్కన|ಹತ್ತಿರ|ಪಕ್ಕ|ಬಳಿ)$",
    re.IGNORECASE,
)
_EDGES = " \t\n,.;:-–—"


def _tidy(text: str) -> str:
    text = re.sub(r"\s*,\s*(?:,\s*)+", ", ", text)  # empty segments left by removals
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(_EDGES)


def clean_landmark(text: str | None) -> str:
    """'near SBI ATM' / 'SBI ATM ke paas' / 'SBI ATM அருகில்' / 'landmark SBI ATM' -> 'SBI ATM'."""
    value = _tidy(text or "")
    for _ in range(2):  # "landmark: near X" has two cues
        value = _tidy(_NEAR_AFTER.sub("", _NEAR_BEFORE.sub("", value)))
    return value


def clean_line1(line1: str | None, landmark: str = "", pincode_placeholders: tuple[str, ...] = ()) -> str:
    """Line1 without the pincode or the landmark, if the model left them in."""
    text = rules_pincode.strip_from(line1 or "", pincode_placeholders)
    target = comparable(landmark)
    if target:
        segments = [s for s in text.split(",") if comparable(clean_landmark(s)) != target]
        text = ",".join(segments)
    return _tidy(text)


def comparable(text: str | None) -> str:
    """Case, punctuation and spacing ignored: used to compare addresses (and by scoring)."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = "".join(ch if ch.isalnum() or ch == "[" or ch == "]" else " " for ch in text)
    return " ".join(text.split())


@dataclass(frozen=True)
class AddressDraft:
    """The model's stage_address arguments after code has checked them (still masked)."""

    line1: str
    landmark: str
    pincode: rules_pincode.PincodeArg
    invented: tuple[str, ...]  # fields with values the customer never wrote
    missing: tuple[str, ...]   # what to ask for next (house_number, landmark, pincode)

    @property
    def complete(self) -> bool:
        return not self.invented and not self.missing and self.pincode.ok

    def real(self, mapping: dict[str, str]) -> dict[str, str]:
        """Real values for the TMS write (and the customer's read-back)."""
        return {"line1": unmask(self.line1, mapping), "landmark": unmask(self.landmark, mapping),
                "pincode": self.pincode.value}


def _is_landmark_phrase(segment: str) -> bool:
    value = _tidy(segment)
    return bool(value) and (bool(_NEAR_BEFORE.match(value)) or bool(_NEAR_AFTER.search(value)))


def _invents(text: str, mapping: dict[str, str]) -> bool:
    if any(ch.isdecimal() for ch in PLACEHOLDER.sub("", text)):
        return True
    return any(m.group(0) not in mapping for m in PLACEHOLDER.finditer(text))


def check(line1: str | None, landmark: str | None, pincode: str | None, mapping: dict[str, str]) -> AddressDraft:
    """Check stage_address arguments. `mapping` holds only values the customer typed."""
    pin = rules_pincode.resolve(pincode, mapping)
    mark = clean_landmark(rules_pincode.strip_from(landmark or "", pin.placeholders))
    if not mark:  # the model left "near SBI ATM" inside line1: move it to the landmark
        mark = next((clean_landmark(s) for s in (line1 or "").split(",") if _is_landmark_phrase(s)), "")
    line = clean_line1(line1, mark, pin.placeholders)
    invented = tuple(name for name, value in (("line1", line), ("landmark", mark)) if _invents(value, mapping))
    missing = []
    if not any(m.group(1) in ("N", "PIN") for m in PLACEHOLDER.finditer(line)):
        missing.append(HOUSE_NUMBER)  # no number at all: "the house number" is what couriers miss
    if not mark:
        missing.append(LANDMARK)
    if pin.problem == rules_pincode.NOT_GIVEN:
        missing.append(PINCODE)
    return AddressDraft(line, mark, pin, invented, tuple(missing))
