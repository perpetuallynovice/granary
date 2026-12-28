"""What the Duplicates page shows about each possible duplicate.

`duplicates.py` finds the marks and changes them. This module only reads them
and works out three things the page shows beside each pair:

* whether the two dates and texts really differ,
* whether there is a *third identical charge* close by (the same account,
  currency and amount, not one of the pair), which suggests these may be
  separate purchases, and
* a **match score** out of 100.

The score is a hint for a person. It is worked out each time it is shown, never
stored, and it never decides anything. Nothing here adds up or converts money.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import duplicates, sync_rows

# The score, in points. Every pair has the same amount, currency and account,
# which is why the first number is given to all of them.
SAME_AMOUNT_POINTS = 50
# Days apart -> points. A number of days that is not listed gets no points.
DATE_POINTS = {0: 25, 1: 20, 2: 15, 3: 10, 4: 5, 5: 5}
SAME_TEXT_POINTS = 15
NO_THIRD_CHARGE_POINTS = 10

# The nearest other charge of the same account, currency and amount. It reads
# the RAW tables like the rest of the possible-duplicate check (constitution,
# MONEY AND DATA INTEGRITY): a split receipt must be seen with the bank's own
# amount. A row hidden by a waiting or confirmed mark does not count today, so
# it is not a "third charge".
_THIRD_CHARGE_SQL = (
    "SELECT t.txn_date"
    " FROM possible_duplicates AS d"
    " JOIN transactions AS n ON n.transaction_id = d.transaction_id"
    " JOIN transactions AS k ON k.transaction_id = d.matched_transaction_id"
    " JOIN transactions AS t ON t.account_id = n.account_id"
    " AND t.currency = n.currency AND t.amount_cents = n.amount_cents"
    " WHERE d.mark_id = ? AND t.source = 'bank'"
    " AND t.transaction_id NOT IN (n.transaction_id, k.transaction_id)"
    " AND NOT EXISTS (SELECT 1 FROM possible_duplicates AS hidden"
    " WHERE hidden.transaction_id = t.transaction_id"
    " AND hidden.status IN ('waiting', 'confirmed'))"
    # A deleted row is no charge either.
    " AND NOT EXISTS (SELECT 1 FROM deleted_transactions AS gone"
    " WHERE gone.transaction_id = t.transaction_id)"
    # `julianday` turns a date into a day number, so subtracting gives days.
    " AND (ABS(julianday(t.txn_date) - julianday(n.txn_date)) <= ?"
    " OR ABS(julianday(t.txn_date) - julianday(k.txn_date)) <= ?)"
    " ORDER BY MIN(ABS(julianday(t.txn_date) - julianday(n.txn_date)),"
    " ABS(julianday(t.txn_date) - julianday(k.txn_date))), t.txn_date"
    " LIMIT 1"
)


@dataclass(frozen=True)
class Side:
    """One of the two rows of a pair, as it arrived from the bank.

    Attributes:
        method_label: How it arrived: "CSV", "SimpleFIN", and so on.
        is_csv: True when it came from a CSV file.
        txn_date: The bank's date.
        description: The bank's exact text.
        left_out: True when this row is not counted in any total.
        is_deleted: True when it is left out because the user deleted it.
    """

    method_label: str
    is_csv: bool
    txn_date: datetime.date
    description: str
    left_out: bool
    is_deleted: bool = False


@dataclass(frozen=True)
class Pair:
    """One possible duplicate with everything the page shows about it.

    Attributes:
        mark_id: The mark's number.
        status: `waiting`, `confirmed` or `kept_both`.
        account_name: The account both rows belong to.
        amount_cents: The amount both rows have, in signed cents.
        currency: The currency both rows have.
        first: The CSV side when there is one, else the older-stored row.
        second: The other side.
        days_apart: Days between the two dates.
        dates_differ: True when the dates are not the same.
        texts_differ: True when the texts differ in more than capitals or spacing.
        third_charge_date: The date of a third identical charge nearby, or None.
        score: The match score, 0 to 100.
    """

    mark_id: int
    status: str
    account_name: str
    amount_cents: int
    currency: str
    first: Side
    second: Side
    days_apart: int
    dates_differ: bool
    texts_differ: bool
    third_charge_date: datetime.date | None
    score: int


def _plain_text(text: str) -> str:
    """Remove all spaces and capitals, so only the letters are compared."""
    return "".join(text.split()).casefold()


def match_score(
    days_apart: int, first_text: str, second_text: str, has_third_charge: bool
) -> int:
    """Score how alike the two rows of a pair are, out of 100.

    Args:
        days_apart: Days between the two dates.
        first_text: One row's bank text.
        second_text: The other row's bank text.
        has_third_charge: True when a third identical charge is nearby.

    Returns:
        The points added up: 50 for the amount, up to 25 for close dates, 15 for
        the same text and 10 when nothing else looks like it.
    """
    score = SAME_AMOUNT_POINTS + DATE_POINTS.get(days_apart, 0)
    if _plain_text(first_text) == _plain_text(second_text):
        score += SAME_TEXT_POINTS
    if not has_third_charge:
        score += NO_THIRD_CHARGE_POINTS
    return score


def without_warning(pairs: list[Pair]) -> list[Pair]:
    """Keep the pairs with no third identical charge.

    Only these may be confirmed all at once; the others need a look.

    Args:
        pairs: Any pairs.

    Returns:
        The ones whose `third_charge_date` is None, in the same order.
    """
    return [pair for pair in pairs if pair.third_charge_date is None]


def _third_charge_date(
    connection: sqlite3.Connection, mark_id: int
) -> datetime.date | None:
    """Find the date of the nearest third identical charge of one mark."""
    window = duplicates.DUPLICATE_WINDOW_DAYS
    row = connection.execute(_THIRD_CHARGE_SQL, (mark_id, window, window)).fetchone()
    if row is None:
        return None
    return datetime.date.fromisoformat(row["txn_date"])


def _side(record: dict, prefix: str, left_out: bool) -> Side:
    """Build one side from a row of `duplicates.list_marks`.

    Args:
        record: The row as a dictionary.
        prefix: `new` (the marked row) or `kept` (the older row).
        left_out: Whether this row is left out of the totals as a duplicate.

    Returns:
        The side.
    """
    method_label = record[f"{prefix}_method_label"]
    return Side(
        method_label=method_label,
        is_csv=method_label == sync_rows.METHOD_LABELS[sync_rows.METHOD_CSV],
        txn_date=datetime.date.fromisoformat(record[f"{prefix}_txn_date"]),
        description=record[f"{prefix}_description"],
        left_out=left_out or record[f"{prefix}_is_deleted"],
        is_deleted=record[f"{prefix}_is_deleted"],
    )


def _pair(connection: sqlite3.Connection, record: dict) -> Pair:
    """Turn one mark into a `Pair`, with its warning and score."""
    mark_id = int(record["mark_id"])
    hides_new_row = record["status"] in duplicates.HIDING_STATUSES
    new_side = _side(record, "new", left_out=hides_new_row)
    kept_side = _side(record, "kept", left_out=False)

    # The CSV row goes on the left, whichever of the two is left out.
    first, second = kept_side, new_side
    if new_side.is_csv and not kept_side.is_csv:
        first, second = new_side, kept_side

    days_apart = int(record["days_apart"])
    third_date = _third_charge_date(connection, mark_id)
    return Pair(
        mark_id=mark_id,
        status=record["status"],
        account_name=record["account_name"],
        amount_cents=int(record["new_amount_cents"]),
        currency=record["currency"],
        first=first,
        second=second,
        days_apart=days_apart,
        dates_differ=first.txn_date != second.txn_date,
        texts_differ=_plain_text(first.description) != _plain_text(second.description),
        third_charge_date=third_date,
        score=match_score(
            days_apart, first.description, second.description, third_date is not None
        ),
    )


def list_pairs(
    connection: sqlite3.Connection, statuses: tuple[str, ...] = (duplicates.WAITING,)
) -> list[Pair]:
    """List the pairs in the given states, newest found first.

    Args:
        connection: An open connection from `db.connect()`.
        statuses: Which mark states to include.

    Returns:
        One `Pair` per mark; empty when there are none. A waiting pair is left out
        while one of its rows is deleted.
    """
    records = []
    for status in statuses:
        records.extend(
            duplicates.list_marks(connection, status).to_dict(orient="records")
        )
    records.sort(
        key=lambda record: (record["found_at"], record["mark_id"]), reverse=True
    )
    return [_pair(connection, record) for record in records]
