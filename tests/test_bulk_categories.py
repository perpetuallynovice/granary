"""Tests for changing the category of several rows at once, and for Undo.

All data is invented.
"""

import datetime
import sqlite3

import pytest
from household import IDS, PERSON_CHOICES
from sample_totals import AS_OF, FIRST_MONTH, LAST_DAY, all_totals

from finance import (
    bulk_categories,
    categories,
    db,
    extra_categories,
    extra_lists,
    queries,
    records,
    refund_links,
    rules,
    sample_data,
    sample_redesign,
    splits,
    transfers,
)
from finance.bulk_categories import RowRef
from finance.queries import Filters


def map_totals(connection: sqlite3.Connection, person: str) -> dict:
    """Helper: every Map bubble and left-out notice for one person, in cents."""
    data = queries.get_map_data(
        connection, Filters(FIRST_MONTH, LAST_DAY, person), today=AS_OF
    )
    bubbles = {
        row.place_name: [
            int(row.days),
            int(row.spend_cents),
            int(row.gross_spend_cents),
            int(row.income_cents),
        ]
        for row in data.bubbles.itertuples()
    }
    left_out = {
        row.reason: [int(row.rows), int(row.spending_cents), int(row.income_cents)]
        for row in data.left_out.itertuples()
    }
    return {"bubbles": bubbles, "left_out": left_out}


def sample_figures(connection: sqlite3.Connection) -> dict:
    """Helper: monthly, category and Map figures, for everyone and each person."""
    figures = all_totals(connection)
    for person in PERSON_CHOICES:
        figures[person]["map"] = map_totals(connection, person)
    return figures


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The sample household as the screenshots show it."""
    connection = db.connect(tmp_path_factory.mktemp("bulk") / "sample.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    sample_redesign.add_refund_examples(connection, AS_OF)
    return connection


# --- check_rows, change_category, undo_change ------------------------------------

WHEN = datetime.date(2026, 3, 10)


@pytest.fixture
def accounts(connection: sqlite3.Connection) -> dict[str, int]:
    """Two invented accounts."""
    return {
        name: records.add_account(
            connection, name, "Test Bank", "p1", "USD", account_type="checking"
        )
        for name in ("One", "Two")
    }


def add(
    connection: sqlite3.Connection,
    account: int,
    cents: int = -1001,
    text: str = "INVENTED SHOP",
) -> RowRef:
    """Helper: one invented row, as a row reference."""
    row_id = records.add_transaction(connection, account, WHEN, cents, "USD", text)
    return (row_id, None)


def stored_by_hand(connection: sqlite3.Connection) -> tuple[list, list, list]:
    """Helper: every hand-made thing in the database, to compare before and after."""
    queries_of = [
        "SELECT * FROM overrides ORDER BY transaction_id",
        "SELECT * FROM transaction_splits ORDER BY split_id",
        "SELECT transaction_id, split_id, category, position FROM extra_categories"
        " ORDER BY transaction_id, split_id, position",
    ]
    return tuple(
        [tuple(row) for row in connection.execute(sql).fetchall()] for sql in queries_of
    )


def shown(connection: sqlite3.Connection, row: RowRef) -> tuple[str, str]:
    """Helper: a row's category and where it comes from."""
    found = connection.execute(
        "SELECT category, category_source FROM v_effective_transactions"
        " WHERE transaction_id = ? AND split_id IS ?",
        row,
    ).fetchone()
    return found["category"], found["category_source"]


def test_rows_and_pieces_change_together(connection, accounts) -> None:
    """Check: a whole row and a piece get the category by hand."""
    whole = add(connection, accounts["One"])
    receipt = add(connection, accounts["One"], -3001)
    first, _ = splits.split_transaction(
        connection,
        receipt[0],
        [splits.SplitPiece(-1501), splits.SplitPiece(-1500)],
    )
    rows = [whole, (receipt[0], first)]

    note = bulk_categories.change_category(connection, rows, "groceries")

    assert [shown(connection, row) for row in rows] == [("groceries", "hand")] * 2
    assert len(note.rows) == 2


