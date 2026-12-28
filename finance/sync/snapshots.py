"""Saving what each account was worth, and what it held, at every sync.

A *snapshot* is a picture of one moment: the balance the bank reported, the day
it was true, and for an investment account the list of holdings. SimpleFIN
keeps no history of either, so a day that is not saved is lost for good.

Three rules shape this module:

* Snapshots are only ever ADDED. The database itself refuses to change or
  delete one (see the triggers in `schema.sql`).
* They are never spending or income. `v_effective_transactions` does not read
  these tables, so no total can pick a balance up by mistake.
* A balance whose account has not passed its sign check is saved with
  `signs_proven` = 0. So is one from a sync that could not compare the account's
  rows (they were unreadable, or storing them failed), even when an earlier
  check passed: that check says nothing about what was sent this time. Whatever
  shows such a balance, or adds it up, must carry the mark from `balance_mark`
  (constitution, MONEY). That is why `LatestBalance` always travels with its
  flag.

Start with `save_snapshot` (called by `runner.py` for each linked account) and
`latest_balances` (what the Accounts page shows).
"""

import datetime
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from finance import db, money, sync_rows
from finance.parsers.common import CREDIT_CARD
from finance.sync import links, records

# Why part of a snapshot could not be saved. These words must equal the CHECK
# list of `snapshot_problems` in `schema.sql` (a test checks).
BALANCE_UNREADABLE = "balance_unreadable"
CURRENCY_DIFFERS = "currency_differs"
HOLDINGS_UNREADABLE = "holdings_unreadable"
HOLDINGS_MISSING = "holdings_missing"
SAVE_FAILED = "save_failed"

# Two problems that are not stored as codes: they are what is MISSING.
NO_RESULT_CODE = "no_result"
NO_BALANCE_CODE = "no_balance"

PROBLEM_TEXT = {
    BALANCE_UNREADABLE: "no booked balance could be read from {service}, so none"
    " was saved",
    CURRENCY_DIFFERS: "{service} sent a balance in another currency, so nothing"
    " was saved",
    HOLDINGS_UNREADABLE: "the holdings {service} sent could not be read, so they"
    " were not saved",
    HOLDINGS_MISSING: "{service} sent no list of holdings",
    SAVE_FAILED: "the balance could not be saved",
}

# For an account with no balance and no recorded problem: the whole account
# was stopped, and its own line on the page says why.
NO_BALANCE_TEXT = "the last sync saved no balance"

# For an account the last sync should have covered but left no result for: even
# writing down how it ended went wrong.
NO_RESULT_TEXT = "the last sync could not record how it ended for this account"

# The one wording of the mark on a balance whose signs are not proven.
UNPROVEN_MARK = "sign not proven"

_ACCOUNT_SQL = "SELECT currency, account_type FROM accounts WHERE account_id = ?"
_SIGN_STATUS_SQL = "SELECT sign_status FROM account_links WHERE link_id = ?"
_INSERT_BALANCE_SQL = (
    "INSERT INTO balance_snapshots (account_id, run_id, service, as_of_date,"
    " fetched_at, balance_cents, available_cents, currency, signs_proven,"
    " holding_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_HOLDING_SQL = (
    "INSERT INTO holding_snapshots (account_id, run_id, service, as_of_date,"
    " fetched_at, position, symbol, description, shares_hundred_millionths,"
    " market_value_cents, cost_basis_cents, currency, signs_proven)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_PROBLEM_SQL = (
    "INSERT INTO snapshot_problems (run_id, account_id, problem) VALUES (?, ?, ?)"
    " ON CONFLICT DO NOTHING"
)

# Each account's newest balance: the latest day, then the latest fetch of that
# day. `ROW_NUMBER() OVER (PARTITION BY ...)` numbers each account's rows
# separately in that order, so number 1 is the newest one.
_LATEST_BALANCES_SQL = (
    "SELECT account_id, balance_cents, currency, as_of_date, signs_proven,"
    " holding_count FROM ("
    "   SELECT *, ROW_NUMBER() OVER (PARTITION BY account_id"
    "     ORDER BY as_of_date DESC, fetched_at DESC, snapshot_id DESC) AS newest"
    "   FROM balance_snapshots)"
    " WHERE newest = 1"
)

