"""Say for several rows at once whom they are for, and take that back.

How it fits the app: on Transactions you can tick rows and choose "Change who it is
for". This module says which of the rows can change, stores the choice, and returns an
*Undo note*: what was chosen for each row before, which is often "nothing". It works
like `finance/bulk_categories.py`, which does the same for categories.

The change and the Undo are one *database transaction* each: everything is stored, or
nothing is.
"""

import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from finance import cost_for, db, people, records, split_history
from finance.bulk_categories import UndoResult
from finance.refund_guards import RowRef

NOTHING_TO_CHANGE_MESSAGE = "None of the ticked rows can be changed."


@dataclass(frozen=True)
class RowCheck:
    """Which of the ticked rows can change, and why the others cannot.

    Attributes:
        can_change: The rows that can get another "For".
        staying: Reason (`cost_for.TRANSFER` and so on) -> how many rows.
    """

    can_change: list[RowRef]
    staying: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class RowBefore:
    """What was chosen for one row before the change, and what the change stored.

    Attributes:
        row: The row or piece.
        before: The set that was chosen for it, or None.
        after: The set the change stored, or None.
        had_override: Whether the bank row had any stored correction at all.
        split_version: The number of its receipt's break-up. Editing a break-up can
            give a new piece an old piece's id.
    """

    row: RowRef
    before: str | None
    after: str | None
    had_override: bool
    split_version: int


@dataclass(frozen=True)
class ForUndoNote:
    """Everything needed to take one change back.

    Attributes:
        rows: What each changed row had before.
        person_ids: Whom the change was for, in their order.
    """

    rows: tuple[RowBefore, ...]
    person_ids: tuple[str, ...]


def check_rows(connection: sqlite3.Connection, rows: Sequence[RowRef]) -> RowCheck:
    """Say which rows can get another "For". Reads only.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The ticked rows.

    Returns:
        The rows that can change, and how many stay for which reason.
    """
    check = RowCheck([])
    # A row that was named twice is looked at once.
    for row in dict.fromkeys(rows):
        reason = cost_for.why_not(connection, row)
        if reason is None:
            check.can_change.append(row)
        else:
            check.staying[reason] = check.staying.get(reason, 0) + 1
    return check


def change_for(
    connection: sqlite3.Connection, rows: Sequence[RowRef], person_ids: Collection[str]
) -> ForUndoNote:
    """Say whom every row that can change is for, all of them or none.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The ticked rows. Those that cannot change are left alone.
        person_ids: One or more people.

    Returns:
        The note that `undo_for` needs.

    Raises:
        CostForError: If nobody is named, or no row can change. Nothing is stored.
        PeopleError: (a `ValueError`) If somebody is not in the household.
    """
    if not person_ids:
        raise cost_for.CostForError(cost_for.NOBODY_MESSAGE)
    with db.write_transaction(connection):
        # Checked again inside the transaction: the window may have been open a while.
        check = check_rows(connection, rows)
        if not check.can_change:
            raise cost_for.CostForError(NOTHING_TO_CHANGE_MESSAGE)
        changed = tuple(
            _change_one(connection, row, person_ids) for row in check.can_change
        )
        household = people.read_household(connection)
    in_order = tuple(one for one in household.person_ids if one in person_ids)
    return ForUndoNote(changed, in_order)


def _change_one(
    connection: sqlite3.Connection, row: RowRef, person_ids: Collection[str]
) -> RowBefore:
    """Store the choice for one row and note what it had before."""
    before = cost_for.read_own(connection, row)
    had_override = records.has_override(connection, row[0])
    after = cost_for.set_to_store(connection, row, person_ids)
    cost_for.store_own(connection, row, after)
    version = split_history.current_version_number(connection, row[0])
    return RowBefore(row, before, after, had_override, version)


def undo_for(connection: sqlite3.Connection, note: ForUndoNote) -> UndoResult:
    """Put back what was chosen for each row, unless it was changed again since.

    Args:
        connection: An open connection from `db.connect()`.
        note: What `change_for` returned.

    Returns:
        How many rows were restored and how many were left as they are now.
    """
    restored = 0
    with db.write_transaction(connection):
        for one in note.rows:
            if _changed_since(connection, one):
                continue
            cost_for.store_own(connection, one.row, one.before)
            if not one.had_override:
                records.drop_empty_override(connection, one.row[0])
            restored += 1
    return UndoResult(restored, len(note.rows) - restored)


def _changed_since(connection: sqlite3.Connection, one: RowBefore) -> bool:
    """Say whether a row is no longer as the change left it.

    Args:
        connection: A connection with an open transaction.
        one: What the row had before the change, and what the change stored.

    Returns:
        True when it must be left alone: deleted, broken up in another way, given
        another "For", or its earlier people are gone from the household.
    """
    if cost_for.why_not(connection, one.row) is not None:
        return True
    version = split_history.current_version_number(connection, one.row[0])
    if version != one.split_version:
        return True
    household = people.read_household(connection)
    if one.before is not None and not household.knows(one.before):
        return True
    return cost_for.read_own(connection, one.row) != one.after
