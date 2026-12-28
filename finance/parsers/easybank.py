"""Read the CSV export of a Visa card of the German easybank (easybank.de).

The export has 15 German column names. We read only these:

- `Referenznummer`: the bank's own ID for the row. It is the row's identity
  when a later export overlaps an earlier one, so the same purchase is never
  stored twice (see `finance/dedup.py`).
- `Buchungsdatum` (the FIRST one): the purchase date. The file has two
  columns with this name; `common.py` calls the second one
  `Buchungsdatum #2` (the posting date). We do not read it.
- `Betrag`: the amount in euros, written the German way: `.` between
  thousands, `,` before the cents, a `+` or `-` sign, and a trailing euro
  sign, for example `-1.234,56 €`. Money out is `-`, money in is `+`.
- `Typ`: `Belastung` (money out) or `Gutschrift` (money in). It must agree
  with the sign of `Betrag`; a mismatch means we misread the file, so the
  file is refused instead of guessed at.
- `Status`: `vorgemerkt` means the bank has only reserved the amount (a
  pending hold). Those rows are counted but not stored; they arrive again,
  settled and with a new reference number, in a later export.
- `Details` (or `Beschreibung` when `Details` is empty): the description.

The other columns (card number, original foreign amount, country, and so on)
must be in the header but are not read. A foreign purchase is already
converted to euros in `Betrag`, and that is the amount we store.

The one `ExportFormat` value at the bottom of this file is what the rest of
the app uses.
"""

import re

from finance.parsers.common import (
    BANK_KIND,
    CREDIT_CARD,
    ExportFormat,
    ParsedBankRow,
    UploadError,
    parse_date,
    parse_money_cell,
)

# Column names. `Buchungsdatum #2` is the label `common.py` gives the second
# column called `Buchungsdatum`.
REFERENCE_COLUMN = "Referenznummer"
PURCHASE_DATE_COLUMN = "Buchungsdatum"
POSTING_DATE_COLUMN = "Buchungsdatum #2"
AMOUNT_COLUMN = "Betrag"
SHORT_DESCRIPTION_COLUMN = "Beschreibung"
TYPE_COLUMN = "Typ"
STATUS_COLUMN = "Status"
DETAILS_COLUMN = "Details"

# Every column the header must have (the ones we do not read included).
EASYBANK_CARD_COLUMNS = frozenset(
    {
        REFERENCE_COLUMN,
        PURCHASE_DATE_COLUMN,
        POSTING_DATE_COLUMN,
        AMOUNT_COLUMN,
        SHORT_DESCRIPTION_COLUMN,
        TYPE_COLUMN,
        STATUS_COLUMN,
        "Kartennummer",
        "Originalbetrag",
        "Mögliche Zahlpläne",
        "Land",
        "Karteninhaber",
        "Kartennetzwerk",
        "Kontaktlose Bezahlung",
        DETAILS_COLUMN,
    }
)

# Dates are written day.month.year, for example 03.02.2026.
DATE_PATTERNS = ("%d.%m.%Y",)

# The two values of `Typ`, and the sign each one requires on `Betrag`.
MONEY_OUT_TYPE = "Belastung"
MONEY_IN_TYPE = "Gutschrift"
MINUS_SIGN = "-"
PLUS_SIGN = "+"

# `Status` values. A settled row is stored; a pending one is only counted.
SETTLED_STATUSES = ("abgerechnet", "noch nicht abgerechnet")
PENDING_STATUS = "vorgemerkt"

# The one accepted shape of `Betrag`. A "verbose" regular expression lets us
# put a comment on each line. `\s` also matches the non-breaking space that
# some exports put before the euro sign.
GERMAN_EURO_PATTERN = re.compile(
    r"""
    [+-]                        # a sign is required
    (?:
        \d{1,3}(?:\.\d{3})+     # thousands: 1.234 or 12.345.678
        |
        \d+                     # or plain digits: 12 or 1234
    )
    (?:,\d{2})?                 # optional comma and exactly two cent digits
    \s*                         # optional space before the euro sign
    €                           # the euro sign
    """,
    re.VERBOSE,
)

# A reference is letters and digits only. This refuses text such as
# `1.23457E+22`, which Excel writes when it turns a long number into
# scientific notation and has already lost digits.
REFERENCE_PATTERN = re.compile(r"[A-Za-z0-9]+")


def _euro_text_to_plain(text: str, row_number: int) -> str:
    """Rewrite a German euro amount as plain text such as `-1234.56`.

    `common.parse_money_cell` already turns plain decimal text into exact
    cents, so we only rewrite the text and never do arithmetic here.

    Args:
        text: The `Betrag` cell, for example `-1.234,56 €`.
        row_number: The file line, for the error message.

    Returns:
        Plain text like `-1234.56`; a leading `+` is dropped.

    Raises:
        UploadError: If the text does not match `GERMAN_EURO_PATTERN`.
            The message names the row and column but not the text.
    """
    trimmed = text.strip()
    if not GERMAN_EURO_PATTERN.fullmatch(trimmed):
        raise UploadError(
            "amount is not in the form -1.234,56 € (sign, two cent digits, euro sign)",
            row_number=row_number,
            column=AMOUNT_COLUMN,
            bad_value=text,
        )

    # Order matters: remove the thousands dots first, so the comma we turn
    # into a dot afterwards is the only dot left.
    plain = trimmed.replace("€", "").replace(".", "").replace(",", ".")
    plain = "".join(plain.split())
    return plain.removeprefix(PLUS_SIGN)