# Each linked account's newest result that was not skipped (a skipped account
# was never asked for, so it says nothing about the balance).
_NEWEST_RESULTS_SQL = (
    "SELECT a.account_id, a.name AS account_name, r.run_id, r.service,"
    " EXISTS (SELECT 1 FROM balance_snapshots AS b"
    "   WHERE b.run_id = r.run_id AND b.account_id = r.account_id) AS has_balance"
    " FROM sync_run_accounts AS r"
    " JOIN accounts AS a ON a.account_id = r.account_id"
    " JOIN account_links AS l ON l.account_id = r.account_id"
    " WHERE r.result_id = (SELECT MAX(result_id) FROM sync_run_accounts"
    "   WHERE account_id = r.account_id AND outcome <> 'skipped')"
    # A result from the account's old link says nothing about the new one.
    " AND r.service = l.service AND r.recorded_at >= l.linked_at"
    " AND l.sign_status <> 'refused'"
    " ORDER BY a.owner, a.name"
)
# Linked accounts that a sync (finished, or cut off) left without any result,
# unless a later sync really asked for them. Looking only at the newest run would
# not do: a later run that merely SKIPPED every account would hide the failure.
# An account linked after a run started could not have been in it. (Both times
# are UTC text in one format, so comparing the text compares the times.)
_NO_RESULT_SQL = (
    "SELECT a.account_id, a.name AS account_name FROM account_links AS l"
    " JOIN accounts AS a ON a.account_id = l.account_id"
    " WHERE EXISTS (SELECT 1 FROM sync_runs AS s"
    "     WHERE s.status <> 'running' AND l.linked_at <= s.started_at"
    "     AND NOT EXISTS (SELECT 1 FROM sync_run_accounts AS r"
    "         WHERE r.run_id = s.run_id AND r.account_id = l.account_id)"
    "     AND s.run_id > COALESCE((SELECT MAX(run_id) FROM sync_run_accounts"
    "         WHERE account_id = l.account_id AND outcome <> 'skipped'), 0))"
    " ORDER BY a.owner, a.name"
)
_PROBLEMS_SQL = (
    "SELECT problem FROM snapshot_problems WHERE run_id = ? AND account_id = ?"
    " ORDER BY problem"
)


@dataclass(frozen=True)
class HoldingReading:
    """One holding as a service reported it, in exact whole numbers.

    Attributes:
        symbol: The ticker symbol, or `""` (some funds have none).
        description: Its name, or `""`.
        shares_hundred_millionths: Shares times 100,000,000.
        market_value_cents: What it was worth.
        cost_basis_cents: What was paid for it, or None when not given.
        currency: The three-letter currency code of both amounts.
    """

    symbol: str
    description: str
    shares_hundred_millionths: int
    market_value_cents: int
    cost_basis_cents: int | None
    currency: str


@dataclass(frozen=True)
class Problem:
    """Why part of a snapshot was refused.

    Attributes:
        code: One of `PROBLEM_TEXT`'s keys; this is what is stored.
        detail: A phrase naming the field, safe to print. It is shown by the
            sample check only and never stored.
    """

    code: str
    detail: str


@dataclass(frozen=True)
class AccountSnapshot:
    """One account's balance and holdings as read from a reply.

    Attributes:
        currency: The currency the service keeps the account in.
        as_of_date: The day the values were true, or None if unreadable.
        balance_cents: The balance, or None if unreadable.
        available_cents: The available balance, or None when not given.
        holdings: The holdings (an empty list means "none"), or None when there
            was no list or it was refused.
        problems: What was refused, and why.
    """

    currency: str
    as_of_date: datetime.date | None
    balance_cents: int | None
    available_cents: int | None
    holdings: list[HoldingReading] | None
    problems: tuple[Problem, ...] = ()


@dataclass(frozen=True)
class LatestBalance:
    """An account's newest saved balance.

    Attributes:
        balance_cents: The balance; money owed is negative.
        currency: Its currency.
        as_of_date: The day it was true.
        signs_proven: False means it must be shown with `balance_mark`.
        holding_count: Holdings in the same snapshot, or None when that
            snapshot had no readable list.
    """

    balance_cents: int
    currency: str
    as_of_date: datetime.date
    signs_proven: bool
    holding_count: int | None


def balance_mark(signs_proven: bool) -> str:
    """Give the mark a balance must carry on every screen and report.

    Args:
        signs_proven: The flag saved with the balance. For a total, pass
            whether EVERY balance in it is proven (see `all_proven`).

    Returns:
        `""` for a proven balance, else "sign not proven".
    """
    return "" if signs_proven else UNPROVEN_MARK


def all_proven(balances: Iterable[LatestBalance]) -> bool:
    """Say whether a total of these balances may be shown without a mark.

    Args:
        balances: Every balance the total adds up.

    Returns:
        True only when every one of them is proven.
    """
    return all(balance.signs_proven for balance in balances)


