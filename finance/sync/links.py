"""Which app account syncs from which bank-data service.

A *link* ties one app account to the service's own ID for that account (for
example SimpleFIN's account ID). It holds no secret: those live in the secrets
folder. The Connections page's SimpleFIN area calls `link_account` and
`unlink_account`.

`automatic_sync` is a per-link switch. Off, an account is left out of the
start-up sync and the daily job, but the Sync button still includes it.

`sign_status` records whether the service's signs have been shown to match
the account's CSV (constitution MONEY: a sync whose sign cannot be shown to
match is refused). A new link starts `unchecked`; the sign check
moves it to `confirmed` or `refused`.

A brokerage account can be linked to SimpleFIN too, for its balance
and holdings only. Its trades still come from the Schwab CSV, and it never goes
through the sign check.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import db, parsers, sync_rows
from finance.parsers.common import INVESTMENT_KIND
from finance.sync import records

# The only service whose reader brings a brokerage account's holdings.
BROKERAGE_SERVICES = (sync_rows.METHOD_SIMPLEFIN,)

_ACCOUNT_SQL = "SELECT export_format, currency FROM accounts WHERE account_id = ?"
_UNLINKED_ACCOUNTS_SQL = (
    "SELECT a.account_id, a.name, a.owner, a.currency, a.export_format"
    " FROM accounts AS a"
    " WHERE a.account_id NOT IN (SELECT account_id FROM account_links)"
    " ORDER BY a.owner, a.name"
)
_DELETE_LINK_SQL = "DELETE FROM account_links WHERE link_id = ?"
_LINK_EXISTS_SQL = "SELECT 1 FROM account_links WHERE account_id = ?"
_SERVICE_ID_TAKEN_SQL = (
    "SELECT 1 FROM account_links WHERE service = ? AND service_account_id = ?"
)
_INSERT_LINK_SQL = (
    "INSERT INTO account_links (account_id, service, service_account_id,"
    " automatic_sync, linked_at) VALUES (?, ?, ?, 1, ?)"
)
_LIST_LINKS_SQL = (
    "SELECT l.link_id, l.account_id, a.name AS account_name, l.service,"
    " l.service_account_id, l.automatic_sync, l.sign_status, l.sign_checked_at,"
    " a.export_format"
    " FROM account_links AS l JOIN accounts AS a ON a.account_id = l.account_id"
    " ORDER BY a.owner, a.name"
)
_SET_AUTOMATIC_SQL = "UPDATE account_links SET automatic_sync = ? WHERE link_id = ?"
_SET_SIGN_SQL = (
    "UPDATE account_links SET sign_status = ?, sign_checked_at = ? WHERE link_id = ?"
)

# The three sign-check states. These words must equal the CHECK list of
# `account_links.sign_status` in `schema.sql` (a test checks).
SIGN_UNCHECKED = "unchecked"
SIGN_CONFIRMED = "confirmed"
SIGN_REFUSED = "refused"
SIGN_STATUSES = (SIGN_UNCHECKED, SIGN_CONFIRMED, SIGN_REFUSED)


@dataclass(frozen=True)
class AccountLink:
    """One account's link to a bank-data service.

    Attributes:
        link_id: The link's id.
        account_id: The app account.
        account_name: The account's name.
        service: `simplefin`, `enable_banking` or `schwab_api`.
        service_account_id: The service's own ID for the account.
        automatic_sync: True when start-up and daily syncs include it.
        sign_status: `unchecked`, `confirmed` or `refused` (see the module
            docstring). A new link is `unchecked`.
        sign_checked_at: The stored UTC time `sign_status` last changed, or
            None while it is `unchecked`.
        is_brokerage: True for a brokerage account. Its sync saves the balance
            and holdings only, and it has no sign check.
    """

    link_id: int
    account_id: int
    account_name: str
    service: str
    service_account_id: str
    automatic_sync: bool
    sign_status: str = SIGN_UNCHECKED
    sign_checked_at: str | None = None
    is_brokerage: bool = False


@dataclass(frozen=True)
class LinkableAccount:
    """An app account that could be linked to a service's account.

    Attributes:
        account_id: The app account.
        name: Its name.
        owner: The id of the set of people it belongs to.
        currency: Its three-letter currency code.
        is_brokerage: True for a brokerage account.
    """

    account_id: int
    name: str
    owner: str
    currency: str
    is_brokerage: bool = False


def is_brokerage_format(export_format: str | None) -> bool:
    """Say whether an account's CSV format makes it a brokerage account.

    Args:
        export_format: The account's format key, or None (manual entries only).

    Returns:
        True for a format that holds brokerage history.
    """
    if export_format is None:
        return False
    return parsers.get_format(export_format).kind == INVESTMENT_KIND


def _refuse_if_currencies_differ(
    connection: sqlite3.Connection, account_id: int, service_currency: str | None
) -> None:
    """Check the service's account is kept in the app account's currency.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: An account that exists.
        service_currency: The service account's currency, or None to skip
            the check.

    Raises:
        ValueError: Naming both currencies, when they differ.
    """
    if service_currency is None:
        return
    account_currency = connection.execute(_ACCOUNT_SQL, (account_id,)).fetchone()[
        "currency"
    ]
    if account_currency != service_currency:
        raise ValueError(
            "the accounts' currencies differ"
            f" ({account_currency} and {service_currency})"
        )


def _refuse_if_account_cannot_be_linked(
    connection: sqlite3.Connection, account_id: int, service: str
) -> None:
    """Check the account exists, suits the service, and is not linked yet.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to link.
        service: The service to link it to.

    Raises:
        ValueError: With a plain message for each problem.
    """
    account_row = connection.execute(_ACCOUNT_SQL, (account_id,)).fetchone()
    if account_row is None:
        raise ValueError(f"there is no account with id {account_id}")

    is_brokerage = is_brokerage_format(account_row["export_format"])
    if is_brokerage and service not in BROKERAGE_SERVICES:
        raise ValueError("a brokerage account can only be linked to SimpleFIN")
    if connection.execute(_LINK_EXISTS_SQL, (account_id,)).fetchone() is not None:
        raise ValueError("this account is already linked to a service")


def _refuse_if_reader_is_not_checked(service: str) -> None:
    """Keep accounts of a service from being linked before its reader is proven.

    Args:
        service: The service to link to.

    Raises:
        ValueError: For Enable Banking, while its reader has not been checked
            against a real reply (constitution: "Never invent a bank format").
    """
    # Imported here, not at the top: `enable_banking` needs this module to load
    # first, so each would otherwise wait for the other (a circular import).
    from finance.sync import enable_banking

    if service != sync_rows.METHOD_ENABLE_BANKING or enable_banking.READER_IS_CHECKED:
        return
    raise ValueError(
        "linking to Enable Banking is switched off until a real reply was checked"
    )


def link_account(
    connection: sqlite3.Connection,
    account_id: int,
    service: str,
    service_account_id: str,
    now: datetime.datetime | None = None,
    service_currency: str | None = None,
) -> int:
    """Link an app account to a service's account, switching automatic sync on.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The app account.
        service: A key of `sync_rows.SYNC_METHODS`.
        service_account_id: The service's own ID (not empty).
        now: When the link was made; defaults to the current time.
        service_currency: The service account's currency. When given, it must
            equal the app account's.

    Returns:
        The new link's id.

    Raises:
        ValueError: If the service is not a sync service (`csv` included) or
            is not switched on yet, the ID is empty, the currencies differ,
            the account is already linked or is a brokerage account (for a
            service other than SimpleFIN), or the service's ID is already
            linked to another account. Nothing is stored.
    """
    if service not in sync_rows.SYNC_METHODS:
        raise ValueError(f"{service!r} is not a bank-data service")
    clean_id = service_account_id.strip()
    if not clean_id:
        raise ValueError("the service account ID must not be empty")
    _refuse_if_account_cannot_be_linked(connection, account_id, service)
    _refuse_if_reader_is_not_checked(service)
    _refuse_if_currencies_differ(connection, account_id, service_currency)
    if connection.execute(_SERVICE_ID_TAKEN_SQL, (service, clean_id)).fetchone():
        raise ValueError("that service account is already linked to another account")

    with db.write_transaction(connection):
        cursor = connection.execute(
            _INSERT_LINK_SQL,
            (account_id, service, clean_id, records.sync_time(now)),
        )
    return int(cursor.lastrowid)


def list_links(connection: sqlite3.Connection) -> list[AccountLink]:
    """List every link, ordered like the accounts list (owner, then name).

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The links.
    """
    return [
        AccountLink(
            link_id=row["link_id"],
            account_id=row["account_id"],
            account_name=row["account_name"],
            service=row["service"],
            service_account_id=row["service_account_id"],
            automatic_sync=bool(row["automatic_sync"]),
            sign_status=row["sign_status"],
            sign_checked_at=row["sign_checked_at"],
            is_brokerage=is_brokerage_format(row["export_format"]),
        )
        for row in connection.execute(_LIST_LINKS_SQL).fetchall()
    ]


def set_automatic_sync(connection: sqlite3.Connection, link_id: int, on: bool) -> None:
    """Switch automatic sync on or off for one link.

    Args:
        connection: An open connection from `db.connect()`.
        link_id: The link.
        on: True to include the account in start-up and daily syncs.

    Raises:
        ValueError: If there is no link with that id.
    """
    with db.write_transaction(connection):
        cursor = connection.execute(_SET_AUTOMATIC_SQL, (1 if on else 0, link_id))
        if cursor.rowcount == 0:
            raise ValueError(f"there is no link with id {link_id}")


def set_sign_status(
    connection: sqlite3.Connection,
    link_id: int,
    status: str,
    now: datetime.datetime,
) -> None:
    """Store a link's sign-check result and when it was decided.

    Args:
        connection: An open connection from `db.connect()`.
        link_id: The link.
        status: One of `SIGN_STATUSES`.
        now: When the status changed (stored in UTC).

    Raises:
        ValueError: If the status is unknown (checked before any SQL runs),
            or there is no link with that id.
    """
    if status not in SIGN_STATUSES:
        raise ValueError(f"unknown sign status: {status!r}")
    with db.write_transaction(connection):
        cursor = connection.execute(
            _SET_SIGN_SQL, (status, records.sync_time(now), link_id)
        )
        if cursor.rowcount == 0:
            raise ValueError(f"there is no link with id {link_id}")


def unlink_account(connection: sqlite3.Connection, link_id: int) -> None:
    """Remove a link, so the account is no longer synced.

    Only the link row goes. The account's uploads, its transactions and the
    records of past syncs stay as they are.

    Args:
        connection: An open connection from `db.connect()`.
        link_id: The link.

    Raises:
        ValueError: If there is no link with that id.
    """
    with db.write_transaction(connection):
        cursor = connection.execute(_DELETE_LINK_SQL, (link_id,))
        if cursor.rowcount == 0:
            raise ValueError(f"there is no link with id {link_id}")


def linkable_accounts(connection: sqlite3.Connection) -> list[LinkableAccount]:
    """List the accounts that have no link yet, brokerage accounts included.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The accounts, ordered by owner then name. Accounts with no export
        format (which cannot take a sync) are left out.
    """
    found = []
    for row in connection.execute(_UNLINKED_ACCOUNTS_SQL).fetchall():
        export_format = row["export_format"]
        if export_format is None:
            continue
        found.append(
            LinkableAccount(
                row["account_id"],
                row["name"],
                row["owner"],
                row["currency"],
                is_brokerage_format(export_format),
            )
        )
    return found
