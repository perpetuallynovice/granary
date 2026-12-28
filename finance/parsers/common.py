"""Pieces every bank parser shares: decoding, header check, dates, and errors.

A bank file arrives as raw bytes. This module turns those bytes into text,
checks that the header line has exactly the columns we expect (repeated
names are labelled `name #2`, and accents are compared in one standard
form), and hands
each data row to a format's own `parse_row` function as a plain
`{column name: text}` dictionary. Every cell stays text until a format
function converts it on purpose, so no number is ever guessed into a float.

Two small format settings live here too. `cell_separator` is the character
between cells (a comma, or a semicolon for Sparkasse). If a header line comes
out as ONE column that contains the other separator, the refusal says the file
probably uses that other separator, instead of listing one giant column name.
A format's `parse_row` may also return None for a row that moves no money; the
row is then left out and counted nowhere.

Concepts used here:

- A *dataclass* is a class whose fields are written as simple annotations;
  Python writes the boring `__init__` (and `==`) for us.
- `frozen=True` makes a dataclass read-only: once a row is parsed, nothing
  can change it by accident.
- `UploadError` is the one error type for "something is wrong with this
  file". It carries the row number and column so the message can point at
  the exact cell, but its text never includes the cell's contents, which may
  be private bank data.
"""

import csv
import datetime
import io
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from finance.money import parse_decimal_text

BANK_KIND = "bank"
INVESTMENT_KIND = "investment"

# The type of a bank account. It decides whether money coming in is a refund
# (on a credit card) or income (anywhere else) until the user says otherwise.
CREDIT_CARD = "credit_card"
CHECKING = "checking"
SAVINGS = "savings"
ACCOUNT_TYPE_LABELS = {
    CREDIT_CARD: "Credit card",
    CHECKING: "Checking",
    SAVINGS: "Savings",
}
# Every type, in the same order. Built from the labels (a dict keeps its
# order), so a new type is added in one place only.
ACCOUNT_TYPES = tuple(ACCOUNT_TYPE_LABELS)

# The two characters that can sit between cells in a CSV line. Most banks use
# a comma; some European banks (Sparkasse) use a semicolon, because their
# amounts contain a comma (`12,34`).
COMMA = ","
SEMICOLON = ";"

# The separators the wrong-separator hint may name (see `_separator_hint`).
KNOWN_CELL_SEPARATORS = (COMMA, SEMICOLON)

# The header is the first line of the file, so it is row 1 and the first
# data line is row 2. This matches the row numbers a spreadsheet shows.
HEADER_ROW_NUMBER = 1

# Tried in this order. UTF-8 is strict, so if it succeeds the
# file really is UTF-8. Windows-1252 accepts almost any byte, so it can only
# be the fallback. "utf-8-sig" also removes a byte-order mark if there is one.
TEXT_ENCODINGS = ("utf-8-sig", "cp1252")

# Added to the 2nd, 3rd, ... copy of a repeated header name, followed by its
# position: a file with two `Buchungsdatum` columns reads them as
# `Buchungsdatum` and `Buchungsdatum #2`.
REPEATED_COLUMN_MARK = " #"


class UploadError(ValueError):
    """Something in an uploaded file is wrong; nothing from it is stored.

    Attributes:
        message: What is wrong, in plain words.
        row_number: The file line of the problem (header = 1), or None.
        column: The column name of the problem, or None.
        bad_value: The cell's text, for on-screen display only, or None.
    """

    def __init__(
        self,
        message: str,
        row_number: int | None = None,
        column: str | None = None,
        bad_value: str | None = None,
    ) -> None:
        """Store the details and build the text that `str(error)` returns.

        Args:
            message: What is wrong, in plain words.
            row_number: The file line of the problem, if known.
            column: The column of the problem, if known.
            bad_value: The cell's text, if there is one.
        """
        self.message = message
        self.row_number = row_number
        self.column = column
        self.bad_value = bad_value

        # The text deliberately leaves out `bad_value`: the cell may hold
        # private bank data, and anything that logs errors uses this text.
        # The UI can show `bad_value` on screen instead.
        details = []
        if row_number is not None:
            details.append(f"row {row_number}")
        if column is not None:
            details.append(f"column {column!r}")
        text = message if not details else f"{message} ({', '.join(details)})"
        super().__init__(text)


