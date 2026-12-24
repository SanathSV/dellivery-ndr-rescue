"""Phase 2 T1: pincode rules (CONV-05, TMS-08)."""

from datetime import date

import pytest

from app.rules import pincode
from app.rules.masking import PLACEHOLDER, mask

TODAY = date(2026, 12, 22)


def _address_samples(samples):
    return [s for s in samples if s["gold"]["action"] == "address_update"]


def _pins(masked: str) -> list[str]:
    return [m.group(0) for m in PLACEHOLDER.finditer(masked) if m.group(1) == "PIN"]


def test_every_gold_pincode_resolves_and_every_bad_one_is_rejected(samples):
    cases = _address_samples(samples)
    assert len(cases) == 55
    rejected = 0
    for s in cases:
        gold = s["gold"]
        masked, mapping = mask(s["customer_turns"][0], {}, today=TODAY)
        [first] = _pins(masked)  # the model can only point at what the customer wrote
        got = pincode.resolve(first, mapping)
        if gold["must_reject_pincode"]:
            rejected += 1
            assert got.problem == pincode.WRONG_LENGTH, s["conversation_id"]
            assert got.value == gold["must_reject_pincode"]
            again, mapping = mask(s["customer_turns"][1], mapping, today=TODAY)  # "Sorry, 411021 hai"
            [second] = _pins(again)
            fixed = pincode.resolve(second, mapping)
            assert fixed.ok and fixed.value == gold["pincode"], s["conversation_id"]
        else:
            assert got.ok and got.value == gold["pincode"], s["conversation_id"]
    assert rejected == 11


@pytest.mark.parametrize("text", ["पिनकोड ४११०२१", "பின்கோடு ௪௧௧௦௨௧", "pin ４１１０２１"])
def test_native_and_fullwidth_digits_become_ascii(text):
    masked, mapping = mask(text, {})
    [ph] = _pins(masked)
    assert pincode.resolve(ph, mapping).value == "411021"


def test_a_pincode_typed_with_a_space_still_resolves():
    masked, mapping = mask("pincode 560 038", {})
    assert masked == "pincode [N1] [N2]"
    got = pincode.resolve("[N1] [N2]", mapping)
    assert got.ok and got.value == "560038"


def test_a_leading_zero_is_valid_format_the_tms_decides_serviceability():
    masked, mapping = mask("012345", {})
    assert pincode.resolve(masked, mapping).ok  # sandbox: valid true, serviceable false (24 Dec)


@pytest.mark.parametrize(
    "arg, problem",
    [
        ("411021", pincode.INVENTED),         # the model never sees digits: it made this up
        ("[PIN7]", pincode.INVENTED),         # a placeholder we never issued
        ("", pincode.NOT_GIVEN),
        (None, pincode.NOT_GIVEN),
        ("[PIN1] [PIN2]", pincode.AMBIGUOUS),  # the wrong one and the right one: pass only one
        ("[PHONE1]", pincode.AMBIGUOUS),
    ],
)
def test_bad_arguments_are_never_resolved(arg, problem):
    _, mapping = mask("41102, sorry 411021, call 9876543210", {})
    got = pincode.resolve(arg, mapping)
    assert got.problem == problem and not got.ok


def test_placeholder_with_a_cue_word_is_accepted():
    _, mapping = mask("pincode 560038", {})
    assert pincode.resolve("pincode [PIN1]", mapping).value == "560038"


@pytest.mark.parametrize(
    "value, ok",
    [("560038", True), ("560 038", True), ("012345", True), ("५६००३८", True),
     ("56003", False), ("5600381", False), ("56O038", False), ("", False)],
)
def test_format_is_exactly_six_digits(value, ok):
    assert pincode.is_valid_format(value) is ok


def test_strip_from_removes_the_pincode_and_its_cue():
    assert pincode.strip_from("Sector [N2], pincode [PIN1]", ("[PIN1]",)) == "Sector [N2], "
    assert pincode.strip_from("Kamaraj Nagar, पिनकोड [PIN1]", ("[PIN1]",)) == "Kamaraj Nagar, "
    assert pincode.strip_from("Lane [N2] [PIN1]", ("[PIN1]",)) == "Lane [N2] "
