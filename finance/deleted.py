"""Delete a transaction, and bring it back.

Deleting takes nothing out of the database. The bank's row must stay, or
the next file or sync would bring it back as a new one. The row gets a *mark* in the
table `deleted_transactions`, and the view that every figure reads leaves marked rows
out. So its category, pieces and links rest untouched, and Restore only takes the mark
away.

Some rows belong to something, and that decides what goes along:

- Both halves of a transfer between two bank accounts are deleted and restored together.
  Of a transfer with a brokerage account, only the bank half is a transaction.
- A broken-up receipt goes with all its pieces.
- A refund and its purchase do NOT go together. The one that stays counts by itself, and
  the link works again after Restore.

`what_goes_along` works this out for the window that asks, and `delete` works it out
again inside its own transaction, because another window may have changed something
meanwhile.

How it fits the app: `deleted_copies.py` keeps a deleted row from coming back when the
bank sends it again, `deleted_list.py` lists what is left out, and `deleted_guards.py`
stops every other change of a deleted row. Here, "user's mark" means that the user
deleted the row; the mark of a *copy* was made by an upload or a sync.
"""

import datetime
import hashlib
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from finance import category_jobs, db, deleted_guards, people, queries

GONE_MESSAGE = "That transaction no longer exists."
ALREADY_DELETED_MESSAGE = "That transaction is already deleted."
POSSIBLE_DUPLICATE_MESSAGE = (
    "That transaction is left out as a possible duplicate. Decide that on the"
    " Duplicates page first."
)
NOT_DELETED_MESSAGE = "That transaction is not deleted any more."
COPY_OF_TRANSFER_MESSAGE = (
    "This is a copy of a deleted transfer, and would count as spending or income."
    " Restore the transfer instead."
)
PLAN_CHANGED_MESSAGE = (
    "Something changed in the meantime, and nothing was deleted yet. Look again."
)
NOT_A_COPY_MESSAGE = "That transaction is not left out as a copy any more."

# Raw reads: a row must be found here whether or not the view shows it.
_ROW_SQL = (
    "SELECT t.transaction_id, t.txn_date, t.description, t.amount_cents, t.currency,"
    " t.source, t.account_id, a.name AS account_name"
    " FROM transactions AS t JOIN accounts AS a ON a.account_id = t.account_id"
    " WHERE t.transaction_id = ?"
)
_IS_HIDDEN_DUPLICATE_SQL = (
    "SELECT 1 FROM possible_duplicates"
    " WHERE transaction_id = ? AND status IN ('waiting', 'confirmed')"
)

# The other bank half of a row's confirmed transfer. A brokerage half has no
# transaction number, so such a pair gives NULL.
_OTHER_HALF_SQL = (
    "SELECT CASE WHEN out_transaction_id = ?1 THEN in_transaction_id"
    " ELSE out_transaction_id END AS other_id"
    " FROM transfer_pairs"
    " WHERE status = 'confirmed' AND ?1 IN (out_transaction_id, in_transaction_id)"
)

_PIECE_COUNT_SQL = (
    "SELECT COUNT(*) FROM transaction_splits WHERE parent_transaction_id = ?"
)
# A row, or its pieces, in links that work now. A link rests when one of its two rows is
# left out already, and then deleting the other one changes nothing about it.
_WORKING_LINKS_SQL = (
    "SELECT v.transaction_id, v.split_id, v.txn_date, v.amount_cents, v.currency,"
    " l.purchase_transaction_id, v.purchase_txn_date"
    " FROM refund_links AS l"
    " JOIN v_effective_transactions AS v"
    " ON v.transaction_id = l.refund_transaction_id AND v.split_id IS l.refund_split_id"
    " WHERE ? IN (l.refund_transaction_id, l.purchase_transaction_id)"
    " AND v.refund_link_on_hold = 0"
    " ORDER BY v.txn_date, l.refund_link_id"
)
_ROWS_OF_ACCOUNT_SQL = (
    "SELECT DISTINCT transaction_id, source FROM v_effective_transactions"
    " WHERE account_id = ?"
)
_ITEMS_SQL = (
    "SELECT DISTINCT i.name FROM item_links AS l"
    " JOIN items AS i ON i.item_id = l.item_id"
    " WHERE l.transaction_id = ? ORDER BY i.name"
)
_FLIGHTS_SQL = (
    "SELECT DISTINCT f.origin_code || ' to ' || f.destination_code AS name"
    " FROM flight_links AS l JOIN flights AS f ON f.flight_id = l.flight_id"
    " WHERE l.transaction_id = ? ORDER BY name"
)