@dataclass(frozen=True)
class ParsedBankRow:
    """One bank transaction read from a file, before it is stored.

    Attributes:
        row_number: The file line it came from (header = 1).
        txn_date: The transaction date.
        amount_cents: Signed whole cents (money out is negative).
        description: The bank's text, unchanged.
        is_posted: False for a row the bank has not finished (a Schwab
            checking row not yet `Posted`, an easybank `vorgemerkt` row, a
            Sparkasse `Umsatz vorgemerkt` row).
        bank_reference: The bank's own ID for the row when the export has
            one (easybank's `Referenznummer`); empty for Capital One and
            Schwab. When set, it is letters and digits only.
        bank_category: The bank's own category text for the row (Capital
            One's `Category` or Sparkasse's `Buchungstext`), with
            surrounding spaces removed. It is kept as information
            only (never used to decide a category, never part of the duplicate
            check). Empty when the bank gives none.
        booked_on: The day the bank filed the row under, when the reader knows
            it and `txn_date` may be another day (a card purchase booked days
            later), else None. It helps to recognise a purchase that is stored
            under its booking day.
    """

    row_number: int
    txn_date: datetime.date
    amount_cents: int
    description: str
    is_posted: bool
    bank_reference: str = ""
    bank_category: str = ""
    booked_on: datetime.date | None = None


@dataclass(frozen=True)
class ParsedActivityRow:
    """One brokerage activity row read from a file, before it is stored.

    Attributes:
        row_number: The file line it came from (header = 1).
        activity_date: The date of the activity.
        as_of_date: The "as of" date Schwab sometimes adds, or None.
        action: The kind of activity, as the bank writes it.
        symbol: The ticker symbol (may be empty).
        description: The bank's text, unchanged.
        quantity_ten_thousandths: Shares in 1/10000 units, or None.
        price_ten_thousandths: Price in 1/10000 units, or None.
        fees_cents: Fees in whole cents, or None.
        amount_cents: Cash amount in whole cents, or None.
    """

    row_number: int
    activity_date: datetime.date
    as_of_date: datetime.date | None
    action: str
    symbol: str
    description: str
    quantity_ten_thousandths: int | None
    price_ten_thousandths: int | None
    fees_cents: int | None
    amount_cents: int | None


@dataclass(frozen=True)
class ExportFormat:
    """Everything needed to read one bank's CSV layout (data only).

    Attributes:
        key: Short identifier stored on the account, e.g. `schwab_checking`.
        label: Human name used in messages, e.g. "Schwab checking".
        columns: The exact set of header names the file must have.
        kind: `BANK_KIND` or `INVESTMENT_KIND`.
        parse_row: Turns one `{column: text}` row and its row number into
            a parsed row, raising `UploadError` for a bad cell. It returns
            None when the row moves no money: that row is left out and
            counted nowhere.
        suggested_account_type: The account type to suggest for accounts that
            use this layout (the user can change it), or None when the layout
            has no account type (brokerage).
        cell_separator: The character between cells on a line, `COMMA` unless
            the bank says otherwise. The `csv` module calls this character
            the *delimiter*.
    """

    key: str
    label: str
    columns: frozenset[str]
    kind: str
    parse_row: Callable[[dict[str, str], int], ParsedBankRow | ParsedActivityRow | None]
    suggested_account_type: str | None
    cell_separator: str = COMMA


def decode_csv_bytes(file_bytes: bytes) -> str:
    """Turn the uploaded bytes into text, trying UTF-8 then Windows-1252.

    Args:
        file_bytes: The file exactly as uploaded.

    Returns:
        The file's text, without a byte-order mark.

    Raises:
        UploadError: If neither encoding can read the bytes.
    """
    for encoding in TEXT_ENCODINGS:
        try:
            return file_bytes.decode(encoding)
        except UnicodeDecodeError:
            # Not this encoding; try the next one.
            continue
    raise UploadError("could not read the file as text")


def _is_blank(cells: list[str]) -> bool:
    """Return True if every cell in a CSV line is empty or only spaces.

    Args:
        cells: The cells of one line, as `csv.reader` gives them.

    Returns:
        True for a blank line (including one with only commas).
    """
    for cell in cells:
        if cell.strip():
            return False
    return True


def _label_repeated_names(names: list[str]) -> list[str]:
    """Rename the 2nd, 3rd, ... copy of a header name by its position.

    Cells are stored in a dictionary keyed by column name. Two columns with
    the same name (easybank has two `Buchungsdatum`) would overwrite each
    other, and one date would silently vanish. Giving later copies their own
    names keeps both.

    Args:
        names: The header names, in file order.

    Returns:
        The same names, except that a repeat becomes `name #2`, `name #3`.
    """
    # How many times each name has appeared so far.
    seen_counts: dict[str, int] = {}
    labelled_names = []
    for name in names:
        seen_counts[name] = seen_counts.get(name, 0) + 1
        position = seen_counts[name]
        if position == 1:
            labelled_names.append(name)
        else:
            labelled_names.append(f"{name}{REPEATED_COLUMN_MARK}{position}")
    return labelled_names


