"""Read Charles Schwab CSV exports: checking and brokerage formats.

This module describes two layouts, both built against real exports:

- "Schwab checking": each row becomes a `ParsedBankRow`.
- "Schwab brokerage" (the Individual brokerage account and the Roth IRA):
  each row becomes a `ParsedActivityRow`.

It does not open files or touch the database: the upload code in
`finance/uploads.py` decodes the file, checks the header with `read_rows`,
and calls the format's `parse_row` function once per row.

A Schwab checking file looks like this (invented values):

    Date,Status,Type,CheckNumber,Description,Withdrawal,Deposit,RunningBalance
    03/04/2026,Posted,DEBIT,,Test Shop,"$1,234.56",,"$5,000.00"

Concepts a beginner needs here:

- Money out and money in live in two separate columns, Withdrawal and
  Deposit. Exactly one of them is filled on each row.
- *Pending* rows: Schwab lists card purchases that have not finished
  clearing with a Status other than `Posted`. A pending row can change its
  description or amount when it posts. These exports have no bank ID per
  transaction, so the duplicate check would see the posted version as a
  brand-new row and count the money twice. That is why only `Posted` rows
  are stored. This module still parses pending rows fully, so a bad cell is
  reported either way, and marks them with `is_posted=False`; the upload
  code leaves them out and counts them.

A Schwab brokerage file looks like this (invented values):

    Date,Action,Symbol,Description,Quantity,Price,Fees & Comm,Amount
    03/04/2026 as of 03/02/2026,Buy,TEST,Test Fund,10.5,$123.4567,,"-$1,296.30"

Concepts a beginner needs for the brokerage layout:

- *Ten-thousandths*: share quantities and prices can have up to 4 decimal
  places (10.5 shares, $123.4567). Like cents for money, they are stored as
  whole numbers of 1/10000 units (10.5 becomes 105000), so no float is ever
  involved. A value with more decimals is refused, never
  rounded.
- *"as of" dates*: Schwab sometimes writes "03/04/2026 as of 03/02/2026",
  meaning the activity was recorded on 4 March but counts from 2 March.
  Both dates are kept.
- *Empty is not zero*: many rows (a stock split, say) have no cash amount.
  An empty cell is stored as None (NULL in the database), which means "no
  value", and is kept apart from a real 0.
- Unknown Action names are stored as written, not refused.
- Brokerage rows are never spending or income. They go to their own
  `investment_activity` table, not to the transactions behind the charts.
"""

import datetime

# Fees and cash amounts are money, so they use the same 2 places (cents)
# as every other amount in the app.
from finance.money import CENT_DECIMAL_PLACES
from finance.parsers.common import (
    BANK_KIND,
    CHECKING,
    INVESTMENT_KIND,
    ExportFormat,
    ParsedActivityRow,
    ParsedBankRow,
    parse_date,
    parse_money_cell,
    signed_amount_from_pair,
)

# Schwab writes dates as month/day/four-digit year, e.g. 03/04/2026.
SCHWAB_DATE_PATTERNS = ("%m/%d/%Y",)

# The only Status value that means "this transaction has finished clearing".
POSTED_STATUS = "Posted"

# Column names used by the row function, kept in one place.
DATE_COLUMN = "Date"
STATUS_COLUMN = "Status"
DESCRIPTION_COLUMN = "Description"
WITHDRAWAL_COLUMN = "Withdrawal"
DEPOSIT_COLUMN = "Deposit"

# Every column a Schwab checking header must have. Type, CheckNumber, and
# RunningBalance must be present but are not stored.
SCHWAB_CHECKING_COLUMNS = frozenset(
    {
        DATE_COLUMN,
        STATUS_COLUMN,
        "Type",
        "CheckNumber",
        DESCRIPTION_COLUMN,
        WITHDRAWAL_COLUMN,
        DEPOSIT_COLUMN,
        "RunningBalance",
    }
)


