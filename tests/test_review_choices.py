"""Tests for the choices made on the Review page.

All data is invented.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
from conftest import insert_claude_suggestion, insert_remembered
from household import IDS
from sample_totals import AS_OF, all_totals
from test_bulk_categories import shown, stored_by_hand

from finance import (
    bulk_categories,
    categories,
    db,
    extra_lists,
    records,
    review_choices,
    review_queue,
    sample_data,
    sample_redesign,
    splits,
    transfers,
)
from finance.bulk_categories import RowChoice, RowRef


def build_household(path: Path) -> sqlite3.Connection:
    """Helper: the whole invented household, as the screenshots show it."""
    connection = db.connect(path)
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    sample_redesign.add_refund_examples(connection, AS_OF)
    sample_redesign.add_review_examples(connection, AS_OF)
    return connection


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """One full household, shared by the tests that put everything back."""
    return build_household(tmp_path_factory.mktemp("review") / "sample.db")


def whole_view(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every row and column the app shows, to compare before and after."""
    rows = connection.execute(
        "SELECT * FROM v_effective_transactions ORDER BY transaction_id, piece_number"
    )
    return [tuple(row) for row in rows]


def suggested(rows: list[review_queue.ReviewRow]) -> list[RowChoice]:
    """Helper: what "Accept ticked suggestions" sends for some rows."""
    return [
        RowChoice(row.row, row.suggestion.category)
        for row in rows
        if row.suggestion is not None
    ]


@pytest.mark.parametrize("with_own", [False, True])
def test_accept_and_undo_restore_every_row_and_month(
    sample: sqlite3.Connection, with_own: bool
) -> None:
    """Check: for the whole invented household at once."""
    before = whole_view(sample), stored_by_hand(sample), all_totals(sample)
    rows = review_queue.read_queue(sample, "all", with_own)
    choices = suggested(rows)
    assert len(choices) > 5

    result = review_choices.accept(sample, choices)

    # Exactly the category that was on the screen, for each of them.
    assert (result.saved, result.decided_meanwhile) == (len(choices), 0)
    for choice in choices:
        assert shown(sample, choice.row) == (choice.category, "hand")
    assert all_totals(sample) != before[2]

    undone = bulk_categories.undo_change(sample, result.note)
    assert (undone.restored, undone.kept) == (len(choices), 0)
    assert (whole_view(sample), stored_by_hand(sample), all_totals(sample)) == before


def test_every_single_choice_can_be_undone(sample: sqlite3.Connection) -> None:
    """Check: pick a category (with and without extras) for each row, undo."""
    before = whole_view(sample), stored_by_hand(sample)
    totals = all_totals(sample)
    for number, row in enumerate(review_queue.read_queue(sample, "all", True)):
        extras = ("Gifts",) if number % 2 else None
        result = review_choices.choose(sample, row.row, "Fun", extras)
        assert shown(sample, row.row) == ("Fun", "hand")
        bulk_categories.undo_change(sample, result.note)
        assert (whole_view(sample), stored_by_hand(sample)) == before
    assert all_totals(sample) == totals


# --- One row at a time, on a small database ----------------------------------------


@pytest.fixture
def account(connection: sqlite3.Connection) -> int:
    """An invented checking account."""
    return records.add_account(
        connection, "One", "Test Bank", "p1", "USD", account_type="checking"
    )


def add(
    connection: sqlite3.Connection,
    account: int,
    cents: int = -1001,
    text: str = "INVENTED SHOP",
) -> RowRef:
    """Helper: one invented row that waits."""
    day = datetime.date(2026, 6, 10)
    return (records.add_transaction(connection, account, day, cents, "USD", text), None)


def test_what_was_shown_is_saved_not_what_is_suggested_now(connection, account) -> None:
    """Check: Claude changed its mind while the page was open."""
    row = add(connection, account)
    insert_claude_suggestion(connection, row[0], "misc", knows_merchant=False)
    choices = suggested(review_queue.read_queue(connection, "all", False))
    connection.execute("UPDATE category_suggestions SET category = 'dining'")

    review_choices.accept(connection, choices)

    assert shown(connection, row) == ("misc", "hand")


