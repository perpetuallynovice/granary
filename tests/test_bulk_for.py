"""Tests for "Change who it is for" on several rows, and its Undo.

The household is the small one of `everything_before.py`. Everything is invented.
"""

import datetime
import sqlite3

import everything_before
import pytest
from everything_before import Household
from test_for_people import found_for
from test_set_for import override_of, piece_ids

from finance import bulk_for, cost_for, deleted, people, records, splits

NOW = datetime.datetime(2026, 12, 26, 12, 0)
Home = tuple[sqlite3.Connection, Household]


def whole(*rows: int) -> list[tuple[int, None]]:
    """Helper: whole rows, as the list hands them over."""
    return [(row, None) for row in rows]


def mixed_rows(connection: sqlite3.Connection, rows: Household) -> list[tuple]:
    """Helper: a plain and a decorated row, a piece, and one of each kind that stays."""
    piece = (rows.receipt, piece_ids(connection, rows.receipt)[1])
    staying = whole(rows.sent, rows.refund, rows.receipt)
    return [*whole(rows.plain, rows.decorated), piece, *staying]


def test_it_says_which_rows_stay_and_why(every_kind: Home) -> None:
    """Check: a transfer, a linked refund, and a row that is broken up by now."""
    connection, rows = every_kind
    check = bulk_for.check_rows(connection, mixed_rows(connection, rows))
    assert len(check.can_change) == 3
    assert check.staying == {
        cost_for.TRANSFER: 1,
        cost_for.LINKED_REFUND: 1,
        cost_for.GONE: 1,
    }


def test_a_change_and_its_undo_give_back_every_table(every_kind: Home) -> None:
    """Check: Undo leaves the whole database exactly as it was."""
    connection, rows = every_kind
    cost_for.set_for(connection, (rows.decorated, None), ["p1"])
    before = everything_before.tables(connection)
    note = bulk_for.change_for(connection, mixed_rows(connection, rows), ["p2"])
    assert note.person_ids == ("p2",)
    assert found_for(connection, rows.plain) == ["p2"]
    assert found_for(connection, rows.decorated) == ["p2"]
    assert found_for(connection, rows.receipt) == ["p1+p2", "p2", "p1+p2"]
    result = bulk_for.undo_for(connection, note)
    assert (result.restored, result.kept) == (3, 0)
    assert everything_before.tables(connection) == before


def test_everybody_clears_the_choices(every_kind: Home) -> None:
    """Check: choosing the default stores nothing, and Undo brings the choice back."""
    connection, rows = every_kind
    cost_for.set_for(connection, (rows.plain, None), ["p2"])
    note = bulk_for.change_for(connection, whole(rows.plain), ["p1", "p2"])
    assert override_of(connection, rows.plain) is None
    bulk_for.undo_for(connection, note)
    assert found_for(connection, rows.plain) == ["p2"]


def test_undo_leaves_rows_that_changed_since(every_kind: Home) -> None:
    """Check: one deleted, one broken up, one changed again, one as it was."""
    connection, rows = every_kind
    ticked = whole(rows.plain, rows.decorated, rows.monthly, rows.typed)
    note = bulk_for.change_for(connection, ticked, ["p2"])
    deleted.delete(connection, [rows.plain], NOW)
    amount = connection.execute(
        "SELECT amount_cents FROM transactions WHERE transaction_id = ?",
        (rows.decorated,),
    ).fetchone()[0]
    parts = [splits.SplitPiece(amount + 100, "misc"), splits.SplitPiece(-100, "misc")]
    splits.split_transaction(connection, rows.decorated, parts)
    cost_for.set_for(connection, (rows.monthly, None), ["p1"])
    result = bulk_for.undo_for(connection, note)
    assert (result.restored, result.kept) == (1, 3)
    assert found_for(connection, rows.typed) == ["p1+p2"]
    assert found_for(connection, rows.monthly) == ["p1"]
    # The deleted row keeps its choice, and the pieces follow the receipt's.
    deleted.restore(connection, [rows.plain], NOW)
    assert found_for(connection, rows.plain) == ["p2"]
    assert found_for(connection, rows.decorated) == ["p2", "p2"]


def test_undo_does_not_bring_back_somebody_who_is_gone(connection, add_txn) -> None:
    """Check: a person removed since then is not named again."""
    row = add_txn(-900)
    people.add_person(connection, "Tarek", "green")
    third = people.read_household(connection).person_ids[-1]
    cost_for.set_for(connection, (row, None), [third])
    note = bulk_for.change_for(connection, whole(row), ["p1"])
    people.remove_person(connection, third)
    result = bulk_for.undo_for(connection, note)
    assert (result.restored, result.kept) == (0, 1)
    assert found_for(connection, row) == ["p1"]


def test_nothing_is_stored_when_nothing_can_change(every_kind: Home) -> None:
    """Check: nobody chosen, and only rows that stay."""
    connection, rows = every_kind
    before = everything_before.tables(connection)
    with pytest.raises(cost_for.CostForError, match="at least one"):
        bulk_for.change_for(connection, whole(rows.plain), [])
    with pytest.raises(cost_for.CostForError, match="None of the ticked"):
        bulk_for.change_for(connection, whole(rows.sent, rows.refund), ["p2"])
    assert everything_before.tables(connection) == before


def test_a_failure_in_the_middle_stores_nothing(
    every_kind: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: all rows or none."""
    connection, rows = every_kind
    before = everything_before.tables(connection)
    store = cost_for.store_own

    def fail_on_the_second(connection, row, set_id) -> None:
        if row[0] == rows.decorated:
            raise sqlite3.OperationalError("database is locked")
        store(connection, row, set_id)

    monkeypatch.setattr(cost_for, "store_own", fail_on_the_second)
    with pytest.raises(sqlite3.OperationalError):
        bulk_for.change_for(connection, whole(rows.plain, rows.decorated), ["p2"])
    assert everything_before.tables(connection) == before
    assert not records.has_override(connection, rows.plain)
