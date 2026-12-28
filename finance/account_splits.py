"""Storing how a brokerage account is divided, and reading it back.

How it fits the app: on the Investments page, "Change" opens a window in which the user
divides an account into current use and short-term savings. `read_window` gives that
window its contents and `save_split` stores the choice. `read_accounts` gives the page
each account with its newest balance, its holdings and its split. The math is in
`finance/money_purpose.py`.

Two of the app's own tables hold the choices (`schema.sql`):

- `account_splits`: the method and the percentage. No row means "Not divided yet".
- `holding_marks`: one row per marked holding. No row means "Not marked yet".

Two rules a reader should know:

- **The newest usable day.** Marks need holdings. When the last sync brought no list of
  holdings, the newest day that has both a balance and holdings is used, if it is at
  most 7 days older than the newest balance.
- **A mark can end.** Once a holding was worth $0.00, its mark never counts again (see
  `money_purpose.ended_marks`). The row stays; it is ignored when reading, because a
  bank sync should not write marks.

A split changes nothing but the visual "What the money is for". No balance, holding or
row of the bank is ever written here.
"""

import datetime
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field

from finance import db, money_purpose
from finance.money_purpose import (
    CASH_KEY,
    CURRENT_USE,
    METHOD_HOLDINGS,
    METHOD_PERCENTAGE,
    SAVINGS,
    Holding,
    HoldingKey,
    Mark,
    Parts,
)
from finance.sync.links import is_brokerage_format

# How much older than the newest balance a day with holdings may be.
MOST_DAYS_WITHOUT_HOLDINGS = 7

BAD_PERCENT_TEXT = "Type a whole number from 0 to 100."
NOT_POSSIBLE_TEXT = "This account cannot be divided. Reload the page."
CHANGED_TEXT = "The holdings have changed. Open the window again. Nothing was saved."

_ACCOUNTS_SQL = (
    "SELECT account_id, name, owner, currency, export_format, is_long_term"
    " FROM accounts ORDER BY account_id"
)
# A balance in another currency than its account's cannot be used.
_NEWEST_SAVED_SQL = (
    "SELECT as_of_date, fetched_at, service, balance_cents, signs_proven"
    " FROM balance_snapshots WHERE account_id = ? AND currency = ?"
    " ORDER BY as_of_date DESC, fetched_at DESC, snapshot_id DESC LIMIT 1"
)
_NEWEST_WITH_HOLDINGS_SQL = (
    "SELECT as_of_date, fetched_at, service, balance_cents, signs_proven"
    " FROM balance_snapshots WHERE account_id = ? AND currency = ?"
    " AND holding_count IS NOT NULL"
    " ORDER BY as_of_date DESC, fetched_at DESC, snapshot_id DESC LIMIT 1"
)
_NEWEST_TYPED_SQL = (
    "SELECT value_date, value_cents FROM past_values"
    " WHERE account_id = ? AND currency = ? ORDER BY value_date DESC LIMIT 1"
)
# The holdings of one sync: they share its day, its time and its service.
_HOLDINGS_SQL = (
    "SELECT symbol, description, shares_hundred_millionths, market_value_cents,"
    " cost_basis_cents, currency FROM holding_snapshots"
    " WHERE account_id = ? AND service = ? AND as_of_date = ? AND fetched_at = ?"
    " ORDER BY position"
)
# Every row of the syncs that listed something at $0.00 (or below), after a given row.
# Whether a holding really was at $0.00 is decided in Python, because the same symbol
# can stand in two rows.
_ROWS_OF_SYNCS_WITH_A_ZERO_SQL = (
    "SELECT h.holding_id, h.symbol, h.description, h.market_value_cents, h.service,"
    " h.as_of_date, h.fetched_at FROM holding_snapshots AS h"
    " WHERE h.account_id = ? AND h.holding_id > ? AND EXISTS ("
    "   SELECT 1 FROM holding_snapshots AS z WHERE z.account_id = h.account_id"
    "   AND z.as_of_date = h.as_of_date AND z.fetched_at = h.fetched_at"
    "   AND z.service = h.service AND z.market_value_cents <= 0)"
)
_NEWEST_HOLDING_ROW_SQL = (
    "SELECT COALESCE(MAX(holding_id), 0) AS newest FROM holding_snapshots"
    " WHERE account_id = ?"
)
_SPLIT_SQL = "SELECT method, savings_percent FROM account_splits WHERE account_id = ?"
_MARKS_SQL = (
    "SELECT holding_kind, holding_key, purpose, after_holding_id FROM holding_marks"
    " WHERE account_id = ?"
)
# "ON CONFLICT ... DO UPDATE" changes the row that is there instead of adding one. The
# percentage is left alone when marks are saved, so it is there after switching back.
_SAVE_PERCENTAGE_SQL = (
    "INSERT INTO account_splits (account_id, method, savings_percent, saved_at)"
    " VALUES (?, 'percentage', ?, ?) ON CONFLICT (account_id) DO UPDATE SET"
    " method = excluded.method, savings_percent = excluded.savings_percent,"
    " saved_at = excluded.saved_at"
)
_SAVE_HOLDINGS_METHOD_SQL = (
    "INSERT INTO account_splits (account_id, method, saved_at)"
    " VALUES (?, 'holdings', ?) ON CONFLICT (account_id) DO UPDATE SET"
    " method = excluded.method, saved_at = excluded.saved_at"
)
_SAVE_MARK_SQL = (
    "INSERT INTO holding_marks (account_id, holding_kind, holding_key, purpose,"
    " after_holding_id, saved_at) VALUES (?, ?, ?, ?, ?, ?)"
    " ON CONFLICT (account_id, holding_kind, holding_key) DO UPDATE SET"
    " purpose = excluded.purpose, after_holding_id = excluded.after_holding_id,"
    " saved_at = excluded.saved_at"
)
_REMOVE_MARK_SQL = (
    "DELETE FROM holding_marks"
    " WHERE account_id = ? AND holding_kind = ? AND holding_key = ?"
)


