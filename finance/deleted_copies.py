"""Keep a deleted transaction from coming back when the bank sends it again.

The app recognises a row it already stored, and skips it, deleted or not. But the same
purchase can also arrive as a NEW row: by another way (a bank sync after a CSV file),
with another date, or with another text. Such a row is stored, because bank rows are
never thrown away, and left out of every figure as a *copy* of the deleted row.
The user is told, and can count it after all.

A new row is a copy when all of these are true:

- it has the same account, currency and signed amount as a row the user deleted;
- it is at most `duplicates.DUPLICATE_WINDOW_DAYS` days from it. The text is not
  compared, because two sources can share not a single word for one purchase;
- the deleted row's *group* is not accounted for. The group is the deleted row, its
  copies, and the rows left out as its possible duplicates. When the file or sync also
  holds one of these unchanged, the bank clearly shows two purchases, and the new one
  counts.

Only rows the user deleted hold others back, never a copy, so the five days cannot
wander along the calendar.

How it fits the app: `uploads.py` asks `find_matches` inside its one write transaction,
stores the rows, and then calls `mark_copies`. Everything else about deleting is in
`finance/deleted.py`. The reads here use the RAW table, because the view leaves these
very rows out. They compare rows and count nothing.
"""

import datetime
import sqlite3
from collections.abc import Set
from dataclasses import dataclass

from finance import duplicates

# What tells one stored bank row of an account from the others (see `dedup.py`).
Identity = tuple[str, int]

# Every row the user deleted in an account. Typed-in rows never hold a bank row back.
_DELETED_ROWS_SQL = (
    "SELECT t.transaction_id, t.txn_date, t.amount_cents, t.currency"
    " FROM deleted_transactions AS d"
    " JOIN transactions AS t ON t.transaction_id = d.transaction_id"
    " WHERE d.copy_of IS NULL AND t.account_id = ? AND t.source = 'bank'"
    " AND t.txn_date BETWEEN ? AND ?"
    " ORDER BY t.transaction_id"
)

# The group of one deleted row, each row with its identity.
_GROUP_SQL = (
    "SELECT t.fingerprint, t.occurrence FROM transactions AS t"
    " WHERE t.transaction_id = ?1"
    " OR t.transaction_id IN (SELECT transaction_id FROM deleted_transactions"
    " WHERE copy_of = ?1)"
    " OR t.transaction_id IN (SELECT transaction_id FROM possible_duplicates"
    " WHERE matched_transaction_id = ?1 AND status IN ('waiting', 'confirmed'))"
)

_INSERT_COPY_SQL = (
    "INSERT INTO deleted_transactions (transaction_id, deleted_at, copy_of)"
    " VALUES (?, ?, ?)"
)


@dataclass(frozen=True)
class ArrivalMatches:
    """Which new rows look like a row the account already has.

    Attributes:
        duplicates: New row's position -> the row that counts it looks like.
        copies: New row's position -> the deleted row it looks like.
    """

    duplicates: dict[int, int]
    copies: dict[int, int]


def match_arrivals(
    new_rows: list[duplicates.NewRow],
    live_partners: list[duplicates.Partner],
    deleted_rows: list[duplicates.Partner],
) -> ArrivalMatches:
    """Match new rows with rows that count and with deleted ones, in one go.

    The nearest date comes first. At the same distance a row that counts comes before a
    deleted one. Every row is used once. It never touches the database.

    Args:
        new_rows: The rows about to be stored.
        live_partners: From `duplicates.read_partners`.
        deleted_rows: From `read_deleted_for_arrivals`, with `is_deleted` set.

    Returns:
        The matches, sorted into the two kinds.
    """
    pairs = duplicates.pair_new_rows(new_rows, [*live_partners, *deleted_rows])
    deleted_ids = {row.transaction_id for row in deleted_rows}
    matches = ArrivalMatches({}, {})
    for position, stored_id in pairs.items():
        kind = matches.copies if stored_id in deleted_ids else matches.duplicates
        kind[position] = stored_id
    _prefer_live_rows(new_rows, live_partners, deleted_rows, matches)
    return matches


