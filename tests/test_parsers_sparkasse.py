"""Tests for the Sparkasse checking parser (`finance/parsers/sparkasse.py`).

Every value here is invented. Only the LAYOUT (the 17 German column names and
the way dates, amounts and card notes are written) copies the real export.

The short names of the tests say what they are about:
P = one good row, E = one refused row, F = whole file, R = registry.
"""

import datetime

import pytest
from conftest import (
    SPARKASSE_CHECKING_HEADER,
    sparkasse_checking_file,
    sparkasse_row,
)

from finance import recurring
from finance.parsers import get_format
from finance.parsers.common import (
    BANK_KIND,
    CHECKING,
    SEMICOLON,
    ParsedBankRow,
    UploadError,
    decode_csv_bytes,
    parse_text,
)
from finance.parsers.sparkasse import (
    PENDING_PLACEHOLDER_DATE,
    SPARKASSE_CHECKING,
    parse_checking_row,
)

PAYEE = "Beguenstigter/Zahlungspflichtiger"
CARD_NOTE = "2026-02-01T14:32 Debitk.12 2028-12"
PAYPAL_PAYEE = "PayPal Europe"
ROW_NUMBER = 7


def parse_one(**changes: str) -> ParsedBankRow:
    """Parse the base row with some cells changed; it must return a row."""
    row = sparkasse_row(**changes)
    parsed = parse_checking_row(row, ROW_NUMBER)
    assert isinstance(parsed, ParsedBankRow)
    return parsed


def parse_card(**changes: str) -> ParsedBankRow:
    """Parse a card purchase row (P5) with some cells changed."""
    card_cells = {
        "Buchungstext": "KARTENZAHLUNG",
        "Verwendungszweck": CARD_NOTE,
        PAYEE: "Corner Bakery",
    }
    card_cells.update(changes)
    return parse_one(**card_cells)


# --- P: good rows -----------------------------------------------------------


def test_p1_base_row() -> None:
    """Check: date, signed cents, joined description, bank category."""
    parsed = parse_one()
    assert parsed.row_number == ROW_NUMBER
    assert parsed.txn_date == datetime.date(2026, 2, 4)
    assert parsed.amount_cents == -1234
    assert parsed.description == "Example Mobile GmbH / Example Mobile invoice 0226"
    assert parsed.is_posted is True
    assert parsed.bank_category == "FOLGELASTSCHRIFT"
    assert parsed.bank_reference == ""


def test_p2_money_in_has_no_sign() -> None:
    """Check: an amount without a minus is money in."""
    parsed = parse_one(Betrag="250,00", Buchungstext="GUTSCHRIFT UEBERWEISUNG")
    assert parsed.amount_cents == 25000


def test_p3_thousands_dot() -> None:
    """Check: the dot between thousands is dropped."""
    assert parse_one(Betrag="-1.234,56").amount_cents == -123456


def test_p4_odd_cent() -> None:
    """Check: one cent stays exactly one cent."""
    assert parse_one(Betrag="-0,01").amount_cents == -1


@pytest.mark.parametrize(
    "payment_type",
    [
        "KARTENZAHLUNG",
        "DIGITALE KARTE (APPLE PAY)",
        "DIG. KARTE (APPLE PAY)",
        "E-COM (APPLE PAY)",
        # A name the app does not know: the purchase time in the note decides.
        "SOME OTHER CARD WORD",
    ],
)
def test_p5_to_p7_card_rows_use_the_purchase_date(payment_type: str) -> None:
    """Check: every card payment reads the date from the note."""
    parsed = parse_card(Buchungstext=payment_type)
    assert parsed.booked_on == datetime.date(2026, 2, 4)
    assert parsed.txn_date == datetime.date(2026, 2, 1)
    assert parsed.bank_category == payment_type
    assert parsed.description == f"Corner Bakery / {CARD_NOTE}"


def test_p8_purchase_date_in_the_previous_month() -> None:
    """Check: the note's date wins even when the booking is a month later."""
    parsed = parse_card(
        Buchungstag="02.03.26", Verwendungszweck="2026-02-27T22:10 Debitk.12 2028-12"
    )
    assert parsed.txn_date == datetime.date(2026, 2, 27)


