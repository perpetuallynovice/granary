"""Saving, listing and removing the past values the user types.

A *past value* is what one account was worth at the end of one past day, typed
from an old screenshot or bank statement (the "Add a past value" form on the
Accounts page). It becomes a fixed point of the balance history
(`finance/balance_history.py`), marked as an estimate.

Only four things are stored: the account, the day, the amount in cents in the
account's own currency, and when it was typed. Nothing is sent anywhere. The
screenshots themselves never come into the app.

One value can be typed, or several pasted at once, one "date amount" per line.
Either way every value is checked first, and all of them are stored or none.

A day holds one typed value. To change it, the new amount must be agreed to: the
first try raises `DayTakenError`, which lists the old and new amounts and carries
a *confirmation*, a short code made from exactly what it lists. Calling again with
that code replaces the old amounts. If anything differs by then, the code no
longer matches and nothing is saved.

Every refusal is a `PastValueError` whose text says what to fix, so the page
can show it as it is. Nothing is stored when a value is refused.
"""

import datetime
import hashlib
import sqlite3
from dataclasses import dataclass

from finance import db, money, typed_dates
from finance.sync import records as sync_records

MISSING_ACCOUNT_MESSAGE = "Choose an account."
MISSING_DATE_MESSAGE = "Choose the date of the value."
MISSING_AMOUNT_MESSAGE = "Type the amount."
UNKNOWN_ACCOUNT_MESSAGE = "That account no longer exists. Reload the page."
FUTURE_DATE_MESSAGE = "The date is after today. Choose today or an earlier day."
NOT_MONEY_MESSAGE = (
    "The amount is not an amount of money. Type it like 12,345.67: digits, at"
    " most two after the point."
)
NEGATIVE_BROKERAGE_MESSAGE = "A brokerage account cannot be worth less than zero."
SAME_DAY_MESSAGE = "{account} already has a typed value for {day}."
NOTHING_PASTED_MESSAGE = "Paste at least one line, such as 2025-11-30 24,692.89."
LINE_SHAPE_MESSAGE = "Type a date, a space, then the amount alone."
REPEATED_DAY_MESSAGE = "{day} is also on line {line}."
CHANGED_SINCE_MESSAGE = (
    "Something changed since the question. Nothing was saved. Save it again."
)
# Put around any message about one pasted line.
LINE_MESSAGE = "Line {line}: {problem} Nothing was saved."

_ACCOUNT_SQL = "SELECT name, currency, account_type FROM accounts WHERE account_id = ?"
_SAME_DAY_SQL = (
    "SELECT value_cents FROM past_values WHERE account_id = ? AND value_date = ?"
)
_REPLACE_SQL = (
    "UPDATE past_values SET value_cents = ?, currency = ?, entered_at = ?"
    " WHERE account_id = ? AND value_date = ?"
)
_INSERT_SQL = (
    "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
    " entered_at) VALUES (?, ?, ?, ?, ?)"
)
_DELETE_SQL = "DELETE FROM past_values WHERE past_value_id = ?"

# Every typed value, newest day first. `EXISTS (...)` is 1 when a sync saved a
# balance for the same account and day: the history then uses that balance
# instead (a saved balance beats a typed one).
_LIST_SQL = (
    "SELECT p.past_value_id, p.account_id, a.name AS account_name, p.value_date,"
    " p.value_cents, p.currency,"
    " EXISTS (SELECT 1 FROM balance_snapshots AS s"
    "   WHERE s.account_id = p.account_id AND s.as_of_date = p.value_date"
    "   AND s.currency = a.currency) AS saved_balance_used"
    " FROM past_values AS p"
    " JOIN accounts AS a ON a.account_id = p.account_id"
    " ORDER BY p.value_date DESC, a.name, p.past_value_id"
)


class PastValueError(ValueError):
    """A typed value was refused. The text says what to fix."""


@dataclass(frozen=True)
class Entry:
    """One value about to be stored: a day and an amount in cents."""

    value_date: datetime.date
    value_cents: int