def _prefer_live_rows(
    new_rows: list[duplicates.NewRow],
    live_partners: list[duplicates.Partner],
    deleted_rows: list[duplicates.Partner],
    matches: ArrivalMatches,
) -> None:
    """Move a match to a row that counts, when that one is at least as near.

    `pair_new_rows` looks at a purchase's own day first and at its booking day only for
    rows left over. So it can pick a deleted row two days away although a row that
    counts has exactly the booking day. The new row is left out either way, but "Count
    this one" would then count the purchase twice.

    Args:
        new_rows: The rows about to be stored.
        live_partners: The rows that count.
        deleted_rows: The deleted rows.
        matches: The matches so far. Changed in place.
    """
    gone = {row.transaction_id: row for row in deleted_rows}
    for new_row in new_rows:
        if new_row.booked_on is None or new_row.position not in matches.copies:
            continue
        chosen = gone[matches.copies[new_row.position]]
        taken = set(matches.duplicates.values())
        free = [row for row in live_partners if row.transaction_id not in taken]
        # The nearest first, by either day; a row that counts wins at the same distance.
        nearest = duplicates.nearest_partner(new_row, [*free, chosen])
        if nearest is not None and nearest != chosen.transaction_id:
            del matches.copies[new_row.position]
            matches.duplicates[new_row.position] = nearest


def read_deleted_for_arrivals(
    connection: sqlite3.Connection,
    account_id: int,
    arrived: Set[Identity],
    earliest: datetime.date,
    latest: datetime.date,
) -> list[duplicates.Partner]:
    """Read the deleted rows that a new row may be a copy of.

    Args:
        connection: An open connection, inside the caller's write transaction.
        account_id: The account the rows are for.
        arrived: The identities of all STORED rows that the file or sync holds again,
            also of those a sync skips because they lie before its start day.
        earliest: The earliest date among the new rows.
        latest: The latest date among the new rows.

    Returns:
        The account's deleted bank rows whose group is not accounted for.
    """
    window = datetime.timedelta(days=duplicates.DUPLICATE_WINDOW_DAYS)
    days = ((earliest - window).isoformat(), (latest + window).isoformat())
    found = connection.execute(_DELETED_ROWS_SQL, (account_id, *days)).fetchall()

    waiting = []
    for row in found:
        group = connection.execute(_GROUP_SQL, (row["transaction_id"],)).fetchall()
        if any(tuple(member) in arrived for member in group):
            continue
        waiting.append(
            duplicates.Partner(
                transaction_id=row["transaction_id"],
                txn_date=datetime.date.fromisoformat(row["txn_date"]),
                amount_cents=row["amount_cents"],
                currency=row["currency"],
                is_deleted=True,
            )
        )
    return waiting


def find_matches(
    connection: sqlite3.Connection,
    account_id: int,
    method: str,
    new_rows: list[duplicates.NewRow],
    arrived: Set[Identity],
) -> ArrivalMatches:
    """Match a batch of new rows with what the account has and what was deleted.

    Args:
        connection: An open connection, inside the caller's write transaction when the
            rows are about to be stored.
        account_id: The account the rows are for.
        method: How they arrived.
        new_rows: The new rows.
        arrived: As in `read_deleted_for_arrivals`.

    Returns:
        The matches; both kinds are empty when there are no new rows.
    """
    if not new_rows:
        return ArrivalMatches({}, {})
    all_days = [day for new_row in new_rows for day in new_row.days()]
    earliest, latest = min(all_days), max(all_days)
    return match_arrivals(
        new_rows,
        duplicates.read_partners(connection, account_id, method, earliest, latest),
        read_deleted_for_arrivals(connection, account_id, arrived, earliest, latest),
    )


def mark_copies(
    connection: sqlite3.Connection, copies: list[tuple[int, int]], found_at: str
) -> None:
    """Leave new rows out as copies of deleted ones.

    Args:
        connection: An open connection, inside the caller's write transaction, so the
            rows and their marks are saved together or not at all.
        copies: `(new transaction id, deleted transaction id)` pairs.
        found_at: When they arrived, as `db.timestamp` text.
    """
    for new_id, deleted_id in copies:
        connection.execute(_INSERT_COPY_SQL, (new_id, found_at, deleted_id))