def describe_balance(balance: LatestBalance) -> str:
    """Write a balance for the screen, always with its mark when it needs one.

    Args:
        balance: The balance.

    Returns:
        "1,250.00 USD on 18 Dec 2026", plus ", sign not proven" when so.
    """
    amount = money.format_money(balance.balance_cents, balance.currency)
    text = f"{amount} on {balance.as_of_date.strftime('%d %b %Y')}"
    mark = balance_mark(balance.signs_proven)
    return f"{text}, {mark}" if mark else text


def _are_signs_proven(
    link: links.AccountLink,
    sign_status: str,
    signs_checked: bool,
    account_type: str | None,
    balance: int | None,
) -> bool:
    """Decide the `signs_proven` flag for one snapshot.

    Args:
        link: The account's link.
        sign_status: The link's sign status now.
        signs_checked: True when this very sync compared the account's signs.
        account_type: The app account's type.
        balance: The balance in cents, or None when it could not be read.

    Returns:
        For a bank account, whether its sign check has passed, this sync's
        included. When the rows could not be compared this time, an earlier
        pass does not vouch for what the service sent today. A brokerage
        account has no rows to compare: it is proven when its balance was read
        and is not negative. A credit card balance above zero from Enable
        Banking is never proven: money owed must be negative,
        Enable Banking does not say which sign it uses, and its balances carry
        no mark like the rows do.
    """
    if link.is_brokerage:
        return balance is not None and balance >= 0
    is_from_enable_banking = link.service == sync_rows.METHOD_ENABLE_BANKING
    is_positive = balance is not None and balance > 0
    if is_from_enable_banking and account_type == CREDIT_CARD and is_positive:
        return False
    return signs_checked and sign_status == links.SIGN_CONFIRMED


def _problem_codes(snapshot: AccountSnapshot, is_brokerage: bool) -> list[str]:
    """List the problem codes to store for a snapshot that was read.

    Args:
        snapshot: The snapshot.
        is_brokerage: True for an account that should have holdings.

    Returns:
        The codes, with `holdings_missing` added for a brokerage account whose
        reply had no list at all.
    """
    codes = [problem.code for problem in snapshot.problems]
    no_list = snapshot.holdings is None and HOLDINGS_UNREADABLE not in codes
    if is_brokerage and no_list:
        codes.append(HOLDINGS_MISSING)
    return codes


def _insert_holdings(
    connection: sqlite3.Connection,
    account_id: int,
    run_id: int | None,
    service: str,
    as_of: str,
    fetched_at: str,
    holdings: list[HoldingReading],
    signs_proven: bool,
) -> None:
    """Insert one row per holding, numbered in the reply's order.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account.
        run_id: The sync run, or None for invented sample data.
        service: The service word.
        as_of: The day the values were true, as ISO text.
        fetched_at: The stored UTC time of the sync.
        holdings: The holdings.
        signs_proven: The same flag the balance gets.
    """
    for position, holding in enumerate(holdings, start=1):
        connection.execute(
            _INSERT_HOLDING_SQL,
            (
                account_id,
                run_id,
                service,
                as_of,
                fetched_at,
                position,
                holding.symbol,
                holding.description,
                holding.shares_hundred_millionths,
                holding.market_value_cents,
                holding.cost_basis_cents,
                holding.currency,
                1 if signs_proven else 0,
            ),
        )


def insert_snapshot(
    connection: sqlite3.Connection,
    account_id: int,
    run_id: int | None,
    service: str,
    snapshot: AccountSnapshot,
    signs_proven: bool,
    now: datetime.datetime,
) -> None:
    """Insert whatever parts of a snapshot were readable.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account.
        run_id: The sync run, or None for invented sample data.
        service: The service word.
        snapshot: The snapshot, in the account's own currency.
        signs_proven: The flag to save with the balance and each holding.
        now: When it was fetched.
    """
    if snapshot.as_of_date is None:
        return
    as_of = snapshot.as_of_date.isoformat()
    fetched_at = records.sync_time(now)
    holdings = snapshot.holdings
    if snapshot.balance_cents is not None:
        connection.execute(
            _INSERT_BALANCE_SQL,
            (
                account_id,
                run_id,
                service,
                as_of,
                fetched_at,
                snapshot.balance_cents,
                snapshot.available_cents,
                snapshot.currency,
                1 if signs_proven else 0,
                None if holdings is None else len(holdings),
            ),
        )
    _insert_holdings(
        connection,
        account_id,
        run_id,
        service,
        as_of,
        fetched_at,
        holdings or [],
        signs_proven,
    )