@dataclass(frozen=True)
class Replacement:
    """A day that already has another amount."""

    value_date: datetime.date
    old_cents: int
    new_cents: int


class DayTakenError(PastValueError):
    """Some days already have another amount. Nothing was stored.

    Attributes:
        currency: The account's currency.
        replacements: The days, with their old and new amounts.
        confirmation: Give this back as `agreed` to replace exactly these.
    """

    def __init__(
        self,
        text: str,
        currency: str,
        replacements: tuple[Replacement, ...],
        confirmation: str,
    ) -> None:
        """Keep what the page needs to offer "Replace"."""
        super().__init__(text)
        self.currency = currency
        self.replacements = replacements
        self.confirmation = confirmation


@dataclass(frozen=True)
class SaveResult:
    """What a save did.

    Attributes:
        currency: The account's currency.
        saved: The values stored or replaced, in the order they were given.
        already: The values that were stored before with the same amount.
    """

    currency: str
    saved: tuple[Entry, ...]
    already: tuple[Entry, ...]


@dataclass(frozen=True)
class PastValue:
    """One typed past value, as the Accounts page lists it.

    Attributes:
        past_value_id: Its id (for the Remove button).
        account_id: The account.
        account_name: The account's name.
        value_date: The day it was true.
        value_cents: The amount in cents; money owed is negative.
        currency: The account's currency.
        saved_balance_used: True when a sync saved a balance for the same day,
            which the history uses instead.
    """

    past_value_id: int
    account_id: int
    account_name: str
    value_date: datetime.date
    value_cents: int
    currency: str
    saved_balance_used: bool


def _require_filled(
    account_id: int | None, value_date: datetime.date | None, amount_text: str | None
) -> str:
    """Refuse a form with an empty field.

    Args:
        account_id: The chosen account, or None.
        value_date: The chosen day, or None.
        amount_text: The typed amount, or None.

    Returns:
        The amount text without spaces at the ends.

    Raises:
        PastValueError: Naming the first empty field.
    """
    if account_id is None:
        raise PastValueError(MISSING_ACCOUNT_MESSAGE)
    if value_date is None:
        raise PastValueError(MISSING_DATE_MESSAGE)
    if amount_text is None or not amount_text.strip():
        raise PastValueError(MISSING_AMOUNT_MESSAGE)
    return amount_text.strip()


def _read_amount(amount_text: str) -> int:
    """Turn the typed amount into cents, or say what is wrong with it.

    Args:
        amount_text: The amount as typed, such as "12,345.67".

    Returns:
        The amount in cents.

    Raises:
        PastValueError: With the specific advice for a decimal comma or a huge
            number, else a general message ("12.345", "abc").
    """
    try:
        return money.parse_typed_cents(amount_text)
    except ValueError as error:
        advice = money.typed_amount_advice(amount_text)
        raise PastValueError(advice or NOT_MONEY_MESSAGE) from error


def _read_account(
    connection: sqlite3.Connection, account_id: int | None
) -> sqlite3.Row:
    """Give the chosen account's name, currency and type.

    Raises:
        PastValueError: If none is chosen or it no longer exists.
    """
    if account_id is None:
        raise PastValueError(MISSING_ACCOUNT_MESSAGE)
    account = connection.execute(_ACCOUNT_SQL, (account_id,)).fetchone()
    if account is None:
        raise PastValueError(UNKNOWN_ACCOUNT_MESSAGE)
    return account


def _check_entry(
    account: sqlite3.Row,
    value_date: datetime.date,
    amount_text: str,
    today: datetime.date,
) -> Entry:
    """Check one day and amount against an account.

    Raises:
        PastValueError: If the date is after today, the amount is not money, or a
            brokerage amount is negative.
    """
    if value_date > today:
        raise PastValueError(FUTURE_DATE_MESSAGE)
    value_cents = _read_amount(amount_text)
    # A brokerage account is the one kind with no account type.
    if account["account_type"] is None and value_cents < 0:
        raise PastValueError(NEGATIVE_BROKERAGE_MESSAGE)
    return Entry(value_date, value_cents)


