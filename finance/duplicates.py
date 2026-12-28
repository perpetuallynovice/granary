"""Possible duplicates: the same purchase arriving by CSV and by bank sync.

A purchase can now reach the app twice: once in a bank's CSV file and once
from a bank sync. The two copies usually have different text ("STARBUCKS #123
SEATTLE" against "Starbucks") and often a date a day or two apart, so the
fingerprint in `dedup.py` cannot tell they are the same purchase. Counting both
would double the spending.

This module is how the app notices. A *possible duplicate* is a new bank row
that matches a row the same account already had from ANOTHER way of arriving
(another upload *method*): same currency, same signed amount, and at most
`DUPLICATE_WINDOW_DAYS` apart, counted from the new row's own date or from the
day its bank booked it, whichever is nearer. The NEWER row is the one marked,
because the older row may already carry the user's own edits.

A *mark* lives in its own table, `possible_duplicates`, never on the bank row:
raw rows are never changed or deleted. While a mark is `waiting` or
`confirmed`, the view `v_effective_transactions` leaves the marked row out, so
no figure counts it. "Keep both" (`kept_both`) puts the row back. Either choice
can be taken back with `undo_choice`, which makes the mark `waiting` again.

Rows that arrived the same way are never compared, so two real identical
coffees from one CSV both count.

A row the user deleted is no partner here: `deleted_copies.py` compares
arriving rows with those. A pair with a deleted row waits for nobody and cannot be
decided until that row is restored.
"""

import datetime
import sqlite3
from dataclasses import dataclass

import pandas as pd

from finance import (
    category_jobs,
    db,
    deleted_guards,
    follow_up,
    refund_guards,
    sync_rows,
)

# How many days apart two rows may be and still count as the same purchase.
# A bank may post a card purchase a few days after it happened, and the two
# sources may use different dates. The sync start point in `uploads.py` uses
# this same number, so the two can never drift apart.
DUPLICATE_WINDOW_DAYS = 5

# The three states of a mark (see the module docstring).
WAITING = "waiting"
CONFIRMED = "confirmed"
KEPT_BOTH = "kept_both"
STATUSES = (WAITING, CONFIRMED, KEPT_BOTH)

# The states in which the marked row is left out of every figure. These words
# must match the condition in `views.sql` (a test checks the SQL text).
HIDING_STATUSES = (WAITING, CONFIRMED)


# The partners a new batch may be paired with (see `read_partners`). One fixed
# SQL string, with every value passed separately as a `?`. It reads the RAW
# `transactions` table on purpose (constitution, MONEY AND DATA INTEGRITY): a split
# row appears in the view only as its pieces, but a bank sync reports the whole
# amount, so the comparison must use the bank's own amount; and rows already left out
# of the view must still be seen to be skipped. No figure is computed from it.
_PARTNERS_SQL = (
    "SELECT t.transaction_id, t.txn_date, t.amount_cents, t.currency"
    " FROM transactions AS t"
    " JOIN uploads AS u ON u.upload_id = t.upload_id"
    " WHERE t.account_id = ? AND t.source = 'bank' AND u.method <> ?"
    " AND t.txn_date >= ? AND t.txn_date <= ?"
    # A row that has a mark of its own is never a partner.
    " AND NOT EXISTS (SELECT 1 FROM possible_duplicates AS own"
    " WHERE own.transaction_id = t.transaction_id)"
    # A row already matched by a waiting or confirmed mark is taken: each row
    # is in at most one pair. A pair dissolved by "keep both" frees it.
    " AND NOT EXISTS (SELECT 1 FROM possible_duplicates AS live"
    " WHERE live.matched_transaction_id = t.transaction_id"
    " AND live.status IN ('waiting', 'confirmed'))"
    # A deleted row, or a copy of one, counts nowhere, so nothing may lean on it.
    " AND NOT EXISTS (SELECT 1 FROM deleted_transactions AS gone"
    " WHERE gone.transaction_id = t.transaction_id)"
    # A restored row whose twin arrived the same way as this batch, while it was
    # deleted, is taken too: that twin stays left out, so the next equal row is another
    # purchase.
    " AND NOT EXISTS (SELECT 1 FROM deleted_transactions AS twin"
    " JOIN transactions AS c ON c.transaction_id = twin.transaction_id"
    " JOIN uploads AS cu ON cu.upload_id = c.upload_id"
    " WHERE twin.copy_of = t.transaction_id AND cu.method = ?)"
)

