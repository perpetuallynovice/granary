"""Give several rows a category at once, and take that change back.

How it fits the app: on Transactions you can tick rows and choose one category for all
of them. On Review each row can get another one (its own suggestion). This module says
which of the rows can change, stores the change, and returns an *Undo note*: what each
row had by hand before. Undo uses the note to put exactly that back.

"By hand" matters. A row may show a category because of a rule or because of what
the app remembers about a shop. Undo must not freeze that answer into a hand choice,
so the note stores the hand choice only, which is often "nothing".

Both the change and the Undo are one *database transaction*: everything is stored,
or nothing is.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace

from finance import (
    categories,
    db,
    extra_categories,
    extra_lists,
    records,
    refund_guards,
    split_history,
)

# A row or piece: `(transaction_id, split_id)`, with split_id None for a whole row.
RowRef = tuple[int, int | None]

CHOOSE_MESSAGE = "Choose a category."
NOTHING_TO_CHANGE_MESSAGE = "None of the ticked rows can be changed."


class BulkCategoryError(ValueError):
    """The change was refused and nothing was stored.

    The message is written for the screen.
    """


@dataclass(frozen=True)
class RowCheck:
    """Which of the ticked rows can change, and why the others cannot.

    Attributes:
        can_change: The rows that can be given a category.
        transfers: How many are half of a confirmed transfer pair.
        linked_refunds: How many are refunds that follow their purchase.
        gone: How many are not in the list any more.
    """

    can_change: list[RowRef]
    transfers: int = 0
    linked_refunds: int = 0
    gone: int = 0


@dataclass(frozen=True)
class RowChoice:
    """The category one row is to get.

    Attributes:
        row: The row or piece.
        category: Its new category.
        extras: Its new list of extra categories, or None to leave the extras alone.
    """

    row: RowRef
    category: str
    extras: tuple[str, ...] | None = None


@dataclass(frozen=True)
class RowBefore:
    """What one row had by hand before the change, and what the change gave it.

    Attributes:
        row: The row or piece.
        hand_category: Its hand-chosen category, or None.
        hand_extras: Its hand-made list of extra categories, or None for no list.
        category_after: Its hand-chosen category right after the change.
        extras_after: The hand-made list right after the change.
        had_override: Whether the bank row had any stored correction at all.
        split_version: For a piece, the number of its receipt's break-up. Editing
            a break-up can give a new piece an old piece's ID.
        listed: The names to be put back that were in the category list then.
    """

    row: RowRef
    hand_category: str | None
    hand_extras: tuple[str, ...] | None
    category_after: str | None
    extras_after: tuple[str, ...] | None
    had_override: bool
    split_version: int
    listed: tuple[str, ...]


@dataclass(frozen=True)
class UndoNote:
    """Everything needed to take one change of several rows back.

    Attributes:
        rows: What each changed row had before.
    """

    rows: tuple[RowBefore, ...]


@dataclass(frozen=True)
class UndoResult:
    """What Undo did.

    Attributes:
        restored: How many rows are as they were.
        kept: How many were changed again since (or are gone) and stay.
    """

    restored: int
    kept: int


def check_rows(connection: sqlite3.Connection, rows: Sequence[RowRef]) -> RowCheck:
    """Say which rows can be given a category. Reads only.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The ticked rows.

    Returns:
        The rows that can change, and counts of the others.
    """
    can_change = []
    transfers = linked_refunds = gone = 0
    for row in rows:
        if extra_lists.read_shown(connection, *row) is None:
            gone += 1
        elif row[1] is None and records.is_in_confirmed_pair(connection, row[0]):
            transfers += 1
        elif refund_guards.refusal_for_edit(connection, row, "category"):
            linked_refunds += 1
        else:
            can_change.append(row)
    return RowCheck(can_change, transfers, linked_refunds, gone)


def change_category(
    connection: sqlite3.Connection, rows: Sequence[RowRef], category: str
) -> UndoNote:
    """Give every row that can change one category, chosen by hand.

    Args:
        connection: An open connection from `db.connect()`.
        rows: The ticked rows. Those that cannot change are left alone.
        category: A name from the category list, `transfer` or `uncategorized`.

    Returns:
        The note that `undo_change` needs.

    Raises:
        BulkCategoryError: For an empty or unlisted category, or when no row can
            change. Nothing is stored.
    """
    # An empty name is refused even when no row is ticked.
    _clean_name(category)
    return change_rows(connection, [RowChoice(row, category) for row in rows])


def change_rows(
    connection: sqlite3.Connection, choices: Sequence[RowChoice]
) -> UndoNote:
    """Give each row its own category, chosen by hand, all of them or none.

    Args:
        connection: An open connection from `db.connect()`.
        choices: What each row gets. Rows that cannot change are left alone.

    Returns:
        The note that `undo_change` needs.

    Raises:
        BulkCategoryError: For an empty or unlisted category, extras that may not be
            used, or when no row can change. Nothing is stored.
    """
    with db.write_transaction(connection):
        return change_in_open_transaction(connection, choices)


def change_in_open_transaction(
    connection: sqlite3.Connection, choices: Sequence[RowChoice]
) -> UndoNote:
    """Do the work of `change_rows` inside a transaction the caller opened.

    Args:
        connection: An open connection, inside a write transaction.
        choices: What each row gets.

    Returns:
        The note that `undo_change` needs.

    Raises:
        BulkCategoryError: As in `change_rows`; the caller's transaction rolls back.
    """
    for name in {_clean_name(choice.category) for choice in choices}:
        is_known = name in categories.SPECIAL_CATEGORIES
        if not is_known and not categories.is_listed(connection, name):
            raise BulkCategoryError(categories.unlisted_message(name))

    # By row, so a row that was named twice is changed (and noted) once.
    wanted = {choice.row: choice for choice in choices}
    # Checked again inside the transaction: the screen may have been open a while.
    check = check_rows(connection, list(wanted))
    if not check.can_change:
        raise BulkCategoryError(NOTHING_TO_CHANGE_MESSAGE)
    return UndoNote(
        tuple(_change_one(connection, wanted[row]) for row in check.can_change)
    )


def _clean_name(category: str | None) -> str:
    """Trim a category's name.

    Args:
        category: The name as it was chosen.

    Returns:
        The trimmed name.

    Raises:
        BulkCategoryError: If there is none.
    """
    name = categories.clean_text(category)
    if name is None:
        raise BulkCategoryError(CHOOSE_MESSAGE)
    return name


def _change_one(connection: sqlite3.Connection, choice: RowChoice) -> RowBefore:
    """Store the choice for one row and note what it had before.

    Args:
        connection: An open connection, inside a write transaction.
        choice: The row and its checked category.

    Returns:
        What the row had.

    Raises:
        BulkCategoryError: If its extra categories may not be used.
    """
    row, category = choice.row, _clean_name(choice.category)
    before = _read_before(connection, row)
    if choice.extras is None:
        records.store_category(connection, *row, category)
    else:
        try:
            extra_categories.save_in_open_transaction(
                connection, row, category, choice.extras, keep_primary=False
            )
        except extra_lists.ExtraCategoryError as error:
            # Its message is written for the screen as well.
            raise BulkCategoryError(str(error)) from error
    extras_after = extra_lists.read_hand_list(connection, *row)
    return replace(before, category_after=category, extras_after=extras_after)


def _read_before(connection: sqlite3.Connection, row: RowRef) -> RowBefore:
    """Note what a row has by hand now, before anything changes.

    Args:
        connection: An open connection, inside a write transaction.
        row: The row or piece.

    Returns:
        The note. Its two "after" fields say "nothing changed" until they are filled.
    """
    hand_category = records.read_hand_category(connection, *row)
    hand_extras = extra_lists.read_hand_list(connection, *row)
    names = [hand_category, *(hand_extras or ())]
    return RowBefore(
        row=row,
        hand_category=hand_category,
        hand_extras=hand_extras,
        category_after=hand_category,
        extras_after=hand_extras,
        had_override=records.has_override(connection, row[0]),
        split_version=split_history.current_version_number(connection, row[0]),
        listed=tuple(n for n in names if n and categories.is_listed(connection, n)),
    )


def follow_rule_again(connection: sqlite3.Connection, row: RowRef) -> UndoNote:
    """Take back a row's own list of extras, so that it has its rule's again.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row or piece.

    Returns:
        The note that `undo_change` needs.

    Raises:
        BulkCategoryError: If the row is gone, or is a refund that follows its purchase.
    """
    with db.write_transaction(connection):
        return follow_rule_in_open_transaction(connection, row)


def follow_rule_in_open_transaction(
    connection: sqlite3.Connection, row: RowRef
) -> UndoNote:
    """Do the work of `follow_rule_again` inside a transaction the caller opened.

    Args:
        connection: An open connection, inside a write transaction.
        row: The row or piece.

    Returns:
        The note that `undo_change` needs.

    Raises:
        BulkCategoryError: As in `follow_rule_again`.
    """
    if extra_lists.read_shown(connection, *row) is None:
        raise BulkCategoryError(NOTHING_TO_CHANGE_MESSAGE)
    refusal = refund_guards.refusal_for_edit(connection, row, "extra_categories")
    if refusal is not None:
        raise BulkCategoryError(refusal)
    before = _read_before(connection, row)
    extra_lists.clear_hand_list(connection, *row)
    return UndoNote((replace(before, extras_after=None),))


def undo_change(connection: sqlite3.Connection, note: UndoNote) -> UndoResult:
    """Put back what each row had by hand, unless it was changed again since.

    Args:
        connection: An open connection from `db.connect()`.
        note: The note that the change returned.

    Returns:
        How many rows were restored and how many were left as they are now.
    """
    restored = 0
    with db.write_transaction(connection):
        for before in note.rows:
            if _changed_since(connection, before):
                continue
            _restore_one(connection, before)
            restored += 1
    return UndoResult(restored, len(note.rows) - restored)


def _changed_since(connection: sqlite3.Connection, before: RowBefore) -> bool:
    """Say whether a row is no longer as the change left it.

    Args:
        connection: An open connection, inside a write transaction.
        before: What the row had before the change, and what the change gave it.

    Returns:
        True when it must be left alone.
    """
    transaction_id, split_id = before.row
    if extra_lists.read_shown(connection, transaction_id, split_id) is None:
        return True
    version = split_history.current_version_number(connection, transaction_id)
    if split_id is not None and version != before.split_version:
        return True
    # A name renamed or deleted since then must not be written back.
    if not all(categories.is_listed(connection, name) for name in before.listed):
        return True
    if records.read_hand_category(connection, *before.row) != before.category_after:
        return True
    if extra_lists.read_hand_list(connection, *before.row) != before.extras_after:
        return True
    # A row paired as a transfer since then must not get a spending category back.
    brings_spending = before.hand_category not in (None, categories.TRANSFER_NAME)
    return (
        brings_spending
        and split_id is None
        and records.is_in_confirmed_pair(connection, transaction_id)
    )


def _restore_one(connection: sqlite3.Connection, before: RowBefore) -> None:
    """Write one row's earlier hand choices back.

    Args:
        connection: An open connection, inside a write transaction.
        before: What the row had before the change.
    """
    records.restore_hand_category(connection, *before.row, before.hand_category)
    # The extras are only touched when the change touched them (a swap).
    if before.extras_after != before.hand_extras:
        if before.hand_extras is None:
            extra_lists.clear_hand_list(connection, *before.row)
        else:
            extra_lists.store_hand_list(connection, *before.row, before.hand_extras)
    if not before.had_override:
        records.drop_empty_override(connection, before.row[0])
