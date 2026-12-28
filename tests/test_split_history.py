"""Tests for the split history: versions, links, and the insert-only rules.

All data is invented. Times are fixed so the saved text is predictable.
"""

import datetime
import sqlite3

import pytest

from finance import break_up, items, records, rules, split_history, splits
from finance.break_up import SplitLine
from finance.splits import SplitError, SplitPiece

RECEIPT = -12000
FIRST_SAVE = datetime.datetime(2026, 11, 1, 14, 5, 0)
SECOND_SAVE = datetime.datetime(2026, 11, 1, 14, 20, 0)
UNDO_TIME = datetime.datetime(2026, 11, 1, 15, 0, 0)
THIRD_SAVE = datetime.datetime(2026, 11, 2, 9, 0, 0)


def two_pieces(first: int = -7000, second: int = -5000) -> list[SplitPiece]:
    """Helper: two pieces adding up to the receipt."""
    return [SplitPiece(first, "groceries", "milk", "shared"), SplitPiece(second)]


def history_of(connection: sqlite3.Connection, transaction_id: int):
    """Helper: the receipt's history, newest first."""
    return split_history.get_split_history(connection, transaction_id)


def test_one_save_gives_one_current_version(connection, add_txn) -> None:
    """Check: version 1 is current, saved at the given time, with its pieces."""
    transaction_id = add_txn(RECEIPT)

    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)

    (version,) = history_of(connection, transaction_id)
    assert version.version_number == 1
    assert version.saved_at == "2026-11-01T14:05:00"
    assert version.end_kind == "current"
    assert version.ended_at is None
    first, second = version.pieces
    assert (first.amount_cents, first.category, first.notes, first.for_whom) == (
        -7000,
        "groceries",
        "milk",
        "shared",
    )
    assert (second.amount_cents, second.currency) == (-5000, "NZD")


def test_history_edit_replaces_version(connection, add_txn) -> None:
    """Check: an edit ends v1 as replaced and starts v2."""
    transaction_id = add_txn(RECEIPT)
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)
    splits.split_transaction(
        connection, transaction_id, two_pieces(-6000, -6000), now=SECOND_SAVE
    )

    newest, oldest = history_of(connection, transaction_id)

    assert (newest.version_number, newest.end_kind) == (2, "current")
    assert (oldest.version_number, oldest.end_kind) == (1, "replaced")
    assert oldest.ended_at == "2026-11-01T14:20:00"
    assert [p.amount_cents for p in oldest.pieces] == [-7000, -5000]
    assert [p.amount_cents for p in newest.pieces] == [-6000, -6000]


def test_history_undo(connection, add_txn) -> None:
    """Check: undo ends the version as undone, keeping the links it ended with."""
    transaction_id = add_txn(RECEIPT)
    item_id = items.add_item(connection, "Couch")
    items.link_transaction(connection, transaction_id, item_id, "cost")
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)

    splits.undo_split(connection, transaction_id, now=UNDO_TIME)

    (version,) = history_of(connection, transaction_id)
    assert (version.end_kind, version.ended_at) == ("undone", "2026-11-01T15:00:00")
    for piece in version.pieces:
        assert (piece.saved_item_name, piece.saved_item_role) == ("Couch", "cost")
        assert (piece.ended_item_name, piece.ended_item_role) == ("Couch", "cost")


def test_history_resplit_after_undo(connection, add_txn) -> None:
    """Check: a split after an undo is version 3; v1 and v2 stay as they were."""
    transaction_id = add_txn(RECEIPT)
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)
    splits.split_transaction(
        connection, transaction_id, two_pieces(-6000, -6000), now=SECOND_SAVE
    )
    splits.undo_split(connection, transaction_id, now=UNDO_TIME)
    before = history_of(connection, transaction_id)

    splits.split_transaction(connection, transaction_id, two_pieces(), now=THIRD_SAVE)

    newest, undone, replaced = history_of(connection, transaction_id)
    assert (newest.version_number, newest.end_kind) == (3, "current")
    assert (undone.version_number, undone.end_kind) == (2, "undone")
    assert (replaced.version_number, replaced.end_kind) == (1, "replaced")
    assert [undone, replaced] == before


def test_a_refused_save_adds_no_version(connection, add_txn) -> None:
    """Check: a save refused by the sum check leaves history alone."""
    transaction_id = add_txn(RECEIPT)
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)
    before = history_of(connection, transaction_id)

    with pytest.raises(SplitError):
        splits.split_transaction(
            connection, transaction_id, two_pieces(-1, -2), now=SECOND_SAVE
        )

    assert history_of(connection, transaction_id) == before