# The columns of the review list, in order (see `list_marks`). "new_" is the row
# that was left out; "kept_" is the older row that still counts. The two "is_deleted"
# columns say that the user has deleted that row since.
MARK_COLUMNS = [
    "mark_id",
    "status",
    "found_at",
    "status_changed_at",
    "days_apart",
    "account_name",
    "currency",
    "new_transaction_id",
    "new_txn_date",
    "new_amount_cents",
    "new_description",
    "new_method_label",
    "new_is_deleted",
    "kept_transaction_id",
    "kept_txn_date",
    "kept_amount_cents",
    "kept_description",
    "kept_method_label",
    "kept_is_deleted",
]

# The review list. Like `_PARTNERS_SQL` it reads the RAW tables on purpose
# (constitution, MONEY AND DATA INTEGRITY): a marked row is left out of the view, so
# the view could not show it. It lists rows and never adds up money.
_LIST_MARKS_SQL = (
    "SELECT d.mark_id, d.status, d.found_at, d.status_changed_at,"
    " CAST(ABS(julianday(n.txn_date) - julianday(k.txn_date)) AS INTEGER)"
    " AS days_apart,"
    " a.name AS account_name, n.currency,"
    " n.transaction_id AS new_transaction_id, n.txn_date AS new_txn_date,"
    " n.amount_cents AS new_amount_cents, n.description AS new_description,"
    " nu.method AS new_method,"
    " EXISTS (SELECT 1 FROM deleted_transactions AS gone"
    " WHERE gone.transaction_id = n.transaction_id) AS new_is_deleted,"
    " k.transaction_id AS kept_transaction_id, k.txn_date AS kept_txn_date,"
    " k.amount_cents AS kept_amount_cents, k.description AS kept_description,"
    " ku.method AS kept_method,"
    " EXISTS (SELECT 1 FROM deleted_transactions AS gone"
    " WHERE gone.transaction_id = k.transaction_id) AS kept_is_deleted"
    " FROM possible_duplicates AS d"
    " JOIN transactions AS n ON n.transaction_id = d.transaction_id"
    " JOIN transactions AS k ON k.transaction_id = d.matched_transaction_id"
    " JOIN uploads AS nu ON nu.upload_id = n.upload_id"
    " JOIN uploads AS ku ON ku.upload_id = k.upload_id"
    " JOIN accounts AS a ON a.account_id = n.account_id"
    " WHERE d.status = ?1"
    # A pair with a deleted row waits for nobody. A decided one stays in its list.
    " AND NOT (d.status = 'waiting' AND EXISTS ("
    " SELECT 1 FROM deleted_transactions AS gone"
    " WHERE gone.transaction_id IN (n.transaction_id, k.transaction_id)))"
    " ORDER BY d.found_at DESC, d.mark_id DESC"
)

# The same pairs as the waiting list above, so the menu and the page agree.
_COUNT_WAITING_SQL = (
    "SELECT COUNT(*) FROM possible_duplicates AS d WHERE d.status = ?"
    " AND NOT EXISTS (SELECT 1 FROM deleted_transactions AS gone"
    " WHERE gone.transaction_id IN (d.transaction_id, d.matched_transaction_id))"
)

_CONFIRM_SQL = (
    "UPDATE possible_duplicates SET status = ?, status_changed_at = ?"
    " WHERE mark_id = ? AND status = ?"
    " AND NOT EXISTS (SELECT 1 FROM deleted_transactions AS gone WHERE"
    " gone.transaction_id IN (possible_duplicates.transaction_id,"
    " possible_duplicates.matched_transaction_id))"
)

_SET_STATUS_SQL = (
    "UPDATE possible_duplicates SET status = ?, status_changed_at = ? WHERE mark_id = ?"
)

_FIND_MARK_SQL = (
    "SELECT status, status_changed_at, transaction_id, matched_transaction_id"
    " FROM possible_duplicates WHERE mark_id = ?"
)

# The transfer pairs that "Not a duplicate" itself made: found by the app (never
# one the user chose), at the very second of that choice, on the returned row.
_DELETE_OWN_PAIRS_SQL = (
    "DELETE FROM transfer_pairs WHERE status = 'confirmed' AND made_by = 'detected'"
    " AND created_at = ?1 AND (out_transaction_id = ?2 OR in_transaction_id = ?2)"
)