def save_snapshot(
    connection: sqlite3.Connection,
    run_id: int,
    link: links.AccountLink,
    snapshot: AccountSnapshot,
    signs_checked: bool,
    now: datetime.datetime,
) -> None:
    """Save one linked account's snapshot, all or nothing.

    The link's sign status is read again here, because the sync that fetched
    this snapshot may just have changed it.

    Args:
        connection: An open connection from `db.connect()`, not inside a
            transaction.
        run_id: The sync run.
        link: The account's link.
        snapshot: What the service reported.
        signs_checked: True when this sync compared the account's signs with
            its CSV (a brokerage account has none to compare).
        now: When it was fetched.
    """
    with db.write_transaction(connection):
        row = connection.execute(_SIGN_STATUS_SQL, (link.link_id,)).fetchone()
        # Unlinked meanwhile, or its signs were found to be wrong: save nothing.
        if row is None or row["sign_status"] == links.SIGN_REFUSED:
            return

        account = connection.execute(_ACCOUNT_SQL, (link.account_id,)).fetchone()
        if account["currency"] != snapshot.currency:
            _insert_problems(connection, run_id, link.account_id, [CURRENCY_DIFFERS])
            return

        proven = _are_signs_proven(
            link,
            row["sign_status"],
            signs_checked,
            account["account_type"],
            snapshot.balance_cents,
        )
        insert_snapshot(
            connection, link.account_id, run_id, link.service, snapshot, proven, now
        )
        codes = _problem_codes(snapshot, link.is_brokerage)
        _insert_problems(connection, run_id, link.account_id, codes)


def _insert_problems(
    connection: sqlite3.Connection, run_id: int, account_id: int, codes: list[str]
) -> None:
    """Insert problem codes; one already there for the run is left as it is.

    Args:
        connection: An open connection, inside `write_transaction`.
        run_id: The sync run.
        account_id: The account.
        codes: Keys of `PROBLEM_TEXT`.
    """
    for code in codes:
        connection.execute(_INSERT_PROBLEM_SQL, (run_id, account_id, code))


def record_save_failure(
    connection: sqlite3.Connection, run_id: int, account_id: int
) -> None:
    """Record that saving an account's snapshot failed for an unknown reason.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The sync run.
        account_id: The account.
    """
    with db.write_transaction(connection):
        _insert_problems(connection, run_id, account_id, [SAVE_FAILED])


def latest_balances(connection: sqlite3.Connection) -> dict[int, LatestBalance]:
    """Read every account's newest saved balance.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Account id -> balance. An account with none saved is not in it.
    """
    return {
        row["account_id"]: LatestBalance(
            balance_cents=row["balance_cents"],
            currency=row["currency"],
            as_of_date=datetime.date.fromisoformat(row["as_of_date"]),
            signs_proven=bool(row["signs_proven"]),
            holding_count=row["holding_count"],
        )
        for row in connection.execute(_LATEST_BALANCES_SQL).fetchall()
    }


@dataclass(frozen=True)
class NotSaved:
    """One thing the newest sync did not save for an account.

    Attributes:
        account_id: The account.
        account_name: Its name.
        text: The whole sentence, naming the account.
        code: The stored problem code, `NO_RESULT_CODE` or `NO_BALANCE_CODE`.
    """

    account_id: int
    account_name: str
    text: str
    code: str


def _not_saved(row: sqlite3.Row, what: str, code: str) -> NotSaved:
    """Build one `NotSaved` for an account row."""
    text = f"{row['account_name']}: {what}."
    return NotSaved(row["account_id"], row["account_name"], text, code)


def current_problems(connection: sqlite3.Connection) -> list[NotSaved]:
    """List the linked accounts whose last sync did not save everything.

    An account whose signs were found to be wrong is left out: saving nothing
    is the rule there, and the page already says it needs a CSV.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One entry per account and problem. Accounts with no result at all
        come first; each part is ordered like the accounts list.
    """
    problems = []
    without_result = set()
    for row in connection.execute(_NO_RESULT_SQL).fetchall():
        without_result.add(row["account_id"])
        problems.append(_not_saved(row, NO_RESULT_TEXT, NO_RESULT_CODE))

    for row in connection.execute(_NEWEST_RESULTS_SQL).fetchall():
        # Its newest result is from an older run, so it says nothing about now.
        if row["account_id"] in without_result:
            continue
        codes = [
            found["problem"]
            for found in connection.execute(
                _PROBLEMS_SQL, (row["run_id"], row["account_id"])
            ).fetchall()
        ]
        service = sync_rows.METHOD_LABELS[row["service"]]
        for code in codes:
            what = PROBLEM_TEXT[code].format(service=service)
            problems.append(_not_saved(row, what, code))
        if not codes and not row["has_balance"]:
            problems.append(_not_saved(row, NO_BALANCE_TEXT, NO_BALANCE_CODE))
    return problems
