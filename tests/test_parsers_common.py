"""Tests for the shared parser pieces in `finance/parsers/common.py`.

All CSV text here is invented. The tiny `TEST_FORMAT` below has just two
columns so the tests can focus on reading and checking, not on any one bank.
"""

import datetime
import unicodedata

import pytest

from finance.parsers.capital_one import CAPITAL_ONE_360_CHECKING, CAPITAL_ONE_CARD
from finance.parsers.common import (
    BANK_KIND,
    COMMA,
    SEMICOLON,
    ExportFormat,
    ParsedBankRow,
    UploadError,
    decode_csv_bytes,
    parse_date,
    parse_money_cell,
    parse_text,
    pick_exactly_one,
    read_rows,
    signed_amount_from_pair,
)
from finance.parsers.easybank import EASYBANK_CARD
from finance.parsers.schwab import SCHWAB_BROKERAGE, SCHWAB_CHECKING

US_DATE_PATTERNS = ("%m/%d/%Y",)


def _dummy_parse_row(row: dict[str, str], row_number: int) -> ParsedBankRow:
    """Stand-in for a real format's row function; never called by `read_rows`."""
    return ParsedBankRow(
        row_number=row_number,
        txn_date=datetime.date(2026, 1, 1),
        amount_cents=0,
        description=row["Date"],
        is_posted=True,
    )


TEST_FORMAT = ExportFormat(
    key="test_format",
    label="Test format",
    columns=frozenset({"Date", "Amount"}),
    kind=BANK_KIND,
    parse_row=_dummy_parse_row,
    suggested_account_type=None,
)


# --- header cleaning: repeated names and Unicode form ----------------------

# A tiny layout with a repeated column, like easybank's two Buchungsdatum.
REPEATED_FORMAT = ExportFormat(
    key="repeated_format",
    label="Repeated format",
    columns=frozenset({"Date", "Date #2", "Date #3", "Amount"}),
    kind=BANK_KIND,
    parse_row=_dummy_parse_row,
    suggested_account_type=None,
)


def test_repeated_header_name_gets_a_position_label() -> None:
    """Check: the second copy of a name is called "<name> #2" and keeps its cells."""
    text = "Date,Date,Amount\n01.01.2026,02.01.2026,1.00\n"
    two_date_format = ExportFormat(
        key="two_dates",
        label="Two dates",
        columns=frozenset({"Date", "Date #2", "Amount"}),
        kind=BANK_KIND,
        parse_row=_dummy_parse_row,
        suggested_account_type=None,
    )
    rows = read_rows(text, two_date_format)
    assert rows == [
        (2, {"Date": "01.01.2026", "Date #2": "02.01.2026", "Amount": "1.00"})
    ]


def test_three_copies_are_labelled_two_and_three() -> None:
    """Check: three copies of a name become Date, Date #2 and Date #3."""
    text = "Date,Date,Date,Amount\n1,2,3,4\n"
    rows = read_rows(text, REPEATED_FORMAT)
    assert rows == [(2, {"Date": "1", "Date #2": "2", "Date #3": "3", "Amount": "4"})]


def test_decomposed_unicode_header_matches_composed_name() -> None:
    """Check: "ö" written as "o" plus a separate dots mark still matches "ö"."""
    composed_name = "Mögliche Zahlpläne"
    decomposed_name = unicodedata.normalize("NFD", composed_name)
    assert decomposed_name != composed_name
    german_format = ExportFormat(
        key="german",
        label="German",
        columns=frozenset({composed_name, "Amount"}),
        kind=BANK_KIND,
        parse_row=_dummy_parse_row,
        suggested_account_type=None,
    )
    rows = read_rows(f"{decomposed_name},Amount\nx,1.00\n", german_format)
    assert rows == [(2, {composed_name: "x", "Amount": "1.00"})]


def test_card_header_with_repeated_name_is_refused() -> None:
    """Check: a repeated column in an old format is now refused."""
    header = (
        "Transaction Date,Posted Date,Card No.,Description,Category,Debit,Debit,Credit"
    )
    with pytest.raises(UploadError) as caught:
        read_rows(header + "\n", CAPITAL_ONE_CARD)
    assert caught.value.row_number == 1
    assert "Debit #2" in str(caught.value)