_REFUND_USE = "linked to a refund or its purchase. Unlink it on the Transactions page"

# What would be lost from view if a returned row were hidden again, as
# (query, the words for it). Each query asks about one row: the marked one.
_USES_OF_A_ROW = (
    (
        "SELECT 1 FROM transfer_pairs WHERE status = 'confirmed'"
        " AND (out_transaction_id = ?1 OR in_transaction_id = ?1)",
        "paired as a transfer. Unpairing is permanent, so only if it is not one, "
        "unpair it on the Transfers page",
    ),
    (
        "SELECT 1 FROM item_links WHERE transaction_id = ?1",
        "linked to an item or a sale. Remove that link",
    ),
    (
        "SELECT 1 FROM flight_links WHERE transaction_id = ?1",
        "linked to a flight. Remove that link",
    ),
    (
        "SELECT 1 FROM refund_links"
        " WHERE refund_transaction_id = ?1 OR purchase_transaction_id = ?1",
        _REFUND_USE,
    ),
)

# Has the older row been matched to some other row since?
_PARTNER_TAKEN_SQL = (
    "SELECT 1 FROM possible_duplicates WHERE matched_transaction_id = ?"
    " AND mark_id <> ? AND status IN ('waiting', 'confirmed')"
)

GONE_MESSAGE = "That possible duplicate no longer exists."
DELETED_SIDE_MESSAGE = "One of these two transactions is deleted. Restore it first."

_INSERT_MARK_SQL = (
    "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
    " found_at, status, status_changed_at) VALUES (?, ?, ?, ?, ?)"
)


@dataclass(frozen=True)
class NewRow:
    """A row about to be stored, as far as matching is concerned.

    Attributes:
        position: The row's place in the list given to `pair_new_rows`, used
            as its name in the result (the row has no database id yet).
        txn_date: The row's date.
        amount_cents: Signed whole cents.
        currency: The row's currency code.
        booked_on: The day the bank booked it, when known. The stored copy may
            be dated by it, so it counts as a second date.
    """

    position: int
    txn_date: datetime.date
    amount_cents: int
    currency: str
    booked_on: datetime.date | None = None

    def days(self) -> list[datetime.date]:
        """List the days the row may be stored under: one or two."""
        return [day for day in (self.txn_date, self.booked_on) if day is not None]


@dataclass(frozen=True)
class Partner:
    """A stored row a new row may be a duplicate of.

    Attributes:
        transaction_id: The stored row's id.
        txn_date: The row's date.
        amount_cents: Signed whole cents.
        currency: The row's currency code.
        is_deleted: True for a row the user deleted (see `deleted_copies.py`). At the
            same distance a row that counts is chosen first.
    """

    transaction_id: int
    txn_date: datetime.date
    amount_cents: int
    currency: str
    is_deleted: bool = False


def _candidate_pairs(
    new_rows: list[NewRow], partners: list[Partner], use_booking_day: bool
) -> list[tuple[int, int, int]]:
    """List every (new row, partner) that could be the same purchase.

    Args:
        new_rows: The rows about to be stored.
        partners: The stored rows they may match.
        use_booking_day: True also compares the day a new row was booked, when
            it is known, and takes the nearer of its two days.

    Returns:
        `(days apart, partner id, new row position)` for each pair with the
        same currency, the same signed amount and at most
        `DUPLICATE_WINDOW_DAYS` days between them, closest first.
    """
    deleted_ids = {one.transaction_id for one in partners if one.is_deleted}
    candidates = []
    for new_row in new_rows:
        days = new_row.days() if use_booking_day else [new_row.txn_date]
        for partner in partners:
            if partner.currency != new_row.currency:
                continue
            if partner.amount_cents != new_row.amount_cents:
                continue
            days_apart = min(abs((day - partner.txn_date).days) for day in days)
            if days_apart <= DUPLICATE_WINDOW_DAYS:
                candidates.append(
                    (days_apart, partner.transaction_id, new_row.position)
                )
    # A deleted partner comes after one that counts at the same distance: False sorts
    # before True. Without deleted partners this is the plain order of the tuples.
    return sorted(
        candidates, key=lambda one: (one[0], one[1] in deleted_ids, one[1], one[2])
    )