def _clean_header(header_cells: list[str]) -> list[str]:
    """Tidy the header names so they can be compared and used as dictionary keys.

    Steps, in order: trim spaces; write each name in Unicode NFC form; drop
    empty columns at the end; label repeated names by position.

    Some exports end every line with a comma, which `csv` reads as one more
    empty column. Those trailing empty names are not real columns.

    NFC is the "composed" way of writing accented letters: "ö" as one
    character instead of "o" plus a separate dots mark. Excel and some banks
    write the second form, which looks identical on screen but does not
    compare equal as text.

    A repeated name is now refused by `_check_header` as an unexpected column,
    for every format, unless the format expects the `name #2` label.

    Args:
        header_cells: The header line's cells.

    Returns:
        The cleaned names, without empty trailing ones.
    """
    names = [unicodedata.normalize("NFC", cell.strip()) for cell in header_cells]
    while names and names[-1] == "":
        names.pop()
    return _label_repeated_names(names)


def _separator_hint(names: list[str], export_format: ExportFormat) -> str | None:
    """Explain a header that was read as one column because of its separator.

    A file split on the wrong character comes out as ONE long "column name"
    that still contains the other separator. Listing that name as an
    unexpected column would be confusing (and could be 300 characters long),
    so a plain hint is given instead.

    Args:
        names: The cleaned header names.
        export_format: The layout the account expects.

    Returns:
        The hint text, or None when the header does not look like this.
    """
    if len(names) != 1:
        return None
    for other_separator in KNOWN_CELL_SEPARATORS:
        if other_separator == export_format.cell_separator:
            continue
        if other_separator in names[0]:
            return (
                "the header reads as one column, so the file probably "
                f"separates cells with '{other_separator}' "
                f"(this format uses '{export_format.cell_separator}')"
            )
    return None


def _check_header(names: list[str], export_format: ExportFormat) -> None:
    """Refuse the file unless its header has exactly the expected columns.

    The order does not matter, so the names are compared as sets.

    Args:
        names: The cleaned header names.
        export_format: The layout the account expects.

    Raises:
        UploadError: Naming the format and any missing or unexpected columns.
            A header that reads as one column gets the separator hint
            instead of an "unexpected columns" list.
    """
    found = set(names)
    missing = sorted(export_format.columns - found)
    unexpected = sorted(found - export_format.columns)
    if not missing and not unexpected:
        return

    # Column names are not private, so they can go in the message.
    message = f"the header does not match the {export_format.label} format"
    if missing:
        message += f"; missing columns: {', '.join(missing)}"

    # A one-column header means the wrong separator, so say that instead of
    # listing the one giant "unexpected column".
    hint = _separator_hint(names, export_format)
    if hint is not None:
        raise UploadError(f"{message}; {hint}", row_number=HEADER_ROW_NUMBER)
    if unexpected:
        message += f"; unexpected columns: {', '.join(unexpected)}"
    raise UploadError(message, row_number=HEADER_ROW_NUMBER)


def _row_to_dict(names: list[str], cells: list[str], row_number: int) -> dict[str, str]:
    """Pair each header name with its cell; a short row gets empty text.

    Empty cells past the last header name are ignored; they come from the
    same trailing commas that `_clean_header` drops. A FILLED cell out
    there means the row does not line up with the header, so it is refused
    rather than silently thrown away.

    Args:
        names: The cleaned header names.
        cells: One data line's cells.
        row_number: The line number, for the error message.

    Returns:
        A `{column name: text}` dictionary with every header name present.

    Raises:
        UploadError: If a cell past the last column has text in it.
    """
    for extra_cell in cells[len(names) :]:
        if extra_cell.strip():
            raise UploadError(
                "row has more filled cells than the header has columns",
                row_number=row_number,
            )

    row = {}
    for position, name in enumerate(names):
        row[name] = cells[position] if position < len(cells) else ""
    return row


def read_rows(
    text: str, export_format: ExportFormat
) -> list[tuple[int, dict[str, str]]]:
    """Check the header and return every non-blank data row as text.

    Args:
        text: The decoded file text.
        export_format: The layout the account expects.

    Returns:
        A list of `(row_number, {column: text})`, where the header is row 1
        and blank lines are skipped but still counted in the numbering.

    Raises:
        UploadError: If the file has no header or the header is wrong.
    """
    # `csv.reader` understands quoted cells such as "Coffee, large". It is
    # given the text through `io.StringIO`, which makes a string act like
    # an open file. The delimiter (the character between cells) comes from
    # the format, because a Sparkasse file uses `;` where others use `,`.
    lines = list(csv.reader(io.StringIO(text), delimiter=export_format.cell_separator))
    if not lines or _is_blank(lines[0]):
        raise UploadError("no transactions found (the file is empty)")

    names = _clean_header(lines[0])
    _check_header(names, export_format)

    # `start=2` because the header was line 1. Blank lines are skipped here,
    # but `enumerate` still counts them, so numbers match the file.
    rows = []
    for row_number, cells in enumerate(lines[1:], start=HEADER_ROW_NUMBER + 1):
        if _is_blank(cells):
            continue
        rows.append((row_number, _row_to_dict(names, cells, row_number)))
    return rows