class SplitError(Exception):
    """A split that cannot be saved. Its text can be shown and names no holding."""


@dataclass(frozen=True)
class BalanceThen:
    """What an account was worth on one day.

    Attributes:
        day: The day.
        cents: The balance, in the account's currency.
        signs_proven: False when it must carry the star.
        is_typed: True for a value typed by hand.
    """

    day: datetime.date
    cents: int
    signs_proven: bool = True
    is_typed: bool = False


@dataclass(frozen=True)
class DividedAccount:
    """A brokerage account with its newest figures and how it is divided.

    Attributes:
        account_id: The account.
        name: Its name.
        owner: Its owner's code.
        currency: Its currency.
        is_long_term: True for money meant for later; a split is then ignored.
        newest: The newest known value, or None when there is none.
        holdings_day: The newest usable day with holdings, or None.
        holdings: The holdings of that day, those worth $0.00 left out.
        method: How it is divided, or None for "Not divided yet".
        savings_percent: The stored percentage, or None.
        marks: What each holding is marked as; only marks that still count.
    """

    account_id: int
    name: str
    owner: str
    currency: str
    is_long_term: bool
    newest: BalanceThen | None = None
    holdings_day: BalanceThen | None = None
    holdings: tuple[Holding, ...] = ()
    method: str | None = None
    savings_percent: int | None = None
    marks: Mapping[HoldingKey, str] = field(default_factory=dict)


@dataclass(frozen=True)
class WindowHolding:
    """One line of the window: a holding, or "Cash not listed".

    Attributes:
        key: What it is known by.
        name: Its name.
        symbol: Its symbol, or "".
        value_cents: What it is worth.
        purpose: What it is marked as, or None.
    """

    key: HoldingKey
    name: str
    symbol: str
    value_cents: int
    purpose: str | None


@dataclass(frozen=True)
class SplitWindow:
    """What the window "Divide K Brokerage" shows.

    Attributes:
        account_id: The account.
        name: Its name.
        currency: Its currency.
        method: The method in use; marks when none was chosen yet.
        savings_percent: The stored percentage, or None.
        newest: The newest known value. One percentage divides it.
        holdings_day: The balance the marks divide, or None without holdings.
        lines: The holdings worth something, then "Cash not listed" when there is any.
    """

    account_id: int
    name: str
    currency: str
    method: str
    savings_percent: int | None
    newest: BalanceThen
    holdings_day: BalanceThen | None
    lines: tuple[WindowHolding, ...]


# --- Reading ------------------------------


def _saved_balance(row: sqlite3.Row) -> BalanceThen:
    """Turn a stored balance into a `BalanceThen`."""
    day = datetime.date.fromisoformat(row["as_of_date"])
    return BalanceThen(day, row["balance_cents"], bool(row["signs_proven"]))


