"""Tests for `format_money` and `cents_to_decimal` (money as display text).

All amounts are invented. Money is compared exactly, never with floats.
"""

from decimal import Decimal

import pytest

from finance.money import (
    cents_to_decimal,
    format_money,
    format_money_sign,
    format_ten_thousandths,
    format_whole_dollars,
)


@pytest.mark.parametrize(
    ("amount_cents", "currency", "expected_text"),
    [
        (-8450, "NZD", "-84.50 NZD"),
        (123456789, "USD", "1,234,567.89 USD"),
        (5, "USD", "0.05 USD"),
        (-1, "USD", "-0.01 USD"),
        (0, "NZD", "0.00 NZD"),
        (100000, "USD", "1,000.00 USD"),
        (-100, "USD", "-1.00 USD"),
        (-123456789, "USD", "-1,234,567.89 USD"),
    ],
)
def test_format_money_text(
    amount_cents: int, currency: str, expected_text: str
) -> None:
    """Check: format money text."""
    assert format_money(amount_cents, currency) == expected_text


@pytest.mark.parametrize("bad_amount", [84.5, True, Decimal("84.50"), "8450"])
def test_format_money_refuses_anything_but_a_plain_int(bad_amount: object) -> None:
    """Check: format money refuses anything but a plain int."""
    with pytest.raises(TypeError):
        format_money(bad_amount, "USD")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("amount_cents", "expected_text"),
    [(12345, "123.45"), (-5, "-0.05"), (0, "0.00"), (100, "1.00")],
)
def test_cents_to_decimal_is_exact(amount_cents: int, expected_text: str) -> None:
    """Check: cents to decimal is exact."""
    result = cents_to_decimal(amount_cents)

    assert isinstance(result, Decimal)
    assert result == Decimal(expected_text)
    assert str(result) == expected_text


def test_cents_to_decimal_refuses_a_float() -> None:
    """Check: cents to decimal refuses a float."""
    with pytest.raises(TypeError):
        cents_to_decimal(123.45)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "minimum_decimals", "expected_text"),
    [
        (105000, 0, "10.5"),
        (1234567, 0, "123.4567"),
        (1000000, 2, "100.00"),
        (0, 0, "0"),
        (-32100, 0, "-3.21"),
        (1, 0, "0.0001"),
    ],
)
def test_format_ten_thousandths_text(
    value: int, minimum_decimals: int, expected_text: str
) -> None:
    """Check: shares and prices are written exactly, without float rounding."""
    assert format_ten_thousandths(value, minimum_decimals) == expected_text


def test_format_ten_thousandths_refuses_non_integers() -> None:
    """Check: a float or numpy integer is refused, like cents."""
    import numpy

    with pytest.raises(TypeError):
        format_ten_thousandths(10.5)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        format_ten_thousandths(numpy.int64(5))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("cents", "currency", "text"),
    [
        (-8415, "USD", "\u2212$84.15"),
        (5, "EUR", "\u20ac0.05"),
        (-123456789, "NZD", "\u2212NZ$1,234,567.89"),
        (0, "CHF", "CHF 0.00"),
    ],
)
def test_format_money_sign(cents: int, currency: str, text: str) -> None:
    """Check: a real minus sign, the currency's sign and exact cents."""
    assert format_money_sign(cents, currency) == text


@pytest.mark.parametrize(
    ("amount_cents", "expected_text"),
    [
        (1_320_000, "$13,200"),
        (0, "$0"),
        (49, "$0"),
        (50, "$1"),
        (149, "$1"),
        (150, "$2"),
        # Below zero the rounding is the same, away from zero.
        (-11_900, "\u2212$119"),
        (-50, "\u2212$1"),
        (-49, "$0"),
    ],
)
def test_whole_dollars(amount_cents: int, expected_text: str) -> None:
    """Half a dollar rounds away from zero, and nothing is ever "minus 0"."""
    assert format_whole_dollars(amount_cents) == expected_text


def test_whole_dollars_refuse_a_float() -> None:
    """Money is whole cents."""
    with pytest.raises(TypeError):
        format_whole_dollars(119.0)  # type: ignore[arg-type]