def test_p9_paypal_shop_goes_first() -> None:
    """Check: the shop after the phrase leads, so the memory key is the shop."""
    note = "1234/PP.5678.PP/. Example Shop, Ihr Einkauf bei Example Shop"
    parsed = parse_one(**{PAYEE: PAYPAL_PAYEE, "Verwendungszweck": note})
    assert parsed.description == f"Example Shop / PayPal Europe / {note}"
    assert recurring.merchant_key(parsed.description) == "EXAMPLE SHOP"


def test_p10_paypal_phrase_with_nothing_after_it() -> None:
    """Check: no shop name means no shop part."""
    note = "1234/PP.5678.PP/. , Ihr Einkauf bei"
    parsed = parse_one(**{PAYEE: PAYPAL_PAYEE, "Verwendungszweck": note})
    assert parsed.description == f"PayPal Europe / {note}"


def test_p11_paypal_without_the_phrase() -> None:
    """Check: without the phrase the description is payee / note."""
    note = "1234/PP.5678.PP/. Example Shop"
    parsed = parse_one(**{PAYEE: PAYPAL_PAYEE, "Verwendungszweck": note})
    assert parsed.description == f"PayPal Europe / {note}"


def test_p12_fee_row_with_empty_payee() -> None:
    """Check: an empty payee leaves only the note."""
    parsed = parse_one(
        **{
            PAYEE: "",
            "Verwendungszweck": "Entgelt fuer Kontofuehrung",
            "Buchungstext": "ENTGELTABSCHLUSS",
        }
    )
    assert parsed.description == "Entgelt fuer Kontofuehrung"


def test_p13_empty_note() -> None:
    """Check: an empty note leaves only the payee."""
    assert parse_one(Verwendungszweck="").description == "Example Mobile GmbH"


def test_p14_umlauts_kept_and_outer_spaces_trimmed() -> None:
    """Check: `Bäckerei Müller` keeps its umlauts, spaces are removed."""
    parsed = parse_one(**{PAYEE: "  Bäckerei Müller  "})
    assert parsed.description == "Bäckerei Müller / Example Mobile invoice 0226"


def test_p15_value_date_is_ignored() -> None:
    """Check: `Valutadatum` never changes the date."""
    assert parse_one(Valutadatum="01.01.26").txn_date == datetime.date(2026, 2, 4)


@pytest.mark.parametrize(
    "note",
    [
        "Invented policy 7",
        "paid 2026-02-01T14:32",  # not at the start
        "2026-02-05T10:00 x",  # after the booking
        "2026-01-03T10:00 x",  # 32 days before it
        "2026-02-30T10:00 x",  # no such day
    ],
)
def test_p16_other_rows_use_the_booking_date(note: str) -> None:
    """Check: no purchase time, or one not to be believed on such a row."""
    parsed = parse_one(Buchungstext="FOLGELASTSCHRIFT", Verwendungszweck=note)
    assert parsed.txn_date == datetime.date(2026, 2, 4)


def test_a_known_card_payment_may_be_booked_much_later() -> None:
    """Check: the 31 days apply only to names the app does not know."""
    parsed = parse_card(Verwendungszweck="2026-01-03T10:00 Debitk.12 2028-12")
    assert parsed.txn_date == datetime.date(2026, 1, 3)


def test_p17_pending_row_is_a_placeholder() -> None:
    """Check: a pending row is read by `Info` alone and is not posted."""
    parsed = parse_one(Info="Umsatz vorgemerkt", Buchungstag="", Betrag="")
    assert parsed.txn_date == PENDING_PLACEHOLDER_DATE
    assert parsed.amount_cents == 0
    assert parsed.description == ""
    assert parsed.is_posted is False


@pytest.mark.parametrize(
    "changes",
    [
        {"Betrag": "0,00", "Buchungstext": "ABSCHLUSS"},
        {"Betrag": "-0,00"},
        {"Betrag": "0,00", "Buchungstag": "", PAYEE: "", "Verwendungszweck": ""},
    ],
)
def test_p18_to_p20_zero_amount_rows_are_left_out(changes: dict[str, str]) -> None:
    """Check: a zero row returns None, even if its other cells are empty."""
    assert parse_checking_row(sparkasse_row(**changes), ROW_NUMBER) is None


