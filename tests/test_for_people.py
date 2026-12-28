"""Tests for whom a cost is for, as the views say it.

The order is: what was chosen for the piece, then for the receipt, then everybody at the
time the row was stored. A linked refund takes it from its purchase.

The household is the small one of `everything_before.py`, with one row of every kind.
All people, shops and amounts are invented.
"""

import datetime
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path

import everything_before
import household
import pytest
import whole_answers
from everything_before import Household

from finance import cost_for, deleted, people, queries, refund_choice

NOW = datetime.datetime(2026, 12, 26, 12, 0)
VIEWS = {
    refund_choice.WITH_PURCHASE: "SELECT * FROM v_effective_transactions",
    refund_choice.ON_ARRIVAL: "SELECT * FROM v_refunds_when_they_arrived",
}


def without_for_people(text: str) -> str:
    """Take the column that says whom a cost is for out of the whole view."""
    rows = json.loads(text)
    for row in rows:
        del row["for_people"]
    return json.dumps(rows, sort_keys=True, ensure_ascii=False)


def choose(connection: sqlite3.Connection, row: int, set_id: str | None) -> None:
    """Helper: store whom a transaction is for, past every check."""
    connection.execute(
        "INSERT INTO overrides (transaction_id, for_people) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET for_people = excluded.for_people",
        (row, set_id),
    )


def found_for(
    connection: sqlite3.Connection,
    row: int,
    refunds: str = refund_choice.WITH_PURCHASE,
) -> list[str]:
    """Helper: whom a transaction counts for, once per piece; empty when left out."""
    rows = connection.execute(VIEWS[refunds]).fetchall()
    found = [one for one in rows if one["transaction_id"] == row]
    return [one["for_people"] for one in sorted(found, key=lambda one: one["split_id"])]


