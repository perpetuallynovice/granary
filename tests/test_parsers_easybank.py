"""Tests for the easybank card parser (`finance/parsers/easybank.py`).

Every value here is invented. Only the LAYOUT (the 15 German column names and
the way dates, amounts, and statuses are written) copies the real export.
"""

import csv
import datetime
import io
import unicodedata

import pytest

from finance.parsers import get_format
from finance.parsers.common import (
    BANK_KIND,
    CREDIT_CARD,
    ParsedBankRow,
    UploadError,
    parse_text,
    read_rows,
)
from finance.parsers.easybank import EASYBANK_CARD, parse_card_row

# The header as the file writes it: `Buchungsdatum` appears twice.
HEADER_NAMES = [
    "Referenznummer",
    "Buchungsdatum",
    "Buchungsdatum",
    "Betrag",
    "Beschreibung",
    "Typ",
    "Status",
    "Kartennummer",
    "Originalbetrag",
    "Mögliche Zahlpläne",
    "Land",
    "Karteninhaber",
    "Kartennetzwerk",
    "Kontaktlose Bezahlung",
    "Details",
]
HEADER_TEXT = ",".join(HEADER_NAMES)

BASE_REFERENCE = "12345678901234567890123"
NON_BREAKING_SPACE = " "


def base_row() -> dict[str, str]:
    """Return an ordinary purchase, keyed the way `read_rows` keys it."""
    return {
        "Referenznummer": BASE_REFERENCE,
        "Buchungsdatum": "03.02.2026",
        "Buchungsdatum #2": "05.02.2026",
        "Betrag": "-12,34 €",
        "Beschreibung": "TEST CAFE",
        "Typ": "Belastung",
        "Status": "abgerechnet",
        "Kartennummer": "1111 **** **** 2222",
        "Originalbetrag": "",
        "Mögliche Zahlpläne": "Nein",
        "Land": "AT",
        "Karteninhaber": "TEST PERSON",
        "Kartennetzwerk": "Visa",
        "Kontaktlose Bezahlung": "Ja",
        "Details": "TEST CAFE WIEN AT",
    }


def row_with(changes: dict[str, str]) -> dict[str, str]:
    """Return the base row with some cells replaced."""
    row = base_row()
    row.update(changes)
    return row


def parse(changes: dict[str, str]) -> ParsedBankRow:
    """Parse the base row with `changes` applied, as file line 2."""
    return parse_card_row(row_with(changes), 2)


def csv_line(row: dict[str, str], names: list[str]) -> str:
    """Write a row as one CSV line, cells in the order of `names`.

    `names` is the header as written in the file, so the second
    `Buchungsdatum` in it is matched to the `Buchungsdatum #2` cell.
    """
    cells = []
    date_copies_seen = 0
    for name in names:
        if name == "Buchungsdatum":
            date_copies_seen += 1
            if date_copies_seen == 2:
                cells.append(row["Buchungsdatum #2"])
                continue
        cells.append(row[name])
    # The amount contains a comma (`-12,34 €`), so cells must be quoted the
    # way the real export quotes them. `csv.writer` does that.
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="").writerow(cells)
    return buffer.getvalue()


def csv_text(rows: list[dict[str, str]]) -> str:
    """Join rows into CSV text with Windows line endings."""
    lines = [HEADER_TEXT]
    for row in rows:
        lines.append(csv_line(row, HEADER_NAMES))
    return "\r\n".join(lines) + "\r\n"


# --- parse_card_row: good rows (P1 to P14) ----------------------------------


def test_p1_base_row() -> None:
    """Check: purchase date, cents, text, posted, and the bank reference."""
    parsed = parse({})
    assert parsed.txn_date == datetime.date(2026, 2, 3)
    assert parsed.amount_cents == -1234
    assert parsed.description == "TEST CAFE WIEN AT"
    assert parsed.is_posted is True
    assert parsed.bank_reference == BASE_REFERENCE
    assert parsed.row_number == 2


def test_easybank_rows_have_no_bank_category() -> None:
    """Easybank gives no category, so none is invented."""
    assert parse({}).bank_category == ""


def test_p2_card_payment_is_money_in() -> None:
    """Check: a card payment (no card number) is positive cents."""
    parsed = parse({"Betrag": "+250,00 €", "Typ": "Gutschrift", "Kartennummer": ""})
    assert parsed.amount_cents == 25000


def test_p3_refund_is_money_in() -> None:
    """Check: a refund is positive cents."""
    parsed = parse({"Betrag": "+8,50 €", "Typ": "Gutschrift"})
    assert parsed.amount_cents == 850


