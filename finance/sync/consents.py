"""The permissions the owners have given at their banks, and the accounts they cover.

A *consent* is a bank's word for such a permission: "this app may read balances
and transactions until that date". An owner gives one by logging in on the bank's
own page, and gives it again before it ends. This module keeps what the app
needs to know about each one, in the tables of `schema.sql`.

Each covered account has two IDs. The *lasting* one never changes, so account
links use it. The *request* one is what requests must name, and it is different
after every login. That is why renewing a permission replaces its list of
accounts, while every link keeps working.

Nothing here is secret: no key, no login address, no one-time code, no account
number and no holder's name ever reaches this module.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import db, sync_rows
from finance.sync import records

SERVICE = sync_rows.METHOD_ENABLE_BANKING

# The warning starts this many calendar days before a permission ends.
WARNING_DAYS = 14


@dataclass(frozen=True)
class ConsentAccount:
    """One account a permission covers.

    Attributes:
        service_account_id: The lasting ID, the one links hold.
        request_id: The ID requests must name; new after every login.
        label: The product's name, such as "Girokonto".
        currency: Its three-letter currency code.
        kind: The service's word for the kind of account, such as "CACC".
    """

    service_account_id: str
    request_id: str
    label: str
    currency: str
    kind: str


@dataclass(frozen=True)
class BankConsent:
    """One bank's permission.

    Attributes:
        consent_id: Its ID in the database.
        bank_name: The bank, as the service names it.
        country: Two capital letters, such as "DE".
        given_at: When it was given or last renewed, as stored UTC text.
        valid_until: When it ends, as stored UTC text.
        withdrawn_at: When the app learned it had stopped early, or None.
        accounts: The accounts it covers.
    """

    consent_id: int
    bank_name: str
    country: str
    given_at: str
    valid_until: str
    withdrawn_at: str | None
    accounts: tuple[ConsentAccount, ...]


@dataclass(frozen=True)
class ConsentLine:
    """One row of the page's "Bank permissions" table.

    Attributes:
        bank_name: The bank.
        country: Its country, which a renewal needs.
        until: A sentence part such as "until 30 Dec 2026".
    """

    bank_name: str
    country: str
    until: str


def save_consent(
    connection: sqlite3.Connection,
    bank_name: str,
    country: str,
    valid_until: datetime.datetime,
    accounts: list[ConsentAccount],
    now: datetime.datetime,
) -> BankConsent:
    """Save a permission, replacing earlier ones it takes the place of.

    That is the same bank's earlier permission, and any other one whose
    accounts are all covered by this one.

    Args:
        connection: An open connection from `db.connect()`.
        bank_name: The bank, as the service names it.
        country: Two capital letters.
        valid_until: When the permission ends.
        accounts: The accounts it covers.
        now: The current time.

    Returns:
        The saved permission.
    """
    # All or nothing: a permission must never be left with half its accounts.
    with db.write_transaction(connection):
        # `ON CONFLICT ... DO UPDATE` renews the row when this bank has one.
        row = connection.execute(
            "INSERT INTO bank_consents (service, bank_name, country, given_at,"
            " valid_until) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (service, bank_name, country) DO UPDATE SET"
            " given_at = excluded.given_at, valid_until = excluded.valid_until,"
            " withdrawn_at = NULL"
            " RETURNING consent_id",
            (
                SERVICE,
                bank_name,
                country,
                records.sync_time(now),
                records.sync_time(valid_until),
            ),
        ).fetchone()
        consent_id = row["consent_id"]
        _replace_accounts(connection, consent_id, accounts)
        _delete_replaced(connection, consent_id)
    return _find_consent(connection, consent_id)


def _replace_accounts(
    connection: sqlite3.Connection, consent_id: int, accounts: list[ConsentAccount]
) -> None:
    """Swap a permission's covered accounts for the new list."""
    connection.execute(
        "DELETE FROM consent_accounts WHERE consent_id = ?", (consent_id,)
    )
    for account in accounts:
        connection.execute(
            "INSERT INTO consent_accounts (consent_id, service_account_id,"
            " request_id, label, currency, kind) VALUES (?, ?, ?, ?, ?, ?)",
            (
                consent_id,
                account.service_account_id,
                account.request_id,
                account.label,
                account.currency,
                account.kind,
            ),
        )


