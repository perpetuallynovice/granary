"""Tests for turning bank number text into exact integers.

Bank CSV files write amounts as text such as `$1,234.56` or `-5`. These tests
check that `parse_cents` and `parse_decimal_text` turn that text into whole
integers exactly (no floats, no rounding) and refuse anything they cannot
read with certainty. All values here are invented.
"""

import pytest

from finance.money import parse_cents, parse_decimal_text

# Each pair is (text as a bank might write it, expected whole cents).
CENTS_EXAMPLES = [
    ("1234.56", 123456),
    ("1,234.56", 123456),
    ("$1,234.56", 123456),
    ("-$1,234.56", -123456),
    ("$-1,234.56", -123456),
    ("$-0.05", -5),
    ("-5", -500),
    (" $99.99 ", 9999),
    ("0", 0),
    ("12.3", 1230),
]

# Each triple is (text, allowed decimal places, expected integer).
DECIMAL_EXAMPLES = [
    ("10.5", 4, 105000),
    ("1,000", 4, 10000000),
    ("0.0001", 4, 1),
    ("-2.5", 4, -25000),
    ("$123.4567", 4, 1234567),
]

# Text that must be refused when read as cents. None of it is guessed at.
BAD_CENTS_TEXT = [
    "",
    "   ",
    "12.345",
    "(5.00)",
    "€5.00",
    "£5",
    "abc",
    "1.2.3",
    "--5",
    "-$-5",
    "5-",
    "1e5",
    "NaN",
    "$",
    ".",
]


@pytest.mark.parametrize(("text", "expected_cents"), CENTS_EXAMPLES)
def test_parse_cents_reads_bank_text(text: str, expected_cents: int) -> None:
    """Check: parse_cents gives the exact cents, as a plain `int`."""
    result = parse_cents(text)

    assert result == expected_cents
    assert type(result) is int


@pytest.mark.parametrize(("text", "decimal_places", "expected"), DECIMAL_EXAMPLES)
def test_parse_decimal_text_reads_more_places(
    text: str, decimal_places: int, expected: int
) -> None:
    """Check: parse_decimal_text scales by the requested decimal places."""
    result = parse_decimal_text(text, decimal_places)

    assert result == expected
    assert type(result) is int


@pytest.mark.parametrize("text", BAD_CENTS_TEXT)
def test_parse_cents_refuses_unreadable_text(text: str) -> None:
    """Check: parse_cents refuses text it cannot read exactly."""
    with pytest.raises(ValueError):
        parse_cents(text)


def test_parse_decimal_text_refuses_too_many_places() -> None:
    """Check: a fifth decimal place is refused, never rounded away."""
    with pytest.raises(ValueError):
        parse_decimal_text("0.00001", 4)


@pytest.mark.parametrize("text", ["12.345", "abc", "$-9,876.54x"])
def test_error_message_does_not_repeat_the_text(text: str) -> None:
    """Check: the error never contains the input, which may be private."""
    with pytest.raises(ValueError) as caught:
        parse_cents(text)

    assert text.strip() not in str(caught.value)
