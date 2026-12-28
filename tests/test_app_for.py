"""Tests for "For" on the screen, for one to eight people.

What a choice does to the database is tested in `test_set_for.py` and
`test_bulk_for.py`. Here it is about what each screen offers, says and saves. No
browser: a test calls the page's functions with what the browser would send. Everything
is invented.
"""

import sqlite3
import sys
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
import other_households
import pytest
from everything_before import AS_OF, Household
from household import THREE, TWO, of
from test_app_deleted import parts_of, text_of

from app import database
from app.components import (
    break_up_view,
    bulk_category_window,
    bulk_for_window,
    people_names,
    transactions_grid,
)
from app.components.filter_bar import default_settings
from app.database import open_connection, read_household
from finance import bulk_for, cost_for, deleted, people
from finance.break_up import SplitLine
from finance.bulk_for import RowCheck

SETTINGS = default_settings([AS_OF.year], AS_OF)
LIST_STATE = (SETTINGS, None, "all", None, None)
ONE = of("Kira", ids=("p1",))


@pytest.fixture
def home(data_page: object, every_kind: tuple[sqlite3.Connection, Household]):
    """Put the household with one row of every kind into the pages' own database."""
    template, rows = every_kind
    with open_connection() as connection:
        template.backup(connection)
    return rows


def page() -> object:
    """Helper: the Transactions page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.transactions"]["module"]]


def list_rows() -> dict[int, dict]:
    """Helper: the rows of the list by their transaction (the last piece wins)."""
    shown, _warning = page().show_transactions(*LIST_STATE)
    return {row["transaction_id"]: row for row in shown}


def edit(row: dict, value: str) -> tuple:
    """Helper: choose another "For" in the opened row; gives the row and the message."""
    change = {
        "colId": "for_people",
        "oldValue": row["for_people"],
        "value": value,
        "data": {**row, "for_people": value},
    }
    update, messages, _all = page().save_cell_edit([change], *LIST_STATE)
    return update["update"][0], messages


def ticked(*rows: int) -> list[dict]:
    """Helper: the grid's `selectedRows` for whole rows."""
    return [{"transaction_id": row, "split_id": None} for row in rows]


# --- Words ------------------------------------------------------------------------


def test_the_words_for_whom() -> None:
    """Check: the menu of two people, and names that travel as one text."""
    assert people_names.for_options(TWO) == [
        ("p1,p2", "Everybody (Kira and Lennox)"),
        ("p1", "Kira"),
        ("p2", "Lennox"),
    ]
    assert people_names.for_options(ONE) == []
    assert people_names.for_text(THREE, ["p1", "p2", "p3"]) == "Everybody"
    assert people_names.for_text(THREE, ["p1", "p3"]) == "Kira and Tarek"
    assert people_names.for_people("p1,p3") == ("p1", "p3")
    assert people_names.for_people("") == people_names.for_people(None) == ()


def test_the_sentences_of_the_window() -> None:
    """Check: one and several, every reason, and nothing to say."""
    assert bulk_for_window.title_text(1) == "Who is this cost for?"
    assert bulk_for_window.title_text(6) == "Who are these 6 costs for?"
    assert bulk_for_window.staying_text(2, RowCheck([(1, None), (2, None)])) == ""
    one = RowCheck([(1, None)], {cost_for.LINKED_REFUND: 1})
    assert bulk_for_window.staying_text(2, one) == (
        "1 of the 2 ticked rows stays as it is: 1 is a refund that follows its"
        " purchase."
    )
    every = {
        cost_for.TRANSFER: 2,
        cost_for.IS_INCOME: 1,
        cost_for.LINKED_REFUND: 3,
        cost_for.GONE: 1,
    }
    assert bulk_for_window.staying_text(8, RowCheck([(1, None)], every)) == (
        "7 of the 8 ticked rows stay as they are: 2 are transfers, 1 is income, 3 are"
        " refunds that follow their purchases, 1 is not in the list any more."
    )


# --- The opened row ---------------------------------------------------------------


def test_the_list_says_whom_each_row_is_for(home: Household) -> None:
    """Check: a cost, a transfer, and a refund like its purchase."""
    with open_connection() as connection:
        cost_for.set_for(connection, (home.purchase, None), ["p2"])
    rows = list_rows()
    assert rows[home.plain]["for_people"] == "p1,p2"
    assert rows[home.plain]["for_is_default"]
    lines = rows[home.plain]["opened_lines"].split(",")
    assert lines[lines.index("funded_by") + 1] == "for"
    assert rows[home.purchase]["for_people"] == "p2"
    assert not rows[home.purchase]["for_is_default"]
    assert rows[home.refund]["follows_purchase"]
    assert rows[home.refund]["for_words"] == "Lennox"
    assert "for" not in rows[home.sent]["opened_lines"].split(",")


def test_choosing_in_the_opened_row_saves_it(home: Household) -> None:
    """Check: saved, shown at once, and back to the default."""
    row, messages = edit(list_rows()[home.plain], "p2")
    assert (row["for_people"], row["for_is_default"], messages) == ("p2", False, [])
    row, messages = edit(row, "p1,p2")
    assert (row["for_people"], row["for_is_default"], messages) == ("p1,p2", True, [])


def test_a_refused_choice_puts_the_row_back_and_says_why(home: Household) -> None:
    """Check: the last tick taken away, and a row deleted in another window."""
    before = list_rows()[home.plain]
    row, messages = edit(before, "")
    assert row["for_people"] == "p1,p2"
    assert cost_for.NOBODY_MESSAGE in text_of(messages)
    with open_connection() as connection:
        deleted.delete(connection, [home.plain])
    row, messages = edit(before, "p2")
    assert row["for_people"] == "p1,p2"
    assert "Restore it first" in text_of(messages)