def test_undo_gives_back_exactly_what_was_there(connection, accounts) -> None:
    """Check: hand choice, rule and "nothing" all come back as they were."""
    rules.add_rule(connection, "RULED", "dining")
    by_hand = add(connection, accounts["One"])
    records.set_override(connection, by_hand[0], category="misc", notes="mine")
    by_rule = add(connection, accounts["One"], text="RULED SHOP")
    nothing = add(connection, accounts["One"], text="UNKNOWN")
    receipt = add(connection, accounts["One"], -3000)
    first, _ = splits.split_transaction(
        connection,
        receipt[0],
        [splits.SplitPiece(-1500), splits.SplitPiece(-1500)],
    )
    rows = [by_hand, by_rule, nothing, (receipt[0], first)]
    before = stored_by_hand(connection)
    looked = [shown(connection, row) for row in rows]

    note = bulk_categories.change_category(connection, rows, "groceries")
    result = bulk_categories.undo_change(connection, note)

    assert (result.restored, result.kept) == (4, 0)
    assert stored_by_hand(connection) == before
    assert [shown(connection, row) for row in rows] == looked
    assert looked[1] == ("dining", "rule")


def test_extras_are_swapped_and_given_back(connection, accounts) -> None:
    """Check: choosing a row's extra swaps the two, and Undo swaps them back."""
    row = add(connection, accounts["One"])
    extra_categories.save_categories(
        connection, *row, "dining", ["groceries"], keep_primary=False
    )
    other = add(connection, accounts["One"])
    extra_categories.save_categories(
        connection, *other, "dining", ["misc"], keep_primary=False
    )
    before = stored_by_hand(connection)

    note = bulk_categories.change_category(connection, [row, other], "groceries")
    assert extra_lists.read_hand_list(connection, *row) == ("dining",)
    assert extra_lists.read_hand_list(connection, *other) == ("misc",)
    bulk_categories.undo_change(connection, note)

    assert stored_by_hand(connection) == before


def test_paired_transfers_and_linked_refunds_stay(connection, accounts) -> None:
    """Check: they are counted and left alone; the purchase changes."""
    out = add(connection, accounts["One"], -5000, "TRANSFER OUT")
    add(connection, accounts["Two"], 5000, "TRANSFER IN")
    transfers.detect_transfers(connection)
    assert records.is_in_confirmed_pair(connection, out[0])
    bought = add(connection, accounts["One"], -4000)
    refund = add(connection, accounts["One"], 4000)
    refund_links.link(connection, refund, bought)
    rows = [out, bought, refund, (999, None)]

    check = bulk_categories.check_rows(connection, rows)
    note = bulk_categories.change_category(connection, rows, "groceries")

    assert check == bulk_categories.RowCheck([bought], 1, 1, 1)
    assert [one.row for one in note.rows] == [bought]
    assert shown(connection, out)[0] == "transfer"
    # The refund follows its purchase.
    assert shown(connection, refund)[0] == "groceries"


@pytest.mark.parametrize("category", ["transfer", "uncategorized"])
def test_the_built_in_names_are_allowed(connection, accounts, category) -> None:
    """Check: the same names one row can be given."""
    row = add(connection, accounts["One"])

    bulk_categories.change_category(connection, [row], category)

    assert shown(connection, row)[0] == category


@pytest.mark.parametrize("category", ["", "   ", "no such category"])
def test_an_unlisted_or_empty_name_is_refused(connection, accounts, category) -> None:
    """Check: nothing is stored."""
    row = add(connection, accounts["One"])
    before = stored_by_hand(connection)

    with pytest.raises(bulk_categories.BulkCategoryError):
        bulk_categories.change_category(connection, [row], category)

    assert stored_by_hand(connection) == before


