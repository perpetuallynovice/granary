"""Tests for changing several rows on Transactions, through the page's callbacks.

No browser: a test calls the page's functions with what the browser would send.
All data is invented.
"""

import sqlite3
import sys

import dash
import pytest
from conftest import TEST_DATE, effective_row, seed_test_categories
from dash.exceptions import PreventUpdate

from app.components import bulk_callbacks
from app.components import bulk_category_window as view
from app.components.filter_bar import default_settings
from app.database import open_connection
from finance import bulk_categories, records
from finance.bulk_categories import RowCheck, UndoResult

SETTINGS = default_settings([TEST_DATE.year], TEST_DATE)
# The filters every "read the list again" gets: search, Show, narrowing, group.
LIST_STATE = (SETTINGS, None, "all", None, None)


@pytest.fixture
def row_ids(data_page: object) -> list[int]:
    """Three invented purchases in the pages' own database."""
    with open_connection() as connection:
        seed_test_categories(connection)
        account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
        return [
            records.add_transaction(
                connection, account, TEST_DATE, -1000 - number, "USD", "INVENTED"
            )
            for number in range(3)
        ]


def page() -> object:
    """Helper: the Transactions page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.transactions"]["module"]]


def ticked(row_ids: list[int]) -> list[dict]:
    """Helper: the grid's `selectedRows` for whole rows."""
    return [{"transaction_id": row_id, "split_id": None} for row_id in row_ids]


def category_of(row_id: int) -> str:
    """Helper: what a row shows now."""
    with open_connection() as connection:
        return effective_row(connection, row_id)["category"]


def save(row_ids: list[int], category: str) -> tuple:
    """Helper: press Save with these rows ticked."""
    return page().save_bulk_category(1, category, ticked(row_ids), *LIST_STATE)


def undo(code: str) -> tuple:
    """Helper: press Undo with this code."""
    return page().undo_bulk_category(1, code, *LIST_STATE)


def test_the_line_shows_ticks_then_the_message_then_the_total(data_page) -> None:
    """Check: one of the three shows."""
    show = page().show_line_above_the_list
    assert show(None, None) == (True, "", True, False)
    assert show([{}, {}, {}], "Changed 1 row to misc.") == (
        False,
        "3 ticked",
        True,
        True,
    )
    assert show([], "Changed 1 row to misc.") == (True, "", False, True)


def test_the_window_opens_on_the_ticked_rows(row_ids) -> None:
    """Check: the title, no note when all can change, Save off until a choice."""
    opened = bulk_callbacks.open_bulk_window(1, ticked(row_ids))
    is_open, title, note, options, value, problem = opened

    assert (is_open, title, note, value, problem) == (
        True,
        "Change 3 rows",
        "",
        None,
        None,
    )
    names = [option["value"] for option in options]
    assert "dining" in names and "+ add another" not in names
    assert bulk_callbacks.allow_bulk_save(None, title, ticked(row_ids)) is True
    assert bulk_callbacks.allow_bulk_save("dining", title, ticked(row_ids)) is False
    assert bulk_callbacks.allow_bulk_save("dining", title, ticked([999])) is True
    with pytest.raises(PreventUpdate):
        bulk_callbacks.open_bulk_window(1, [])


def test_save_changes_the_rows_and_undo_gives_them_back(row_ids) -> None:
    """Check: the messages, no ticks left, and the list is read again."""
    is_open, _, message, code, undo_class, selected, rows = save(row_ids, "dining")

    assert (is_open, message, undo_class, selected) == (
        False,
        "Changed 3 rows to dining.",
        "",
        [],
    )
    assert [row["category"] for row in rows] == ["dining"] * 3
    message, undo_class, rows = undo(code)
    assert message == "Undone. 3 rows are as they were."
    assert undo_class != ""
    assert category_of(row_ids[0]) == "uncategorized"


def test_an_unknown_or_used_code_changes_nothing(row_ids) -> None:
    """Check: the app says so."""
    code = save(row_ids, "dining")[3]
    undo(code)

    for one in (code, "no such code", ""):
        assert undo(one)[0] == "This change can no longer be undone."


def test_two_windows_each_have_their_own_undo(row_ids) -> None:
    """Check: the edge case of two browser windows."""
    first = save(row_ids[:1], "dining")[3]
    second = save(row_ids[1:2], "misc")[3]

    undo(first)

    assert category_of(row_ids[0]) == "uncategorized"
    assert category_of(row_ids[1]) == "misc"
    undo(second)
    assert category_of(row_ids[1]) == "uncategorized"


def test_only_the_latest_changes_can_be_undone() -> None:
    """Check: the memory keeps 20 notes."""
    note = bulk_categories.UndoNote(())
    codes = [view.remember(note) for _number in range(view.UNDO_NOTES_KEPT + 1)]

    assert view.find(codes[0]) is None
    assert view.find(codes[-1]) == note


def test_a_refusal_stays_in_the_window(row_ids) -> None:
    """Check: nothing is changed and the window says why."""
    result = page().save_bulk_category(1, "misc", ticked([999]), *LIST_STATE)

    assert result[0] is True
    assert "None of the ticked rows" in str(result[1].children)


def test_the_sentences() -> None:
    """Check: the words of the window and the line."""
    check = RowCheck([(1, None)] * 3, transfers=1, linked_refunds=1)
    assert view.title_text(check) == "Change 3 rows"
    assert view.left_alone_text(5, check) == (
        "2 of the 5 ticked rows stay as they are: 1 is a paired transfer, "
        "1 is a refund linked to its purchase."
    )
    assert view.left_alone_text(1, RowCheck([], transfers=1)) == (
        "1 of the 1 ticked row stays as it is: 1 is a paired transfer."
    )
    assert view.undone_text(UndoResult(2, 1)) == (
        "Undone for 2 rows. 1 was changed again since and stays."
    )
    assert view.undone_text(UndoResult(1, 0)) == "Undone. 1 row is as it was."


def test_a_row_that_left_the_list_is_unticked(data_page) -> None:
    """Check: only rows that are ticked AND in the list can change."""
    keep = bulk_callbacks.untick_rows_that_left
    ticked_rows = [{"row_key": "1"}, {"row_key": "2"}]

    assert keep([{"row_key": "2"}, {"row_key": "3"}], ticked_rows) == [{"row_key": "2"}]
    assert keep([], ticked_rows) == []
    with pytest.raises(PreventUpdate):
        keep(ticked_rows, ticked_rows)


def test_a_locked_database_is_reported_and_undo_stays(row_ids, monkeypatch) -> None:
    """Check: the message shows, and Undo still works afterwards."""
    code = save(row_ids, "dining")[3]

    def locked(*_arguments: object) -> None:
        raise sqlite3.OperationalError("invented: database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(bulk_categories, "undo_change", locked)
        patch.setattr(bulk_categories, "change_category", locked)
        assert undo(code)[0] == (
            "Nothing was changed: the change could not be saved. Try again."
        )
        refused = save(row_ids, "misc")
        assert refused[0] is True
        assert refused[1].children == view.NOT_SAVED_MESSAGE

    assert undo(code)[0] == "Undone. 3 rows are as they were."
