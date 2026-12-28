"""Read Capital One's two CSV exports: 360 Checking and the credit card.

These layouts match the files Capital One's website gives when you download
transactions as CSV (checked against real exports):

- **360 Checking**: one `Transaction Amount` column plus a
  `Transaction Type` column that says `Debit` (money out) or `Credit`
  (money in). The 2023 exports wrote debits WITH a minus sign ("-12.34");
  the 2026 exports write them WITHOUT one ("12.34"). So the sign in the
  amount cannot be trusted. We take only the amount's size and let
  `Transaction Type` decide the direction, which handles both years.
  A minus on a `Credit` row fits neither year, so it is
  refused rather than guessed.
- **Credit card**: separate `Debit` (purchases) and `Credit` (payments and
  refunds) columns, and exactly one of them is filled on each row.

Both layouts have a `Transaction Date` and the card also has a
`Posted Date`. We use the Transaction Date: it is when the purchase
happened, which is what people remember and what a receipt shows. The
posted date is just when the bank finished processing it, often a day or
two later.

Each layout becomes an `ExportFormat` value at the bottom of this file.
An `ExportFormat` is plain data: the column names to expect plus the
function that turns one row of text into a `ParsedBankRow`.
"""

from finance.parsers.common import (
    BANK_KIND,
    CHECKING,
    CREDIT_CARD,
    ExportFormat,
    ParsedBankRow,
    UploadError,
    parse_date,
    parse_money_cell,
    signed_amount_from_pair,
)

# Dates as each export writes them. `%y` is a two-digit year,
# so "26" means 2026. Only these patterns are accepted, so a file of the
# wrong kind fails loudly instead of being misread.
CAPITAL_ONE_360_DATE_PATTERNS = ("%m/%d/%y",)
CAPITAL_ONE_CARD_DATE_PATTERNS = ("%Y-%m-%d",)

# The two words the 360 export uses in its Transaction Type column.
DEBIT_TYPE = "Debit"
CREDIT_TYPE = "Credit"

# Column names, used both for the header check and for reading cells.
DATE_COLUMN = "Transaction Date"
CHECKING_AMOUNT_COLUMN = "Transaction Amount"
CHECKING_TYPE_COLUMN = "Transaction Type"
CHECKING_DESCRIPTION_COLUMN = "Transaction Description"
CARD_DESCRIPTION_COLUMN = "Description"
CARD_CATEGORY_COLUMN = "Category"
CARD_DEBIT_COLUMN = "Debit"
CARD_CREDIT_COLUMN = "Credit"

# The exact header each file must have (any order). Columns we do not store,
# such as Balance, must still be present: a missing one means the file is
# not the layout we expect.
CAPITAL_ONE_360_COLUMNS = frozenset(
    {
        "Account Number",
        DATE_COLUMN,
        CHECKING_AMOUNT_COLUMN,
        CHECKING_TYPE_COLUMN,
        CHECKING_DESCRIPTION_COLUMN,
        "Balance",
    }
)
CAPITAL_ONE_CARD_COLUMNS = frozenset(
    {
        DATE_COLUMN,
        "Posted Date",
        "Card No.",
        CARD_DESCRIPTION_COLUMN,
        "Category",
        CARD_DEBIT_COLUMN,
        CARD_CREDIT_COLUMN,
    }
)


