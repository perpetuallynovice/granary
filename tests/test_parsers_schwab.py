"""Tests for the Schwab parsers in `finance/parsers/schwab.py`.

Covers both Schwab layouts: checking (bank) and brokerage (investment).
All CSV text here is invented ("Test Shop", "Test Employer", symbol "TEST",
"Test Fund"). The rows use the real Schwab column layouts, so the tests go
through `parse_text`, the same header check and row-by-row parsing that a
real upload uses.
"""

import datetime

import pytest

from finance.parsers.common import (
    BANK_KIND,
    INVESTMENT_KIND,
    ParsedActivityRow,
    ParsedBankRow,
    UploadError,
    parse_text,
)
from finance.parsers.schwab import (
    SCHWAB_BROKERAGE,
    SCHWAB_CHECKING,
    parse_brokerage_row,
    parse_checking_row,
)

# The header line of a Schwab checking export, in the real column order.
CHECKING_HEADER = (
    "Date,Status,Type,CheckNumber,Description,Withdrawal,Deposit,RunningBalance"
)


def _parse_checking_text(data_lines: list[str]) -> list[ParsedBankRow]:
    """Build a Schwab checking file from data lines and parse every row.

    Args:
        data_lines: CSV lines that go under the header, one per row.

    Returns:
        The parsed rows, in file order.
    """
    text = CHECKING_HEADER + "\n" + "\n".join(data_lines) + "\n"
    return parse_text(text, SCHWAB_CHECKING)


# --- the format description -------------------------------------------------


def test_format_key_label_and_kind() -> None:
    """Check: accounts are stored with this key, so it may never change."""
    assert SCHWAB_CHECKING.key == "schwab_checking"
    assert SCHWAB_CHECKING.label == "Schwab checking"
    assert SCHWAB_CHECKING.kind == BANK_KIND
    assert SCHWAB_CHECKING.parse_row is parse_checking_row


def test_format_columns_match_the_header() -> None:
    """Check: the expected columns are exactly the Schwab checking header."""
    assert SCHWAB_CHECKING.columns == frozenset(CHECKING_HEADER.split(","))


# --- amounts and signs ------------------------------------------------------


def test_withdrawal_is_money_out() -> None:
    """Check: a Withdrawal of $1,234.56 becomes -123456 cents."""
    rows = _parse_checking_text(
        ['03/04/2026,Posted,DEBIT,,Test Shop,"$1,234.56",,"$5,000.00"']
    )
    assert rows[0].amount_cents == -123456


def test_checking_rows_have_no_bank_category() -> None:
    """Schwab checking gives no category, so none is invented."""
    rows = _parse_checking_text(["03/04/2026,Posted,DEBIT,,Test Shop,$1.00,,$9.00"])
    assert rows[0].bank_category == ""


def test_deposit_is_money_in() -> None:
    """Check: a Deposit of $2,000.00 becomes +200000 cents."""
    rows = _parse_checking_text(
        ['03/04/2026,Posted,ACH,,Test Employer,,"$2,000.00","$7,000.00"']
    )
    assert rows[0].amount_cents == 200000


def test_negative_withdrawal_is_money_in() -> None:
    """Check: Withdrawal "-$5.00" becomes +500, signs used as written."""
    rows = _parse_checking_text(
        ['03/04/2026,Posted,ADJ,,Test Shop Refund,-$5.00,,"$1,005.00"']
    )
    assert rows[0].amount_cents == 500


def test_both_money_columns_filled_is_refused() -> None:
    """Check: Withdrawal AND Deposit filled is refused, naming the row."""
    with pytest.raises(UploadError) as caught:
        _parse_checking_text(
            [
                '03/04/2026,Posted,DEBIT,,Test Shop,$1.00,,"$100.00"',
                '03/05/2026,Posted,DEBIT,,Test Shop,$1.00,$2.00,"$101.00"',
            ]
        )
    assert caught.value.row_number == 3


def test_neither_money_column_filled_is_refused() -> None:
    """Check: neither Withdrawal nor Deposit filled is refused, naming the row."""
    with pytest.raises(UploadError) as caught:
        _parse_checking_text(['03/04/2026,Posted,DEBIT,,Test Shop,,,"$100.00"'])
    assert caught.value.row_number == 2


def test_bad_amount_names_row_and_column() -> None:
    """Check: an unreadable Withdrawal names its row and column."""
    with pytest.raises(UploadError) as caught:
        _parse_checking_text(['03/04/2026,Posted,DEBIT,,Test Shop,abc,,"$100.00"'])
    assert caught.value.row_number == 2
    assert caught.value.column == "Withdrawal"


# --- dates and descriptions -------------------------------------------------


def test_date_is_month_day_year() -> None:
    """Check: "03/04/2026" is 4 March 2026 (US order: month first)."""
    rows = _parse_checking_text(["03/04/2026,Posted,DEBIT,,Test Shop,$1.00,,$9.00"])
    assert rows[0].txn_date == datetime.date(2026, 3, 4)