def _delete_replaced(connection: sqlite3.Connection, newest_id: int) -> None:
    """Delete older permissions whose accounts the newest one covers as well.

    A bank can change its name. Its new permission is then a new row, and the
    old one would ask to be renewed for ever.

    Args:
        connection: A connection with a write transaction open.
        newest_id: The permission that was just saved.
    """
    newest = _find_consent(connection, newest_id)
    covered = {account.service_account_id for account in newest.accounts}
    for older in list_consents(connection):
        its_accounts = {account.service_account_id for account in older.accounts}
        # `<=` between two sets asks: is every one of these in the other?
        is_replaced = bool(its_accounts) and its_accounts <= covered
        if older.consent_id == newest_id or not is_replaced:
            continue
        _replace_accounts(connection, older.consent_id, [])
        connection.execute(
            "DELETE FROM bank_consents WHERE consent_id = ?", (older.consent_id,)
        )


def _accounts_of(
    connection: sqlite3.Connection, consent_id: int
) -> tuple[ConsentAccount, ...]:
    """Read the accounts one permission covers, in the order they arrived."""
    rows = connection.execute(
        "SELECT service_account_id, request_id, label, currency, kind"
        " FROM consent_accounts WHERE consent_id = ? ORDER BY consent_account_id",
        (consent_id,),
    ).fetchall()
    return tuple(ConsentAccount(**dict(row)) for row in rows)


def _find_consent(connection: sqlite3.Connection, consent_id: int) -> BankConsent:
    """Read one permission that is known to exist."""
    row = connection.execute(
        "SELECT consent_id, bank_name, country, given_at, valid_until, withdrawn_at"
        " FROM bank_consents WHERE consent_id = ?",
        (consent_id,),
    ).fetchone()
    return BankConsent(**dict(row), accounts=_accounts_of(connection, consent_id))


def list_consents(connection: sqlite3.Connection) -> list[BankConsent]:
    """List every permission, by bank name.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The permissions with their accounts.
    """
    rows = connection.execute(
        "SELECT consent_id FROM bank_consents ORDER BY bank_name, country"
    ).fetchall()
    return [_find_consent(connection, row["consent_id"]) for row in rows]


def find_for_account(
    connection: sqlite3.Connection, service_account_id: str
) -> tuple[BankConsent, ConsentAccount] | None:
    """Find the permission that covers an account.

    Args:
        connection: An open connection from `db.connect()`.
        service_account_id: The account's lasting ID, as its link holds it.

    Returns:
        The permission and the account's entry in it, or None when no
        permission covers it. If two do (a bank can change its name), the one
        given last counts.
    """
    row = connection.execute(
        "SELECT c.consent_id FROM bank_consents AS c"
        " JOIN consent_accounts AS a ON a.consent_id = c.consent_id"
        " WHERE a.service_account_id = ?"
        " ORDER BY c.given_at DESC, c.consent_id DESC LIMIT 1",
        (service_account_id,),
    ).fetchone()
    if row is None:
        return None
    consent = _find_consent(connection, row["consent_id"])
    for account in consent.accounts:
        if account.service_account_id == service_account_id:
            return consent, account
    return None


