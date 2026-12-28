"""Tests for the page "Brokerage money" and marked rows in lists.

No browser: a test calls the page's functions with what the browser would send. What a
mark does to figures is tested in `test_marked_income.py`. All data is invented.
"""

import dataclasses
import sys
from types import SimpleNamespace

import dash
import outside_money_household as outside
import pytest
from conftest import add_brokerage_row
from dash.exceptions import PreventUpdate
from household import start_people
from investment_stand_in import add_brokerage

from app.components import brokerage_money_view as view
from app.components import transactions_grid
from app.database import open_connection
from finance import brokerage_marks as marks
from finance import categories, people, queries, transfers
from finance.brokerage_marks import Choice
from finance.queries import Filters


@pytest.fixture
def rows(data_page: object) -> outside.Rows:
    """The household with money outside the bank accounts, in the pages' database."""
    with open_connection() as connection:
        found = outside.build(connection)
        categories.add_category(connection, "Pay", "Money")
    return found


def page(name: str = "brokerage_money") -> object:
    """Helper: a page's module, as Dash imported it."""
    return sys.modules[dash.page_registry[f"pages.{name}"]["module"]]


@pytest.fixture
def choose(monkeypatch: pytest.MonkeyPatch):
    """Give a function that chooses something in a menu of one line."""

    def press(part: str, row: int, *values: object) -> object:
        """Call the page's function for the first or the second menu."""
        context = SimpleNamespace(triggered_id={"type": part, "row": row})
        monkeypatch.setattr(dash, "ctx", context)
        if part == view.KIND_TYPE:
            return page().choose_kind(*values)
        return page().choose_detail(*values)

    return press


def words_in(part: object) -> str:
    """Helper: everything a component says, with its links and choices."""
    return str(part)


def stored(row: int) -> marks.MoneyRow:
    """Helper: one line as it is now."""
    with open_connection() as connection:
        lines = marks.list_money_rows(connection)
    return next(line for line in lines if line.activity_id == row)


def test_the_page_shows_every_deposit_and_wire(rows) -> None:
    """Check: the sentence, the menus of each direction, and lines without a menu."""
    text = words_in(page().layout())
    assert view.EXPLANATION in text
    for words in (
        "Not explained",
        "Income",
        "Gift for",
        "Sent to",
        "Transfer with K Checking",
        view.DELETED_HALF_TEXT,
        "Moved between brokerage accounts",
    ):
        assert words in text
    assert text.count(f"'type': '{view.KIND_TYPE}'") == 5


def test_income_is_stored_once_its_category_is_chosen(rows, choose) -> None:
    """Check: the first menu stores nothing and says so."""
    detail, note, is_locked = choose(view.KIND_TYPE, rows.wages, marks.INCOME)
    assert "Choose a category" in words_in(detail)
    assert "transfer" not in words_in(detail)
    assert note == "Not saved yet: choose a category."
    assert not is_locked
    assert stored(rows.wages).kind is None

    with pytest.raises(PreventUpdate):
        choose(view.DETAIL_TYPE, rows.wages, None, marks.INCOME)
    assert choose(view.DETAIL_TYPE, rows.wages, "Pay", marks.INCOME) == view.SAVED_TEXT
    assert stored(rows.wages).category == "Pay"
    # The same answer again (the page was only drawn) saves nothing.
    with pytest.raises(PreventUpdate):
        choose(view.DETAIL_TYPE, rows.wages, "Pay", marks.INCOME)


def test_a_gift_and_a_wire(rows, choose) -> None:
    """Check: whom a gift is for, and who got the money."""
    detail, note, _locked = choose(view.KIND_TYPE, rows.gift, marks.GIFT)
    household_words = "Everybody ("
    assert household_words in words_in(detail)
    assert note == "Not saved yet: choose for whom."
    assert choose(view.DETAIL_TYPE, rows.gift, "p1+p2", marks.GIFT) == view.SAVED_TEXT
    assert stored(rows.gift).gift_for == "p1+p2"
    assert choose(view.DETAIL_TYPE, rows.wire, "p2", marks.SENT) == view.SAVED_TEXT
    assert stored(rows.wire).sent_to == "p2"