@pytest.mark.parametrize(
    ("amount_text", "expected_cents"),
    [
        ("-1.234,56 €", -123456),  # P4 thousands mark and comma decimals
        ("-1.234 €", -123400),  # P5 thousands mark, no decimals
        ("-0,01 €", -1),  # P6 one cent
        ("-12,34" + NON_BREAKING_SPACE + "€", -1234),  # P14 non-breaking space
        ("-1.234.567,89 €", -123456789),  # two thousands marks
        ("-5 €", -500),  # whole euros
    ],
)
def test_amount_text_shapes(amount_text: str, expected_cents: int) -> None:
    """Check P4-P6, P14: German amount text becomes exact signed cents."""
    assert parse({"Betrag": amount_text}).amount_cents == expected_cents


def test_p7_foreign_row_uses_betrag() -> None:
    """Check: a foreign purchase stores the euro `Betrag`, not the original."""
    parsed = parse({"Betrag": "-30,12 €", "Originalbetrag": "-55,00 NZD"})
    assert parsed.amount_cents == -3012


def test_p8_not_yet_settled_counts_as_posted() -> None:
    """Check: `noch nicht abgerechnet` is stored like a settled row."""
    assert parse({"Status": "noch nicht abgerechnet"}).is_posted is True


def test_p9_pending_row_is_parsed_but_not_posted() -> None:
    """Check: `vorgemerkt` parses fully with `is_posted` False."""
    parsed = parse(
        {
            "Status": "vorgemerkt",
            "Buchungsdatum #2": "",
            "Referenznummer": "123456789",
        }
    )
    assert parsed.is_posted is False
    assert parsed.txn_date == datetime.date(2026, 2, 3)
    assert parsed.amount_cents == -1234
    assert parsed.bank_reference == "123456789"


def test_p10_empty_details_falls_back_to_beschreibung() -> None:
    """Check: an empty `Details` uses `Beschreibung`."""
    assert parse({"Details": ""}).description == "TEST CAFE"


def test_p11_outer_spaces_are_trimmed() -> None:
    """Check: spaces around the description are removed."""
    parsed = parse({"Details": "  TEST CAFE WIEN AT  "})
    assert parsed.description == "TEST CAFE WIEN AT"


def test_p12_purchase_date_wins_over_posting_date() -> None:
    """Check: the first date is used even if the second is earlier."""
    parsed = parse({"Buchungsdatum #2": "01.02.2026"})
    assert parsed.txn_date == datetime.date(2026, 2, 3)


def test_p13_letters_and_digits_reference_is_kept() -> None:
    """Check: a reference with letters keeps its exact text."""
    parsed = parse({"Referenznummer": "ABCDE123456789AB123456C"})
    assert parsed.bank_reference == "ABCDE123456789AB123456C"


def test_zero_amount_with_matching_sign_is_accepted() -> None:
    """Check: `-0,00 €` on a Belastung and `+0,00 €` on a Gutschrift are fine."""
    assert parse({"Betrag": "-0,00 €"}).amount_cents == 0
    assert parse({"Betrag": "+0,00 €", "Typ": "Gutschrift"}).amount_cents == 0


def test_unread_posting_date_is_never_checked() -> None:
    """Check: garbage in the unread posting date does not matter."""
    assert parse({"Buchungsdatum #2": "not a date"}).amount_cents == -1234


# --- parse_card_row: refused rows (E1 to E15) -------------------------------


@pytest.mark.parametrize(
    ("changes", "column"),
    [
        ({"Buchungsdatum": "31.02.2026"}, "Buchungsdatum"),  # E1
        ({"Buchungsdatum": "2026-02-03"}, "Buchungsdatum"),  # E2
        ({"Betrag": "12,34 €"}, "Betrag"),  # E3 no sign
        ({"Betrag": "-12.34 €"}, "Betrag"),  # E4 dot decimals
        ({"Betrag": "-12,3 €"}, "Betrag"),  # E5 one decimal
        ({"Betrag": "-1.23,45 €"}, "Betrag"),  # E6 bad grouping
        ({"Betrag": "-12,34 USD"}, "Betrag"),  # E7 other currency
        ({"Betrag": ""}, "Betrag"),  # E8 empty
        ({"Betrag": "+12,34 €", "Typ": "Belastung"}, "Betrag"),  # E9
        ({"Betrag": "-12,34 €", "Typ": "Gutschrift"}, "Betrag"),  # E10
        ({"Typ": "Storno"}, "Typ"),  # E11
        ({"Status": "storniert"}, "Status"),  # E12
        ({"Referenznummer": ""}, "Referenznummer"),  # E13
        ({"Referenznummer": "1.23457E+22"}, "Referenznummer"),  # E14
        # E15: pending rows are checked too.
        ({"Status": "vorgemerkt", "Buchungsdatum": "31.02.2026"}, "Buchungsdatum"),
    ],
)
def test_refused_rows_name_row_and_column(changes: dict[str, str], column: str) -> None:
    """Check: the error names row 7 and the column, never the cell text."""
    row = row_with(changes)
    bad_text = row[column]
    with pytest.raises(UploadError) as caught:
        parse_card_row(row, 7)
    assert caught.value.row_number == 7
    assert caught.value.column == column
    # The message must not repeat the cell's contents.
    if bad_text:
        assert bad_text not in str(caught.value)