def _checking_signed_amount(row: dict[str, str], row_number: int) -> int:
    """Work out a 360 Checking row's signed amount in cents.

    The size comes from Transaction Amount and the direction from
    Transaction Type. A Debit may be written "12.34" or "-12.34" (the
    export changed between 2023 and 2026); both mean 12.34 out.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for error messages.

    Returns:
        Whole cents: negative for a Debit, positive for a Credit.

    Raises:
        UploadError: If the type is not Debit or Credit, if a Credit has a
            minus sign, or if the amount cannot be read.
    """
    amount_text = row[CHECKING_AMOUNT_COLUMN]
    transaction_type = row[CHECKING_TYPE_COLUMN].strip()

    # Check the type first: an unknown type means we cannot know the
    # direction at all, so there is no point reading the amount.
    if transaction_type not in (DEBIT_TYPE, CREDIT_TYPE):
        raise UploadError(
            "transaction type must be Debit or Credit",
            row_number=row_number,
            column=CHECKING_TYPE_COLUMN,
            bad_value=row[CHECKING_TYPE_COLUMN],
        )

    # No export year writes a minus on money coming in, so a minus here
    # means the file is not what we think it is. Refuse instead of guessing.
    if transaction_type == CREDIT_TYPE and "-" in amount_text:
        raise UploadError(
            "a Credit amount must not have a minus sign",
            row_number=row_number,
            column=CHECKING_AMOUNT_COLUMN,
            bad_value=amount_text,
        )

    # `abs` drops the 2023-style minus so only the size is left; the type
    # then supplies the sign.
    amount_size = abs(parse_money_cell(amount_text, row_number, CHECKING_AMOUNT_COLUMN))
    if transaction_type == DEBIT_TYPE:
        return -amount_size
    return amount_size


def parse_360_checking_row(row: dict[str, str], row_number: int) -> ParsedBankRow:
    """Turn one Capital One 360 Checking row into a `ParsedBankRow`.

    Args:
        row: One data row, `{column: text}`, as `read_rows` gives it.
        row_number: The file line it came from (header = 1).

    Returns:
        The parsed row. Capital One has no pending rows, so `is_posted` is
        always True.

    Raises:
        UploadError: For a bad date, amount, or transaction type, naming
            the row and column.
    """
    return ParsedBankRow(
        row_number=row_number,
        txn_date=parse_date(
            row[DATE_COLUMN], CAPITAL_ONE_360_DATE_PATTERNS, row_number, DATE_COLUMN
        ),
        amount_cents=_checking_signed_amount(row, row_number),
        # Kept exactly as the bank wrote it; duplicate checks
        # normalise their own copy instead.
        description=row[CHECKING_DESCRIPTION_COLUMN],
        is_posted=True,
    )


def parse_card_row(row: dict[str, str], row_number: int) -> ParsedBankRow:
    """Turn one Capital One credit card row into a `ParsedBankRow`.

    Args:
        row: One data row, `{column: text}`, as `read_rows` gives it.
        row_number: The file line it came from (header = 1).

    Returns:
        The parsed row, with `is_posted` always True.

    Raises:
        UploadError: For a bad date or amount, or when Debit and Credit are
            both or neither filled, naming the row (and column if known).
    """
    return ParsedBankRow(
        row_number=row_number,
        txn_date=parse_date(
            row[DATE_COLUMN], CAPITAL_ONE_CARD_DATE_PATTERNS, row_number, DATE_COLUMN
        ),
        # A Debit is a purchase (money out); a Credit is a payment or refund.
        amount_cents=signed_amount_from_pair(
            row, CARD_DEBIT_COLUMN, CARD_CREDIT_COLUMN, row_number
        ),
        description=row[CARD_DESCRIPTION_COLUMN],
        is_posted=True,
        # The card export's own category, kept as information only.
        bank_category=row[CARD_CATEGORY_COLUMN].strip(),
    )


# The two layouts as data. `finance/parsers/__init__.py` collects these by
# key so an account's stored `export_format` text can find its parser.
CAPITAL_ONE_360_CHECKING = ExportFormat(
    key="capital_one_360_checking",
    label="Capital One 360 Checking",
    columns=CAPITAL_ONE_360_COLUMNS,
    kind=BANK_KIND,
    parse_row=parse_360_checking_row,
    suggested_account_type=CHECKING,
)
CAPITAL_ONE_CARD = ExportFormat(
    key="capital_one_card",
    label="Capital One credit card",
    columns=CAPITAL_ONE_CARD_COLUMNS,
    kind=BANK_KIND,
    parse_row=parse_card_row,
    suggested_account_type=CREDIT_CARD,
)
