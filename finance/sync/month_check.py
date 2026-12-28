"""Comparing one past month of synced rows with the month's CSV rows.

This is the proof that syncing can be trusted: for each account linked to a
service it counts and totals the month both ways, says how many of the
service's rows the app would count as new (the right answer is 0 when the
month's CSV is loaded), and re-runs the sign comparison. It is used by
`python -m finance.sync simplefin-check-month` and `enable-banking-check-month`.

Only the asking differs between the two: SimpleFIN sends every account in one
reply, Enable Banking is asked per account.

It stores nothing except the count of its requests. The
rows it reads from the database are compared and then thrown away; none of
them is added to any figure (constitution, "a bank sync's ... one-month
check").
"""

import calendar
import datetime
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from finance import dedup, deleted_copies, duplicates, sync_rows, web
from finance.parsers.common import ParsedBankRow, UploadError
from finance.sync import (
    enable_banking,
    links,
    reasons,
    records,
    sign_check,
    simplefin,
)

# How many days either side of the month to ask for and to compare with: a row
# may be dated a few days apart in the CSV and at the service.
MARGIN = datetime.timedelta(days=duplicates.DUPLICATE_WINDOW_DAYS)

ONE_DAY = datetime.timedelta(days=1)

_CURRENCY_SQL = "SELECT currency FROM accounts WHERE account_id = ?"

# A raw read: a synced row's fingerprint is made from the service's ID alone, so this
# answers "has the app already stored this exact row?". Deleted rows are stored too.
_STORED_IDENTITIES_SQL = (
    "SELECT fingerprint, occurrence FROM transactions"
    " WHERE account_id = ? AND source = 'bank'"
)

# What a service's reader makes of one account: its rows, or a reason code.
Answer = list[sync_rows.SyncedRow] | str


@dataclass(frozen=True)
class MonthCheckLine:
    """What one linked account's month looks like both ways.

    Attributes:
        account_id: The app's account id.
        account_name: The app's name for the account.
        currency: The account's currency, for printing the totals.
        csv_count: Rows of the month loaded from CSV files.
        csv_total_cents: Their sum, in whole cents.
        synced_count: Posted rows of the month in the service's reply.
        synced_total_cents: Their sum, in whole cents.
        would_be_new: How many of those rows a sync would add AND count.
        sign_agreeing: Rows that pair with a CSV row of the same sign.
        sign_disagreeing: Rows that pair with a CSV row of the opposite sign.
        refused: A reason code when the account's part of the reply could not
            be used (the service's figures are then all 0), else None.
    """

    account_id: int
    account_name: str
    currency: str
    csv_count: int
    csv_total_cents: int
    synced_count: int
    synced_total_cents: int
    would_be_new: int
    sign_agreeing: int
    sign_disagreeing: int
    refused: str | None


def month_bounds(year: int, month: int) -> tuple[datetime.date, datetime.date]:
    """Give the first and last day of a calendar month.

    Args:
        year: The year, such as 2026.
        month: The month, 1 to 12.

    Returns:
        `(first day, last day)`.
    """
    days_in_month = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, 1), datetime.date(year, month, days_in_month)


def _read_posted_rows(
    service: str, currency: str, answer: Answer
) -> list[ParsedBankRow] | str:
    """Take one account's posted rows out of its answer, checked like a sync.

    Args:
        service: The service word.
        currency: The account's currency; every row must match it.
        answer: What the service's reader made of the account.

    Returns:
        The posted rows, or the reason code a sync would have stopped with.
    """
    if isinstance(answer, str):
        return answer
    try:
        rows = sync_rows.to_parsed_rows(service, answer, currency)
    except UploadError:
        return reasons.REASON_REPLY_REFUSED
    return [row for row in rows if row.is_posted]


def _count_would_be_new(
    connection: sqlite3.Connection,
    account_id: int,
    service: str,
    currency: str,
    rows: list[ParsedBankRow],
) -> int:
    """Count the rows the account has neither by ID nor as a CSV duplicate.

    A row that a sync would leave out as a copy of a deleted transaction is not new
    either: it would count nowhere.

    The sync start point is deliberately ignored: a past month lies before it,
    and the question here is whether the rows would have matched.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        service: The service word.
        currency: The account's currency.
        rows: The service's posted rows of the month.

    Returns:
        How many rows are unknown to the account.
    """
    stored = connection.execute(_STORED_IDENTITIES_SQL, (account_id,)).fetchall()
    known = {found["fingerprint"] for found in stored}
    sent = {dedup.bank_fingerprint(row) for row in rows}
    arrived_again = {tuple(found) for found in stored if found["fingerprint"] in sent}
    unknown = [row for row in rows if dedup.bank_fingerprint(row) not in known]
    new_rows = [
        duplicates.NewRow(
            position, row.txn_date, row.amount_cents, currency, row.booked_on
        )
        for position, row in enumerate(unknown)
    ]
    matches = deleted_copies.find_matches(
        connection, account_id, service, new_rows, arrived_again
    )
    return len(unknown) - len(matches.duplicates) - len(matches.copies)