def mark_withdrawn(
    connection: sqlite3.Connection, consent: BankConsent, now: datetime.datetime
) -> None:
    """Note that a permission stopped before its end date.

    Args:
        connection: An open connection from `db.connect()`.
        consent: The permission, as it was when the request was sent.
        now: When the app learned of it. An earlier note is kept.
    """
    # `given_at` is checked too: the owner may have renewed it while a sync was
    # still using the old one, and the new permission must not be marked.
    connection.execute(
        "UPDATE bank_consents SET withdrawn_at = ?"
        " WHERE consent_id = ? AND given_at = ? AND withdrawn_at IS NULL",
        (records.sync_time(now), consent.consent_id, consent.given_at),
    )


def has_ended(consent: BankConsent, now: datetime.datetime) -> bool:
    """Say whether a permission no longer works.

    Args:
        consent: The permission.
        now: The current time (with a time zone).

    Returns:
        True when it was withdrawn or its end has come.
    """
    if consent.withdrawn_at is not None:
        return True
    return datetime.datetime.fromisoformat(consent.valid_until) <= now


def _local_day(stored_time: str) -> datetime.date:
    """Turn a stored UTC time into the calendar day on this computer."""
    return datetime.datetime.fromisoformat(stored_time).astimezone().date()


def _show_day(day: datetime.date) -> str:
    """Write a day for people, such as "30 Dec 2026"."""
    return day.strftime("%d %b %Y")


def consent_lines(
    connection: sqlite3.Connection, now: datetime.datetime
) -> list[ConsentLine]:
    """Write one line per permission for the Connections page's table.

    Args:
        connection: An open connection from `db.connect()`.
        now: The current time (with a time zone).

    Returns:
        The lines, by bank name.
    """
    lines = []
    for consent in list_consents(connection):
        if consent.withdrawn_at is not None:
            day = _show_day(_local_day(consent.withdrawn_at))
            until = f"stopped early, noticed on {day}"
        elif has_ended(consent, now):
            until = f"ended on {_show_day(_local_day(consent.valid_until))}"
        else:
            until = f"until {_show_day(_local_day(consent.valid_until))}"
        lines.append(ConsentLine(consent.bank_name, consent.country, until))
    return lines


def _days_left_text(days_left: int) -> str:
    """Write how long a permission still lasts: "today", "tomorrow", "in 5 days"."""
    if days_left == 0:
        return "today"
    if days_left == 1:
        return "tomorrow"
    return f"in {days_left} days"


@dataclass(frozen=True)
class ConsentWarning:
    """A permission that needs renewing, ready for the yellow box.

    Attributes:
        consent: The permission.
        text: The whole line, such as "Sparkasse: the permission ends in 10 days".
        short_text: A few words for an account's line.
    """

    consent: BankConsent
    text: str
    short_text: str


def _warning_for(consent: BankConsent, now: datetime.datetime) -> ConsentWarning | None:
    """Write the warning one permission needs, or None."""
    name = consent.bank_name
    if consent.withdrawn_at is not None:
        text = f"{name}: the permission stopped before its end date"
        return ConsentWarning(consent, text, "Permission stopped")

    end_day = _local_day(consent.valid_until)
    if has_ended(consent, now):
        text = f"{name}: the permission ended on {_show_day(end_day)}"
        return ConsentWarning(consent, text, "Permission ended")

    # Whole calendar days, so the warning appears at the start of a day.
    days_left = (end_day - now.astimezone().date()).days
    if days_left > WARNING_DAYS:
        return None
    when = _days_left_text(days_left)
    text = f"{name}: the permission ends {when}"
    return ConsentWarning(consent, text, f"Permission ends {when}")


def consent_warnings(
    connection: sqlite3.Connection, now: datetime.datetime
) -> list[ConsentWarning]:
    """List the permissions that need renewing.

    Args:
        connection: An open connection from `db.connect()`.
        now: The current time (with a time zone).

    Returns:
        One per permission that ends within `WARNING_DAYS` days, has ended, or
        stopped early. Empty when nothing needs doing.
    """
    warnings = []
    for consent in list_consents(connection):
        warning = _warning_for(consent, now)
        if warning is not None:
            warnings.append(warning)
    return warnings
