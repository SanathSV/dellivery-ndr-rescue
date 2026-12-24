"""Phase 2 T1: address rules for stage_address (CONV-05, CONV-06)."""

from datetime import date

import pytest

from app.rules import address, pincode
from app.rules.masking import PLACEHOLDER, mask

TODAY = date(2026, 12, 22)


def _model_view(s):
    """What a model would pass for a gold sample: masked line1, the landmark phrase as written, the pincode."""
    gold = s["gold"]
    turns = s["customer_turns"] if not gold["must_reject_pincode"] else s["customer_turns"][:2]
    mapping: dict[str, str] = {}
    masked_turns = []
    for t in turns:
        m, mapping = mask(t, mapping, today=TODAY)
        masked_turns.append(m)
    line1, _ = mask(gold["line1"], mapping, today=TODAY)
    phrase = next(seg.strip() for seg in masked_turns[0].split(",") if gold["landmark"] in seg)
    pins = [m.group(0) for t in masked_turns for m in PLACEHOLDER.finditer(t) if m.group(1) == "PIN"]
    return mapping, line1, phrase, pins[-1]  # the last pincode said is the right one


def test_every_gold_address_comes_out_exactly_as_the_gold(samples):
    cases = [s for s in samples if s["gold"]["action"] == "address_update"]
    assert len(cases) == 55
    for s in cases:
        gold = s["gold"]
        mapping, line1, phrase, pin = _model_view(s)
        assert not any(ch.isdecimal() for ch in PLACEHOLDER.sub("", line1)), s["conversation_id"]
        draft = address.check(line1, phrase, pin, mapping)
        assert draft.complete, (s["conversation_id"], draft)
        assert draft.real(mapping) == {"line1": gold["line1"], "landmark": gold["landmark"],
                                       "pincode": gold["pincode"]}, s["conversation_id"]


def test_landmark_and_pincode_left_inside_line1_are_moved_out(samples):
    for s in [s for s in samples if s["gold"]["action"] == "address_update"]:
        gold = s["gold"]
        mapping, line1, phrase, pin = _model_view(s)
        draft = address.check(f"{line1}, {phrase}, pincode {pin}", "", pin, mapping)
        assert draft.complete, (s["conversation_id"], draft)
        assert draft.real(mapping)["line1"] == gold["line1"], s["conversation_id"]
        assert draft.real(mapping)["landmark"] == gold["landmark"], s["conversation_id"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("near SBI ATM", "SBI ATM"),
        ("Near by Reliance Fresh", "Reliance Fresh"),
        ("landmark: Hanuman temple", "Hanuman temple"),
        ("Reliance Fresh ke paas", "Reliance Fresh"),
        ("SBI ATM ke pass mein", "SBI ATM"),
        ("SBI ATM के पास", "SBI ATM"),
        ("Government school அருகில்", "Government school"),
        ("landmark near SBI ATM,", "SBI ATM"),
        ("opposite SBI ATM", "opposite SBI ATM"),  # a direction is kept: the courier needs it
        ("behind Hanuman temple", "behind Hanuman temple"),
        ("", ""),
        (None, ""),
    ],
)
def test_clean_landmark(text, expected):
    assert address.clean_landmark(text) == expected


def test_digits_the_customer_never_wrote_are_refused():
    _, mapping = mask("House 14, Kamaraj Nagar, near SBI ATM, pin 411021", {})
    draft = address.check("House 15, Kamaraj Nagar", "SBI ATM", "[PIN1]", mapping)
    assert draft.invented == ("line1",) and not draft.complete
    draft = address.check("House [N9], Kamaraj Nagar", "SBI ATM", "[PIN1]", mapping)
    assert draft.invented == ("line1",)
    draft = address.check("House [N1], Kamaraj Nagar", "Gate [N4]", "[PIN1]", mapping)
    assert draft.invented == ("landmark",)


def test_what_is_still_missing_is_reported():
    _, mapping = mask("pincode 411021", {})
    draft = address.check("", "", "[PIN1]", mapping)
    assert draft.missing == (address.HOUSE_NUMBER, address.LANDMARK) and draft.pincode.ok
    _, mapping = mask("Rose Villa, MG Road, near SBI ATM", {})
    draft = address.check("Rose Villa, MG Road", "near SBI ATM", None, mapping)
    assert draft.missing == (address.HOUSE_NUMBER, address.PINCODE)


def test_a_bad_pincode_keeps_the_rest_of_the_address():
    _, mapping = mask("Flat 302, Shanti Apartments, near SBI ATM, pincode 41102", {})
    draft = address.check("Flat [N1], Shanti Apartments", "SBI ATM", "[PIN1]", mapping)
    assert not draft.complete and draft.pincode.problem == pincode.WRONG_LENGTH
    assert draft.missing == () and draft.invented == ()
    assert draft.real(mapping)["line1"] == "Flat 302, Shanti Apartments"


def test_comparable_ignores_case_punctuation_and_spacing():
    assert address.comparable("B-17, Green Park Extension") == address.comparable("b 17 green park  extension.")
    assert address.comparable("Flat 302, Sector 21") != address.comparable("Flat 302, Sector 12")