# A copy whose original is deleted and half of a confirmed transfer.
_COPY_OF_TRANSFER_SQL = (
    "SELECT 1 FROM deleted_transactions AS copy"
    " JOIN deleted_transactions AS first"
    " ON first.transaction_id = copy.copy_of AND first.copy_of IS NULL"
    " JOIN transfer_pairs AS pair ON first.transaction_id"
    " IN (pair.out_transaction_id, pair.in_transaction_id)"
    " WHERE copy.transaction_id = ? AND pair.status = 'confirmed'"
)

_MARK_SQL = (
    "INSERT INTO deleted_transactions (transaction_id, deleted_at) VALUES (?, ?)"
)
_USER_MARK_SQL = (
    "SELECT 1 FROM deleted_transactions WHERE transaction_id = ? AND copy_of IS NULL"
)
_TAKE_USER_MARK_SQL = (
    "DELETE FROM deleted_transactions WHERE transaction_id = ? AND copy_of IS NULL"
)
_TAKE_COPY_MARK_SQL = (
    "DELETE FROM deleted_transactions WHERE transaction_id = ? AND copy_of IS NOT NULL"
)


class DeleteError(ValueError):
    """A plain-language refusal to delete or restore; nothing changed."""


class PlanChangedError(DeleteError):
    """Deleting would do something else than the window said."""


@dataclass(frozen=True)
class DeleteRow:
    """One whole stored row that would be deleted, as the window names it.

    Attributes:
        transaction_id: The row.
        txn_date: Its date, as ISO text.
        description: The bank's text, or the typed one.
        account_id: Its account.
        account_name: The account's name.
        amount_cents: The signed amount of the whole row.
        currency: Its currency code.
        is_typed: True for a row typed in by hand.
    """

    transaction_id: int
    txn_date: str
    description: str
    account_id: int
    account_name: str
    amount_cents: int
    currency: str
    is_typed: bool


@dataclass(frozen=True)
class Receipt:
    """A broken-up row: all its pieces go along.

    Attributes:
        transaction_id: The whole row.
        piece_count: How many pieces it has.
    """

    transaction_id: int
    piece_count: int


@dataclass(frozen=True)
class RestingRefund:
    """A refund that stays and will count by itself, on its own day.

    Attributes:
        transaction_id: The refund's row.
        split_id: Its piece, or None for a whole row.
        txn_date: The day it arrived, as ISO text.
        amount_cents: What came back (above 0).
        currency: Its currency code.
    """

    transaction_id: int
    split_id: int | None
    txn_date: str
    amount_cents: int
    currency: str


@dataclass(frozen=True)
class LeftPurchase:
    """A purchase that stays while its refund, or one of them, is deleted.

    Attributes:
        transaction_id: The purchase's row.
        txn_date: Its day, as ISO text.
        counts_in_full: False when another refund still makes it smaller.
    """

    transaction_id: int
    txn_date: str
    counts_in_full: bool


@dataclass(frozen=True)
class SentMoney:
    """A transfer between two people that Who paid will no longer count.

    Attributes:
        amount_cents: How much was sent (above 0).
        currency: Its currency code.
    """

    amount_cents: int
    currency: str