# --- E: refused rows --------------------------------------------------------


def assert_refused(changes: dict[str, str], column: str | None) -> None:
    """Parse a changed base row and check the refusal names row and column.

    The bad cell's text must never appear in `str(error)`.
    """
    row = sparkasse_row(**changes)
    with pytest.raises(UploadError) as caught:
        parse_checking_row(row, ROW_NUMBER)
    error = caught.value
    assert error.row_number == ROW_NUMBER
    assert error.column == column
    for cell_text in changes.values():
        # Short or common cells (like "EUR") could match by accident; check
        # only the cells that are long enough to be distinctive.
        if len(cell_text) > 4 and cell_text not in error.message:
            assert cell_text not in str(error)


@pytest.mark.parametrize(
    ("changes", "column"),
    [
        ({"Buchungstag": "31.02.26"}, "Buchungstag"),
        ({"Buchungstag": "04.02.2026"}, "Buchungstag"),
        ({"Betrag": "12.34"}, "Betrag"),
        ({"Betrag": "-12,3"}, "Betrag"),
        ({"Betrag": "-1.23,45"}, "Betrag"),
        ({"Betrag": "+12,34"}, "Betrag"),
        ({"Betrag": "-12,34 €"}, "Betrag"),
        ({"Betrag": ""}, "Betrag"),
        ({"Waehrung": "USD"}, "Waehrung"),
        ({"Info": "Umsatz storniert"}, "Info"),
        ({"Info": ""}, "Info"),
        (
            {"Buchungstext": "KARTENZAHLUNG", "Verwendungszweck": "Corner Bakery"},
            "Verwendungszweck",
        ),
        (
            {
                "Buchungstext": "KARTENZAHLUNG",
                "Verwendungszweck": "2026-02-30T10:00 Debitk.12 2028-12",
            },
            "Verwendungszweck",
        ),
        ({PAYEE: "", "Verwendungszweck": ""}, None),
        ({"Waehrung": "USD", "Betrag": "0,00"}, "Waehrung"),
    ],
    ids=[f"E{number}" for number in range(1, 16)],
)
def test_e1_to_e15_bad_rows_are_refused(
    changes: dict[str, str], column: str | None
) -> None:
    """Check: each bad cell is refused with its row and column."""
    assert_refused(changes, column)


# --- F: whole files ---------------------------------------------------------


def parse_file(file_bytes: bytes) -> list:
    """Decode a file's bytes and parse it the way an upload does."""
    return parse_text(decode_csv_bytes(file_bytes), SPARKASSE_CHECKING)


def test_f1_header_only_gives_no_rows() -> None:
    """Check: a header with no data lines parses to an empty list."""
    assert parse_file(sparkasse_checking_file([])) == []


def test_f2_header_in_another_order_is_accepted() -> None:
    """Check: the order of the columns does not matter."""
    reversed_header = list(reversed(SPARKASSE_CHECKING_HEADER))
    values = sparkasse_row()
    cells = [values.get(name, "") for name in reversed_header]
    line_one = ";".join(f'"{name}"' for name in reversed_header)
    line_two = ";".join(f'"{cell}"' for cell in cells)
    parsed = parse_text(f"{line_one}\n{line_two}\n", SPARKASSE_CHECKING)
    assert len(parsed) == 1


def test_f3_header_without_info_is_refused() -> None:
    """Check: a missing column is named."""
    header = [name for name in SPARKASSE_CHECKING_HEADER if name != "Info"]
    text = ";".join(f'"{name}"' for name in header) + "\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, SPARKASSE_CHECKING)
    assert caught.value.row_number == 1
    assert "Sparkasse checking" in str(caught.value)
    assert "missing columns: Info" in str(caught.value)


def test_f4_header_with_an_extra_column_is_refused() -> None:
    """Check: an extra column is named."""
    header = SPARKASSE_CHECKING_HEADER + ["Extra"]
    text = ";".join(f'"{name}"' for name in header) + "\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, SPARKASSE_CHECKING)
    assert caught.value.row_number == 1
    assert "unexpected columns: Extra" in str(caught.value)