def _read_newest(
    connection: sqlite3.Connection, account_id: int, currency: str
) -> BalanceThen | None:
    """Read an account's newest known value; a saved one wins over a typed one."""
    saved = connection.execute(_NEWEST_SAVED_SQL, (account_id, currency)).fetchone()
    typed = connection.execute(_NEWEST_TYPED_SQL, (account_id, currency)).fetchone()
    newest = None if saved is None else _saved_balance(saved)
    if typed is None:
        return newest
    typed_day = datetime.date.fromisoformat(typed["value_date"])
    if newest is not None and newest.day >= typed_day:
        return newest
    return BalanceThen(typed_day, typed["value_cents"], is_typed=True)


def _as_holding(row: sqlite3.Row) -> Holding:
    """Turn a stored holding row into a `Holding`."""
    key = money_purpose.holding_key(row["symbol"], row["description"])
    return Holding(
        key=key,
        name=row["description"].strip() or key[1],
        symbol=row["symbol"].strip(),
        value_cents=row["market_value_cents"],
        shares_hundred_millionths=row["shares_hundred_millionths"],
        cost_cents=row["cost_basis_cents"],
    )


def read_holdings(
    connection: sqlite3.Connection,
    account_id: int,
    currency: str,
    snapshot: sqlite3.Row,
) -> list[Holding] | None:
    """Read the holdings that were saved together with one balance.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        currency: The account's currency.
        snapshot: The balance's row: its `service`, `as_of_date` and `fetched_at`.

    Returns:
        The holdings, joined by key, those worth $0.00 included. None when one of them
        is in another currency: it could not be added to the balance.
    """
    sync = (snapshot["service"], snapshot["as_of_date"], snapshot["fetched_at"])
    rows = connection.execute(_HOLDINGS_SQL, (account_id, *sync)).fetchall()
    if any(row["currency"] != currency for row in rows):
        return None
    return money_purpose.join_holdings(_as_holding(row) for row in rows)


def _read_holdings_day(
    connection: sqlite3.Connection,
    account_id: int,
    currency: str,
    newest: BalanceThen,
) -> tuple[BalanceThen | None, tuple[Holding, ...]]:
    """Read the newest usable day: its balance, and its holdings worth something."""
    row = connection.execute(
        _NEWEST_WITH_HOLDINGS_SQL, (account_id, currency)
    ).fetchone()
    if row is None:
        return None, ()
    balance = _saved_balance(row)
    if (newest.day - balance.day).days > MOST_DAYS_WITHOUT_HOLDINGS:
        return None, ()
    holdings = read_holdings(connection, account_id, currency, row)
    if holdings is None:
        return None, ()
    return balance, tuple(money_purpose.worth_something(holdings))


def _zero_rows(
    connection: sqlite3.Connection, account_id: int, after_holding_id: int
) -> list[tuple[HoldingKey, int]]:
    """List each time a sync listed a holding at $0.00 in total.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        after_holding_id: Only rows after this one are looked at.

    Returns:
        The holding's key and the number of its last row in that sync.
    """
    totals: dict[tuple, int] = defaultdict(int)
    last_rows: dict[tuple, int] = {}
    for row in connection.execute(
        _ROWS_OF_SYNCS_WITH_A_ZERO_SQL, (account_id, after_holding_id)
    ):
        key = money_purpose.holding_key(row["symbol"], row["description"])
        one = (row["service"], row["as_of_date"], row["fetched_at"], key)
        totals[one] += row["market_value_cents"]
        last_rows[one] = max(row["holding_id"], last_rows.get(one, 0))
    return [(one[-1], last_rows[one]) for one, total in totals.items() if total == 0]


def _read_marks(
    connection: sqlite3.Connection, account_id: int
) -> dict[HoldingKey, str]:
    """Read an account's marks that still count."""
    marks = {
        (row["holding_kind"], row["holding_key"]): Mark(
            row["purpose"], row["after_holding_id"]
        )
        for row in connection.execute(_MARKS_SQL, (account_id,))
    }
    if not marks:
        return {}
    oldest = min(mark.after_holding_id for mark in marks.values())
    ended = money_purpose.ended_marks(marks, _zero_rows(connection, account_id, oldest))
    return {key: mark.purpose for key, mark in marks.items() if key not in ended}