@dataclass(frozen=True)
class DeletePlan:
    """What deleting some rows takes along, and what it changes elsewhere.

    Attributes:
        ticked: The rows asked for, each once.
        other_halves: The other halves of their transfers, unless asked for too.
        receipts: Which of the rows are broken up.
        resting_refunds: Refunds that stay and count by themselves.
        purchases_left: Purchases that stay without their refund, or one of them.
        items: Names of items that lose a cost or a sale.
        flights: Flights that lose a cost, such as "BER to JFK".
        sent_between_people: Transfers that Who paid no longer counts.
        worked_out_balances: Names of accounts whose past balances change.
        balances_from_typed_rows: Those of them that lose their last bank row. Their
            past balances then come from the rows typed by hand.
    """

    ticked: tuple[DeleteRow, ...]
    other_halves: tuple[DeleteRow, ...]
    receipts: tuple[Receipt, ...]
    resting_refunds: tuple[RestingRefund, ...]
    purchases_left: tuple[LeftPurchase, ...]
    items: tuple[str, ...]
    flights: tuple[str, ...]
    sent_between_people: tuple[SentMoney, ...]
    worked_out_balances: tuple[str, ...]
    balances_from_typed_rows: tuple[str, ...]

    @property
    def rows(self) -> tuple[DeleteRow, ...]:
        """Every row that will be marked."""
        return self.ticked + self.other_halves

    @property
    def transaction_ids(self) -> tuple[int, ...]:
        """The numbers of every row that will be marked."""
        return tuple(row.transaction_id for row in self.rows)

    @property
    def fingerprint(self) -> str:
        """A short code for all of the plan: another plan has another code."""
        # `repr` writes out every field. The hash makes the text short, and keeps bank
        # texts out of the page's address and buttons.
        return hashlib.sha256(repr(self).encode()).hexdigest()[:16]


def _read_row(connection: sqlite3.Connection, transaction_id: int) -> DeleteRow:
    """Read one row that may be deleted.

    Raises:
        DeleteError: If there is no such row, or it is left out already.
    """
    row = connection.execute(_ROW_SQL, (transaction_id,)).fetchone()
    if row is None:
        raise DeleteError(GONE_MESSAGE)
    if deleted_guards.is_deleted(connection, transaction_id):
        raise DeleteError(ALREADY_DELETED_MESSAGE)
    if connection.execute(_IS_HIDDEN_DUPLICATE_SQL, (transaction_id,)).fetchone():
        raise DeleteError(POSSIBLE_DUPLICATE_MESSAGE)
    return DeleteRow(
        transaction_id=row["transaction_id"],
        txn_date=row["txn_date"],
        description=row["description"],
        account_id=row["account_id"],
        account_name=row["account_name"],
        amount_cents=row["amount_cents"],
        currency=row["currency"],
        is_typed=row["source"] == "manual",
    )


def _other_half(connection: sqlite3.Connection, transaction_id: int) -> int | None:
    """Find the other bank half of a row's confirmed transfer.

    Returns:
        Its number, or None without a transfer or with a brokerage half.
    """
    pair = connection.execute(_OTHER_HALF_SQL, (transaction_id,)).fetchone()
    return None if pair is None else pair["other_id"]


def _other_halves(
    connection: sqlite3.Connection, ticked: tuple[DeleteRow, ...]
) -> tuple[DeleteRow, ...]:
    """Read the halves that go along although nobody asked for them."""
    ticked_ids = {row.transaction_id for row in ticked}
    found = []
    for row in ticked:
        other_id = _other_half(connection, row.transaction_id)
        if other_id is not None and other_id not in ticked_ids:
            found.append(_read_row(connection, other_id))
    return tuple(found)


def _receipts(
    connection: sqlite3.Connection, rows: tuple[DeleteRow, ...]
) -> tuple[Receipt, ...]:
    """Say which rows are broken up, and into how many pieces."""
    found = []
    for row in rows:
        (pieces,) = connection.execute(
            _PIECE_COUNT_SQL, (row.transaction_id,)
        ).fetchone()
        if pieces:
            found.append(Receipt(row.transaction_id, pieces))
    return tuple(found)


def _refund_effects(
    connection: sqlite3.Connection, rows: tuple[DeleteRow, ...]
) -> tuple[tuple[RestingRefund, ...], tuple[LeftPurchase, ...]]:
    """Work out which refunds and purchases stay without the other.

    When both are deleted, nothing is left to count by itself, so neither is named.
    """
    going = {row.transaction_id for row in rows}
    refunds = {}
    purchases = {}
    for transaction_id in going:
        for link in connection.execute(_WORKING_LINKS_SQL, (transaction_id,)):
            purchase_id = link["purchase_transaction_id"]
            refund = (link["transaction_id"], link["split_id"])
            if refund[0] not in going:
                refunds[refund] = RestingRefund(
                    *refund, link["txn_date"], link["amount_cents"], link["currency"]
                )
            elif purchase_id not in going:
                purchases[purchase_id] = LeftPurchase(
                    purchase_id,
                    link["purchase_txn_date"],
                    _loses_every_refund(connection, purchase_id, going),
                )
    # Dictionaries keep each one once, however many pieces of a receipt lead to it.
    return (
        tuple(
            sorted(refunds.values(), key=lambda one: (one.txn_date, one.amount_cents))
        ),
        tuple(sorted(purchases.values(), key=lambda one: one.txn_date)),
    )


