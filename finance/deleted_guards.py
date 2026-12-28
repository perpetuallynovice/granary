"""Refuse to change a transaction while it is deleted.

A deleted transaction keeps everything that hangs on it (its category, pieces, links),
so that Restore can bring it back exactly as it was. That only works when
nobody changes it meanwhile, for example from a window that was still open.

How it fits the app: every function that edits, breaks up, pairs or links ONE row asks
here first, to give a message that says what to do. For most of these changes the
database's *triggers* (rules it runs by itself, `schema.sql`) stay the guarantee.
Deleting and restoring is in `finance/deleted.py`. This check is in a file of its own
because that one imports many modules that need the check, and two files that import
each other cannot be loaded.
"""

import sqlite3

DELETED_MESSAGE = "That transaction is deleted. Restore it first."

_IS_DELETED_SQL = "SELECT 1 FROM deleted_transactions WHERE transaction_id = ?"

_READ_MARK_SQL = (
    "SELECT transaction_id, deleted_at, copy_of FROM deleted_transactions"
    " WHERE transaction_id = ?"
)
_LIFT_MARK_SQL = "DELETE FROM deleted_transactions WHERE transaction_id = ?"
_PUT_MARK_BACK_SQL = (
    "INSERT INTO deleted_transactions (transaction_id, deleted_at, copy_of)"
    " VALUES (?, ?, ?)"
)


class DeletedRowError(ValueError):
    """A change was refused because the transaction is deleted."""


def is_deleted(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a row is left out because it was deleted.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The row.

    Returns:
        True for a row the user deleted, and for a later copy of one.
    """
    found = connection.execute(_IS_DELETED_SQL, (transaction_id,)).fetchone()
    return found is not None


def refuse_deleted(
    connection: sqlite3.Connection,
    transaction_id: int,
    error: type[ValueError] = DeletedRowError,
) -> None:
    """Stop when a row is deleted.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The row about to be changed.
        error: The kind of error to raise. A module names its own kind here, so that
            whoever calls it needs to catch only one.

    Raises:
        DeletedRowError: Or the kind that was given, saying what to do first.
    """
    if is_deleted(connection, transaction_id):
        raise error(DELETED_MESSAGE)


def lift_mark(
    connection: sqlite3.Connection, transaction_id: int
) -> tuple[int, str, int | None] | None:
    """Take the mark off a deleted row, only to put it back in the same transaction.

    Saving a broken-up receipt writes its refund links again. When the row on the other
    side is deleted, the database would refuse that, although the link is not new.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The row.

    Returns:
        The mark, for `put_mark_back`; None when the row is not deleted.
    """
    mark = connection.execute(_READ_MARK_SQL, (transaction_id,)).fetchone()
    if mark is None:
        return None
    connection.execute(_LIFT_MARK_SQL, (transaction_id,))
    return tuple(mark)


def put_mark_back(
    connection: sqlite3.Connection, mark: tuple[int, str, int | None]
) -> None:
    """Put back exactly the mark that `lift_mark` took.

    Args:
        connection: The same connection, still inside the write transaction.
        mark: What `lift_mark` gave.
    """
    connection.execute(_PUT_MARK_BACK_SQL, mark)