def _read_account(connection: sqlite3.Connection, row: sqlite3.Row) -> DividedAccount:
    """Read one brokerage account with its newest figures and its split."""
    account_id, currency = row["account_id"], row["currency"]
    newest = _read_newest(connection, account_id, currency)
    holdings_day, holdings = None, ()
    if newest is not None:
        holdings_day, holdings = _read_holdings_day(
            connection, account_id, currency, newest
        )
    split = connection.execute(_SPLIT_SQL, (account_id,)).fetchone()
    return DividedAccount(
        account_id=account_id,
        name=row["name"],
        owner=row["owner"],
        currency=currency,
        is_long_term=bool(row["is_long_term"]),
        newest=newest,
        holdings_day=holdings_day,
        holdings=holdings,
        method=None if split is None else split["method"],
        savings_percent=None if split is None else split["savings_percent"],
        marks=_read_marks(connection, account_id),
    )


def read_accounts(connection: sqlite3.Connection) -> list[DividedAccount]:
    """Read every brokerage account with its newest figures and its split.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The accounts, the oldest first.
    """
    return [
        _read_account(connection, row)
        for row in connection.execute(_ACCOUNTS_SQL).fetchall()
        if is_brokerage_format(row["export_format"])
    ]


# --- Dividing ------------------------------


def can_divide(account: DividedAccount) -> bool:
    """Say whether an account can be divided at all.

    Money meant for later is always whole. A balance below zero is no money to divide,
    and without a value there is nothing to divide either.
    """
    if account.is_long_term or account.newest is None:
        return False
    return account.newest.cents >= 0


def _whole_in(field_name: str, balance: BalanceThen) -> Parts:
    """Put a whole balance into one part."""
    return Parts(
        **{field_name: balance.cents},
        signs_proven=balance.signs_proven,
        is_typed=balance.is_typed,
        as_of=balance.day,
    )


def divide(account: DividedAccount) -> Parts | None:
    """Divide an account's newest balance by its split.

    Args:
        account: The account.

    Returns:
        The parts, in the account's currency, or None when it has no known value. The
        whole balance is "not divided" when there is no split, when the balance is
        below zero, and when marks are used but no day with holdings can be.
    """
    newest = account.newest
    if newest is None:
        return None
    if account.is_long_term:
        return _whole_in("long_term", newest)
    if not can_divide(account) or account.method is None:
        return _whole_in("not_divided", newest)

    if account.method == METHOD_PERCENTAGE:
        savings, current_use = money_purpose.divide_by_percent(
            newest.cents, account.savings_percent
        )
        return Parts(
            current_use=current_use,
            savings=savings,
            signs_proven=newest.signs_proven,
            is_typed=newest.is_typed,
            as_of=newest.day,
        )

    then = account.holdings_day
    if then is None or then.cents < 0:
        return _whole_in("not_divided", newest)
    parts = money_purpose.divide_by_marks(then.cents, account.holdings, account.marks)
    return Parts(
        current_use=parts.current_use,
        savings=parts.savings,
        not_marked=parts.not_marked,
        signs_proven=then.signs_proven,
        as_of=then.day,
    )


# --- The window ------------------------------


def _window_lines(account: DividedAccount) -> tuple[WindowHolding, ...]:
    """List what can be marked: the holdings, then the cash that is not listed."""
    if account.holdings_day is None:
        return ()
    lines = [
        WindowHolding(
            holding.key,
            holding.name,
            holding.symbol,
            holding.value_cents,
            account.marks.get(holding.key),
        )
        # The largest first, as in the list of holdings on the page.
        for holding in sorted(account.holdings, key=lambda one: -one.value_cents)
    ]
    cash = money_purpose.cash_not_listed(account.holdings_day.cents, account.holdings)
    # Below zero there is no cash: the holdings are worth more than the balance.
    if cash > 0:
        mark = account.marks.get(CASH_KEY)
        name = money_purpose.CASH_NOT_LISTED
        lines.append(WindowHolding(CASH_KEY, name, "", cash, mark))
    return tuple(lines)


