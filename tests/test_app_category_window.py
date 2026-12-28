"""Tests for the Categories window, through the pages' callbacks.

No browser: a test calls a page's function with what the browser would send. All
data is invented.
"""

import sys
from dataclasses import asdict
from types import SimpleNamespace

import dash
import pytest
from conftest import TEST_DATE, effective_row, seed_test_categories
from dash.exceptions import PreventUpdate

from app.components import category_window, grid
from app.components.filter_bar import default_settings
from app.components.review_view import ReviewView
from app.database import open_connection
from finance import extra_categories, records, rules
from finance.categories import ADD_ANOTHER_LABEL

SETTINGS = default_settings([TEST_DATE.year], TEST_DATE)
# What the Review page sends along: what its address asks for, and the tab's code.
REVIEW_STATE = (asdict(ReviewView()), "invented tab")
PAGES = {
    category_window.TRANSACTIONS: ("pages.transactions", "category"),
    category_window.REVIEW: ("pages.review", "chosen_category"),
}


@pytest.fixture
def row_id(data_page: object) -> int:
    """One waiting row on the pages' own database: a review rule names it "misc"."""
    with open_connection() as connection:
        seed_test_categories(connection)
        account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
        rules.add_rule(connection, "NETFLIX", "misc", needs_review=True)
        return records.add_transaction(
            connection, account, TEST_DATE, -1799, "USD", "NETFLIX"
        )


def page_module(page: str) -> object:
    """Helper: a page file, as Dash imported it."""
    return sys.modules[dash.page_registry[PAGES[page][0]]["module"]]


def chosen(page: str, transaction_id: int, value: str = ADD_ANOTHER_LABEL) -> list:
    """Helper: what the grid sends when this is picked in the Category cell."""
    data = {
        "row_key": str(transaction_id),
        "transaction_id": transaction_id,
        "split_id": None,
        "description": "NETFLIX",
        PAGES[page][1]: value,
    }
    return [{"colId": PAGES[page][1], "oldValue": "misc", "value": value, "data": data}]


def press(
    monkeypatch: pytest.MonkeyPatch,
    page: str,
    transaction_id: int,
    primary: str | None,
    extras: list[str] | None,
    button: str = category_window.SAVE,
) -> tuple:
    """Helper: press a button of the window, with these choices in its boxes."""
    module = page_module(page)
    pressed = SimpleNamespace(triggered_id=category_window.part_id(page, button))
    monkeypatch.setattr(module, "ctx", pressed)
    changes = chosen(page, transaction_id)
    last = REVIEW_STATE
    if page == category_window.TRANSACTIONS:
        last = (SETTINGS, None, "all", None, None)
    return module.save_category_window(1, None, changes, primary, extras, *last)


def stored(transaction_id: int) -> dict:
    """Helper: the row as the view gives it now."""
    with open_connection() as connection:
        return effective_row(connection, transaction_id)


def parts(content: list, page: str) -> dict:
    """Helper: the window's parts that have an id, by the last word of the id."""
    found = {}

    def look(node: object) -> None:
        """Collect a component and everything inside it."""
        if isinstance(node, list | tuple):
            for child in node:
                look(child)
            return
        node_id = getattr(node, "id", None)
        if isinstance(node_id, str):
            found[node_id.removeprefix(f"{page}-categories-")] = node
        # Not `children or []`: Dash counts a component without children as empty, so a
        # lone box inside a wrapper would be skipped.
        children = getattr(node, "children", None)
        if children is not None:
            look(children)

    look(content)
    return found


@pytest.mark.parametrize("page", PAGES)
def test_add_another_opens_the_window_and_saves_nothing(row_id: int, page: str) -> None:
    """Check: the window holds the row's categories; the command is never stored."""
    module = page_module(page)
    is_open, content = module.open_category_window(chosen(page, row_id))

    assert is_open
    found = parts(content, page)
    assert (found["main"].value, found["also"].value) == ("misc", [])
    assert "transfer" not in found["also"].options
    assert "d-none" in found["use-rule"].className
    text = str(content[0].children[0].children)
    assert text == "NETFLIX · -17.99 USD · 1 Oct 2026"

    # The page's ordinary save sees the same event, and must leave the row alone.
    if page == category_window.TRANSACTIONS:
        update, messages, _all = module.save_cell_edit(
            chosen(page, row_id), SETTINGS, None, "all", None
        )
        assert update["update"][0]["category"] == "misc"
        assert messages == []
    else:
        with pytest.raises(PreventUpdate):
            module.save_choice(chosen(page, row_id), *REVIEW_STATE)
    assert stored(row_id)["category_source"] == "rule"