def _loses_every_refund(
    connection: sqlite3.Connection, purchase_id: int, going: set[int]
) -> bool:
    """Say whether no working refund of a purchase would be left."""
    links = connection.execute(_WORKING_LINKS_SQL, (purchase_id,)).fetchall()
    return all(
        link["transaction_id"] in going
        for link in links
        if link["purchase_transaction_id"] == purchase_id
    )


def _names(
    connection: sqlite3.Connection, sql: str, rows: tuple[DeleteRow, ...]
) -> tuple[str, ...]:
    """Collect the names one of the fixed queries gives for the rows, each once."""
    names = set()
    for row in rows:
        for (name,) in connection.execute(sql, (row.transaction_id,)):
            names.add(name)
    return tuple(sorted(names))


def _sent_between_people(
    connection: sqlite3.Connection, rows: tuple[DeleteRow, ...]
) -> tuple[SentMoney, ...]:
    """Find the transfers from one person to another among the rows."""
    going = {row.transaction_id for row in rows}
    household = people.read_household(connection)
    sent = []
    for pair in queries.read_confirmed_pairs(connection).values():
        half = pair.counted_half
        if half.transaction_id in going and pair.is_person_to_person(household):
            sent.append(SentMoney(abs(half.amount_cents), half.currency))
    return tuple(sent)


def _worked_out_balances(
    reading: queries.HistoryReading, rows: tuple[DeleteRow, ...]
) -> tuple[str, ...]:
    """Name the accounts whose past balances are worked out from one of the rows.

    An account has such balances once a balance was saved or typed for it. A row typed
    by hand is left out of them when the account also has bank rows.
    """
    names = set()
    for row in rows:
        is_unused = row.is_typed and row.account_id in reading.cash_left_out
        if row.account_id in reading.histories and not is_unused:
            names.add(row.account_name)
    return tuple(sorted(names))


def _balances_from_typed_rows(
    connection: sqlite3.Connection,
    reading: queries.HistoryReading,
    rows: tuple[DeleteRow, ...],
) -> tuple[str, ...]:
    """Name the accounts whose past balances would come from typed rows instead.

    Rows typed by hand are left out of these balances only while the account has a bank
    row. Without its last one, all of them count at once.
    """
    going = {row.transaction_id for row in rows}
    names = set()
    for row in rows:
        if row.is_typed or row.account_id not in reading.cash_left_out:
            continue
        found = connection.execute(_ROWS_OF_ACCOUNT_SQL, (row.account_id,))
        staying = {one["source"] for one in found if one["transaction_id"] not in going}
        if row.account_id in reading.histories and staying == {"manual"}:
            names.add(row.account_name)
    return tuple(sorted(names))


def what_goes_along(
    connection: sqlite3.Connection, transaction_ids: Iterable[int]
) -> DeletePlan:
    """Work out what deleting these rows takes along and changes elsewhere.

    It only reads.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_ids: The rows asked for. For a piece of a receipt, give the number
            of its whole row; giving it twice changes nothing.

    Returns:
        The plan.

    Raises:
        DeleteError: If a row does not exist, is deleted, or is left out as a possible
            duplicate.
    """
    # `dict.fromkeys` keeps the order and drops repeats.
    wanted = dict.fromkeys(transaction_ids)
    ticked = tuple(_read_row(connection, one) for one in wanted)
    other_halves = _other_halves(connection, ticked)
    rows = ticked + other_halves
    refunds, purchases = _refund_effects(connection, rows)
    reading = queries.read_balance_history(connection)
    return DeletePlan(
        ticked=ticked,
        other_halves=other_halves,
        receipts=_receipts(connection, rows),
        resting_refunds=refunds,
        purchases_left=purchases,
        items=_names(connection, _ITEMS_SQL, rows),
        flights=_names(connection, _FLIGHTS_SQL, rows),
        sent_between_people=_sent_between_people(connection, rows),
        worked_out_balances=_worked_out_balances(reading, rows),
        balances_from_typed_rows=_balances_from_typed_rows(connection, reading, rows),
    )