# --- decode_csv_bytes -------------------------------------------------------


def test_decode_plain_utf8() -> None:
    """Check: plain UTF-8 bytes decode unchanged."""
    assert decode_csv_bytes("Café Test\n".encode()) == "Café Test\n"


def test_decode_utf8_with_byte_order_mark() -> None:
    """Check: a UTF-8 byte-order mark is removed, not left in the text."""
    text = decode_csv_bytes("﻿Date,Amount\n".encode())
    assert text == "Date,Amount\n"
    assert "﻿" not in text


def test_decode_windows_1252() -> None:
    """Check: Windows-1252 bytes (not valid UTF-8) fall back correctly."""
    assert decode_csv_bytes("Caf\xe9 Test".encode("cp1252")) == "Café Test"


def test_decode_refuses_unreadable_bytes() -> None:
    """Check: 0x81 is invalid UTF-8 and undefined in cp1252, so it is refused."""
    with pytest.raises(UploadError):
        decode_csv_bytes(b"Date,Amount\n\x81\n")


# --- read_rows --------------------------------------------------------------


def test_read_rows_any_column_order() -> None:
    """Check: columns may come in any order."""
    rows = read_rows("Amount,Date\n1.00,03/04/2026\n", TEST_FORMAT)
    assert rows == [(2, {"Amount": "1.00", "Date": "03/04/2026"})]


def test_read_rows_trims_header_names() -> None:
    """Check: spaces around header names are ignored."""
    rows = read_rows(" Date , Amount \n03/04/2026,1.00\n", TEST_FORMAT)
    assert rows == [(2, {"Date": "03/04/2026", "Amount": "1.00"})]


def test_read_rows_ignores_empty_trailing_columns() -> None:
    """Check: a trailing comma (empty last column) is ignored."""
    rows = read_rows("Date,Amount,\n03/04/2026,1.00,\n", TEST_FORMAT)
    assert rows == [(2, {"Date": "03/04/2026", "Amount": "1.00"})]


def test_read_rows_refuses_filled_cell_past_header() -> None:
    """Check: a row with more filled cells than columns is refused, not cut."""
    with pytest.raises(UploadError) as caught:
        read_rows("Date,Amount\n03/04/2026,1.00,Test extra\n", TEST_FORMAT)
    assert caught.value.row_number == 2


def test_read_rows_skips_blank_lines_but_keeps_line_numbers() -> None:
    """Check: blank lines are skipped; row numbers still follow file lines."""
    text = "Date,Amount\n\n03/04/2026,1.00\n,\n03/05/2026,2.00\n\n"
    rows = read_rows(text, TEST_FORMAT)
    assert [row_number for row_number, _ in rows] == [3, 5]


def test_read_rows_values_are_text() -> None:
    """Check: every value is a `str`, never converted to a number."""
    rows = read_rows("Date,Amount\n03/04/2026,12.30\n", TEST_FORMAT)
    for _, row in rows:
        for value in row.values():
            assert isinstance(value, str)
    assert rows[0][1]["Amount"] == "12.30"


def test_read_rows_refuses_missing_column() -> None:
    """Check: a missing column is named in the message with the format label."""
    with pytest.raises(UploadError) as caught:
        read_rows("Date\n03/04/2026\n", TEST_FORMAT)
    message = str(caught.value)
    assert "Test format" in message
    assert "Amount" in message


def test_read_rows_refuses_unexpected_column() -> None:
    """Check: an unexpected column is named, along with the missing one."""
    with pytest.raises(UploadError) as caught:
        read_rows("Date,Total\n03/04/2026,1.00\n", TEST_FORMAT)
    message = str(caught.value)
    assert "Test format" in message
    assert "Amount" in message
    assert "Total" in message


@pytest.mark.parametrize("text", ["", "\n\n"])
def test_read_rows_refuses_empty_text(text: str) -> None:
    """Check: a file with no header at all is refused."""
    with pytest.raises(UploadError):
        read_rows(text, TEST_FORMAT)


# --- parse_date -------------------------------------------------------------