def lines_of(*amounts: str) -> list[SplitLine]:
    """Helper: lines with only amounts."""
    return [SplitLine(amount) for amount in amounts]


def test_history_changed_while_open(connection, add_txn) -> None:
    """Check: a second window's save or undo is refused untouched."""
    transaction_id = add_txn(RECEIPT)
    first_window = break_up.open_break_up(connection, transaction_id)
    second_window = break_up.open_break_up(connection, transaction_id)
    assert first_window.opened_version == second_window.opened_version == 0

    # Two windows opened on an unsplit row: the first save wins.
    assert (
        break_up.save_break_up(
            connection, transaction_id, lines_of("70.00", "50.00"), 0, FIRST_SAVE
        )
        == []
    )
    assert break_up.save_break_up(
        connection, transaction_id, lines_of("60.00", "60.00"), 0, SECOND_SAVE
    ) == [splits.CHANGED_WHILE_OPEN_MESSAGE]
    assert [
        p.amount_cents for p in history_of(connection, transaction_id)[0].pieces
    ] == [
        -7000,
        -5000,
    ]

    # Two windows opened on a split row (version 1): the first save gives v2.
    assert (
        break_up.save_break_up(
            connection, transaction_id, lines_of("80.00", "40.00"), 1, SECOND_SAVE
        )
        == []
    )
    assert break_up.save_break_up(
        connection, transaction_id, lines_of("10.00", "110.00"), 1, THIRD_SAVE
    ) == [splits.CHANGED_WHILE_OPEN_MESSAGE]
    assert break_up.undo_break_up(connection, transaction_id, 1, UNDO_TIME) == [
        splits.CHANGED_WHILE_OPEN_MESSAGE
    ]
    assert len(history_of(connection, transaction_id)) == 2
    assert (
        connection.execute("SELECT COUNT(*) FROM transaction_splits").fetchone()[0] == 2
    )


def test_not_recorded_version_reads_as_none(connection, add_txn) -> None:
    """Check: a version with no save time (from before history) reads None."""
    transaction_id = add_txn(RECEIPT)
    cursor = connection.execute(
        "INSERT INTO split_versions (transaction_id, version_number) VALUES (?, 1)",
        (transaction_id,),
    )
    connection.execute(
        "INSERT INTO split_version_pieces (version_id, piece_number, amount_cents)"
        " VALUES (?, 1, -12000)",
        (cursor.lastrowid,),
    )

    (version,) = history_of(connection, transaction_id)

    assert version.saved_at is None
    assert version.end_kind == "current"


def test_history_ignores_category_edits_and_rules(connection, add_txn) -> None:
    """Check: later grid edits and rule changes are not versions."""
    transaction_id = add_txn(RECEIPT, description="TEST SHOP")
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)
    before = history_of(connection, transaction_id)

    records.set_override(connection, transaction_id, category="fun")
    rules.add_rule(connection, "TEST SHOP", "household")
    connection.execute(
        "UPDATE transaction_splits SET category = 'changed' WHERE piece_number = 1"
    )

    assert history_of(connection, transaction_id) == before


def test_history_keeps_a_deleted_items_name(connection, add_txn) -> None:
    """Check: renaming or deleting an item never rewrites the history."""
    transaction_id = add_txn(RECEIPT)
    item_id = items.add_item(connection, "Couch")
    items.link_transaction(connection, transaction_id, item_id, "cost")
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)

    connection.execute("UPDATE items SET name = 'Sofa' WHERE item_id = ?", (item_id,))
    connection.execute("DELETE FROM item_links")
    connection.execute("DELETE FROM items")

    (version,) = history_of(connection, transaction_id)
    assert {p.saved_item_name for p in version.pieces} == {"Couch"}


def test_never_split_row_has_empty_history(connection, add_txn) -> None:
    """Check: a row that was never split has no history."""
    assert history_of(connection, add_txn(RECEIPT)) == []


def test_history_survives_the_database_rules(connection, add_txn) -> None:
    """Check: the triggers refuse deleting what the app wrote."""
    transaction_id = add_txn(RECEIPT)
    splits.split_transaction(connection, transaction_id, two_pieces(), now=FIRST_SAVE)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("DELETE FROM split_versions")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("DELETE FROM split_version_pieces")
