"""Saving what was decided on the Review page.

How it fits the app: accepting suggestions, picking another category, and filing the
rest of a shop all end here. Each is one database *transaction*: everything is stored,
or nothing is.

The screen may be old: a sync, another window or shop memory can have decided a row
since. So every choice brings along the category that was ON THE SCREEN, and exactly
that is stored, but only on rows that still wait (or that Claude decided by itself).
The others are left alone and counted.

The *Undo note* in the answer takes the change back (`bulk_categories.undo_change`).
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from finance import bulk_categories, db
from finance.bulk_categories import RowChoice, UndoNote
from finance.refund_guards import RowRef

_STILL_OPEN_SQL = (
    "SELECT 1 FROM v_effective_transactions"
    " WHERE transaction_id = ? AND split_id IS ?"
    " AND (needs_review = 1 OR category_source = 'claude')"
)


def _is_still_open(connection: sqlite3.Connection, row: RowRef) -> bool:
    """Say whether a row still waits, or was decided by Claude alone."""
    return connection.execute(_STILL_OPEN_SQL, row).fetchone() is not None


@dataclass(frozen=True)
class ReviewResult:
    """What a choice did.

    Attributes:
        note: What Undo needs, or None when nothing was changed.
        saved: How many rows got their category.
        decided_meanwhile: How many were decided (or went) since the screen was drawn,
            and stay as they are.
    """

    note: UndoNote | None
    saved: int
    decided_meanwhile: int


def accept(connection: sqlite3.Connection, shown: Sequence[RowChoice]) -> ReviewResult:
    """Store the categories that were on the screen, as choices made by hand.

    Args:
        connection: An open connection from `db.connect()`.
        shown: Each row with the category that was shown for it.

    Returns:
        What was stored and what was left alone.

    Raises:
        BulkCategoryError: For a category that is not in the list (any more), or extras
            that may not be used. Nothing is stored.
    """
    with db.write_transaction(connection):
        still_open = [
            choice for choice in shown if _is_still_open(connection, choice.row)
        ]
        if not still_open:
            return ReviewResult(None, 0, len(shown))
        note = bulk_categories.change_in_open_transaction(connection, still_open)
    return ReviewResult(note, len(note.rows), len(shown) - len(note.rows))


def choose(
    connection: sqlite3.Connection,
    row: RowRef,
    category: str,
    extras: Sequence[str] | None = None,
) -> ReviewResult:
    """Store the category picked for one row.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row or piece.
        category: The picked category.
        extras: The extra categories from the "+ add another" window, or None to leave
            them alone.

    Returns:
        As `accept`.

    Raises:
        BulkCategoryError: As `accept`.
    """
    wanted = None if extras is None else tuple(extras)
    return accept(connection, [RowChoice(row, category, wanted)])


def follow_rule_again(connection: sqlite3.Connection, row: RowRef) -> ReviewResult:
    """Give a waiting row its rule's extra categories again.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row or piece.

    Returns:
        As `accept`. A row decided meanwhile is left alone.

    Raises:
        BulkCategoryError: If the row is a refund that follows its purchase.
    """
    with db.write_transaction(connection):
        if not _is_still_open(connection, row):
            return ReviewResult(None, 0, 1)
        note = bulk_categories.follow_rule_in_open_transaction(connection, row)
    return ReviewResult(note, 1, 0)