def test_bad_date_names_row_and_column() -> None:
    """Check: a two-digit year is not the Schwab format and is refused."""
    with pytest.raises(UploadError) as caught:
        _parse_checking_text(["03/04/26,Posted,DEBIT,,Test Shop,$1.00,,$9.00"])
    assert caught.value.row_number == 2
    assert caught.value.column == "Date"


def test_description_and_row_number_kept() -> None:
    """Check: the description is stored unchanged and the row number is kept."""
    rows = _parse_checking_text(
        ['03/04/2026,Posted,DEBIT,,"  Test Shop, Main St ",$1.00,,$9.00']
    )
    assert rows[0].description == "  Test Shop, Main St "
    assert rows[0].row_number == 2


# --- posted and pending rows ------------------------------------------------


def test_posted_status_is_posted() -> None:
    """Check: Status "Posted" gives `is_posted=True`."""
    rows = _parse_checking_text(["03/04/2026,Posted,DEBIT,,Test Shop,$1.00,,$9.00"])
    assert rows[0].is_posted is True


def test_posted_status_with_spaces_is_posted() -> None:
    """Check: spaces around "Posted" do not matter."""
    rows = _parse_checking_text(["03/04/2026, Posted ,DEBIT,,Test Shop,$1.00,,$9.00"])
    assert rows[0].is_posted is True


@pytest.mark.parametrize("status", ["Pending", ""])
def test_other_status_is_not_posted_but_still_parsed(status: str) -> None:
    """Check: any other Status gives `is_posted=False`, row fully parsed."""
    rows = _parse_checking_text([f"03/04/2026,{status},DEBIT,,Test Shop,$12.34,,$9.00"])
    assert rows[0].is_posted is False
    assert rows[0].amount_cents == -1234
    assert rows[0].txn_date == datetime.date(2026, 3, 4)
    assert rows[0].description == "Test Shop"


# ============================================================================
# Schwab brokerage format
# ============================================================================
#
# The brokerage tests use the same approach: invented rows under the real
# brokerage header, run through `parse_text`.
# The symbol is always "TEST" and the fund "Test Fund".

# The header line of a Schwab brokerage export, in the real column order.
BROKERAGE_HEADER = "Date,Action,Symbol,Description,Quantity,Price,Fees & Comm,Amount"


def _parse_brokerage_text(data_lines: list[str]) -> list[ParsedActivityRow]:
    """Build a Schwab brokerage file from data lines and parse every row.

    Args:
        data_lines: CSV lines that go under the header, one per row.

    Returns:
        The parsed rows, in file order.
    """
    text = BROKERAGE_HEADER + "\n" + "\n".join(data_lines) + "\n"
    return parse_text(text, SCHWAB_BROKERAGE)


def _brokerage_line(
    date: str = "03/04/2026",
    action: str = "Buy",
    symbol: str = "TEST",
    quantity: str = "10",
    price: str = "$1.00",
    fees: str = "",
    amount: str = "-$10.00",
) -> str:
    """Build one brokerage CSV line, changing only the cells a test cares about.

    Every cell is quoted, as Schwab does, so commas inside numbers such as
    "1,000" stay in one cell.

    Args:
        date: The Date cell.
        action: The Action cell.
        symbol: The Symbol cell.
        quantity: The Quantity cell.
        price: The Price cell.
        fees: The Fees & Comm cell.
        amount: The Amount cell.

    Returns:
        One CSV line with the description "Test Fund".
    """
    cells = [date, action, symbol, "Test Fund", quantity, price, fees, amount]
    quoted_cells = []
    for cell in cells:
        quoted_cells.append(f'"{cell}"')
    return ",".join(quoted_cells)


# --- the brokerage format description ---------------------------------------


def test_brokerage_format_key_label_and_kind() -> None:
    """Check: accounts are stored with this key, so it may never change."""
    assert SCHWAB_BROKERAGE.key == "schwab_brokerage"
    assert SCHWAB_BROKERAGE.label == "Schwab brokerage"
    assert SCHWAB_BROKERAGE.kind == INVESTMENT_KIND
    assert SCHWAB_BROKERAGE.parse_row is parse_brokerage_row


def test_brokerage_format_columns_match_the_header() -> None:
    """Check: the expected columns are exactly the Schwab brokerage header."""
    assert SCHWAB_BROKERAGE.columns == frozenset(BROKERAGE_HEADER.split(","))


# --- a whole row ------------------------------------------------------------


