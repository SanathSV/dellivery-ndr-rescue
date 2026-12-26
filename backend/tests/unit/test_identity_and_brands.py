"""Phase 4: who may open a chat (AWB + last 4, D4) and the brand rules (D15)."""

from decimal import Decimal

import pytest

from app.rules.brands import BrandRules, defaults, is_high_value
from app.rules.identity import clean_awb, last4, matches


@pytest.mark.parametrize("given,ok", [("0042", True), (" 00 42 ", True), ("042", False), ("00042", False),
                                      ("1234", False), ("", False), (None, False), ("००४२", False)])
def test_last4_must_be_exactly_the_last_four_digits(given, ok):
    assert matches("+91 98765 00042", given) is ok


def test_no_phone_never_matches():
    assert not matches(None, "0042") and not matches("12", "12") and last4(None) is None
    assert last4("98765 00042") == "0042"


@pytest.mark.parametrize("raw,clean", [(" DLV123456 ", "DLV123456"), ("dlv-12ab", "dlv-12ab"), ("ab", None),
                                       ("DLV 123", None), ("DLV<script>", None), ("", None), (None, None)])
def test_awb_shape(raw, clean):
    assert clean_awb(raw) == clean


def test_high_value_uses_the_brand_threshold_and_only_for_cod():
    low = BrandRules(Decimal(300), custom=True)
    assert is_high_value(399, "COD", low) and not is_high_value(299.99, "COD", low)
    assert not is_high_value(5000, "PREPAID", defaults(1500)) and is_high_value(1500, None, defaults(1500))
    assert not is_high_value(None, "COD", low)
    assert defaults(1500).prepaid_allowed is True and defaults(1500).custom is False


def test_a_brand_with_the_high_value_check_off_never_goes_to_the_desk_for_its_amount():
    off = BrandRules(Decimal(300), custom=True, high_value_check=False)
    assert not is_high_value(99999, "COD", off) and not is_high_value(300, None, off)
    assert defaults(1500).high_value_check is True and is_high_value(1500, "COD", defaults(1500))