def _read_line(account: sqlite3.Row, line: str, today: datetime.date) -> Entry:
    """Read one pasted "date amount" line.

    The amount is the last word, because a date may hold spaces ("Nov 30, 2025").

    Raises:
        PastValueError: If the line is not a date and an amount.
    """
    parts = line.rsplit(maxsplit=1)
    if len(parts) != 2:
        raise PastValueError(LINE_SHAPE_MESSAGE)
    try:
        value_date = typed_dates.read_typed_date(parts[0])
    except typed_dates.TypedDateError as error:
        raise PastValueError(LINE_SHAPE_MESSAGE) from error
    return _check_entry(account, value_date, parts[1], today)


def _read_lines(
    account: sqlite3.Row, pasted_text: str | None, today: datetime.date
) -> list[Entry]:
    """Read every pasted line before anything is stored. Empty lines are skipped.

    Raises:
        PastValueError: Naming the first wrong line, counted as the box shows them.
    """
    entries = []
    line_of_day: dict[datetime.date, int] = {}
    for number, line in enumerate((pasted_text or "").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = _read_line(account, line.strip(), today)
            if entry.value_date in line_of_day:
                raise PastValueError(
                    REPEATED_DAY_MESSAGE.format(
                        day=typed_dates.day_text(entry.value_date),
                        line=line_of_day[entry.value_date],
                    )
                )
        except PastValueError as refusal:
            message = LINE_MESSAGE.format(line=number, problem=refusal)
            raise PastValueError(message) from refusal
        line_of_day[entry.value_date] = number
        entries.append(entry)

    if not entries:
        raise PastValueError(NOTHING_PASTED_MESSAGE)
    return entries


def _confirmation(account_id: int, entries: list[Entry], stored: list) -> str:
    """Make a short code of what would be written and what it would replace.

    A *hash* turns any text into a short code; a different text gives a different
    code. `stored` holds the amount now stored for each entry, or None.
    """
    lines = sorted(
        (entry.value_date.isoformat(), entry.value_cents, old)
        for entry, old in zip(entries, stored, strict=True)
    )
    return hashlib.sha256(repr((account_id, lines)).encode()).hexdigest()[:16]


def _store(
    connection: sqlite3.Connection,
    account_id: int,
    account: sqlite3.Row,
    entries: list[Entry],
    agreed: str | None,
    now: datetime.datetime | None,
) -> SaveResult:
    """Store checked entries: all of them, or none.

    Args:
        connection: An open connection.
        account_id: The account.
        account: Its row from `_ACCOUNT_SQL`.
        entries: The checked values, one per day.
        agreed: The confirmation of a `DayTakenError`, to replace; else None.
        now: The time to record as "typed at"; None for the current time.

    Raises:
        DayTakenError: If a day has another amount and that was not agreed to.
    """
    currency = account["currency"]
    typed_at = sync_records.sync_time(now)
    # The checks and the writes share one write transaction, so nothing can change
    # between them, and a failure part way leaves nothing behind.
    with db.write_transaction(connection):
        stored = []
        for entry in entries:
            day = (account_id, entry.value_date.isoformat())
            row = connection.execute(_SAME_DAY_SQL, day).fetchone()
            stored.append(None if row is None else row["value_cents"])

        pairs = list(zip(entries, stored, strict=True))
        replacements = tuple(
            Replacement(entry.value_date, old, entry.value_cents)
            for entry, old in pairs
            if old is not None and old != entry.value_cents
        )
        confirmation = _confirmation(account_id, entries, stored)
        if replacements and agreed != confirmation:
            days = ", ".join(typed_dates.day_text(r.value_date) for r in replacements)
            message = SAME_DAY_MESSAGE.format(account=account["name"], day=days)
            raise DayTakenError(message, currency, replacements, confirmation)
        # A second press of Replace finds everything stored already, which is fine.
        # A day that is still free means this is not what was asked about.
        if agreed is not None and agreed != confirmation and None in stored:
            raise PastValueError(CHANGED_SINCE_MESSAGE)

        for entry, old in pairs:
            day_text = entry.value_date.isoformat()
            if old is None:
                values = (account_id, day_text, entry.value_cents, currency, typed_at)
                connection.execute(_INSERT_SQL, values)
            elif old != entry.value_cents:
                values = (entry.value_cents, currency, typed_at, account_id, day_text)
                connection.execute(_REPLACE_SQL, values)
    return SaveResult(
        currency=currency,
        saved=tuple(entry for entry, old in pairs if old != entry.value_cents),
        already=tuple(entry for entry, old in pairs if old == entry.value_cents),
    )


def add_past_value(
    connection: sqlite3.Connection,
    account_id: int | None,
    value_date: datetime.date | None,
    amount_text: str | None,
    today: datetime.date,
    now: datetime.datetime | None = None,
    agreed: str | None = None,
) -> SaveResult:
    """Check one typed value and save it.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The chosen account, or None.
        value_date: The day the value was true, or None.
        amount_text: The amount as typed, in the account's currency. A
            checking or card value may be negative; a brokerage value may not.
        today: Today's date (passed in, so tests do not depend on the clock).
        now: The time to record as "typed at"; None for the current time.
        agreed: The confirmation of a `DayTakenError`, to replace that day's value.

    Returns:
        What was stored.

    Raises:
        DayTakenError: If the day has another amount and `agreed` does not match.
        PastValueError: If a field is missing, the account is unknown, the date
            is after today, the amount is not money, or a brokerage amount is
            negative.
    """
    amount_text = _require_filled(account_id, value_date, amount_text)
    account = _read_account(connection, account_id)
    entry = _check_entry(account, value_date, amount_text, today)
    return _store(connection, account_id, account, [entry], agreed, now)


def add_pasted_values(
    connection: sqlite3.Connection,
    account_id: int | None,
    pasted_text: str | None,
    today: datetime.date,
    now: datetime.datetime | None = None,
    agreed: str | None = None,
) -> SaveResult:
    """Check every pasted "date amount" line, then save all of them or none.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The chosen account, or None.
        pasted_text: One value per line.
        today: Today's date.
        now: The time to record as "typed at"; None for the current time.
        agreed: The confirmation of a `DayTakenError`, to replace those values.

    Returns:
        What was stored.

    Raises:
        DayTakenError: If days have other amounts and `agreed` does not match.
        PastValueError: If the account is unknown, nothing was pasted, or a line
            is wrong (the message names it).
    """
    account = _read_account(connection, account_id)
    entries = _read_lines(account, pasted_text, today)
    return _store(connection, account_id, account, entries, agreed, now)


def remove_past_value(connection: sqlite3.Connection, past_value_id: int) -> bool:
    """Delete one typed value. There is no undo: it can be typed again.

    Args:
        connection: An open connection from `db.connect()`.
        past_value_id: The value's id.

    Returns:
        True when it was deleted, False when there was no such value (for
        example, already removed in another window).
    """
    cursor = connection.execute(_DELETE_SQL, (past_value_id,))
    return cursor.rowcount == 1


def list_past_values(connection: sqlite3.Connection) -> list[PastValue]:
    """List every typed value, newest day first.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The values, each saying whether a saved balance is used for its day.
    """
    return [
        PastValue(
            past_value_id=row["past_value_id"],
            account_id=row["account_id"],
            account_name=row["account_name"],
            value_date=datetime.date.fromisoformat(row["value_date"]),
            value_cents=row["value_cents"],
            currency=row["currency"],
            saved_balance_used=bool(row["saved_balance_used"]),
        )
        for row in connection.execute(_LIST_SQL)
    ]