def _signed_amount(row: dict[str, str], row_number: int) -> int:
    """Read `Betrag` as signed cents and check that `Typ` agrees with its sign.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for error messages.

    Returns:
        Whole cents: negative for `Belastung`, positive for `Gutschrift`.

    Raises:
        UploadError: If `Betrag` is unreadable, `Typ` is unknown, or the sign
            of `Betrag` does not match `Typ`.
    """
    amount_text = row[AMOUNT_COLUMN]
    plain_text = _euro_text_to_plain(amount_text, row_number)
    amount_cents = parse_money_cell(plain_text, row_number, AMOUNT_COLUMN)

    money_type = row[TYPE_COLUMN].strip()
    if money_type not in (MONEY_OUT_TYPE, MONEY_IN_TYPE):
        raise UploadError(
            "type must be Belastung or Gutschrift",
            row_number=row_number,
            column=TYPE_COLUMN,
            bad_value=row[TYPE_COLUMN],
        )

    # Read the sign from the written text, not from the cents: "-0,00 €" has
    # cents of 0, but its written sign is still a minus.
    written_sign = amount_text.strip()[0]
    expected_sign = MINUS_SIGN if money_type == MONEY_OUT_TYPE else PLUS_SIGN
    if written_sign != expected_sign:
        raise UploadError(
            "amount sign does not match Typ",
            row_number=row_number,
            column=AMOUNT_COLUMN,
            bad_value=amount_text,
        )
    return amount_cents


def _is_posted(row: dict[str, str], row_number: int) -> bool:
    """Say whether the bank has settled the row (False for a pending hold).

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for error messages.

    Returns:
        True for a settled row, False for `vorgemerkt`.

    Raises:
        UploadError: If `Status` is any other value, since we cannot tell
            whether the money really moved.
    """
    status = row[STATUS_COLUMN].strip()
    if status in SETTLED_STATUSES:
        return True
    if status == PENDING_STATUS:
        return False
    raise UploadError(
        "unknown status",
        row_number=row_number,
        column=STATUS_COLUMN,
        bad_value=row[STATUS_COLUMN],
    )


def _reference(row: dict[str, str], row_number: int) -> str:
    """Read the bank's reference number, which must be letters and digits only.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for error messages.

    Returns:
        The reference, trimmed.

    Raises:
        UploadError: If it is empty or has other characters (for example
            Excel's scientific notation).
    """
    reference = row[REFERENCE_COLUMN].strip()
    if not REFERENCE_PATTERN.fullmatch(reference):
        raise UploadError(
            "reference number must be letters and digits only",
            row_number=row_number,
            column=REFERENCE_COLUMN,
            bad_value=row[REFERENCE_COLUMN],
        )
    return reference


def _description(row: dict[str, str]) -> str:
    """Pick the description: `Details`, or `Beschreibung` when `Details` is empty.

    Args:
        row: One data row, `{column: text}`.

    Returns:
        The description, with outer spaces removed.
    """
    details = row[DETAILS_COLUMN].strip()
    if details:
        return details
    return row[SHORT_DESCRIPTION_COLUMN].strip()


def parse_card_row(row: dict[str, str], row_number: int) -> ParsedBankRow:
    """Turn one easybank card row into a `ParsedBankRow`.

    A pending row is parsed completely too, so a bad cell in it is still
    reported; the upload step is what leaves it out of storage.

    Args:
        row: One data row, `{column: text}`, as `read_rows` gives it.
        row_number: The file line it came from (header = 1).

    Returns:
        The parsed row, with `bank_reference` filled in.

    Raises:
        UploadError: For a bad date, amount, type, status, or reference,
            naming the row and column.
    """
    return ParsedBankRow(
        row_number=row_number,
        txn_date=parse_date(
            row[PURCHASE_DATE_COLUMN], DATE_PATTERNS, row_number, PURCHASE_DATE_COLUMN
        ),
        amount_cents=_signed_amount(row, row_number),
        description=_description(row),
        is_posted=_is_posted(row, row_number),
        bank_reference=_reference(row, row_number),
    )


# The layout as data. `finance/parsers/__init__.py` registers it by key.
EASYBANK_CARD = ExportFormat(
    key="easybank_card",
    label="easybank credit card",
    columns=EASYBANK_CARD_COLUMNS,
    kind=BANK_KIND,
    parse_row=parse_card_row,
    suggested_account_type=CREDIT_CARD,
)