def _find_room(
    position: int,
    options: dict[int, list[int]],
    holders: dict[int, int],
    tried: set[int],
) -> bool:
    """Find a partner for one left-over row, moving other rows along if needed.

    Like finding a seat at a full table: take a free one, or ask someone in a
    seat that suits you to move to another seat that suits them. The function
    calls itself for the one who is asked to move (this is called *recursion*),
    and `tried` keeps it from asking about the same seat twice.

    Args:
        position: The row that needs a partner.
        options: Row position -> the partners that suit it, closest first.
        holders: Partner id -> the row that has it now. Changed in place.
        tried: The partners already asked about in this search.

    Returns:
        True when the row got a partner. Nobody who had one loses it.
    """
    for partner_id in options.get(position, []):
        if partner_id in tried:
            continue
        tried.add(partner_id)
        holder = holders.get(partner_id)
        if holder is None or _find_room(holder, options, holders, tried):
            holders[partner_id] = position
            return True
    return False


def nearest_partner(new_row: NewRow, partners: list[Partner]) -> int | None:
    """Give the partner closest to a new row, by its own day or its booking day.

    Args:
        new_row: A row about to be stored.
        partners: The stored rows it may match.

    Returns:
        The partner's `transaction_id`, or None when none fits.
    """
    candidates = _candidate_pairs([new_row], partners, True)
    return candidates[0][1] if candidates else None


def pair_new_rows(new_rows: list[NewRow], partners: list[Partner]) -> dict[int, int]:
    """Pair new rows with stored rows: closest date first, one to one.

    First, the rows' own dates. Every possible pair is listed, sorted by days
    apart, then by the partner's id (so a tie goes to the row stored earlier),
    then by the new row's position. Walking that list, a pair is taken only
    when neither side has been taken already. So two coffees and two earlier
    coffees pair up one to one, and a third identical coffee stays unpaired
    and counts.

    Then the rows left over whose booking day is known. The stored copy may be
    dated by that day, and another row of the same amount may have taken it, so
    rows are moved along while that gives a left-over row a partner.

    This function never touches the database, so tests call it with plain
    lists.

    Args:
        new_rows: The rows about to be stored.
        partners: The stored rows (from another method) they may match.

    Returns:
        A map from a new row's `position` to its partner's `transaction_id`.
    """
    # Partner id -> the new row that has it.
    holders: dict[int, int] = {}
    paired: set[int] = set()
    for _days, partner_id, position in _candidate_pairs(new_rows, partners, False):
        if position in paired or partner_id in holders:
            continue
        holders[partner_id] = position
        paired.add(position)

    options: dict[int, list[int]] = {}
    for _days, partner_id, position in _candidate_pairs(new_rows, partners, True):
        options.setdefault(position, []).append(partner_id)
    for new_row in new_rows:
        if new_row.booked_on is not None and new_row.position not in paired:
            _find_room(new_row.position, options, holders, set())
    return {position: partner_id for partner_id, position in holders.items()}


def read_partners(
    connection: sqlite3.Connection,
    account_id: int,
    method: str,
    earliest: datetime.date,
    latest: datetime.date,
) -> list[Partner]:
    """Read the stored rows a new batch may be paired with.

    Args:
        connection: An open connection, inside the caller's write transaction.
        account_id: The account the batch is for.
        method: How the new batch arrived; rows from the SAME method are never
            compared (two real identical coffees from one CSV both count).
        earliest: The earliest date among the new rows.
        latest: The latest date among the new rows.

    Returns:
        Bank rows of the account from other methods, dated from `earliest`
        minus the window to `latest` plus the window, that have no mark of
        their own and are not the partner of a waiting or confirmed mark, or of a
        copy that `method` brought while the row was deleted.
        Manual rows are never included.
    """
    window = datetime.timedelta(days=DUPLICATE_WINDOW_DAYS)
    stored_rows = connection.execute(
        _PARTNERS_SQL,
        (
            account_id,
            method,
            (earliest - window).isoformat(),
            (latest + window).isoformat(),
            method,
        ),
    ).fetchall()

    partners = []
    for stored in stored_rows:
        partners.append(
            Partner(
                transaction_id=stored["transaction_id"],
                txn_date=datetime.date.fromisoformat(stored["txn_date"]),
                amount_cents=stored["amount_cents"],
                currency=stored["currency"],
            )
        )
    return partners


