"""Read the CSV export of a Sparkasse checking account (Girokonto).

Sparkasse offers several download formats. This module reads the one called
"CSV-CAMT". It differs from the other banks in these ways:

- Cells are separated by semicolons (`;`) and every cell is in double
  quotes. `common.py` reads the separator from the format.
- The text is Windows-1252 (so `ä` is one byte); `common.decode_csv_bytes`
  already falls back to it when UTF-8 fails.
- Amounts are German: `.` between thousands, `,` before exactly two cent
  digits, a `-` only on money OUT, and no euro sign: `-1.234,56`, `250,00`.
- Dates in `Buchungstag` have a two-digit year: `04.02.26`.

The header has 17 columns (written here without accents, as the bank does).
We read only these seven:

- `Buchungstag`: the booking date. Used for every row without a purchase time.
- `Buchungstext`: the kind of payment (`FOLGELASTSCHRIFT`, `KARTENZAHLUNG`,
  ...). Kept as the row's bank category, and used to spot card payments.
- `Verwendungszweck`: the note. For a card payment it starts with the
  purchase timestamp, `2026-02-01T14:32 ...`.
- `Beguenstigter/Zahlungspflichtiger`: the payee (or payer).
- `Betrag`: the signed amount.
- `Waehrung`: the currency; it must say `EUR`.
- `Info`: `Umsatz gebucht` (booked) or `Umsatz vorgemerkt` (pending).

The other ten columns (account IBAN, value date, mandate references, and so
on) must be in the header but are never read or stored.

Rules that surprise a beginner:

- A card payment is dated by the PURCHASE timestamp in the note, because the
  booking date can be days later (even in the next month). Other rows use the
  booking date. The bank renames its card payments now and then, so a row whose
  note starts with such a timestamp counts as one even under an unknown name
  (see `row_day`, which the Enable Banking reader uses too).
- A PayPal row names the real shop only inside the note ("Ihr Einkauf bei
  Example Shop"). We put that shop name FIRST in the description, because the
  shop memory keys on the first words of a description.
- A pending row is read by `Info` alone and becomes a *placeholder* (a stand-in
  row with no real date or amount). The upload step counts and drops it.
- A row whose amount is zero (the quarterly `ABSCHLUSS` rows) moves no money.
  It is left out and counted nowhere.
- The export has no bank reference number, so the duplicate check uses date,
  amount and description (see `finance/dedup.py`).

The one `ExportFormat` value at the bottom of this file is what the rest of
the app uses.
"""

import datetime
import re

from finance.parsers.common import (
    BANK_KIND,
    CHECKING,
    SEMICOLON,
    ExportFormat,
    ParsedBankRow,
    UploadError,
    parse_date,
    parse_money_cell,
)

# The seven columns we read.
BOOKING_DATE_COLUMN = "Buchungstag"
PAYMENT_TYPE_COLUMN = "Buchungstext"
NOTE_COLUMN = "Verwendungszweck"
PAYEE_COLUMN = "Beguenstigter/Zahlungspflichtiger"
AMOUNT_COLUMN = "Betrag"
CURRENCY_COLUMN = "Waehrung"
INFO_COLUMN = "Info"

# Every column the header must have (the ten we do not read included).
SPARKASSE_CHECKING_COLUMNS = frozenset(
    {
        "Auftragskonto",
        BOOKING_DATE_COLUMN,
        "Valutadatum",
        PAYMENT_TYPE_COLUMN,
        NOTE_COLUMN,
        "Glaeubiger ID",
        "Mandatsreferenz",
        "Kundenreferenz (End-to-End)",
        "Sammlerreferenz",
        "Lastschrift Ursprungsbetrag",
        "Auslagenersatz Ruecklastschrift",
        PAYEE_COLUMN,
        "Kontonummer/IBAN",
        "BIC (SWIFT-Code)",
        AMOUNT_COLUMN,
        CURRENCY_COLUMN,
        INFO_COLUMN,
    }
)

# `%y` is a two-digit year; Python reads 00 to 68 as 2000 to 2068.
BOOKING_DATE_PATTERNS = ("%d.%m.%y",)

