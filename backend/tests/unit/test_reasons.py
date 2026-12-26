"""Reason codes from the TMS: variants map to the five the bot handles; unknown ones stay as sent."""
import pytest

from app.engine.core import ALL_REASONS
from app.rules import reasons
from app.tms.ndrs import row_values


def test_the_five_are_the_engine_s_five():
    assert set(reasons.REASONS) == set(ALL_REASONS)


@pytest.mark.parametrize("code", reasons.REASONS)
def test_an_official_code_is_kept(code):
    assert reasons.normalize(code) == code


@pytest.mark.parametrize("sent, expected", [
    ("customer_unreachable", "CUSTOMER_NOT_REACHABLE"),          # what reached the desk on 26 Dec
    ("Customer Not Reachable", "CUSTOMER_NOT_REACHABLE"),
    ("customer-not-reachable ", "CUSTOMER_NOT_REACHABLE"),
    ("CNR", "CUSTOMER_NOT_REACHABLE"),
    ("future delivery", "FUTURE_DELIVERY_REQUESTED"),
    ("reschedule_requested", "FUTURE_DELIVERY_REQUESTED"),
    ("incomplete address", "ADDRESS_ISSUE"),
    ("wrong-address", "ADDRESS_ISSUE"),
    ("cash_not_ready", "COD_NOT_READY"),
    ("refused", "CUSTOMER_REFUSED"),
    ("Customer_Rejected", "CUSTOMER_REFUSED"),
])
def test_clear_variants_map_to_the_official_code(sent, expected):
    assert reasons.normalize(sent) == expected


@pytest.mark.parametrize("sent", ["damaged_package", "OTHER", "", "customer reachable later maybe"])
def test_an_unknown_code_is_kept_exactly_as_sent(sent):
    assert reasons.normalize(sent) == sent


def test_a_stored_ndr_gets_the_official_code_and_raw_keeps_the_original():
    ndr = {"ndr_id": "N1", "awb": "A1", "reason_code": "customer_unreachable"}
    values = row_values(1, ndr)
    assert values["reason_code"] == "CUSTOMER_NOT_REACHABLE"
    assert values["raw"]["reason_code"] == "customer_unreachable"