@pytest.mark.parametrize("page", PAGES)
def test_another_edit_or_a_missing_row_opens_nothing(row_id: int, page: str) -> None:
    """Check: only the command opens it, and a row that is gone opens nothing."""
    module = page_module(page)
    for changes in (None, [], chosen(page, row_id, "gifts"), chosen(page, 999)):
        with pytest.raises(PreventUpdate):
            module.open_category_window(changes)


def test_saving_on_transactions_keeps_the_rule_as_decider(
    row_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the row shows both, and the reloaded grid carries the "+1"."""
    is_open, message, rows = press(
        monkeypatch, category_window.TRANSACTIONS, row_id, "misc", ["gifts"]
    )
    assert (is_open, message) == (False, None)
    [row] = rows
    assert (row["category"], row[grid.EXTRAS_COUNT_FIELD]) == ("misc", 1)
    assert row[grid.EXTRAS_NOTE_FIELD] == "Also: gifts"
    assert stored(row_id)["category_source"] == "rule"


def test_saving_on_review_is_the_decision(
    row_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: both are stored and the row leaves the Waiting list."""
    is_open, _message, _heading, _own, rows, *_rest = press(
        monkeypatch, category_window.REVIEW, row_id, "misc", ["gifts"]
    )
    assert (is_open, rows) == (False, [])
    row = stored(row_id)
    assert (row["category"], row["category_source"]) == ("misc", "hand")
    assert row["extra_categories"] == '["gifts"]'


@pytest.mark.parametrize("page", PAGES)
def test_a_refusal_stays_in_the_window(
    row_id: int, page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no main category; the window stays open and says so."""
    is_open, message, *rest = press(monkeypatch, page, row_id, None, ["gifts"])
    assert is_open
    assert extra_categories.CHOOSE_MAIN_MESSAGE in str(message)
    assert all(part is dash.no_update for part in rest)
    assert stored(row_id)["extra_categories"] == "[]"


@pytest.mark.parametrize("page", PAGES)
def test_use_the_rules_again(
    row_id: int, page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: offered only on a hand list, and it takes that list back."""
    press(monkeypatch, category_window.TRANSACTIONS, row_id, "misc", ["gifts"])
    _open, content = page_module(page).open_category_window(chosen(page, row_id))
    assert "d-none" not in (parts(content, page)["use-rule"].className or "")
    assert category_window.BY_HAND_TEXT in str(content[0])

    is_open, *_rest = press(
        monkeypatch, page, row_id, "misc", ["gifts"], category_window.USE_RULE
    )
    assert not is_open
    row = stored(row_id)
    assert (row["extra_categories"], row["category_source"]) == ("[]", "rule")


@pytest.mark.parametrize("page", PAGES)
def test_a_transfer_shows_only_the_reason(row_id: int, page: str) -> None:
    """Check: no Save button, and the boxes are hidden."""
    with open_connection() as connection:
        records.set_override(connection, row_id, category="transfer")
    _open, content = page_module(page).open_category_window(chosen(page, row_id))
    found = parts(content, page)
    assert extra_categories.TRANSFER_REFUSAL in str(content[0])
    assert "d-none" in found["save"].className
    assert found["cancel"].children == "Close"


@pytest.mark.parametrize("page", PAGES)
def test_buttons_drawn_without_a_click_do_nothing(row_id: int, page: str) -> None:
    """Check: Dash also calls a callback when its button first appears."""
    module = page_module(page)
    last = REVIEW_STATE if page == category_window.REVIEW else (SETTINGS, None, "all")
    if page == category_window.TRANSACTIONS:
        last = (*last, None)
    with pytest.raises(PreventUpdate):
        module.save_category_window(
            None, None, chosen(page, row_id), "misc", ["gifts"], *last
        )
    with pytest.raises(PreventUpdate):
        module.cancel_category_window(None)
    assert module.cancel_category_window(1) is False


# --- The window on the Rules page --------------------------------------------------


@pytest.fixture
def rule_id(data_page: object) -> int:
    """One rule on the pages' own database, with one extra."""
    with open_connection() as connection:
        seed_test_categories(connection)
        return rules.add_rule(connection, "GYM", "misc", note="club", extras=["gifts"])


def rules_module() -> object:
    """Helper: the Rules page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.rules"]["module"]]


def rule_change(rule_id: int, value: str = ADD_ANOTHER_LABEL) -> list:
    """Helper: what the Rules grid sends when this is picked as a category."""
    data = {
        "row_key": str(rule_id),
        "rule_id": rule_id,
        "pattern": "GYM",
        "category": value,
        "account_name": "All accounts",
        "place_name": "Anywhere",
        "needs_review": False,
        "note": "club",
        "direction": "Both",
    }
    return [{"colId": "category", "oldValue": "misc", "value": value, "data": data}]


def test_the_window_on_the_rules_page(rule_id: int) -> None:
    """Check: opens with the rule's categories, saves both, and the "+1" follows."""
    page = rules_module()
    message, rows = page.save_rule_edit(rule_change(rule_id))
    assert (message, rows[0]["category"]) == ("", "misc")

    is_open, content = page.open_category_window(rule_change(rule_id))
    found = parts(content, category_window.RULES)
    assert is_open
    assert (found["main"].value, found["also"].value) == ("misc", ["gifts"])
    assert "d-none" in found["use-rule"].className

    result = page.save_category_window(1, rule_change(rule_id), "misc", ["x", "gifts"])
    is_open, _message, [row] = result
    assert not is_open
    assert row[grid.EXTRAS_NOTE_FIELD] == "Also: x, gifts"

    is_open, message, rows = page.save_category_window(
        1, rule_change(rule_id), None, ["x"]
    )
    assert is_open and rows is dash.no_update
    assert rules.EMPTY_CATEGORY_MESSAGE in str(message)


def test_an_ordinary_rule_edit_keeps_or_swaps_its_extras(rule_id: int) -> None:
    """Check: the drop-down in the grid, with a new category and with an extra."""
    page = rules_module()
    _message, [row] = page.save_rule_edit(rule_change(rule_id, "x"))
    assert (row["category"], row[grid.EXTRAS_NOTE_FIELD]) == ("x", "Also: gifts")
    _message, [row] = page.save_rule_edit(rule_change(rule_id, "gifts"))
    assert (row["category"], row[grid.EXTRAS_NOTE_FIELD]) == ("gifts", "Also: x")


def test_the_add_form_saves_extras(rule_id: int) -> None:
    """Check: with extras, and without ever unfolding the box."""
    page = rules_module()
    form = ("All accounts", "Anywhere", "Both", False, "")
    added = page.add_rule_from_form(1, "POOL", "misc", *form, ["gifts", "x"])
    assert added[2:] == ("", "", [])
    page.add_rule_from_form(1, "SAUNA", "misc", *form, None)
    with open_connection() as connection:
        frame = rules.list_rules(connection, page.ALL_ROWS)
    stored_lists = dict(zip(frame["pattern"], frame["extra_categories"], strict=True))
    assert stored_lists["POOL"] == '["gifts","x"]'
    assert stored_lists["SAUNA"] == "[]"


def test_a_transfer_rule_and_a_missing_rule(rule_id: int) -> None:
    """Check: the reason only, and nothing for a rule that is gone."""
    page = rules_module()
    with open_connection() as connection:
        rules.set_rule_categories(connection, rule_id, "transfer", [])
    _open, content = page.open_category_window(rule_change(rule_id))
    assert category_window.TRANSFER_RULE_REFUSAL in str(content[0])
    with pytest.raises(PreventUpdate):
        page.open_category_window(rule_change(999))
    with pytest.raises(PreventUpdate):
        page.save_category_window(None, rule_change(rule_id), "misc", [])
    assert page.cancel_category_window(1) is False