# The purchase date inside a card note is written year-month-day.
CARD_NOTE_DATE_PATTERNS = ("%Y-%m-%d",)

# A card note starts with `2026-02-01T14:32`. Group 1 captures the date part.
CARD_NOTE_DATE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}")

# The `Buchungstext` values that mean "paid by card" (including phone wallets).
# The bank wrote Apple Pay out in full in an older export and shortens it in
# newer ones.
CARD_PAYMENT_TYPES = (
    "KARTENZAHLUNG",
    "DIGITALE KARTE (APPLE PAY)",
    "DIG. KARTE (APPLE PAY)",
    "E-COM (APPLE PAY)",
)

# Under a name the list above does not know, a purchase time is believed only
# this long before the booking. It keeps a date someone typed into a transfer's
# note from being taken for a purchase.
LONGEST_BOOKING_DELAY = datetime.timedelta(days=31)

# The account is in euros, and every row must say so.
ACCOUNT_CURRENCY = "EUR"

# The two values of `Info` we accept.
BOOKED_INFO = "Umsatz gebucht"
PENDING_INFO = "Umsatz vorgemerkt"

# A pending row has no usable date, so the placeholder gets the earliest date.
# It never reaches the database: `uploads._drop_pending` removes it first.
PENDING_PLACEHOLDER_DATE = datetime.date.min

# PayPal notes end with this phrase followed by the shop's name.
PAYPAL_SHOP_PHRASE = "Ihr Einkauf bei"

# Placed between the parts of a description: shop / payee / note.
DESCRIPTION_JOINER = " / "

# The one accepted shape of `Betrag`. A "verbose" regular expression lets us
# put a comment on each line.
SPARKASSE_AMOUNT_PATTERN = re.compile(
    r"""
    -?                          # a minus only on money out; money in has no sign
    (?:
        \d{1,3}(?:\.\d{3})+     # thousands: 1.234 or 12.345.678
        |
        \d+                     # or plain digits: 12 or 1234
    )
    ,                           # the comma before the cents
    \d{2}                       # exactly two cent digits
    """,
    re.VERBOSE,
)


def _pending_row(row_number: int) -> ParsedBankRow:
    """Make the stand-in for a pending row.

    A *placeholder* is a row with the right shape but no real content. The
    upload step counts it as pending and drops it before any of its fields
    are read, so the made-up date and amount are never stored.

    Args:
        row_number: The file line, kept so the row can still be traced.

    Returns:
        A not-posted row with the earliest date, zero cents, no description.
    """
    return ParsedBankRow(
        row_number=row_number,
        txn_date=PENDING_PLACEHOLDER_DATE,
        amount_cents=0,
        description="",
        is_posted=False,
    )


def _booking_state(row: dict[str, str], row_number: int) -> bool:
    """Say whether the bank has booked the row (False for a pending one).

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for the error message.

    Returns:
        True for `Umsatz gebucht`, False for `Umsatz vorgemerkt`.

    Raises:
        UploadError: For any other `Info` value, since we cannot tell whether
            the money really moved.
    """
    info = row[INFO_COLUMN].strip()
    if info == BOOKED_INFO:
        return True
    if info == PENDING_INFO:
        return False
    raise UploadError(
        "unknown booking status",
        row_number=row_number,
        column=INFO_COLUMN,
        bad_value=row[INFO_COLUMN],
    )


def _check_currency(row: dict[str, str], row_number: int) -> None:
    """Refuse a row that is not in euros.

    The account stores euros, so a row in another currency would be stored
    with the wrong meaning.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for the error message.

    Raises:
        UploadError: If `Waehrung` is not `EUR`.
    """
    if row[CURRENCY_COLUMN].strip() != ACCOUNT_CURRENCY:
        raise UploadError(
            f"currency must be {ACCOUNT_CURRENCY}",
            row_number=row_number,
            column=CURRENCY_COLUMN,
            bad_value=row[CURRENCY_COLUMN],
        )