def test_not_explained_takes_the_mark_away(rows, choose) -> None:
    """Check: the search for transfers runs, because the row is free again."""
    with open_connection() as connection:
        marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    detail, note, is_locked = choose(view.KIND_TYPE, rows.wages, marks.UNEXPLAINED)
    assert (detail, note, is_locked) == (None, view.SAVED_TEXT, False)
    assert stored(rows.wages).kind is None

    with open_connection() as connection:
        marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
        outside.bank_row(
            connection, rows.accounts["K Checking"], "2026-02-01", -200_000
        )
    _detail, note, is_locked = choose(view.KIND_TYPE, rows.wages, marks.UNEXPLAINED)
    assert "Transfer with K Checking" in words_in(note)
    assert is_locked


def test_a_refusal_is_said_beside_the_line(rows, choose) -> None:
    """Check: a row that became half of a transfer since the page was loaded."""
    with open_connection() as connection:
        outside.bank_row(
            connection, rows.accounts["K Checking"], "2026-02-01", -200_000
        )
        transfers.detect_transfers(connection, outside.NOW)
    said = choose(view.DETAIL_TYPE, rows.wages, "Pay", marks.INCOME)
    assert said == marks.TRANSFER_MESSAGE


def test_a_waiting_row_leads_to_the_transfers_page(rows) -> None:
    """Check: "May be a transfer", with the way to decide."""
    with open_connection() as connection:
        marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
        outside.bank_row(
            connection, rows.accounts["K Checking"], "2026-02-01", -200_000
        )
        body = page().layout()
    assert "May be a transfer. " in words_in(body)
    assert view.TRANSFERS_PATH in words_in(body)


def test_investments_says_how_many_are_not_explained(rows, choose) -> None:
    """Check: the quiet line, which goes when everything is explained."""
    assert "5 not explained" in words_in(page("investments").layout())
    choose(view.DETAIL_TYPE, rows.wages, "Pay", marks.INCOME)
    assert "4 not explained" in words_in(page("investments").layout())
    assert view.build_link(0) is None


def test_a_marked_row_in_the_list_can_only_be_read(rows, choose) -> None:
    """Check: no tick box, no field to type into, no "Delete"."""
    choose(view.DETAIL_TYPE, rows.wages, "Pay", marks.INCOME)
    with open_connection() as connection:
        filters = dataclasses.replace(Filters.for_year(2026), search="Pay")
        frame = queries.get_transactions(connection, filters)
        household = people.read_household(connection)
    (line,) = [
        row
        for row in transactions_grid.transaction_rows(frame, household)
        if row["source"] == "brokerage"
    ]
    assert line["opened_lines"] == "full_text,group,account,date,marked"
    for column in transactions_grid.transaction_grid_columns([], [], ["p1", "p2"]):
        if column.get("editable"):
            rule = column["editable"]["function"]
            assert rule.startswith(transactions_grid.NOT_FROM_BROKER)
    assert transactions_grid.NOT_FROM_BROKER in words_in(page("transactions").layout())


def test_one_person_answers_with_the_first_menu(data_page, choose) -> None:
    """Check: "Gift" and "Sent outside the app"."""
    with open_connection() as connection:
        start_people(connection, ("p1",))
        broker = add_brokerage(connection, "Funds", "p1")
        rows = [
            add_brokerage_row(connection, broker, "2026-02-01", action, cents)
            for action, cents in (("MoneyLink Deposit", 5_000), ("Wire Sent", -7_000))
        ]
    text = words_in(page().layout())
    assert view.EXPLANATION_ALONE in text
    for gone in ("Who paid", "Gift for", "Sent to", "Kira"):
        assert gone not in text
    assert "Sent outside the app" in text

    for row, kind in zip(rows, (marks.GIFT, marks.SENT), strict=True):
        assert choose(view.KIND_TYPE, row, kind) == (None, view.SAVED_TEXT, False)
    assert stored(rows[0]).gift_for == "p1"
    assert stored(rows[1]).sent_to == "p1"
    assert words_in(page().layout()).count(f"'type': '{view.DETAIL_TYPE}'") == 0