def read_window(connection: sqlite3.Connection, account_id: int) -> SplitWindow:
    """Read what the window for one account shows.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        Its method, percentage, balance and holdings with their marks.

    Raises:
        SplitError: If the account cannot be divided: no brokerage account, long-term,
            without a value or below zero.
    """
    for account in read_accounts(connection):
        if account.account_id == account_id and can_divide(account):
            return SplitWindow(
                account_id=account_id,
                name=account.name,
                currency=account.currency,
                method=account.method or METHOD_HOLDINGS,
                savings_percent=account.savings_percent,
                newest=account.newest,
                holdings_day=account.holdings_day,
                lines=_window_lines(account),
            )
    raise SplitError(NOT_POSSIBLE_TEXT)


def read_percent(text: object) -> int:
    """Read a typed percentage.

    Args:
        text: What was typed; it may be anything.

    Returns:
        The number.

    Raises:
        SplitError: If it is not a whole number from 0 to 100.
    """
    typed = str(text).strip() if isinstance(text, str | int) else ""
    # `isascii` and `isdigit` together allow only 0 to 9: no sign, point or percent.
    is_number = typed.isascii() and typed.isdigit() and len(typed) <= len("100")
    if not is_number or int(typed) > money_purpose.WHOLE:
        raise SplitError(BAD_PERCENT_TEXT)
    return int(typed)


def window_parts(
    window: SplitWindow, method: str, percent: int, marks: Mapping[HoldingKey, str]
) -> Parts:
    """Work out the totals at the bottom of the window, before anything is saved.

    Args:
        window: The window's contents.
        method: The method chosen in it.
        percent: The percentage in it (used by that method only).
        marks: The marks in it (used by the other method only).

    Returns:
        The parts they give.
    """
    if method == METHOD_PERCENTAGE:
        savings, current_use = money_purpose.divide_by_percent(
            window.newest.cents, percent
        )
        return Parts(current_use=current_use, savings=savings)
    if window.holdings_day is None:
        return Parts(not_divided=window.newest.cents)
    holdings = [
        Holding(line.key, line.name, line.symbol, line.value_cents)
        for line in window.lines
        if line.key != CASH_KEY
    ]
    return money_purpose.divide_by_marks(window.holdings_day.cents, holdings, marks)


# --- Saving ------------------------------


def _save_marks(
    connection: sqlite3.Connection,
    window: SplitWindow,
    marks: Mapping[HoldingKey, str | None],
    now: str,
) -> None:
    """Store the marks of the holdings the window showed, and no others.

    A holding that is worth $0.00 right now is not in the window. Saving its old mark
    again would bring the mark back to life.
    """
    shown = {line.key for line in window.lines}
    purposes = {CURRENT_USE, SAVINGS, None}
    if not set(marks) <= shown or not set(marks.values()) <= purposes:
        raise SplitError(CHANGED_TEXT)

    account_id = window.account_id
    newest = connection.execute(_NEWEST_HOLDING_ROW_SQL, (account_id,)).fetchone()[0]
    for key, purpose in marks.items():
        if purpose is None:
            connection.execute(_REMOVE_MARK_SQL, (account_id, *key))
        else:
            connection.execute(_SAVE_MARK_SQL, (account_id, *key, purpose, newest, now))


def save_split(
    connection: sqlite3.Connection,
    account_id: int,
    method: str,
    percent_text: object,
    marks: Mapping[HoldingKey, str | None],
) -> None:
    """Store how an account is divided, all or nothing.

    Only what belongs to the chosen method is written. The other method's choices stay
    as they were, in case the user switches back.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        method: `METHOD_HOLDINGS` or `METHOD_PERCENTAGE`.
        percent_text: The typed percentage (used by that method only).
        marks: For each holding the window showed: its mark, or None for no mark (used
            by the other method only).

    Raises:
        SplitError: For a bad percentage, a holding that is no longer there, or an
            account that cannot be divided. Nothing is stored then.
    """
    now = db.timestamp(datetime.datetime.now())
    with db.write_transaction(connection):
        # Read inside the transaction: a sync cannot change the holdings in between.
        window = read_window(connection, account_id)
        if method == METHOD_PERCENTAGE:
            percent = read_percent(percent_text)
            connection.execute(_SAVE_PERCENTAGE_SQL, (account_id, percent, now))
        elif method == METHOD_HOLDINGS:
            _save_marks(connection, window, marks, now)
            connection.execute(_SAVE_HOLDINGS_METHOD_SQL, (account_id, now))
        else:
            raise SplitError(NOT_POSSIBLE_TEXT)
