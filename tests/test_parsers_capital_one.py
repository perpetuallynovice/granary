"""Tests for the two Capital One layouts in `finance/parsers/capital_one.py`.

All CSV text here is invented ("Test Cafe", account number "1234"). Each
test reads a small file with `parse_text`, which checks the header and then
hands every row to the format's own `parse_row` function, exactly as an
upload does. No database is involved.
"""

import datetime

import pytest

from finance.parsers.capital_one import CAPITAL_ONE_360_CHECKING, CAPITAL_ONE_CARD
from finance.parsers.common import UploadError, parse_text

CHECKING_HEADER = (
    "Account Number,Transaction Description,Transaction Date,"
    "Transaction Type,Transaction Amount,Balance\n"
)
CARD_HEADER = (
    "Transaction Date,Posted Date,Card No.,Description,Category,Debit,Credit\n"
)


def _checking_line(description: str, date_text: str, kind: str, amount: str) -> str:
    """Build one 360 Checking data line in the `CHECKING_HEADER` order.

    Args:
        description: The Transaction Description cell.
        date_text: The Transaction Date cell, e.g. "03/04/26".
        kind: The Transaction Type cell, e.g. "Debit".
        amount: The Transaction Amount cell, e.g. "12.34".

    Returns:
        The CSV line, ending with a newline.
    """
    return f"1234,{description},{date_text},{kind},{amount},100.00\n"


# --- Capital One 360 Checking -----------------------------------------------


def test_checking_debit_without_minus_is_money_out() -> None:
    """Check: a Debit of "12.34" (the 2026 style) becomes -1234 cents."""
    text = CHECKING_HEADER + _checking_line("Test Cafe", "03/04/26", "Debit", "12.34")
    [row] = parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert row.amount_cents == -1234


def test_checking_debit_with_minus_is_money_out() -> None:
    """Check: a Debit of "-12.34" (the 2023 style) is also -1234, not +1234."""
    text = CHECKING_HEADER + _checking_line("Test Cafe", "03/04/26", "Debit", "-12.34")
    [row] = parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert row.amount_cents == -1234


def test_checking_credit_is_money_in() -> None:
    """Check: a Credit of "50.00" becomes +5000 cents."""
    text = CHECKING_HEADER + _checking_line("Test Pay", "03/04/26", "Credit", "50.00")
    [row] = parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert row.amount_cents == 5000


def test_checking_credit_with_minus_is_refused() -> None:
    """Check: a minus sign on a Credit row is refused, naming row and column."""
    text = CHECKING_HEADER + _checking_line("Test Pay", "03/04/26", "Credit", "-50.00")
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert caught.value.row_number == 2
    assert caught.value.column == "Transaction Amount"


def test_checking_unknown_type_is_refused() -> None:
    """Check: a Transaction Type other than Debit/Credit is refused."""
    text = CHECKING_HEADER + _checking_line("Test Cafe", "03/04/26", "Other", "1.00")
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert caught.value.row_number == 2
    assert caught.value.column == "Transaction Type"


def test_checking_bad_amount_names_the_cell() -> None:
    """Check: an unreadable amount names its row (3 here) and column."""
    text = (
        CHECKING_HEADER
        + _checking_line("Test Cafe", "03/04/26", "Debit", "1.00")
        + _checking_line("Test Cafe", "03/04/26", "Debit", "abc")
    )
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert caught.value.row_number == 3
    assert caught.value.column == "Transaction Amount"


def test_checking_date_two_digit_year() -> None:
    """Check: "03/04/26" is read as 4 March 2026 (month first)."""
    text = CHECKING_HEADER + _checking_line("Test Cafe", "03/04/26", "Debit", "1.00")
    [row] = parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert row.txn_date == datetime.date(2026, 3, 4)


def test_checking_bad_date_names_the_cell() -> None:
    """Check: a four-digit-year date is not this format, and is refused."""
    text = CHECKING_HEADER + _checking_line("Test Cafe", "2026-03-04", "Debit", "1.00")
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert caught.value.row_number == 2
    assert caught.value.column == "Transaction Date"