def insert_marks(
    connection: sqlite3.Connection, marks: list[tuple[int, int]], found_at: str
) -> None:
    """Store one `waiting` mark for each pair.

    It never opens its own transaction: the caller (`uploads._store_rows`)
    holds the write transaction, so the rows and their marks are saved
    together or not at all.

    Args:
        connection: An open connection, inside the caller's write transaction.
        marks: `(marked transaction id, matched transaction id)` pairs.
        found_at: When the marks were made, as `db.timestamp` text. It is also
            the time of the (not yet changed) status.
    """
    for marked_id, matched_id in marks:
        connection.execute(
            _INSERT_MARK_SQL, (marked_id, matched_id, found_at, WAITING, found_at)
        )


def list_marks(connection: sqlite3.Connection, status: str = WAITING) -> pd.DataFrame:
    """List the marks in one status, newest first, for the review page.

    Args:
        connection: An open connection from `db.connect()`.
        status: `waiting`, `confirmed` or `kept_both`. A waiting pair is left out
            while one of its rows is deleted.

    Returns:
        One row per mark with the columns in `MARK_COLUMNS`: the mark, the
        account, how many days apart the two rows are, and for each side
        (`new_` left out, `kept_` still counted) its id, date, amount,
        description and how it arrived ("CSV", "SimpleFIN"). An empty table
        with every column when there are none.
    """
    rows = connection.execute(_LIST_MARKS_SQL, (status,)).fetchall()

    # Turn the stored method word into its readable label for each side.
    records_list = []
    for row in rows:
        record = dict(row)
        record["new_method_label"] = sync_rows.METHOD_LABELS[record.pop("new_method")]
        record["kept_method_label"] = sync_rows.METHOD_LABELS[record.pop("kept_method")]
        for column in ("new_is_deleted", "kept_is_deleted"):
            record[column] = bool(record[column])
        records_list.append(record)
    return pd.DataFrame(records_list, columns=MARK_COLUMNS)


def count_waiting(connection: sqlite3.Connection) -> int:
    """Count the marks that are waiting for the user's look.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The number of `waiting` marks.
    """
    return int(connection.execute(_COUNT_WAITING_SQL, (WAITING,)).fetchone()[0])


def confirm_marks(
    connection: sqlite3.Connection,
    mark_ids: list[int],
    now: datetime.datetime | None = None,
) -> int:
    """Confirm marks: "yes, these are duplicates". Waiting becomes confirmed.

    Confirming changes nothing in the totals (a waiting mark already leaves the
    row out); it only records that the user looked. Marks that are not waiting are
    left alone.

    Args:
        connection: An open connection from `db.connect()`.
        mark_ids: The marks to confirm.
        now: The time to record, or None for the current time.

    Returns:
        How many marks changed.
    """
    changed_at = db.timestamp(now)
    changed = 0
    with db.write_transaction(connection):
        for mark_id in mark_ids:
            cursor = connection.execute(
                _CONFIRM_SQL, (CONFIRMED, changed_at, mark_id, WAITING)
            )
            changed += cursor.rowcount
    return changed


def _find_mark(connection: sqlite3.Connection, mark_id: int) -> sqlite3.Row:
    """Read one mark's state and two row ids.

    Raises:
        ValueError: If there is no such mark.
    """
    mark = connection.execute(_FIND_MARK_SQL, (mark_id,)).fetchone()
    if mark is None:
        raise ValueError(GONE_MESSAGE)
    return mark


def _refuse_deleted_side(connection: sqlite3.Connection, mark: sqlite3.Row) -> None:
    """Refuse a choice on a pair while one of its two rows is deleted.

    Raises:
        ValueError: Saying what to do first.
    """
    for column in ("transaction_id", "matched_transaction_id"):
        if deleted_guards.is_deleted(connection, mark[column]):
            raise ValueError(DELETED_SIDE_MESSAGE)