def test_parse_date_accepts_matching_pattern() -> None:
    """Check: a date in the expected pattern becomes a `datetime.date`."""
    parsed = parse_date("03/04/2026", US_DATE_PATTERNS, 2, "Date")
    assert parsed == datetime.date(2026, 3, 4)


@pytest.mark.parametrize("bad_text", ["02/30/2026", "2026-03-04"])
def test_parse_date_refuses_bad_dates(bad_text: str) -> None:
    """Check: an impossible date or a wrong pattern is refused with details."""
    with pytest.raises(UploadError) as caught:
        parse_date(bad_text, US_DATE_PATTERNS, 7, "Date")
    assert caught.value.row_number == 7
    assert caught.value.column == "Date"
    assert caught.value.bad_value == bad_text


# --- parse_money_cell -------------------------------------------------------


def test_parse_money_cell_reads_cents() -> None:
    """Check: money text becomes whole cents."""
    assert parse_money_cell("$1,234.56", 2, "Amount") == 123456


def test_parse_money_cell_other_decimal_places() -> None:
    """Check: four decimal places give ten-thousandths."""
    assert parse_money_cell("10.5", 2, "Quantity", decimal_places=4) == 105000


@pytest.mark.parametrize("bad_text", ["abc", "1.234", ""])
def test_parse_money_cell_refuses_bad_text(bad_text: str) -> None:
    """Check: unreadable or over-precise text names the row and column."""
    with pytest.raises(UploadError) as caught:
        parse_money_cell(bad_text, 4, "Amount")
    assert caught.value.row_number == 4
    assert caught.value.column == "Amount"
    assert caught.value.bad_value == bad_text


# --- pick_exactly_one -------------------------------------------------------


def test_pick_exactly_one_first_filled() -> None:
    """Check: only the first column filled returns that column."""
    row = {"Debit": " 12.34 ", "Credit": ""}
    assert pick_exactly_one(row, "Debit", "Credit", 2) == ("Debit", "12.34")


def test_pick_exactly_one_second_filled() -> None:
    """Check: only the second column filled returns that column."""
    row = {"Debit": "", "Credit": "50.00"}
    assert pick_exactly_one(row, "Debit", "Credit", 2) == ("Credit", "50.00")


@pytest.mark.parametrize(
    "row",
    [
        {"Debit": "1.00", "Credit": "2.00"},
        {"Debit": "", "Credit": ""},
        {"Debit": "   ", "Credit": " "},
    ],
)
def test_pick_exactly_one_refuses_both_or_neither(row: dict[str, str]) -> None:
    """Check: both filled, or neither (spaces count as empty), is refused."""
    with pytest.raises(UploadError) as caught:
        pick_exactly_one(row, "Debit", "Credit", 9)
    assert caught.value.row_number == 9
    assert caught.value.column is None
    assert caught.value.bad_value is None
    assert "Debit" in str(caught.value)
    assert "Credit" in str(caught.value)


def test_pick_exactly_one_whitespace_counts_as_empty() -> None:
    """Check: a cell of only spaces is treated as empty."""
    row = {"Debit": "  ", "Credit": "5.00"}
    assert pick_exactly_one(row, "Debit", "Credit", 2) == ("Credit", "5.00")


# --- signed_amount_from_pair -------------------------------------------------


@pytest.mark.parametrize(
    ("row", "expected_cents"),
    [
        ({"Debit": "12.34", "Credit": ""}, -1234),
        ({"Debit": "", "Credit": "50.00"}, 5000),
        # The file's own sign is kept: a negative money-out is money in.
        ({"Debit": "-5.00", "Credit": ""}, 500),
    ],
)
def test_signed_amount_from_pair(row: dict[str, str], expected_cents: int) -> None:
    """Check: money out is negative, money in positive, the file's sign kept."""
    assert signed_amount_from_pair(row, "Debit", "Credit", 2) == expected_cents


# --- UploadError ------------------------------------------------------------


def test_upload_error_is_value_error() -> None:
    """Check: callers that catch `ValueError` also catch `UploadError`."""
    assert issubclass(UploadError, ValueError)