# --- whole file and registry ------------------------------------------------


def test_f1_header_only_gives_no_rows() -> None:
    """Check: a header and no data gives an empty list."""
    assert parse_text(HEADER_TEXT + "\n", EASYBANK_CARD) == []


def test_f2_columns_in_another_order_are_accepted() -> None:
    """Check: other columns may move; the two dates keep their order."""
    # Move Referenznummer from the front to the back.
    names = HEADER_NAMES[1:] + [HEADER_NAMES[0]]
    text = ",".join(names) + "\n" + csv_line(base_row(), names) + "\n"
    parsed = parse_text(text, EASYBANK_CARD)
    assert len(parsed) == 1
    assert parsed[0].txn_date == datetime.date(2026, 2, 3)
    assert parsed[0].bank_reference == BASE_REFERENCE


def test_f3_one_date_column_is_refused() -> None:
    """Check: a header with a single `Buchungsdatum` is refused at row 1."""
    names = list(HEADER_NAMES)
    names.remove("Buchungsdatum")
    with pytest.raises(UploadError) as caught:
        read_rows(",".join(names) + "\n", EASYBANK_CARD)
    assert caught.value.row_number == 1
    assert "Buchungsdatum #2" in str(caught.value)


def test_f4_three_date_columns_are_refused() -> None:
    """Check: a third `Buchungsdatum` is named as unexpected."""
    with pytest.raises(UploadError) as caught:
        read_rows(HEADER_TEXT + ",Buchungsdatum\n", EASYBANK_CARD)
    assert caught.value.row_number == 1
    assert "Buchungsdatum #3" in str(caught.value)


def test_f5_capital_one_header_is_refused() -> None:
    """Check: another bank's header names this format and the differences."""
    capital_one_header = (
        "Transaction Date,Posted Date,Card No.,Description,Category,Debit,Credit"
    )
    with pytest.raises(UploadError) as caught:
        read_rows(capital_one_header + "\n", EASYBANK_CARD)
    message = str(caught.value)
    assert "easybank credit card" in message
    assert "missing columns" in message
    assert "unexpected columns" in message


def test_f6_decomposed_header_name_is_accepted() -> None:
    """Check: `Mögliche Zahlpläne` with separate accent marks still matches."""
    decomposed = unicodedata.normalize("NFD", "Mögliche Zahlpläne")
    header = HEADER_TEXT.replace("Mögliche Zahlpläne", decomposed)
    assert header != HEADER_TEXT
    assert parse_text(header + "\n", EASYBANK_CARD) == []


def test_f7_extra_filled_cell_is_refused() -> None:
    """Check: a data line with 16 filled cells is refused with its row number."""
    line = csv_line(base_row(), HEADER_NAMES) + ",extra"
    with pytest.raises(UploadError) as caught:
        parse_text(HEADER_TEXT + "\n" + line + "\n", EASYBANK_CARD)
    assert caught.value.row_number == 2


def test_f8_windows_line_endings_and_outer_spaces() -> None:
    """Check: Windows line endings and outer spaces are accepted and trimmed."""
    padded = row_with({"Details": "  TEST CAFE WIEN AT  ", "Betrag": " -12,34 € "})
    parsed = parse_text(csv_text([padded]), EASYBANK_CARD)
    assert parsed[0].description == "TEST CAFE WIEN AT"
    assert parsed[0].amount_cents == -1234


def test_r1_registry_lists_the_format() -> None:
    """Check: the registry finds it; it is a bank format for credit cards."""
    export_format = get_format("easybank_card")
    assert export_format is EASYBANK_CARD
    assert export_format.kind == BANK_KIND
    assert export_format.suggested_account_type == CREDIT_CARD