def keep_both(
    connection: sqlite3.Connection,
    mark_id: int,
    now: datetime.datetime | None = None,
) -> follow_up.FollowUpResult:
    """Say "not a duplicate": the marked row counts again.

    A `kept_both` mark stays in the table, so a later upload or sync of the same
    purchase is never marked again (the marked row is never a partner, and the
    pair is not offered twice). `undo_choice` can take the answer back.

    Args:
        connection: An open connection from `db.connect()`.
        mark_id: The mark to dissolve. It must still be waiting.
        now: The time to record, or None for the current time.

    Returns:
        What the follow-up steps found, because the returning row may be a
        transfer or need a category, as if it had just arrived.

    Raises:
        ValueError: If there is no such mark, it is no longer waiting (for
            example, it was decided in another browser tab), or a row is deleted.
    """
    # One moment for the mark and for anything the follow-up saves, so that
    # `undo_choice` can tell which transfer pairs this choice made.
    moment = now or datetime.datetime.now()
    changed_at = db.timestamp(moment)
    # The check and the change share one write transaction, so nothing can
    # change the mark in between.
    with db.write_transaction(connection):
        mark = _find_mark(connection, mark_id)
        _refuse_deleted_side(connection, mark)
        status = mark["status"]
        if status == KEPT_BOTH:
            raise ValueError("That row is already kept.")
        if status != WAITING:
            raise ValueError("That pair is already confirmed. Use Undo first.")
        connection.execute(_SET_STATUS_SQL, (KEPT_BOTH, changed_at, mark_id))
        # The row counts again, but no upload brought it, so the jobs are told here.
        category_jobs.mark_jobs_due(connection)
    return follow_up.run_follow_up_steps(connection, moment)


def _check_can_hide_again(
    connection: sqlite3.Connection, mark_id: int, mark: sqlite3.Row
) -> None:
    """Refuse to hide a returned row that has been put to use since.

    Hiding it would silently take a transfer or a link out of the figures.

    Raises:
        ValueError: Saying what to do first.
    """
    for query, use in _USES_OF_A_ROW:
        if connection.execute(query, (mark["transaction_id"],)).fetchone():
            message = f"Cannot undo: the returned row has since been {use} first."
            if use == _REFUND_USE:
                message = refund_guards.refusal_for_link(
                    connection, mark["transaction_id"], message
                )
            raise ValueError(message)
    partner = (mark["matched_transaction_id"], mark_id)
    if connection.execute(_PARTNER_TAKEN_SQL, partner).fetchone():
        raise ValueError(
            "Cannot undo: the other row has since been matched to another row. "
            "Decide that pair first."
        )


def undo_choice(
    connection: sqlite3.Connection,
    mark_id: int,
    now: datetime.datetime | None = None,
) -> follow_up.FollowUpResult | None:
    """Take back "Confirm duplicate" or "Not a duplicate": waiting again.

    The mark's status changes. No bank row, correction, split or link of
    the user's is changed or deleted. The one thing removed is a transfer pair the
    app itself made as part of the "Not a duplicate" being undone: it is part
    of that choice, and choosing it again finds it again.

    Args:
        connection: An open connection from `db.connect()`.
        mark_id: A confirmed or kept mark.
        now: The time to record, or None for the current time.

    Returns:
        After undoing "Not a duplicate", what the follow-up steps found (the
        row has left the figures again). After undoing a confirm, None: no
        total changed, so there was nothing to run.

    Raises:
        ValueError: If there is no such mark, it is already waiting, a row is
            deleted, or the returned row is now used elsewhere (see
            `_check_can_hide_again`).
            Nothing is changed.
    """
    changed_at = db.timestamp(now)
    with db.write_transaction(connection):
        mark = _find_mark(connection, mark_id)
        _refuse_deleted_side(connection, mark)
        if mark["status"] == WAITING:
            raise ValueError("That pair is already waiting.")
        was_kept = mark["status"] == KEPT_BOTH
        if was_kept:
            own_pairs = (mark["status_changed_at"], mark["transaction_id"])
            connection.execute(_DELETE_OWN_PAIRS_SQL, own_pairs)
            # A refusal raises, which also puts those pairs back (one
            # transaction: all or nothing).
            _check_can_hide_again(connection, mark_id, mark)
        connection.execute(_SET_STATUS_SQL, (WAITING, changed_at, mark_id))
        if was_kept:
            category_jobs.mark_jobs_due(connection)
    if not was_kept:
        return None
    return follow_up.run_follow_up_steps(connection, now or datetime.datetime.now())