def _check_link(
    connection: sqlite3.Connection,
    link: links.AccountLink,
    answer: Answer,
    first: datetime.date,
    last: datetime.date,
) -> MonthCheckLine:
    """Compare one linked account's month.

    Args:
        connection: An open connection from `db.connect()`.
        link: The account's link.
        answer: What the service's reader made of the account.
        first: The month's first day.
        last: The month's last day.

    Returns:
        The account's line.
    """
    currency = connection.execute(_CURRENCY_SQL, (link.account_id,)).fetchone()[0]
    in_month = sign_check.read_csv_amounts(connection, link.account_id, first, last)

    checked = _read_posted_rows(link.service, currency, answer)
    refused = checked if isinstance(checked, str) else None
    posted = [] if isinstance(checked, str) else checked
    rows = [row for row in posted if first <= row.txn_date <= last]

    nearby = sign_check.read_csv_amounts(
        connection, link.account_id, first - MARGIN, last + MARGIN
    )
    signs = sign_check.compare_signs(rows, nearby)
    return MonthCheckLine(
        account_id=link.account_id,
        account_name=link.account_name,
        currency=currency,
        csv_count=len(in_month),
        csv_total_cents=sum(row.amount_cents for row in in_month),
        synced_count=len(rows),
        synced_total_cents=sum(row.amount_cents for row in rows),
        would_be_new=_count_would_be_new(
            connection, link.account_id, link.service, currency, rows
        ),
        sign_agreeing=signs.agreeing,
        sign_disagreeing=signs.disagreeing,
        refused=refused,
    )


def _ask_simplefin(
    connection: sqlite3.Connection,
    service_links: list[links.AccountLink],
    first: datetime.date,
    last: datetime.date,
    now: datetime.datetime | None,
    transport: Callable[[web.ServiceRequest], str] | None,
) -> dict[int, Answer]:
    """Ask SimpleFIN for the month of every account, in one request.

    Args:
        connection: An open connection from `db.connect()`.
        service_links: The links to ask for.
        first: The first day to ask for.
        last: The last day to ask for.
        now: The current time, or None for the real one.
        transport: What sends the request, or None for the real sender.

    Returns:
        Link id -> that account's rows, or a reason code.
    """
    # SimpleFIN leaves the end date itself out, hence the next day.
    text = simplefin.fetch_range(
        connection,
        first,
        last + ONE_DAY,
        records.PURPOSE_MONTH_CHECK,
        now=now,
        transport=transport,
    )
    today = now.date() if now is not None else datetime.date.today()
    reply = simplefin.read_usable_reply(text, today)
    return {
        link.link_id: simplefin.answer_for_link(link, reply) for link in service_links
    }


def _ask_enable_banking(
    connection: sqlite3.Connection,
    service_links: list[links.AccountLink],
    first: datetime.date,
    last: datetime.date,
    now: datetime.datetime | None,
    transport: Callable[[web.ServiceRequest], str] | None,
) -> dict[int, Answer]:
    """Ask Enable Banking for the month, one account after the other.

    Args and returns are the same as `_ask_simplefin`'s.
    """
    client = enable_banking.make_client(
        connection, records.PURPOSE_MONTH_CHECK, now, transport
    )
    return {
        link.link_id: enable_banking.fetch_account_range(
            client, link.service_account_id, first, last
        )
        for link in service_links
    }


# Service word -> how its accounts are asked for a month.
ASK_BY_SERVICE = {
    sync_rows.METHOD_SIMPLEFIN: _ask_simplefin,
    sync_rows.METHOD_ENABLE_BANKING: _ask_enable_banking,
}


def check_month(
    connection: sqlite3.Connection,
    year: int,
    month: int,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
    service: str = sync_rows.METHOD_SIMPLEFIN,
) -> list[MonthCheckLine]:
    """Compare one month of every account linked to a service with its CSV rows.

    Args:
        connection: An open connection from `db.connect()`.
        year: The month's year.
        month: The month, 1 to 12.
        now: The current time; tests pass a fixed one.
        transport: What sends the request; tests pass a fake.
        service: The service word, a key of `ASK_BY_SERVICE`.

    Returns:
        One line per linked bank account (a brokerage account has no
        transactions to compare). Empty, with no request sent, when there is
        none linked to the service.

    Raises:
        StopAllAccounts: When nothing can be read for any account.
        Anything `simplefin.fetch_range` or
        `enable_banking.fetch_account_range` raises.
    """
    service_links = [
        link
        for link in links.list_links(connection)
        if link.service == service and not link.is_brokerage
    ]
    if not service_links:
        return []

    first, last = month_bounds(year, month)
    answers = ASK_BY_SERVICE[service](
        connection, service_links, first - MARGIN, last + MARGIN, now, transport
    )
    return [
        _check_link(connection, link, answers[link.link_id], first, last)
        for link in service_links
    ]
