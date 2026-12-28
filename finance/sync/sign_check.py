"""Checking that a sync's signs match the account's own CSV, before storing.

The app has one sign rule: money out of an account is negative. A bank-data
service might write a credit card purchase as a positive number instead, and
then every purchase would look like income. SimpleFIN's documents do not say
which it does for cards, so the app does not guess: it compares.

How it compares: each posted synced row looks for a CSV row of the same account
with the same size of amount within a few days. If the two have the same sign,
that pair *agrees*; opposite signs *disagree*. A link is confirmed once at least
`MIN_AGREEING_PAIRS` pairs agree and more agree than disagree. Why 3: one
agreeing pair could be a coincidence (a refund the size of some purchase), and
a coincidence must never open the door to a whole account of flipped rows.

The check runs on every sync, so a service that starts flipping signs later is
caught too.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import duplicates
from finance.parsers.common import ParsedBankRow
from finance.sync import links, reasons

# How far apart a synced row and its CSV partner may be dated: the same window
# the duplicate check uses.
SIGN_WINDOW_DAYS = duplicates.DUPLICATE_WINDOW_DAYS

# How many agreeing pairs it takes to confirm a link.
MIN_AGREEING_PAIRS = 3

SIGN_UNCHECKED = links.SIGN_UNCHECKED
SIGN_CONFIRMED = links.SIGN_CONFIRMED
SIGN_REFUSED = links.SIGN_REFUSED

# A raw read of `transactions`, not the view: the view cannot say which rows
# came from a CSV. Allowed by the constitution
# ("a bank sync's sign check"). These amounts are only compared, never counted.
_CSV_AMOUNTS_SQL = (
    "SELECT t.txn_date, t.amount_cents FROM transactions AS t"
    " JOIN uploads AS u ON u.upload_id = t.upload_id"
    " WHERE u.method = 'csv' AND t.source = 'bank'"
    " AND t.account_id = ? AND t.txn_date BETWEEN ? AND ?"
    " ORDER BY t.txn_date"
)


@dataclass(frozen=True)
class CsvAmount:
    """The only two things the check needs from a CSV row.

    Attributes:
        txn_date: The row's date.
        amount_cents: Its signed amount in whole cents.
    """

    txn_date: datetime.date
    amount_cents: int


@dataclass(frozen=True)
class SignComparison:
    """How many synced rows found a CSV partner, by whether the signs match.

    Attributes:
        agreeing: Pairs with the same sign.
        disagreeing: Pairs with opposite signs.
    """

    agreeing: int
    disagreeing: int


def read_csv_amounts(
    connection: sqlite3.Connection,
    account_id: int,
    earliest: datetime.date,
    latest: datetime.date,
) -> list[CsvAmount]:
    """Read the dates and amounts of an account's CSV rows in a date range.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        earliest: The first date to include.
        latest: The last date to include.

    Returns:
        The CSV-loaded bank rows. Manual rows and synced rows are not included.
    """
    rows = connection.execute(
        _CSV_AMOUNTS_SQL, (account_id, earliest.isoformat(), latest.isoformat())
    ).fetchall()
    return [
        CsvAmount(datetime.date.fromisoformat(row["txn_date"]), row["amount_cents"])
        for row in rows
    ]


def _take_partner(
    row: ParsedBankRow, partner_amount: int, unused: list[CsvAmount]
) -> bool:
    """Pair one synced row with the nearest unused CSV row of a given amount.

    Args:
        row: The synced row.
        partner_amount: The signed amount the CSV row must have.
        unused: CSV rows not paired yet. The partner is removed from it.

    Returns:
        True if a partner within `SIGN_WINDOW_DAYS` was found and taken.
    """
    nearest = None
    nearest_days = SIGN_WINDOW_DAYS + 1
    for candidate in unused:
        days_apart = abs((candidate.txn_date - row.txn_date).days)
        if candidate.amount_cents == partner_amount and days_apart < nearest_days:
            nearest, nearest_days = candidate, days_apart
    if nearest is None:
        return False
    unused.remove(nearest)
    return True


def compare_signs(
    synced: list[ParsedBankRow], csv_rows: list[CsvAmount]
) -> SignComparison:
    """Pair synced rows with CSV rows and count matching and opposite signs.

    It works in two rounds. First every synced row looks for a partner with
    the SAME sign; only then do the rows left over look for one with the
    opposite sign. Doing it in one round would let a purchase that is not in
    the CSV yet take a refund's CSV row, and a correct reply would look wrong.

    Args:
        synced: The posted synced rows.
        csv_rows: The account's CSV rows around the same dates.

    Returns:
        The two counts. Each row, on either side, is in at most one pair, and
        rows of exactly zero are left out (zero has no sign).
    """
    unused = [row for row in csv_rows if row.amount_cents != 0]
    in_date_order = sorted(synced, key=lambda row: row.txn_date)

    agreeing = 0
    left_over = []
    for row in in_date_order:
        if row.amount_cents == 0:
            continue
        if _take_partner(row, row.amount_cents, unused):
            agreeing += 1
        else:
            left_over.append(row)

    disagreeing = 0
    for row in left_over:
        if _take_partner(row, -row.amount_cents, unused):
            disagreeing += 1
    return SignComparison(agreeing, disagreeing)


def decide(
    sign_status: str, comparison: SignComparison
) -> tuple[str | None, str | None]:
    """Decide what a comparison means for a link.

    Args:
        sign_status: The link's status before this sync.
        comparison: What `compare_signs` counted.

    Returns:
        The new status (None when it does not change) and the reason this
        sync must stop (None when the rows may be stored).
    """
    agreeing, disagreeing = comparison.agreeing, comparison.disagreeing
    if disagreeing > agreeing:
        new_status = None if sign_status == SIGN_REFUSED else SIGN_REFUSED
        return new_status, reasons.REASON_SIGN_MISMATCH

    proven = agreeing >= MIN_AGREEING_PAIRS and agreeing > disagreeing
    if sign_status == SIGN_CONFIRMED:
        return None, None
    if proven:
        return SIGN_CONFIRMED, None
    return None, reasons.REASON_SIGN_UNCHECKED


def _compare_with_csv(
    connection: sqlite3.Connection,
    account_id: int,
    posted_rows: list[ParsedBankRow],
) -> SignComparison:
    """Compare synced rows with the account's CSV rows around their dates.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        posted_rows: The posted synced rows (may be empty).

    Returns:
        The counts; both 0 when there are no synced rows.
    """
    if not posted_rows:
        return SignComparison(0, 0)

    window = datetime.timedelta(days=SIGN_WINDOW_DAYS)
    dates = [row.txn_date for row in posted_rows]
    csv_rows = read_csv_amounts(
        connection, account_id, min(dates) - window, max(dates) + window
    )
    return compare_signs(posted_rows, csv_rows)


def check_link(
    connection: sqlite3.Connection,
    link: links.AccountLink,
    posted_rows: list[ParsedBankRow],
    now: datetime.datetime,
) -> str | None:
    """Check one account's synced rows against its CSV and keep the verdict.

    Args:
        connection: An open connection from `db.connect()`, not inside a
            transaction (a status change is written in its own).
        link: The account's link.
        posted_rows: The account's posted synced rows.
        now: The current time, stored when the status changes.

    Returns:
        `sign_mismatch` or `sign_unchecked` when nothing may be stored, or
        None when the rows may be stored.
    """
    comparison = _compare_with_csv(connection, link.account_id, posted_rows)
    new_status, stop_reason = decide(link.sign_status, comparison)
    if new_status is not None:
        links.set_sign_status(connection, link.link_id, new_status, now)
    return stop_reason
