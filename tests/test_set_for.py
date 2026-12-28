"""Tests for choosing whom one row or piece is for.

The household is the small one of `everything_before.py`, with one row of every kind.
All people, shops and amounts are invented.
"""

import datetime
import sqlite3

import household
import pandas as pd
import pytest
from everything_before import Household
from test_for_people import found_for

from finance import cost_for, deleted, people, queries, records

NOW = datetime.datetime(2026, 12, 26, 12, 0)
Home = tuple[sqlite3.Connection, Household]


def piece_ids(connection: sqlite3.Connection, receipt: int) -> list[int]:
    """Helper: the pieces of a receipt, in order."""
    rows = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE parent_transaction_id = ?"
        " ORDER BY piece_number",
        (receipt,),
    )
    return [row["split_id"] for row in rows]


def override_of(connection: sqlite3.Connection, row: int) -> sqlite3.Row | None:
    """Helper: the stored corrections of a row, or None without any."""
    return connection.execute(
        "SELECT * FROM overrides WHERE transaction_id = ?", (row,)
    ).fetchone()


def shown_rows(connection: sqlite3.Connection) -> list[dict]:
    """Helper: every row of the view, as a list hands them over."""
    frame = queries.get_transactions(
        connection,
        queries.Filters(datetime.date(2020, 1, 1), datetime.date(2030, 1, 1)),
    )
    return frame.to_dict("records")


def test_a_choice_is_stored_and_cleared(every_kind: Home) -> None:
    """Check: a default is stored as nothing, so no empty correction stays behind."""
    connection, rows = every_kind
    assert override_of(connection, rows.plain) is None
    cost_for.set_for(connection, (rows.plain, None), ["p2"])
    assert found_for(connection, rows.plain) == ["p2"]
    cost_for.set_for(connection, (rows.plain, None), ["p2", "p1"])
    assert found_for(connection, rows.plain) == ["p1+p2"]
    assert override_of(connection, rows.plain) is None


def test_the_other_corrections_stay(every_kind: Home) -> None:
    """Check: a category, note, people and place are as they were before."""
    connection, rows = every_kind
    before = dict(override_of(connection, rows.decorated))
    cost_for.set_for(connection, (rows.decorated, None), ["p1"])
    after = dict(override_of(connection, rows.decorated))
    assert after.pop("for_people") == "p1"
    before.pop("for_people")
    before.pop("updated_at", None)
    after.pop("updated_at", None)
    assert after == before


def test_a_correction_that_holds_only_a_for_is_kept(every_kind: Home) -> None:
    """Check: clearing a category does not throw the "For" away."""
    connection, rows = every_kind
    cost_for.set_for(connection, (rows.plain, None), ["p2"])
    records.save_correction(connection, rows.plain, None, "category", "misc")
    records.save_correction(connection, rows.plain, None, "category", None)
    records.drop_empty_override(connection, rows.plain)
    assert found_for(connection, rows.plain) == ["p2"]


def test_a_piece_follows_the_receipt_until_it_is_chosen(every_kind: Home) -> None:
    """Check: the default of a piece is the receipt's choice, not everybody."""
    connection, rows = every_kind
    first, second, _third = piece_ids(connection, rows.receipt)
    connection.execute(
        "INSERT INTO overrides (transaction_id, for_people) VALUES (?, 'p2')"
        " ON CONFLICT (transaction_id) DO UPDATE SET for_people = 'p2'",
        (rows.receipt,),
    )
    cost_for.set_for(connection, (rows.receipt, first), ["p1"])
    cost_for.set_for(connection, (rows.receipt, second), ["p1", "p2"])
    assert found_for(connection, rows.receipt) == ["p1", "p1+p2", "p2"]
    # The same as the receipt is nothing of its own.
    cost_for.set_for(connection, (rows.receipt, first), ["p2"])
    assert cost_for.read_own(connection, (rows.receipt, first)) is None


def test_a_set_that_is_not_there_yet_is_made(connection, add_txn) -> None:
    """Check: two of three people, who own nothing together."""
    row = add_txn(-900)
    people.add_person(connection, "Tarek", "green")
    third = people.read_household(connection).person_ids[-1]
    cost_for.set_for(connection, (row, None), [third, "p1"])
    everybody = people.read_household(connection)
    assert everybody.members[found_for(connection, row)[0]] == ("p1", third)


