"""Tests for `finance/merchant_text.py`. Every description is invented."""

import pytest
from conftest import (
    CARD_BAKERY,
    CARD_ONE_SLASH,
    CARD_PHARMACY,
    EASYBANK_PADDED,
    ELV_LONG,
    ELV_SHORT,
    ORDINARY_ROW,
    PAYPAL_NO_SHOP,
    PAYPAL_WITH_SHOP,
)

from finance.merchant_text import PAYPAL_MERCHANT, merchant_text


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        (CARD_BAKERY, "Corner Bakery"),
        (CARD_PHARMACY, "Sample Apotheke"),
        (CARD_ONE_SLASH, "Sample Apotheke"),
        (PAYPAL_WITH_SHOP, "Example Shoes"),
        (PAYPAL_NO_SHOP, PAYPAL_MERCHANT),
        (ELV_LONG, "SAMPLE DROGERIE"),
        (ELV_SHORT, "SAMPLE SHOP"),
        (EASYBANK_PADDED, "TEST CAFE"),
    ],
)
def test_each_shape_gives_its_merchant(description: str, expected: str) -> None:
    """Check: every shape a bank writes reduces to its merchant."""
    assert merchant_text(description) == expected


def test_paypal_without_a_shop_is_the_paypal_marker() -> None:
    """Check: the no-shop PayPal text is exactly `PAYPAL`."""
    assert merchant_text(PAYPAL_NO_SHOP) == "PAYPAL"


def test_paypal_shop_with_a_separator_keeps_the_part_before_it() -> None:
    """Check: a shop name containing ' / ' is cut at the first one."""
    description = (
        "Shop A / Shop B / PayPal Europe S.a.r.l. et Cie S.C.A / 1/PP.1.PP/. x"
    )
    assert merchant_text(description) == "Shop A"


def test_ordinary_descriptions_come_back_trimmed_and_unchanged() -> None:
    """Check: a description that fits no shape is only trimmed."""
    assert merchant_text(ORDINARY_ROW) == ORDINARY_ROW
    assert merchant_text(f"  {ORDINARY_ROW}  ") == ORDINARY_ROW


@pytest.mark.parametrize(
    "description",
    [
        "/Musterstadt/DE / 2026-10-14T08:30 Debitk.9 2029-01",
        "2026-10-14T08:30 Debitk.9 2029-01",
        "ELV12345678 01.01 12.00 Der Einzug erfolgt",
        "ELV12345678",
    ],
)
def test_boilerplate_only_input_falls_back_to_the_trimmed_description(
    description: str,
) -> None:
    """Check: when a shape leaves nothing, the trimmed text is returned, never ''."""
    result = merchant_text(description)
    assert result == description.strip()
    assert result != ""


def test_a_number_led_merchant_keeps_its_first_word() -> None:
    """Check: a first word of digits is not mistaken for the store number."""
    description = (
        "7 SAMPLE MARKT 1234 MUSTERSTADT / 7 SAMPLE MARKT ELV12345678 01.01 3.00"
    )
    assert merchant_text(description) == "7 SAMPLE MARKT"


def test_a_long_number_as_the_first_word_is_kept_too() -> None:
    """Check: even a 3-digit first word stays; the cut is at the NEXT number."""
    description = "100 SAMPLE SHOP 4567 TOWN / x ELV12345678 01.01 3.00"
    assert merchant_text(description) == "100 SAMPLE SHOP"


def test_the_empty_description_stays_empty() -> None:
    """Check: nothing in, nothing out (there is no text to fall back to)."""
    assert merchant_text("   ") == ""