def delete(
    connection: sqlite3.Connection,
    transaction_ids: Iterable[int],
    now: datetime.datetime | None = None,
    fingerprint: str | None = None,
) -> tuple[int, ...]:
    """Delete rows, with everything that goes along, or none of them.

    Afterwards the monthly charges and the shop memory are worked out again. Transfers
    are NOT searched again: with a row missing, another match could look like the only
    one.

    Args:
        connection: An open connection from `db.connect()`, not in a transaction.
        transaction_ids: As in `what_goes_along`.
        now: The time to store, or None for the current time.
        fingerprint: `DeletePlan.fingerprint` of what the user was shown, or None to
            delete whatever goes along now.

    Returns:
        The numbers of all rows deleted; give them to `restore` to undo exactly this.

    Raises:
        DeleteError: As in `what_goes_along`. Nothing is deleted then.
        PlanChangedError: If deleting would now do something else than was shown.
    """
    deleted_at = db.timestamp(now)
    wanted = tuple(transaction_ids)
    with db.write_transaction(connection):
        plan = what_goes_along(connection, wanted)
        if fingerprint is not None and plan.fingerprint != fingerprint:
            raise PlanChangedError(PLAN_CHANGED_MESSAGE)
        going = plan.transaction_ids
        for transaction_id in going:
            connection.execute(_MARK_SQL, (transaction_id, deleted_at))
        category_jobs.mark_jobs_due(connection)
    category_jobs.run_jobs(connection, now)
    return going


def restore(
    connection: sqlite3.Connection,
    transaction_ids: Iterable[int],
    now: datetime.datetime | None = None,
) -> int:
    """Bring deleted rows back, all of them or none.

    The other half of a transfer comes back too. A copy that arrived meanwhile stays
    left out: the row itself counts again, and the copy is still the same purchase.

    Args:
        connection: An open connection from `db.connect()`, not in a transaction.
        transaction_ids: Rows that the user deleted.
        now: The time to note for the jobs, or None for the current time.

    Returns:
        How many rows count again.

    Raises:
        DeleteError: If one of them is not deleted any more.
    """
    asked = dict.fromkeys(transaction_ids)
    with db.write_transaction(connection):
        coming_back = dict(asked)
        for transaction_id in asked:
            if not connection.execute(_USER_MARK_SQL, (transaction_id,)).fetchone():
                raise DeleteError(NOT_DELETED_MESSAGE)
            other_id = _other_half(connection, transaction_id)
            if other_id is not None:
                coming_back[other_id] = None
        for transaction_id in coming_back:
            connection.execute(_TAKE_USER_MARK_SQL, (transaction_id,))
        category_jobs.mark_jobs_due(connection)
    category_jobs.run_jobs(connection, now)
    return len(coming_back)


def still_deleted(
    connection: sqlite3.Connection, transaction_ids: Iterable[int]
) -> tuple[int, ...]:
    """Say which of these rows are still deleted by the user, in the same order.

    Undo asks this first, because one of them may have been restored elsewhere.
    """
    return tuple(
        one
        for one in transaction_ids
        if connection.execute(_USER_MARK_SQL, (one,)).fetchone()
    )


def count_copy(
    connection: sqlite3.Connection,
    transaction_id: int,
    now: datetime.datetime | None = None,
) -> None:
    """Count a row that was left out as a copy of a deleted one ("Count this one").

    It is an ordinary row from then on. The next sync recognises it as stored, so it is
    not left out a second time.

    Args:
        connection: An open connection from `db.connect()`, not in a transaction.
        transaction_id: The copy.
        now: The time to note for the jobs, or None for the current time.

    Raises:
        DeleteError: If the row is not left out as a copy any more, or looks like half
            of a deleted transfer. Counted alone it would be spending or income.
    """
    with db.write_transaction(connection):
        if connection.execute(_COPY_OF_TRANSFER_SQL, (transaction_id,)).fetchone():
            raise DeleteError(COPY_OF_TRANSFER_MESSAGE)
        taken = connection.execute(_TAKE_COPY_MARK_SQL, (transaction_id,))
        if taken.rowcount == 0:
            raise DeleteError(NOT_A_COPY_MESSAGE)
        category_jobs.mark_jobs_due(connection)
    category_jobs.run_jobs(connection, now)