def parse_checking_row(row: dict[str, str], row_number: int) -> ParsedBankRow:
    """Turn one Schwab checking row into a `ParsedBankRow`.

    Pending rows are parsed just like posted ones (so a bad cell is still
    reported) and come back with `is_posted=False`.

    Args:
        row: One data row, `{column: text}`, as `read_rows` gives it.
        row_number: The file line (header = 1), for error messages.

    Returns:
        The parsed row, with the description exactly as the bank wrote it.

    Raises:
        UploadError: If the date or amount cells are invalid, naming the
            row and column.
    """
    txn_date = parse_date(
        row[DATE_COLUMN], SCHWAB_DATE_PATTERNS, row_number, DATE_COLUMN
    )
    # Why not treat every Withdrawal as money out, whatever its sign? An export
    # can hold a Withdrawal with a minus sign, and the RunningBalance goes UP on
    # that row. Subtracting the withdrawal as written matches the running
    # balance; forcing it negative does not.
    amount_cents = signed_amount_from_pair(
        row, WITHDRAWAL_COLUMN, DEPOSIT_COLUMN, row_number
    )

    # Spaces around the status are ignored; anything other than "Posted"
    # (for example "Pending", or an empty cell) counts as not posted.
    is_posted = row[STATUS_COLUMN].strip() == POSTED_STATUS

    return ParsedBankRow(
        row_number=row_number,
        txn_date=txn_date,
        amount_cents=amount_cents,
        description=row[DESCRIPTION_COLUMN],
        is_posted=is_posted,
    )


# The data the upload code needs to read a Schwab checking file. The key is
# what an account stores in its `export_format` column.
SCHWAB_CHECKING = ExportFormat(
    key="schwab_checking",
    label="Schwab checking",
    columns=SCHWAB_CHECKING_COLUMNS,
    kind=BANK_KIND,
    parse_row=parse_checking_row,
    suggested_account_type=CHECKING,
)


# --- Schwab brokerage format ------------------------------------------------
#
# The "Schwab brokerage" layout, used by both the Individual brokerage
# account and the Roth IRA. It reuses `SCHWAB_DATE_PATTERNS`, `DATE_COLUMN`,
# and `DESCRIPTION_COLUMN` from above, because Schwab writes those the same
# way in both exports.

# Shares and prices are stored in ten-thousandths (1/10000), so they may
# have at most 4 digits after the decimal point.
SHARE_DECIMAL_PLACES = 4

# The words Schwab puts between the activity date and the "as of" date, as
# in "03/04/2026 as of 03/02/2026". The spaces are part of the separator.
AS_OF_SEPARATOR = " as of "

# Brokerage column names used by the row function.
ACTION_COLUMN = "Action"
SYMBOL_COLUMN = "Symbol"
QUANTITY_COLUMN = "Quantity"
PRICE_COLUMN = "Price"
FEES_COLUMN = "Fees & Comm"
AMOUNT_COLUMN = "Amount"

# Every column a Schwab brokerage header must have. All of them are stored.
SCHWAB_BROKERAGE_COLUMNS = frozenset(
    {
        DATE_COLUMN,
        ACTION_COLUMN,
        SYMBOL_COLUMN,
        DESCRIPTION_COLUMN,
        QUANTITY_COLUMN,
        PRICE_COLUMN,
        FEES_COLUMN,
        AMOUNT_COLUMN,
    }
)


