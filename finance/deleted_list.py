"""List what is left out because it was deleted.

Two kinds of rows are left out: those the user deleted, and *copies*, which arrived
later and look like one of them (see `deleted_copies.py`). The page "Deleted" shows
both, so that every row that counts nowhere can be found and counted again.

The rows come in *groups*, because they are restored in groups: a deleted row, or both
halves of a transfer, with the copies of each under it. When a row was restored, its
copy stays left out and stands alone in a group that says so.

How it fits the app: `finance/deleted.py` deletes and restores. The reads here use the
RAW table, because the view leaves these very rows out. They count no money.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import sync_rows

# How long the link to the list says that a sync or upload left something out.
LEFT_OUT_NOTICE_DAYS = 30

# `pair_id` is the row's confirmed transfer, if it has one. `original_is_deleted` says
# for a copy whether the row it looks like is still deleted by the user.
_LEFT_OUT_SQL = (
    "SELECT d.transaction_id, d.deleted_at, d.copy_of, t.txn_date, t.description,"
    " t.amount_cents, t.currency, a.name AS account_name, u.method,"
    " (SELECT pair.pair_id FROM transfer_pairs AS pair"
    "  WHERE pair.status = 'confirmed' AND d.transaction_id"
    "  IN (pair.out_transaction_id, pair.in_transaction_id)) AS pair_id,"
    " EXISTS (SELECT 1 FROM deleted_transactions AS first"
    "  WHERE first.transaction_id = d.copy_of AND first.copy_of IS NULL)"
    "  AS original_is_deleted"
    " FROM deleted_transactions AS d"
    " JOIN transactions AS t ON t.transaction_id = d.transaction_id"
    " JOIN accounts AS a ON a.account_id = t.account_id"
    # A row typed in by hand belongs to no upload.
    " LEFT JOIN uploads AS u ON u.upload_id = t.upload_id"
    " ORDER BY d.deleted_at DESC, t.txn_date DESC, d.transaction_id DESC"
)

# A copy under a deleted row is not in the first number: Restore of that row is what the
# user would look for, and the copy stands under it.
_COUNT_SQL = (
    "SELECT COUNT(*) FROM deleted_transactions AS d"
    " WHERE d.copy_of IS NULL OR NOT EXISTS ("
    " SELECT 1 FROM deleted_transactions AS first"
    " WHERE first.transaction_id = d.copy_of AND first.copy_of IS NULL)"
)
# `substr(..., 1, 10)` is the day of a stored time.
_COUNT_NEW_COPIES_SQL = (
    "SELECT COUNT(*) FROM deleted_transactions"
    " WHERE copy_of IS NOT NULL AND substr(deleted_at, 1, 10) >= ?"
)


@dataclass(frozen=True)
class LeftOutRow:
    """One row that counts nowhere.

    Attributes:
        transaction_id: The row.
        txn_date: Its date, as ISO text.
        description: The bank's text, or the typed one.
        account_name: Its account.
        amount_cents: The signed amount of the whole row.
        currency: Its currency code.
        left_out_at: When it was deleted or, for a copy, when it arrived.
        method_label: How it arrived, such as "SimpleFIN"; None when typed in.
        copy_of: For a copy, the row it looks like; None when the user deleted it.
    """

    transaction_id: int
    txn_date: str
    description: str
    account_name: str
    amount_cents: int
    currency: str
    left_out_at: str
    method_label: str | None
    copy_of: int | None


@dataclass(frozen=True)
class DeletedGroup:
    """Rows that stand together in the list.

    Attributes:
        rows: The rows one Restore brings back (two for a transfer). Empty when
            `counts_again`.
        copies: The copies that arrived later.
        counts_again: True when the row the copy looks like counts, so only the copy is
            left out.
    """

    rows: tuple[LeftOutRow, ...]
    copies: tuple[LeftOutRow, ...]
    counts_again: bool = False


def _left_out_row(row: sqlite3.Row) -> LeftOutRow:
    """Build one row of the list from a row of `_LEFT_OUT_SQL`."""
    method = row["method"]
    return LeftOutRow(
        transaction_id=row["transaction_id"],
        txn_date=row["txn_date"],
        description=row["description"],
        account_name=row["account_name"],
        amount_cents=row["amount_cents"],
        currency=row["currency"],
        left_out_at=row["deleted_at"],
        method_label=None if method is None else sync_rows.METHOD_LABELS[method],
        copy_of=row["copy_of"],
    )


def list_deleted(connection: sqlite3.Connection) -> list[DeletedGroup]:
    """List everything that is left out as deleted, the newest deletion first.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The groups; empty when nothing is deleted.
    """
    # Each group is built up under a key: the pair for a transfer, else the row itself.
    # A dictionary keeps the order of the first row, and that is the newest one.
    rows: dict[tuple[str, int], list[LeftOutRow]] = {}
    copies: dict[int, list[LeftOutRow]] = {}
    for found in connection.execute(_LEFT_OUT_SQL).fetchall():
        row = _left_out_row(found)
        if row.copy_of is None:
            pair_id = found["pair_id"]
            key = ("row", row.transaction_id) if pair_id is None else ("pair", pair_id)
            rows.setdefault(key, []).append(row)
        elif found["original_is_deleted"]:
            copies.setdefault(row.copy_of, []).append(row)
        else:
            rows[("lone copy", row.transaction_id)] = [row]

    groups = []
    for (kind, _), members in rows.items():
        if kind == "lone copy":
            groups.append(DeletedGroup((), tuple(members), counts_again=True))
            continue
        under = [copy for row in members for copy in copies.get(row.transaction_id, [])]
        # Of a transfer, the half where the money went out stands first.
        members.sort(key=lambda row: row.amount_cents)
        groups.append(DeletedGroup(tuple(members), tuple(under)))
    return groups


def count_for_link(
    connection: sqlite3.Connection, today: datetime.date
) -> tuple[int, int]:
    """Give the two numbers of the link "Deleted (3) · 1 left out by itself".

    Args:
        connection: An open connection from `db.connect()`.
        today: The current date.

    Returns:
        First the rows the user deleted, together with the copies whose row counts
        again. Then the copies that an upload or sync left out in the last
        `LEFT_OUT_NOTICE_DAYS` days.
    """
    (left_out,) = connection.execute(_COUNT_SQL).fetchone()
    since = today - datetime.timedelta(days=LEFT_OUT_NOTICE_DAYS)
    (new_copies,) = connection.execute(
        _COUNT_NEW_COPIES_SQL, (since.isoformat(),)
    ).fetchone()
    return left_out, new_copies