def _amount_cents(row: dict[str, str], row_number: int) -> int:
    """Read `Betrag` as signed whole cents.

    `common.parse_money_cell` already turns plain decimal text into exact
    cents, so we only rewrite the German text and never do arithmetic here.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for the error message.

    Returns:
        Whole cents: negative for money out, positive for money in.

    Raises:
        UploadError: If the text is not in the form `-1.234,56`.
    """
    text = row[AMOUNT_COLUMN].strip()
    if not SPARKASSE_AMOUNT_PATTERN.fullmatch(text):
        raise UploadError(
            "amount is not in the form -1.234,56 (two cent digits, no euro sign)",
            row_number=row_number,
            column=AMOUNT_COLUMN,
            bad_value=row[AMOUNT_COLUMN],
        )

    # Order matters: remove the thousands dots first, so the comma we turn
    # into a dot afterwards is the only dot left.
    plain_text = text.replace(".", "").replace(",", ".")
    return parse_money_cell(plain_text, row_number, AMOUNT_COLUMN)


def _txn_date(
    row: dict[str, str], row_number: int, booking_day: datetime.date
) -> datetime.date:
    """Pick the transaction date: purchase day for cards, booking day otherwise.

    The value date (`Valutadatum`) is never read.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for the error message.
        booking_day: The row's booking date, already read.

    Returns:
        The date.

    Raises:
        UploadError: If a known card payment has no readable purchase date, so
            that a change in the bank's note layout is noticed.
    """
    payment_type = row[PAYMENT_TYPE_COLUMN].strip()
    note = row[NOTE_COLUMN].strip()

    if is_card_payment(payment_type):
        purchase_date = purchase_date_text(note)
        if purchase_date is None:
            raise UploadError(
                "card payment note does not start with a purchase date",
                row_number=row_number,
                column=NOTE_COLUMN,
                bad_value=row[NOTE_COLUMN],
            )
        # Refuses a day that does not exist, such as 2026-02-30.
        parse_date(purchase_date, CARD_NOTE_DATE_PATTERNS, row_number, NOTE_COLUMN)

    return row_day(payment_type, note, booking_day)


def shop_name(note: str) -> str:
    """Find the shop a PayPal note names, or an empty string.

    The shop is the text after the LAST "Ihr Einkauf bei" in the note. Putting
    it first in the description matters because `merchant_text`
    reads the text before the first separator as the merchant: with the shop
    first, every PayPal shop gets its own key instead of all sharing
    `PAYPAL EUROPE`. A card payee's town no longer leaks into the key either,
    because `merchant_text` cuts a card row at the payee's first `/`.

    Args:
        note: The trimmed `Verwendungszweck` text.

    Returns:
        The trimmed shop name, or "" when there is no phrase or nothing
        after it.
    """
    _before, phrase, after = note.rpartition(PAYPAL_SHOP_PHRASE)
    if not phrase:
        return ""
    return after.strip()


def join_description(payee: str, note: str) -> str:
    """Put a row's text together: shop, payee and note, filled parts only.

    The Enable Banking reader uses this too, so that the same purchase has the
    same text whether it came from a file or from a sync, and rules keep
    matching it.

    Args:
        payee: The trimmed name of the other party, or "".
        note: The trimmed note, or "".

    Returns:
        The parts joined with `DESCRIPTION_JOINER`, or "" when all are empty.
    """
    parts = []
    for part in (shop_name(note), payee, note):
        if part:
            parts.append(part)
    return DESCRIPTION_JOINER.join(parts)


def purchase_date_text(note: str) -> str | None:
    """Find the purchase date a card note starts with.

    Args:
        note: The trimmed note, such as `2026-02-01T14:32 Debitk.1 2027-12`.

    Returns:
        The date as written (`2026-02-01`), not yet checked to be a real day,
        or None when the note does not start with a date and time.
    """
    note_match = CARD_NOTE_DATE_PATTERN.match(note)
    return None if note_match is None else note_match.group(1)


def is_card_payment(payment_type: str) -> bool:
    """Say whether a kind of payment is one the bank is known to use for cards.

    Args:
        payment_type: The trimmed `Buchungstext`, or Enable Banking's word.

    Returns:
        True for a word in `CARD_PAYMENT_TYPES`, capitals ignored.
    """
    return payment_type.upper() in CARD_PAYMENT_TYPES