def parse_text(
    text: str, export_format: ExportFormat
) -> list[ParsedBankRow | ParsedActivityRow]:
    """Check the header and parse every data row with the format's own function.

    This is the whole-file step an upload uses; tests call it too, so they
    run exactly the same path.

    Args:
        text: The decoded file text, header first.
        export_format: The layout the account expects.

    Returns:
        One parsed row per data line that moves money, in file order. Blank
        lines and rows the format's `parse_row` leaves out (it returns None)
        are not included.

    Raises:
        UploadError: If the header is wrong or any row is bad.
    """
    parsed_rows = []
    for row_number, row in read_rows(text, export_format):
        parsed_row = export_format.parse_row(row, row_number)

        # None means "this row moves no money": leave it out, count it nowhere.
        if parsed_row is None:
            continue
        parsed_rows.append(parsed_row)
    return parsed_rows


def parse_date(
    text: str, patterns: tuple[str, ...], row_number: int, column: str
) -> datetime.date:
    """Read a date using the first `strptime` pattern that fits.

    `strptime` also refuses impossible dates such as 30 February.

    Args:
        text: The cell's text.
        patterns: The patterns this format allows, e.g. `("%m/%d/%Y",)`.
        row_number: The file line, for the error message.
        column: The column name, for the error message.

    Returns:
        The date.

    Raises:
        UploadError: If no pattern fits.
    """
    cleaned = text.strip()
    for pattern in patterns:
        try:
            return datetime.datetime.strptime(cleaned, pattern).date()
        except ValueError:
            # Not this pattern (or not a real date); try the next one.
            continue
    raise UploadError(
        "not a valid date", row_number=row_number, column=column, bad_value=text
    )


def parse_money_cell(
    text: str, row_number: int, column: str, decimal_places: int = 2
) -> int:
    """Read a number cell as an exact integer, naming the cell if it fails.

    This wraps `money.parse_decimal_text` so that every number error in
    every format names the row and column.

    Args:
        text: The cell's text, such as "$1,234.56".
        row_number: The file line, for the error message.
        column: The column name, for the error message.
        decimal_places: 2 for cents, 4 for ten-thousandths.

    Returns:
        The amount as an integer in units of `10 ** -decimal_places`.

    Raises:
        UploadError: If the text is empty, unreadable, or too precise.
    """
    try:
        return parse_decimal_text(text, decimal_places)
    except ValueError as error:
        raise UploadError(
            "not a valid amount", row_number=row_number, column=column, bad_value=text
        ) from error


def pick_exactly_one(
    row: dict[str, str], first_column: str, second_column: str, row_number: int
) -> tuple[str, str]:
    """Return the one filled column of a pair such as Debit and Credit.

    Some banks put money out in one column and money in in another, and
    exactly one of the two should hold a number. A cell of only spaces
    counts as empty.

    Args:
        row: One data row, `{column: text}`.
        first_column: The first column of the pair, e.g. "Debit".
        second_column: The second column of the pair, e.g. "Credit".
        row_number: The file line, for the error message.

    Returns:
        `(column_name, text)` for the filled column, with spaces trimmed.

    Raises:
        UploadError: If both columns are filled or neither is.
    """
    first_text = row[first_column].strip()
    second_text = row[second_column].strip()

    # Exactly one filled means one is non-empty and the other is empty.
    if first_text and not second_text:
        return first_column, first_text
    if second_text and not first_text:
        return second_column, second_text
    raise UploadError(
        f"exactly one of {first_column} and {second_column} must be filled",
        row_number=row_number,
    )


def signed_amount_from_pair(
    row: dict[str, str], money_out_column: str, money_in_column: str, row_number: int
) -> int:
    """Work out a signed amount from a money-out / money-in column pair.

    Exactly one of the two columns is filled. The rule is
    amount = money in - money out, using each number's sign exactly as the
    file writes it: "5.00" in the money-out column is -500, and "-5.00" there
    is +500. Each bank's module explains why that holds for its files.

    Args:
        row: One data row, `{column: text}`.
        money_out_column: The column for money leaving, e.g. "Debit".
        money_in_column: The column for money arriving, e.g. "Credit".
        row_number: The file line, for error messages.

    Returns:
        Signed whole cents: negative for money out, positive for money in.

    Raises:
        UploadError: If both or neither column is filled, or the filled one
            is not a valid amount.
    """
    filled_column, amount_text = pick_exactly_one(
        row, money_out_column, money_in_column, row_number
    )
    amount_cents = parse_money_cell(amount_text, row_number, filled_column)
    if filled_column == money_out_column:
        return -amount_cents
    return amount_cents
