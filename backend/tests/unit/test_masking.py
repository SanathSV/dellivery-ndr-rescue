"""T4: masking (CONV-05 / R3)."""

import pytest

from app.rules import masking


def test_typed_placeholders():
    text = "mera number 9876543210 hai, pincode 400013, Thursday ko aana"
    masked, mapping = masking.mask(text)
    assert masked == "mera number [PHONE1] hai, pincode [PIN1], Thursday ko aana"
    assert mapping == {"[PHONE1]": "9876543210", "[PIN1]": "400013"}


@pytest.mark.parametrize(
    "raw, placeholder",
    [
        ("+91 98765 43210", "[PHONE1]"),
        ("+91-9876543210", "[PHONE1]"),
        ("919876543210", "[PHONE1]"),
        ("09876543210", "[PHONE1]"),
        ("98765-43210", "[PHONE1]"),
        ("41102", "[PIN1]"),  # 5 digits: a mistyped pincode is still a PIN
        ("560038", "[PIN1]"),
        ("302", "[N1]"),
        ("20", "[N1]"),
        ("12345678", "[N1]"),
    ],
)
def test_kinds(raw, placeholder):
    masked, mapping = masking.mask(f"x {raw} y")
    assert masked == f"x {placeholder} y"
    assert mapping[placeholder] == raw


def test_numbering_continues_across_turns_and_reuses_same_value():
    m1, mapping = masking.mask("Flat 302, pin 41102")
    assert m1 == "Flat [N1], pin [PIN1]"
    m2, mapping = masking.mask("Sorry, 411021 hai. Flat 302 sahi hai", mapping)
    assert m2 == "Sorry, [PIN2] hai. Flat [N1] sahi hai"
    assert mapping == {"[N1]": "302", "[PIN1]": "41102", "[PIN2]": "411021"}


def test_mask_is_idempotent():
    once, mapping = masking.mask("Flat 302, pin 560038")
    twice, mapping2 = masking.mask(once, mapping)
    assert twice == once and mapping2 == mapping


def test_input_mapping_not_mutated():
    original = {"[PIN1]": "560038"}
    masking.mask("call 9876543210", original)
    assert original == {"[PIN1]": "560038"}


def test_native_digits_are_masked_too():
    masked, mapping = masking.mask("पिनकोड ४११०२१ है")
    assert masked == "पिनकोड [PIN1] है"
    assert masking.digits_only(mapping["[PIN1]"]) == "411021"


def test_leak_check_ignores_placeholders():
    assert not masking.has_unmasked_digits("Flat [N1], pin [PIN1]")
    assert masking.has_unmasked_digits("Flat [N1], pin 560038")


def test_unmask_and_unresolved():
    _, mapping = masking.mask("pin 560038")
    assert masking.unmask("Pincode [PIN1], correct?", mapping) == "Pincode 560038, correct?"
    assert masking.unresolved_placeholders("call [PHONE3] or [PIN1]", mapping) == ["[PHONE3]"]
    assert masking.unmask("[PHONE3]", mapping) == "[PHONE3]"


def test_redact_known_values():
    text = "Hi Kavya Sharma, this is about 108, Civil Lines. Kavya, reply please."
    out = masking.redact_known(text, {"[NAME]": "Kavya Sharma", "[ADDRESS]": "108, Civil Lines"})
    assert out == "Hi [NAME], this is about [ADDRESS]. [NAME], reply please."
    assert masking.redact_known("no pii here", {"[NAME]": None}) == "no pii here"


def test_every_sample_turn_masks_to_no_digits_and_round_trips(samples):
    turns = 0
    mapping: dict[str, str] = {}
    for s in samples:
        mapping = {}
        for t in s["customer_turns"]:
            masked, mapping = masking.mask(t, mapping)
            assert not masking.has_unmasked_digits(masked), (s["conversation_id"], masked)
            assert masking.unmask(masked, mapping) == t
            turns += 1
    assert turns > 400


def test_every_gold_pincode_is_typed_as_pin(samples):
    """The model must see pincodes as [PIN#], including the 5-digit wrong ones."""
    for s in samples:
        gold = s["gold"]
        pins = {p for p in (gold.get("pincode"), gold.get("must_reject_pincode")) if p}
        if not pins:
            continue
        mapping: dict[str, str] = {}
        for t in s["customer_turns"]:
            _, mapping = masking.mask(t, mapping)
        pin_values = {v for k, v in mapping.items() if k.startswith("[PIN")}
        assert pins <= pin_values, (s["conversation_id"], pins, mapping)


def test_describe_numbers_gives_kind_and_length_never_digits():
    _, m = masking.mask("pin 560100, wrong one 56010, flat 12, call 98765 43210, on 25 dec", today=None)
    d = masking.describe_numbers(m)
    assert d == {"[PIN1]": "a 6-digit pincode", "[PIN2]": "a 5-digit number (one digit short for a pincode)",
                 "[N1]": "a 2-digit number", "[N2]": "a 2-digit number", "[PHONE1]": "a phone number"}
    assert not any(value in " ".join(d.values()) for value in m.values())