def test_rows_decided_meanwhile_are_left_alone(connection, account) -> None:
    """Check: for every way a row can stop waiting."""
    waiting = add(connection, account)
    by_hand = add(connection, account)
    records.save_correction(connection, *by_hand, "category", "dining")
    remembered = add(connection, account, text="REMEMBERED")
    insert_remembered(connection, remembered[0], "groceries")
    paired = add(connection, account, -5000, "TO SAVINGS")
    other = records.add_account(connection, "Two", "Test Bank", "p1", "USD")
    arrived = add(connection, other, 5000, "FROM CHECKING")
    transfers.detect_transfers(connection)
    receipt = add(connection, account, -3000)
    splits.split_transaction(
        connection, receipt[0], [splits.SplitPiece(-1000), splits.SplitPiece(-2000)]
    )
    rows = [waiting, by_hand, remembered, paired, arrived, receipt, (999, None)]
    others_before = [shown(connection, row) for row in rows[1:5]]

    result = review_choices.accept(connection, [RowChoice(row, "misc") for row in rows])

    assert (result.saved, result.decided_meanwhile) == (1, 6)
    assert shown(connection, waiting) == ("misc", "hand")
    assert [shown(connection, row) for row in rows[1:5]] == others_before


def test_nothing_left_to_decide_stores_nothing(connection, account) -> None:
    """Check: no note, so the page offers no Undo."""
    row = add(connection, account)
    records.save_correction(connection, *row, "category", "dining")
    before = stored_by_hand(connection)

    result = review_choices.choose(connection, row, "misc")

    assert result == review_choices.ReviewResult(None, 0, 1)
    assert stored_by_hand(connection) == before


def test_a_choice_over_claudes_own_decision(connection, account) -> None:
    """Check: it becomes a hand choice, and Undo gives it back."""
    row = add(connection, account)
    insert_claude_suggestion(connection, row[0], "misc", knows_merchant=True)
    assert shown(connection, row) == ("misc", "claude")

    result = review_choices.choose(connection, row, "dining")

    assert shown(connection, row) == ("dining", "hand")
    bulk_categories.undo_change(connection, result.note)
    assert shown(connection, row) == ("misc", "claude")


def test_a_deleted_category_stores_nothing_at_all(connection, account) -> None:
    """Check: the edge case, all rows or none, with the usual message."""
    good, bad = add(connection, account), add(connection, account)
    categories.add_category(connection, "Short lived", "Test other")
    connection.execute("DELETE FROM categories WHERE name = 'Short lived'")
    before = stored_by_hand(connection)

    with pytest.raises(bulk_categories.BulkCategoryError, match="Short lived"):
        review_choices.accept(
            connection, [RowChoice(good, "misc"), RowChoice(bad, "Short lived")]
        )

    assert stored_by_hand(connection) == before
    assert shown(connection, good)[0] == "uncategorized"


def test_extras_are_saved_with_the_choice_and_undone(connection, account) -> None:
    """Check: a list from the window, also an empty one."""
    row = add(connection, account)
    before = stored_by_hand(connection)
    result = review_choices.choose(connection, row, "dining", ["gifts", "misc"])
    assert extra_lists.read_shown(connection, *row).extras == ("gifts", "misc")
    bulk_categories.undo_change(connection, result.note)
    assert stored_by_hand(connection) == before

    with pytest.raises(bulk_categories.BulkCategoryError):
        review_choices.choose(connection, row, "dining", ["not listed"])
    assert stored_by_hand(connection) == before


def test_pieces_are_accepted_on_their_own(connection, account) -> None:
    """Check: the edge case of a broken-up receipt."""
    receipt = add(connection, account, -3001)
    first, second = splits.split_transaction(
        connection, receipt[0], [splits.SplitPiece(-1501), splits.SplitPiece(-1500)]
    )
    result = review_choices.choose(connection, (receipt[0], first), "misc")
    assert shown(connection, (receipt[0], first)) == ("misc", "hand")
    assert shown(connection, (receipt[0], second))[0] == "uncategorized"
    bulk_categories.undo_change(connection, result.note)
    assert shown(connection, (receipt[0], first))[0] == "uncategorized"