def test_upload_error_text_never_contains_bad_value() -> None:
    """Check: `str(error)` names row and column but hides the cell."""
    error = UploadError(
        "not a valid date",
        row_number=12,
        column="Posted Date",
        bad_value="SECRET-CELL-TEXT",
    )
    text = str(error)
    assert "12" in text
    assert "Posted Date" in text
    assert "SECRET-CELL-TEXT" not in text
    assert error.bad_value == "SECRET-CELL-TEXT"
    assert error.message == "not a valid date"


# --- cell separator, rows left out, and the wrong-separator hint ------------

SEMICOLON_FORMAT = ExportFormat(
    key="semicolon_format",
    label="Semicolon format",
    columns=frozenset({"A", "B"}),
    kind=BANK_KIND,
    parse_row=_dummy_parse_row,
    suggested_account_type=None,
    cell_separator=SEMICOLON,
)

THREE_COLUMN_COMMA_FORMAT = ExportFormat(
    key="three_column_comma_format",
    label="Three column format",
    columns=frozenset({"A", "B", "C"}),
    kind=BANK_KIND,
    parse_row=_dummy_parse_row,
    suggested_account_type=None,
)

THREE_COLUMN_SEMICOLON_FORMAT = ExportFormat(
    key="three_column_semicolon_format",
    label="Three column format",
    columns=frozenset({"A", "B", "C"}),
    kind=BANK_KIND,
    parse_row=_dummy_parse_row,
    suggested_account_type=None,
    cell_separator=SEMICOLON,
)


def test_semicolon_format_reads_quoted_cells_and_keeps_inner_commas() -> None:
    """Check: a semicolon format splits on `;` and keeps `x, y` whole."""
    text = '"A";"B"\n"1";"x, y"'
    rows = read_rows(text, SEMICOLON_FORMAT)
    assert rows == [(2, {"A": "1", "B": "x, y"})]


def test_every_existing_format_uses_commas() -> None:
    """Check: adding the separator field changed no existing format."""
    existing_formats = [
        CAPITAL_ONE_360_CHECKING,
        CAPITAL_ONE_CARD,
        SCHWAB_CHECKING,
        SCHWAB_BROKERAGE,
        EASYBANK_CARD,
    ]
    for export_format in existing_formats:
        assert export_format.cell_separator == COMMA


def test_parse_text_leaves_out_rows_that_return_none() -> None:
    """Check: a row function may return None; that row is left out."""

    def skip_second_row(row: dict[str, str], row_number: int) -> ParsedBankRow | None:
        if row_number == 3:
            return None
        return _dummy_parse_row(row, row_number)

    skipping_format = ExportFormat(
        key="skipping_format",
        label="Skipping format",
        columns=frozenset({"Date", "Amount"}),
        kind=BANK_KIND,
        parse_row=skip_second_row,
        suggested_account_type=None,
    )
    text = "Date,Amount\nfirst,1\nsecond,2\nthird,3\n"
    parsed_rows = parse_text(text, skipping_format)
    assert [parsed.description for parsed in parsed_rows] == ["first", "third"]


def test_comma_format_given_semicolon_header_gets_a_hint() -> None:
    """Check: a one-column header is explained, not listed as a column."""
    with pytest.raises(UploadError) as caught:
        parse_text('"A";"B";"C"\n', THREE_COLUMN_COMMA_FORMAT)
    message = str(caught.value)
    assert "row 1" in message
    assert "Three column format" in message
    assert "missing columns: A, B, C" in message
    assert "probably separates cells with ';'" in message
    assert "this format uses ','" in message
    assert "A;B;C" not in message
    assert "unexpected" not in message


def test_semicolon_format_given_comma_header_gets_a_hint() -> None:
    """Check: the same hint with the two separators swapped."""
    with pytest.raises(UploadError) as caught:
        parse_text("A,B,C\n", THREE_COLUMN_SEMICOLON_FORMAT)
    message = str(caught.value)
    assert "probably separates cells with ','" in message
    assert "this format uses ';'" in message
    assert "A,B,C" not in message


def test_real_wrong_header_keeps_the_old_message() -> None:
    """Check: a multi-column wrong header gets no separator hint."""
    with pytest.raises(UploadError) as caught:
        parse_text("A,B,X\n", THREE_COLUMN_COMMA_FORMAT)
    message = str(caught.value)
    assert "missing columns: C" in message
    assert "unexpected columns: X" in message
    assert "probably separates" not in message