def test_a_refused_choice_leaves_no_set_behind(every_kind: Home) -> None:
    """Check: nobody, somebody unknown, and a set made for a refused row."""
    connection, rows = every_kind
    sets = connection.execute("SELECT COUNT(*) FROM person_sets").fetchone()[0]
    with pytest.raises(cost_for.CostForError, match="at least one"):
        cost_for.set_for(connection, (rows.plain, None), [])
    with pytest.raises(people.PeopleError):
        cost_for.set_for(connection, (rows.plain, None), ["p1", "nobody"])
    assert override_of(connection, rows.plain) is None
    assert connection.execute("SELECT COUNT(*) FROM person_sets").fetchone()[0] == sets


@pytest.mark.parametrize("kind", ["sent", "received", "invested", "refund"])
def test_no_cost_of_its_own_is_refused(every_kind: Home, kind: str) -> None:
    """Check: both halves of a transfer, and a linked refund."""
    connection, rows = every_kind
    row = getattr(rows, kind)
    before = found_for(connection, row)
    with pytest.raises(cost_for.CostForError):
        cost_for.set_for(connection, (row, None), ["p2"])
    assert found_for(connection, row) == before


def test_income_is_refused_and_a_refund_without_purchase_is_not(
    connection, add_txn
) -> None:
    """Check: money in is for somebody only when it lowers a cost."""
    row = add_txn(5000)
    records.save_correction(connection, row, None, "money_in_kind", "income")
    with pytest.raises(cost_for.CostForError, match="Income"):
        cost_for.set_for(connection, (row, None), ["p2"])
    records.save_correction(connection, row, None, "money_in_kind", "refund")
    cost_for.set_for(connection, (row, None), ["p2"])
    assert found_for(connection, row) == ["p2"]


def test_a_deleted_row_is_refused(every_kind: Home) -> None:
    """Check: the message says what to do first."""
    connection, rows = every_kind
    deleted.delete(connection, [rows.plain], NOW)
    with pytest.raises(cost_for.CostForError, match="Restore it first"):
        cost_for.set_for(connection, (rows.plain, None), ["p2"])


def test_the_list_says_the_same_as_the_view(every_kind: Home) -> None:
    """Check: `read_states` against the view for every row, with choices everywhere."""
    connection, rows = every_kind
    first, *_others = piece_ids(connection, rows.receipt)
    for row in ((rows.plain, None), (rows.purchase, None), (rows.receipt, first)):
        cost_for.set_for(connection, row, ["p2"])
    # From here on, "everybody" was one person only.
    connection.execute("INSERT INTO everybody_since VALUES (?, 'p1')", (rows.typed,))
    shown = shown_rows(connection)
    states = cost_for.read_states(connection, shown)
    members = people.read_household(connection).members
    in_view = {
        (row["transaction_id"], row["split_id"]): members[row["for_people"]]
        for row in connection.execute("SELECT * FROM v_effective_transactions")
    }
    assert {row: state.person_ids for row, state in states.items()} == {
        row: in_view[row] for row in states
    }
    left_out = {
        (one["transaction_id"], None if pd.isna(one["split_id"]) else one["split_id"])
        for one in shown
    } - set(states)
    assert {(rows.sent, None), (rows.received, None)} <= left_out
    assert not states[(rows.plain, None)].is_default
    assert states[(rows.monthly, None)].is_default
    assert states[(rows.refund, None)].follows_purchase
    assert states[(rows.refund, None)].person_ids == ("p2",)


def test_a_household_of_one(tmp_path, new_app_template) -> None:
    """Check: every cost is for that person, chosen or not."""
    from conftest import copy_of

    connection = copy_of(new_app_template, tmp_path / "one.db")
    household.start_people(connection, ids=("p1",))
    account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
    row = records.add_transaction(connection, account, NOW.date(), -100, "USD", "SHOP")
    cost_for.set_for(connection, (row, None), ["p1"])
    assert found_for(connection, row) == ["p1"]
    assert override_of(connection, row) is None
    connection.close()