def test_without_a_choice_every_row_is_for_everybody(
    every_kind: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: in both ways of counting refunds."""
    connection, _rows = every_kind
    for sql in VIEWS.values():
        rows = connection.execute(sql).fetchall()
        assert len(rows) > 20
        assert {row["for_people"] for row in rows} == {"p1+p2"}


def test_a_piece_goes_before_its_receipt_and_that_before_everybody(
    every_kind: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the order."""
    connection, rows = every_kind
    choose(connection, rows.plain, "p1")
    choose(connection, rows.receipt, "p2")
    connection.execute(
        "UPDATE transaction_splits SET for_people = 'p1'"
        " WHERE parent_transaction_id = ? AND piece_number = 2",
        (rows.receipt,),
    )
    assert found_for(connection, rows.plain) == ["p1"]
    assert found_for(connection, rows.receipt) == ["p2", "p1", "p2"]
    assert found_for(connection, rows.monthly) == ["p1+p2"]


def test_everybody_goes_by_the_number_of_the_row(
    every_kind: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the line with the largest number that is not above the row's."""
    connection, rows = every_kind
    connection.executemany(
        "INSERT INTO everybody_since VALUES (?, ?)",
        [(rows.decorated, "p1"), (rows.purchase, "p2")],
    )
    assert rows.plain < rows.decorated < rows.purchase
    assert found_for(connection, rows.plain) == ["p1+p2"]
    assert found_for(connection, rows.decorated) == ["p1"]
    assert found_for(connection, rows.purchase) == ["p2"]
    assert found_for(connection, rows.receipt) == ["p2"] * 3


@pytest.mark.parametrize("side", ["purchase", "receipt"])
def test_a_linked_refund_is_for_whom_its_purchase_is(
    every_kind: tuple[sqlite3.Connection, Household], side: str
) -> None:
    """Check: whichever day the refund counts on."""
    connection, rows = every_kind
    refund = {"purchase": rows.refund, "receipt": rows.piece_refund}[side]
    choose(connection, getattr(rows, side), "p2")
    assert found_for(connection, refund) == ["p2"]
    assert found_for(connection, refund, refund_choice.ON_ARRIVAL) == ["p2"]


def test_a_link_on_hold_gives_nothing(
    every_kind: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: a purchase that became a transfer no longer decides."""
    connection, rows = every_kind
    choose(connection, rows.purchase, "p2")
    connection.execute(
        "UPDATE overrides SET category = 'transfer' WHERE transaction_id = ?",
        (rows.purchase,),
    )
    assert found_for(connection, rows.refund) == ["p1+p2"]


def test_deleted_rows_are_for_nobody_and_restore_gives_all_back(
    every_kind: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: a deleted cost, purchase and refund, each in both ways of counting."""
    connection, rows = every_kind
    for row in (rows.plain, rows.purchase, rows.receipt):
        choose(connection, row, "p2")
    before = {
        choice: [tuple(row) for row in connection.execute(sql)]
        for choice, sql in VIEWS.items()
    }
    for row in (rows.plain, rows.purchase, rows.receipt, rows.refund):
        deleted.delete(connection, [row], NOW)
        for choice in VIEWS:
            assert found_for(connection, row, choice) == []
        if row == rows.purchase:
            # Its refund stands by itself while the purchase is deleted.
            assert found_for(connection, rows.refund) == ["p1+p2"]
        if row == rows.refund:
            assert found_for(connection, rows.purchase) == ["p2"]
        deleted.restore(connection, [row], NOW)
    after = {
        choice: [tuple(row) for row in connection.execute(sql)]
        for choice, sql in VIEWS.items()
    }
    assert after == before


def test_a_choice_changes_no_figure(
    every_kind: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: every figure outside the new view stays the same."""
    connection, rows = every_kind
    before = everything_before.main_figures(connection)
    # The view itself is one of the answers. Its new columns are what must differ.
    old_view = before.pop("view")
    for row in (rows.plain, rows.purchase, rows.receipt, rows.item_cost, rows.ticket):
        choose(connection, row, "p2")
    connection.execute("UPDATE transaction_splits SET for_people = 'p1'")
    after = everything_before.main_figures(connection)
    new_view = after.pop("view")
    assert new_view != old_view
    assert without_for_people(new_view) == without_for_people(old_view)
    assert after == before


def test_a_new_person_gets_no_part_of_an_old_cost(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: straight in the tables."""
    old = add_txn(-1001)
    connection.execute("INSERT INTO people VALUES ('p3', 'Tarek', 'lime', 3)")
    everybody = household.add_set(connection, *household.THREE_IDS)
    connection.execute(
        "INSERT INTO everybody_since VALUES (?, ?)", (old + 1, everybody)
    )
    new = add_txn(-1001)
    assert found_for(connection, old) == ["p1+p2"]
    assert found_for(connection, new) == [everybody]
    assert len(queries.get_effective_transactions(connection)) == 2


@pytest.mark.parametrize("size", ["one", "two", "three", "eight"])
def test_a_choice_for_every_cost_changes_no_figure(size: str, tmp_path: Path) -> None:
    """Check: for households of every size, through the real code."""
    connection = whole_answers.build_of_size(tmp_path / "home.db", size)
    ids = people.read_household(connection).person_ids
    before = everything_before.main_figures(connection, ids)
    before.pop("view")
    shown = connection.execute(
        "SELECT transaction_id, split_id FROM v_effective_transactions"
    ).fetchall()
    costs = [
        tuple(row) for row in shown if cost_for.why_not(connection, tuple(row)) is None
    ]
    assert costs
    for number, row in enumerate(costs):
        cost_for.set_for(connection, row, [ids[number % len(ids)]])
    after = everything_before.main_figures(connection, ids)
    after.pop("view")
    assert after == before
    connection.close()


def test_the_old_mark_is_not_read_or_written_by_anything_new() -> None:
    """Check: `for_whom` (shared or personal) is left alone."""
    for name in ("cost_for", "bulk_for", "everybody"):
        code = (Path("finance") / f"{name}.py").read_text(encoding="utf-8")
        in_code = [line for line in code.splitlines() if "for_whom" in line]
        assert in_code == [line for line in in_code if "The old column" in line]