def test_checking_column_order_does_not_matter() -> None:
    """Check: the same rows in two column orders give equal parsed rows."""
    first_order = CHECKING_HEADER + _checking_line(
        "Test Cafe", "03/04/26", "Debit", "12.34"
    )
    second_order = (
        "Balance,Transaction Amount,Transaction Type,Transaction Date,"
        "Transaction Description,Account Number\n"
        "100.00,12.34,Debit,03/04/26,Test Cafe,1234\n"
    )
    assert parse_text(first_order, CAPITAL_ONE_360_CHECKING) == parse_text(
        second_order, CAPITAL_ONE_360_CHECKING
    )


def test_checking_description_kept_exactly() -> None:
    """Check: the description keeps its case and double spaces."""
    text = CHECKING_HEADER + _checking_line(
        "TEST  Cafe  #1", "03/04/26", "Debit", "1.00"
    )
    [row] = parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert row.description == "TEST  Cafe  #1"
    assert row.is_posted is True
    assert row.row_number == 2


# --- Capital One credit card ------------------------------------------------


def test_card_debit_is_money_out() -> None:
    """Check: a purchase of "12.34" in Debit becomes -1234 cents."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Cafe,Dining,12.34,\n"
    [row] = parse_text(text, CAPITAL_ONE_CARD)
    assert row.amount_cents == -1234
    assert row.txn_date == datetime.date(2026, 3, 4)
    assert row.description == "Test Cafe"


def test_card_row_keeps_the_banks_category_without_padding() -> None:
    """The card's Category text is kept, with surrounding spaces removed."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Cafe,  Dining ,12.34,\n"
    [row] = parse_text(text, CAPITAL_ONE_CARD)
    assert row.bank_category == "Dining"


def test_card_row_with_an_empty_category_has_none() -> None:
    """An empty Category cell gives an empty bank category."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Cafe,,12.34,\n"
    [row] = parse_text(text, CAPITAL_ONE_CARD)
    assert row.bank_category == ""


def test_checking_row_has_no_bank_category() -> None:
    """The 360 Checking layout has no category, so none is invented."""
    text = CHECKING_HEADER + _checking_line("Test Cafe", "03/04/26", "Debit", "1.00")
    [row] = parse_text(text, CAPITAL_ONE_360_CHECKING)
    assert row.bank_category == ""


def test_card_credit_is_money_in() -> None:
    """Check: a payment of "50.00" in Credit becomes +5000 cents."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Payment,Payment,,50.00\n"
    [row] = parse_text(text, CAPITAL_ONE_CARD)
    assert row.amount_cents == 5000


def test_card_both_filled_is_refused() -> None:
    """Check: a row with both Debit and Credit filled names its row."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Cafe,Dining,1.00,2.00\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_CARD)
    assert caught.value.row_number == 2


def test_card_neither_filled_is_refused() -> None:
    """Check: a row with neither Debit nor Credit filled names its row."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Cafe,Dining, ,\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_CARD)
    assert caught.value.row_number == 2


def test_card_zero_debit_is_zero() -> None:
    """Check: a Debit of "0.00" counts as filled and is stored as 0."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Cafe,Dining,0.00,\n"
    [row] = parse_text(text, CAPITAL_ONE_CARD)
    assert row.amount_cents == 0


def test_card_bad_amount_names_the_cell() -> None:
    """Check: an unreadable Credit names its row and the Credit column."""
    text = CARD_HEADER + "2026-03-04,2026-03-05,1234,Test Payment,Payment,,1.234\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_CARD)
    assert caught.value.row_number == 2
    assert caught.value.column == "Credit"


def test_card_bad_date_names_the_cell() -> None:
    """Check: a US-style date is not this format, and is refused."""
    text = CARD_HEADER + "03/04/2026,2026-03-05,1234,Test Cafe,Dining,1.00,\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, CAPITAL_ONE_CARD)
    assert caught.value.row_number == 2
    assert caught.value.column == "Transaction Date"


# --- The two ExportFormat values --------------------------------------------


def test_format_keys_and_labels() -> None:
    """Check: accounts are stored with these keys, so they may never change."""
    assert CAPITAL_ONE_360_CHECKING.key == "capital_one_360_checking"
    assert CAPITAL_ONE_360_CHECKING.label == "Capital One 360 Checking"
    assert CAPITAL_ONE_CARD.key == "capital_one_card"
    assert CAPITAL_ONE_CARD.label == "Capital One credit card"