def _parse_activity_dates(
    text: str, row_number: int
) -> tuple[datetime.date, datetime.date | None]:
    """Read a brokerage Date cell, which may carry a second "as of" date.

    "03/04/2026" gives (4 March, None). "03/04/2026 as of 03/02/2026" gives
    (4 March, 2 March): the first date is when Schwab recorded the activity,
    the second is the date it counts from.

    Args:
        text: The Date cell's text.
        row_number: The file line, for error messages.

    Returns:
        `(activity_date, as_of_date)`, where `as_of_date` is None when the
        cell has only one date.

    Raises:
        UploadError: If either date is not a valid MM/DD/YYYY date, naming
            the row and the Date column.
    """
    # `partition` splits at the first separator. If there is none, the
    # separator part comes back empty and the whole text is the first part.
    activity_text, separator, as_of_text = text.partition(AS_OF_SEPARATOR)
    activity_date = parse_date(
        activity_text, SCHWAB_DATE_PATTERNS, row_number, DATE_COLUMN
    )
    if not separator:
        return activity_date, None

    as_of_date = parse_date(as_of_text, SCHWAB_DATE_PATTERNS, row_number, DATE_COLUMN)
    return activity_date, as_of_date


def _parse_optional_number(
    row: dict[str, str], column: str, row_number: int, decimal_places: int
) -> int | None:
    """Read a number cell that may be empty, keeping empty apart from zero.

    Args:
        row: One data row, `{column: text}`.
        column: The column to read, e.g. "Quantity".
        row_number: The file line, for error messages.
        decimal_places: 4 for shares and prices, 2 for cents.

    Returns:
        None if the cell is empty (or only spaces); otherwise the exact
        integer in units of `10 ** -decimal_places`.

    Raises:
        UploadError: If the cell has text that is not a valid number, or
            has more decimal places than allowed (it is never rounded).
    """
    # An empty cell means "no value here", which is different from 0: a
    # stock split has no cash amount at all, not an amount of zero.
    if not row[column].strip():
        return None
    return parse_money_cell(row[column], row_number, column, decimal_places)


def parse_brokerage_row(row: dict[str, str], row_number: int) -> ParsedActivityRow:
    """Turn one Schwab brokerage row into a `ParsedActivityRow`.

    Action, Symbol, and Description are stored exactly as written. An
    Action the app does not know (say, "Mystery Action"; Schwab adds new
    names now and then) is stored, NOT refused: the history
    is only being kept, so there is no list of "allowed" actions to check
    against, and refusing a whole file over a new action name would help
    no one. Amount is stored with its sign as written.

    Args:
        row: One data row, `{column: text}`, as `read_rows` gives it.
        row_number: The file line (header = 1), for error messages.

    Returns:
        The parsed row. Empty number cells come back as None.

    Raises:
        UploadError: If the date or a number cell is invalid, naming the
            row and column.
    """
    activity_date, as_of_date = _parse_activity_dates(row[DATE_COLUMN], row_number)

    return ParsedActivityRow(
        row_number=row_number,
        activity_date=activity_date,
        as_of_date=as_of_date,
        action=row[ACTION_COLUMN],
        symbol=row[SYMBOL_COLUMN],
        description=row[DESCRIPTION_COLUMN],
        quantity_ten_thousandths=_parse_optional_number(
            row, QUANTITY_COLUMN, row_number, SHARE_DECIMAL_PLACES
        ),
        price_ten_thousandths=_parse_optional_number(
            row, PRICE_COLUMN, row_number, SHARE_DECIMAL_PLACES
        ),
        fees_cents=_parse_optional_number(
            row, FEES_COLUMN, row_number, CENT_DECIMAL_PLACES
        ),
        amount_cents=_parse_optional_number(
            row, AMOUNT_COLUMN, row_number, CENT_DECIMAL_PLACES
        ),
    )


# The data the upload code needs to read a Schwab brokerage file. Its kind
# tells the upload code to store rows in `investment_activity`, never in
# the spending and income transactions.
SCHWAB_BROKERAGE = ExportFormat(
    key="schwab_brokerage",
    label="Schwab brokerage",
    columns=SCHWAB_BROKERAGE_COLUMNS,
    kind=INVESTMENT_KIND,
    parse_row=parse_brokerage_row,
    # Brokerage rows never reach the spending view, so there is no type.
    suggested_account_type=None,
)