# --- Several rows -----------------------------------------------------------------


def test_the_window_opens_says_what_stays_and_saves(home: Household) -> None:
    """Check: with Undo in the line above the list."""
    rows = ticked(home.plain, home.typed, home.refund)
    opened, title, note, value, save_off, problem = page().open_for_window(1, rows)
    assert (opened, title, value) == (True, "Who are these 3 costs for?", "p1+p2")
    assert note.startswith("1 of the 3 ticked rows stays as it is")
    assert (save_off, problem) == (False, None)

    answer = page().save_for_window(1, "p2", rows, *LIST_STATE)
    is_open, problem, message, code, _look, selected, _list = answer
    assert (is_open, problem, selected) == (False, None, [])
    assert message == "2 rows are for Lennox now."
    assert list_rows()[home.typed]["for_people"] == "p2"

    message, look, _rows = page().undo_bulk_category(1, code, *LIST_STATE)
    assert message == "Undone. 2 rows are as they were."
    assert look == break_up_view.HIDDEN_CLASS
    assert list_rows()[home.typed]["for_is_default"]


def test_save_is_off_when_nothing_can_change(home: Household) -> None:
    """Check: only rows that stay; nobody ticked is refused in the window."""
    assert page().open_for_window(1, ticked(home.sent, home.refund))[4] is True
    with pytest.raises(dash.exceptions.PreventUpdate):
        page().open_for_window(1, [])
    answer = page().save_for_window(1, [], ticked(home.plain), *LIST_STATE)
    assert answer[0] is True
    assert cost_for.NOBODY_MESSAGE in text_of(answer[1])


def test_a_locked_database_is_reported(home: Household, monkeypatch) -> None:
    """Check: the window stays open and nothing is lost."""

    def locked(*_arguments: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(bulk_for, "change_for", locked)
    answer = page().save_for_window(1, "p2", ticked(home.plain), *LIST_STATE)
    assert answer[0] is True
    assert text_of(answer[1]) == bulk_for_window.NOT_SAVED_MESSAGE


def test_the_window_does_not_fade() -> None:
    """Check: an Escape in the moment it opens cannot leave a sheet over the page."""
    assert bulk_for_window.build_window(TWO).fade is False


# --- Every size of household ------------------------------------------------------


@pytest.mark.parametrize("size", ["one", "two", "three", "eight"])
def test_every_size_has_its_own_choice(
    size: str, data_page: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: none for one, a menu for two, tick boxes from three on."""
    path = tmp_path / f"{size}.db"
    other_households.make(path, size)
    monkeypatch.setattr(database, "_database_path", path)
    household = read_household()
    drawn = parts_of(page().layout())
    found = {getattr(one, "id", None): one for one in drawn}
    context = found[transactions_grid.GRID_ID].dashGridOptions["context"]
    rows = page().show_transactions(*LIST_STATE)[0]
    shops = [row for row in rows if row["description"] == "SHOP"]
    has_line = all("for" in row["opened_lines"].split(",") for row in shops)
    is_hidden = found[bulk_for_window.OPEN_ID].className == "d-none"
    # For one person the field is there out of sight, so that saving keeps it.
    columns = [
        one["field"]
        for one in found[break_up_view.LINES_ID].columnDefs
        if not one.get("hide")
    ]

    count = len(household.people)
    assert shops
    assert has_line == (count > 1) == (not is_hidden)
    assert (break_up_view.FOR_FIELD in columns) == (count > 1)
    assert context["ticks"] == people.can_tick_people(household) == (count > 2)
    choice = found[bulk_for_window.CHOICE_ID]
    assert len(choice.options) == (count if count != 2 else 3)


# --- Break up ---------------------------------------------------------------------


def test_the_lines_of_break_up_keep_whom_they_are_for() -> None:
    """Check: to the grid and back, and the sentence about the history."""
    lines = [SplitLine("1.00", for_people=("p2",)), SplitLine("2.00")]
    rows = break_up_view.rows_from_lines(lines)
    assert [row["for_people"] for row in rows] == ["p2", ""]
    assert break_up_view.lines_from_rows(rows) == lines
    menu, boxes = (
        next(
            column
            for column in break_up_view.line_columns(["misc"], home)
            if column["field"] == "for_people"
        )
        for home in (TWO, THREE)
    )
    assert menu["cellEditorParams"]["values"] == ["", "p1,p2", "p1", "p2"]
    assert boxes["cellRenderer"] == "ForBoxes"


def test_the_history_says_that_it_does_not_keep_it(home: Household) -> None:
    """Check: only while a piece has its own."""
    click = {"rowId": str(home.receipt), "value": "break_up"}
    assert "whom a piece was for" not in text_of(page().open_break_up(click)[4])
    with open_connection() as connection:
        [piece] = connection.execute(
            "SELECT MIN(split_id) FROM transaction_splits"
            " WHERE parent_transaction_id = ?",
            (home.receipt,),
        ).fetchone()
        cost_for.set_for(connection, (home.receipt, piece), ["p2"])
    opened = page().open_break_up(click)
    assert opened[2][0]["for_people"] == "p2"
    assert "whom a piece was for" in text_of(opened[4])


def test_only_transactions_offers_it_for_ticked_rows() -> None:
    """Check: the order of the line, and Review as it was."""
    line = bulk_category_window.build_line_parts(
        "transactions", [bulk_for_window.build_open_button(TWO)]
    )
    names = [text_of(one) for one in parts_of(line) if isinstance(one, dbc.Button)]
    assert names[:3] == ["Change category", "Change who it is for", "Untick all"]