def test_buy_row_is_stored_exactly() -> None:
    """Check: a Buy of 10.5 at $123.4567 is stored exactly."""
    rows = _parse_brokerage_text(
        [_brokerage_line(quantity="10.5", price="$123.4567", amount="-$1,296.30")]
    )
    row = rows[0]
    assert row.row_number == 2
    assert row.activity_date == datetime.date(2026, 3, 4)
    assert row.as_of_date is None
    assert row.action == "Buy"
    assert row.symbol == "TEST"
    assert row.description == "Test Fund"
    assert row.quantity_ten_thousandths == 105000
    assert row.price_ten_thousandths == 1234567
    assert row.fees_cents is None
    assert row.amount_cents == -129630


def test_empty_amount_is_none_not_zero() -> None:
    """Check: an empty Amount is None, not 0."""
    rows = _parse_brokerage_text([_brokerage_line(action="Stock Split", amount="")])
    assert rows[0].amount_cents is None


def test_fees_are_cents() -> None:
    """Check: Fees & Comm "$4.95" becomes 495 cents."""
    rows = _parse_brokerage_text([_brokerage_line(fees="$4.95")])
    assert rows[0].fees_cents == 495


def test_empty_quantity_price_and_fees_are_none() -> None:
    """Check: empty Quantity, Price, and Fees & Comm become None."""
    rows = _parse_brokerage_text(
        [_brokerage_line(action="Cash Dividend", quantity="", price="", fees="")]
    )
    assert rows[0].quantity_ten_thousandths is None
    assert rows[0].price_ten_thousandths is None
    assert rows[0].fees_cents is None


def test_empty_symbol_is_empty_text() -> None:
    """Check: an empty Symbol is stored as "" (some cash rows have none)."""
    rows = _parse_brokerage_text([_brokerage_line(symbol="")])
    assert rows[0].symbol == ""


def test_unknown_action_is_accepted_as_written() -> None:
    """Check: an Action the app has never seen is stored, not refused."""
    rows = _parse_brokerage_text([_brokerage_line(action="Test Action")])
    assert rows[0].action == "Test Action"


# --- dates ------------------------------------------------------------------


def test_as_of_date_is_split_off() -> None:
    """Check: "03/04/2026 as of 03/02/2026" gives both dates."""
    rows = _parse_brokerage_text([_brokerage_line(date="03/04/2026 as of 03/02/2026")])
    assert rows[0].activity_date == datetime.date(2026, 3, 4)
    assert rows[0].as_of_date == datetime.date(2026, 3, 2)


def test_plain_date_has_no_as_of_date() -> None:
    """Check: a plain date gives `as_of_date=None`."""
    rows = _parse_brokerage_text([_brokerage_line(date="03/04/2026")])
    assert rows[0].activity_date == datetime.date(2026, 3, 4)
    assert rows[0].as_of_date is None


def test_bad_brokerage_date_names_row_and_column() -> None:
    """Check: an unreadable Date names its row and column."""
    with pytest.raises(UploadError) as caught:
        _parse_brokerage_text([_brokerage_line(date="not a date")])
    assert caught.value.row_number == 2
    assert caught.value.column == "Date"


def test_bad_as_of_date_names_row_and_column() -> None:
    """Check: an unreadable "as of" part is refused too, naming the cell."""
    with pytest.raises(UploadError) as caught:
        _parse_brokerage_text([_brokerage_line(date="03/04/2026 as of 03/99/2026")])
    assert caught.value.row_number == 2
    assert caught.value.column == "Date"


# --- quantities and prices --------------------------------------------------


@pytest.mark.parametrize(
    ("quantity_text", "expected_ten_thousandths"),
    [("-5", -50000), ("1,000", 10000000), ("0.0001", 1)],
)
def test_quantity_is_stored_exactly(
    quantity_text: str, expected_ten_thousandths: int
) -> None:
    """Check: negative, comma, and 4-decimal quantities are stored exactly."""
    rows = _parse_brokerage_text([_brokerage_line(quantity=quantity_text)])
    assert rows[0].quantity_ten_thousandths == expected_ten_thousandths


def test_too_precise_quantity_is_refused() -> None:
    """Check: Quantity "0.00001" is refused (not rounded), naming the cell."""
    with pytest.raises(UploadError) as caught:
        _parse_brokerage_text([_brokerage_line(quantity="0.00001")])
    assert caught.value.row_number == 2
    assert caught.value.column == "Quantity"


def test_too_precise_price_is_refused() -> None:
    """Check: Price "$1.23456" is refused (not rounded), naming the cell."""
    with pytest.raises(UploadError) as caught:
        _parse_brokerage_text([_brokerage_line(price="$1.23456")])
    assert caught.value.row_number == 2
    assert caught.value.column == "Price"


def test_bad_amount_in_brokerage_names_row_and_column() -> None:
    """Check: an Amount with three decimals is refused, naming the cell."""
    with pytest.raises(UploadError) as caught:
        _parse_brokerage_text([_brokerage_line(amount="$1.234")])
    assert caught.value.row_number == 2
    assert caught.value.column == "Amount"