def test_f5_comma_header_gets_the_separator_hint() -> None:
    """Check: an easybank-style comma header is not listed as one column."""
    long_comma_header = ",".join(f'"Column number {number}"' for number in range(15))
    with pytest.raises(UploadError) as caught:
        parse_text(long_comma_header + "\n", SPARKASSE_CHECKING)
    message = str(caught.value)
    assert "Sparkasse checking" in message
    assert "probably separates cells with ','" in message
    assert "this format uses ';'" in message
    assert "Column number 3" not in message


def data_line(cells: list[str]) -> str:
    """Write one quoted, semicolon-separated line."""
    return ";".join(f'"{cell}"' for cell in cells)


def test_f6_too_many_filled_cells_is_refused() -> None:
    """Check: a data line with 18 filled cells names its row number."""
    header = data_line(SPARKASSE_CHECKING_HEADER)
    row = sparkasse_row()
    cells = [row.get(name, "x") or "x" for name in SPARKASSE_CHECKING_HEADER]
    text = f"{header}\n{data_line(cells + ['extra'])}\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, SPARKASSE_CHECKING)
    assert caught.value.row_number == 2


def test_f7_line_without_the_last_cell_is_refused() -> None:
    """Check: 16 cells means `Info` is empty, which is refused by column."""
    header = data_line(SPARKASSE_CHECKING_HEADER)
    row = sparkasse_row()
    cells = [row.get(name, "") for name in SPARKASSE_CHECKING_HEADER][:-1]
    text = f"{header}\n{data_line(cells)}\n"
    with pytest.raises(UploadError) as caught:
        parse_text(text, SPARKASSE_CHECKING)
    assert caught.value.row_number == 2
    assert caught.value.column == "Info"


def test_f8_outer_spaces_and_a_semicolon_inside_quotes() -> None:
    """Check: cells are trimmed and an inner `;` stays in the description."""
    row = sparkasse_row(
        **{PAYEE: "  Example Shop  ", "Verwendungszweck": " note; with semicolon "}
    )
    parsed = parse_file(sparkasse_checking_file([row]))
    assert parsed[0].description == "Example Shop / note; with semicolon"


# --- R: registry ------------------------------------------------------------


def test_r1_format_is_registered() -> None:
    """Check: the registry finds the format with the right settings."""
    export_format = get_format("sparkasse_checking")
    assert export_format is SPARKASSE_CHECKING
    assert export_format.kind == BANK_KIND
    assert export_format.suggested_account_type == CHECKING
    assert export_format.cell_separator == SEMICOLON
    assert export_format.parse_row is parse_checking_row


# --- The merchant key of a parsed description -----------------------------------


def test_p13_card_merchant_key_is_the_payee_and_the_description_is_unchanged() -> None:
    """The key reads the merchant; the stored description stays as parsed."""
    parsed = parse_card(**{PAYEE: "Corner Bakery//Musterstadt/DE"})
    assert parsed.description == f"Corner Bakery//Musterstadt/DE / {CARD_NOTE}"
    assert recurring.merchant_key(parsed.description) == "CORNER BAKERY"


def test_p14_paypal_shop_key_and_unchanged_description() -> None:
    """The PayPal shop is the key, and the stored text keeps the wrapper."""
    note = "1234/PP.5678.PP/. Example Shop, Ihr Einkauf bei Example Shop"
    parsed = parse_one(**{PAYEE: PAYPAL_PAYEE, "Verwendungszweck": note})
    assert recurring.merchant_key(parsed.description) == "EXAMPLE SHOP"
    assert parsed.description == f"Example Shop / PayPal Europe / {note}"


def test_p15_paypal_without_a_shop_has_the_paypal_key() -> None:
    """No shop name means the key is just PAYPAL."""
    note = "1234/PP.5678.PP/. , Ihr Einkauf bei"
    parsed = parse_one(**{PAYEE: PAYPAL_PAYEE, "Verwendungszweck": note})
    assert recurring.merchant_key(parsed.description) == "PAYPAL"