def test_no_row_that_can_change_is_refused(connection, accounts) -> None:
    """Check: the edge case where every ticked row is one that cannot change."""
    with pytest.raises(bulk_categories.BulkCategoryError, match="None of the"):
        bulk_categories.change_category(connection, [(999, None)], "groceries")


def test_a_failure_half_way_stores_nothing(
    connection, accounts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: all rows or none."""
    rows = [add(connection, accounts["One"]), add(connection, accounts["One"])]
    before = stored_by_hand(connection)
    real_store = records.store_category

    def fail_on_second(link, transaction_id, split_id, category) -> None:
        if transaction_id == rows[1][0]:
            raise sqlite3.OperationalError("invented failure")
        real_store(link, transaction_id, split_id, category)

    monkeypatch.setattr(records, "store_category", fail_on_second)

    with pytest.raises(sqlite3.OperationalError):
        bulk_categories.change_category(connection, rows, "groceries")

    assert stored_by_hand(connection) == before


def test_a_row_changed_again_keeps_its_newer_category(connection, accounts) -> None:
    """Check: Undo restores the others and counts the one it left."""
    first = add(connection, accounts["One"])
    second = add(connection, accounts["One"])
    note = bulk_categories.change_category(connection, [first, second], "groceries")
    records.save_correction(connection, *second, "category", "dining")

    result = bulk_categories.undo_change(connection, note)

    assert (result.restored, result.kept) == (1, 1)
    assert shown(connection, second)[0] == "dining"
    assert shown(connection, first)[0] == "uncategorized"


def test_undo_twice_changes_nothing_more(connection, accounts) -> None:
    """Check: the second Undo finds nothing that is still as the change left it."""
    row = add(connection, accounts["One"])
    note = bulk_categories.change_category(connection, [row], "groceries")
    bulk_categories.undo_change(connection, note)
    after = stored_by_hand(connection)

    result = bulk_categories.undo_change(connection, note)

    assert (result.restored, result.kept) == (0, 1)
    assert stored_by_hand(connection) == after


def test_monthly_totals_come_back_to_the_cent(sample) -> None:
    """Check: on the sample database."""
    refs = [
        (row["transaction_id"], row["split_id"])
        for row in sample.execute(
            "SELECT transaction_id, split_id FROM v_effective_transactions"
        )
    ]
    before = sample_figures(sample)
    stored = stored_by_hand(sample)
    name = sample.execute("SELECT name FROM categories LIMIT 1").fetchone()["name"]

    note = bulk_categories.change_category(sample, refs, name)
    assert sample_figures(sample) != before
    result = bulk_categories.undo_change(sample, note)

    assert result.kept == 0
    assert stored_by_hand(sample) == stored
    assert sample_figures(sample) == before


def test_undo_leaves_the_pieces_of_an_edited_break_up(connection, accounts) -> None:
    """Check: a new piece can have an old piece's ID, so it is not written to."""
    receipt = add(connection, accounts["One"], -3000)
    halves = [splits.SplitPiece(-1500), splits.SplitPiece(-1500)]
    first, _ = splits.split_transaction(connection, receipt[0], halves)
    note = bulk_categories.change_category(
        connection, [(receipt[0], first)], "groceries"
    )
    splits.split_transaction(
        connection,
        receipt[0],
        [splits.SplitPiece(-1000, "groceries"), splits.SplitPiece(-2000)],
    )
    before = stored_by_hand(connection)

    result = bulk_categories.undo_change(connection, note)

    assert (result.restored, result.kept) == (0, 1)
    assert stored_by_hand(connection) == before


def test_undo_does_not_bring_back_a_deleted_name(connection, accounts) -> None:
    """Check: the row keeps what it has now."""
    categories.add_category(connection, "short lived", "Home")
    row = add(connection, accounts["One"])
    records.set_override(connection, row[0], category="short lived")
    note = bulk_categories.change_category(connection, [row], "groceries")
    connection.execute("DELETE FROM categories WHERE name = 'short lived'")

    result = bulk_categories.undo_change(connection, note)

    assert (result.restored, result.kept) == (0, 1)
    assert shown(connection, row)[0] == "groceries"


def test_each_row_gets_its_own_category(connection, accounts) -> None:
    """Check: a row, a piece and extras in one change and one Undo."""
    rules.add_rule(connection, "RULED", "dining", extras=["snacks"])
    ruled = add(connection, accounts["One"], text="RULED SHOP")
    plain = add(connection, accounts["One"])
    receipt = add(connection, accounts["Two"], -3001)
    first, _ = splits.split_transaction(
        connection,
        receipt[0],
        [splits.SplitPiece(-1501, "misc"), splits.SplitPiece(-1500)],
    )
    piece = (receipt[0], first)
    before = stored_by_hand(connection)
    looked = [shown(connection, row) for row in (ruled, plain, piece)]

    note = bulk_categories.change_rows(
        connection,
        [
            bulk_categories.RowChoice(ruled, "dining"),
            bulk_categories.RowChoice(plain, "groceries", ("gifts", "treats")),
            bulk_categories.RowChoice(piece, "taxi", ()),
        ],
    )

    after = [shown(connection, row)[0] for row in (ruled, plain, piece)]
    assert after == ["dining", "groceries", "taxi"]
    # `None` leaves the rule's extras alone; a list replaces them.
    assert extra_lists.read_shown(connection, *ruled).extras == ("snacks",)
    assert extra_lists.read_hand_list(connection, *ruled) is None
    assert extra_lists.read_shown(connection, *plain).extras == ("gifts", "treats")

    result = bulk_categories.undo_change(connection, note)
    assert (result.restored, result.kept) == (3, 0)
    assert stored_by_hand(connection) == before
    assert [shown(connection, row) for row in (ruled, plain, piece)] == looked


@pytest.mark.parametrize(
    ("category", "extras"),
    [("not listed", None), (" ", None), ("dining", ("not listed",))],
)
def test_one_bad_choice_stores_nothing(connection, accounts, category, extras) -> None:
    """Check: all rows or none, also when the second one is refused."""
    good, bad = add(connection, accounts["One"]), add(connection, accounts["One"])
    before = stored_by_hand(connection)

    with pytest.raises(bulk_categories.BulkCategoryError):
        bulk_categories.change_rows(
            connection,
            [
                bulk_categories.RowChoice(good, "groceries"),
                bulk_categories.RowChoice(bad, category, extras),
            ],
        )

    assert stored_by_hand(connection) == before


def test_undo_judges_each_row_by_its_own_new_category(connection, accounts) -> None:
    """Check: a row changed since to the OTHER row's new category still counts."""
    first, second = add(connection, accounts["One"]), add(connection, accounts["One"])
    note = bulk_categories.change_rows(
        connection,
        [
            bulk_categories.RowChoice(first, "groceries"),
            bulk_categories.RowChoice(second, "dining"),
        ],
    )
    records.save_correction(connection, *second, "category", "groceries")

    result = bulk_categories.undo_change(connection, note)

    assert (result.restored, result.kept) == (1, 1)
    assert shown(connection, second) == ("groceries", "hand")


def test_a_row_named_twice_is_changed_and_undone_once(connection, accounts) -> None:
    """Check: the last choice counts and Undo gives the first state."""
    row = add(connection, accounts["One"])
    note = bulk_categories.change_rows(
        connection,
        [
            bulk_categories.RowChoice(row, "groceries"),
            bulk_categories.RowChoice(row, "dining"),
        ],
    )
    assert shown(connection, row)[0] == "dining"
    result = bulk_categories.undo_change(connection, note)
    assert (result.restored, result.kept) == (1, 0)
    assert shown(connection, row)[0] == "uncategorized"