def purchase_day(note: str) -> datetime.date | None:
    """Read the purchase day a note starts with.

    Args:
        note: The trimmed note.

    Returns:
        The day, or None when there is none or it is not a real day.
    """
    written = purchase_date_text(note)
    if written is None:
        return None
    try:
        return datetime.date.fromisoformat(written)
    except ValueError:
        return None


def row_day(payment_type: str, note: str, booking_day: datetime.date) -> datetime.date:
    """Choose a row's date: the day of the purchase if the note says it.

    This is the ONE date rule for Sparkasse rows. The CSV reader, the Enable
    Banking reader and the report of wrongly dated rows all use it. The two
    sources can still differ in one rare case: a purchase booked more than 31
    days later, whose kind of payment is known in one source and not in the
    other.

    Args:
        payment_type: The bank's kind of payment, or "".
        note: The trimmed note.
        booking_day: The day the bank booked the row.

    Returns:
        The purchase day for a known card payment, and for a row of any other
        kind when its purchase time lies on the booking day or up to
        `LONGEST_BOOKING_DELAY` before it. Otherwise the booking day.
    """
    bought_on = purchase_day(note)
    if bought_on is None:
        return booking_day
    if is_card_payment(payment_type):
        return bought_on
    is_believable = booking_day - LONGEST_BOOKING_DELAY <= bought_on <= booking_day
    return bought_on if is_believable else booking_day


def _description(row: dict[str, str], row_number: int) -> str:
    """Build the description: shop, payee and note, filled parts only.

    Args:
        row: One data row, `{column: text}`.
        row_number: The file line, for the error message.

    Returns:
        The parts joined with `DESCRIPTION_JOINER`.

    Raises:
        UploadError: If every part is empty (the row would be unreadable and
            could not be told apart from another).
    """
    payee = row[PAYEE_COLUMN].strip()
    note = row[NOTE_COLUMN].strip()

    text = join_description(payee, note)
    if not text:
        raise UploadError("row has no payee and no note", row_number=row_number)
    return text


def parse_checking_row(row: dict[str, str], row_number: int) -> ParsedBankRow | None:
    """Turn one Sparkasse checking row into a `ParsedBankRow`.

    The reading order matters (see the module docstring): a pending row is
    read by `Info` alone, and a zero row is left out before its date and text
    are read, because those rows may have empty cells.

    Args:
        row: One data row, `{column: text}`, as `read_rows` gives it.
        row_number: The file line it came from (header = 1).

    Returns:
        The parsed row, a placeholder for a pending row, or None for a row
        that moves no money.

    Raises:
        UploadError: For a bad status, currency, amount, date or text,
            naming the row and column.
    """
    # Step 1: pending rows are only counted, so nothing else is read.
    if not _booking_state(row, row_number):
        return _pending_row(row_number)

    # Step 2: the currency, before the zero rule, so a foreign row is refused.
    _check_currency(row, row_number)

    # Step 3: the amount. Zero means no money moved: leave the row out.
    amount_cents = _amount_cents(row, row_number)
    if amount_cents == 0:
        return None

    # Step 4: the dates and the description. The booking day is kept beside the
    # row's own date, so that a purchase stored under it is recognised.
    booking_day = parse_date(
        row[BOOKING_DATE_COLUMN], BOOKING_DATE_PATTERNS, row_number, BOOKING_DATE_COLUMN
    )
    return ParsedBankRow(
        row_number=row_number,
        txn_date=_txn_date(row, row_number, booking_day),
        amount_cents=amount_cents,
        description=_description(row, row_number),
        is_posted=True,
        bank_category=row[PAYMENT_TYPE_COLUMN].strip(),
        booked_on=booking_day,
    )


# The layout as data. `finance/parsers/__init__.py` registers it by key.
SPARKASSE_CHECKING = ExportFormat(
    key="sparkasse_checking",
    label="Sparkasse checking",
    columns=SPARKASSE_CHECKING_COLUMNS,
    kind=BANK_KIND,
    parse_row=parse_checking_row,
    suggested_account_type=CHECKING,
    cell_separator=SEMICOLON,
)
