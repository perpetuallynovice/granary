"""Tests for the Categories page's helpers (invented data only; no browser)."""

import ast
import contextlib
import datetime
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import dash
import pandas as pd
import pytest
from dash import html
from dash.exceptions import PreventUpdate

from app import database
from app.components import categories_view, category_panel
from app.database import open_connection
from finance import (
    backup,
    categories,
    category_changes,
    extra_categories,
    queries,
    records,
    rules,
    settings,
)

CATEGORIES_PAGE = (
    Path(__file__).resolve().parent.parent / "app" / "pages" / "categories.py"
)


def list_frame() -> pd.DataFrame:
    """Helper: a table shaped like `categories.list_categories`."""
    return pd.DataFrame(
        {
            "name": ["Gas", "Rent"],
            "group_name": ["Car", "Home"],
            "meaning": [None, "monthly rent"],
            "rules_using": pd.Series([1, 0], dtype="int64"),
            "rows_using": pd.Series([4, 0], dtype="int64"),
        },
        columns=["name", "group_name", "meaning", "rules_using", "rows_using"],
    )


def test_the_page_registers_under_the_data_tab() -> None:
    """Check: path /categories, name Categories, under the Data menu tab."""
    tree = ast.parse(CATEGORIES_PAGE.read_text())
    settings = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", "") == "register_page"
        ):
            for keyword in node.keywords:
                settings[keyword.arg] = ast.literal_eval(keyword.value)
    assert settings["path"] == "/categories"
    assert settings["name"] == "Categories"
    assert settings["menu_tab"] == "/data"
    assert settings["order"] == 10


def text_of(component: object) -> str:
    """Helper: everything inside a component (or a list), as one string."""
    if isinstance(component, list):
        return " ".join(text_of(part) for part in component)
    return str(component.to_plotly_json())


def test_each_group_is_one_row_with_its_categories_as_chips() -> None:
    """Check: each group is one row with its categories as chips."""
    car, home = categories_view.build_group_list(list_frame())

    assert car.children[0].children == "Car"
    assert [chip.children for chip in car.children[1].children] == ["Gas"]
    assert home.children[1].children[0].href == "/categories?open=Rent"


def test_an_opened_chip_has_a_panel_under_its_group() -> None:
    """Check: the open chip links back to close it."""
    car, panel, _home = categories_view.build_group_list(list_frame(), "Gas")

    assert car.children[1].children[0].href == "/categories"
    found: dict = {}
    _find_by_id(panel, found)
    assert found[category_panel.OPEN_NAME_ID].value == "Gas"
    assert "Used by 1 rule and 4 rows." in text_of(panel)
    # No form is open, and there is no Save or Delete button before one is.
    assert not getattr(found[category_panel.FORM_ID], "children", None)
    assert category_panel.DELETE_ID not in found


def test_an_unknown_name_opens_nothing() -> None:
    """Check: `?open=` with a name that is not listed is ignored."""
    assert len(categories_view.build_group_list(list_frame(), "Nope")) == 2


def test_an_empty_list_says_so() -> None:
    """Check: no categories give one sentence."""
    empty = pd.DataFrame(
        columns=["name", "group_name", "meaning", "rules_using", "rows_using"]
    )
    [note] = categories_view.build_group_list(empty)
    assert note.children == categories_view.NO_CATEGORIES_MESSAGE


def _find_by_id(node: object, found: dict) -> None:
    """Collect every component that has an id."""
    node_id = getattr(node, "id", None)
    if isinstance(node_id, dict):
        node_id = node_id["form"]
    if node_id is not None:
        found[node_id] = node
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            _find_by_id(child, found)
    elif children is not None and not isinstance(children, str):
        _find_by_id(children, found)


def test_the_add_form_offers_the_existing_groups_as_suggestions() -> None:
    """Check: the form has Category, Group (with a datalist), Meaning and Add."""
    form = categories_view.build_category_form(["Car", "Home"])
    found: dict = {}
    _find_by_id(form, found)
    for component_id in (
        categories_view.NAME_ID,
        categories_view.GROUP_ID,
        categories_view.MEANING_ID,
        categories_view.ADD_ID,
    ):
        assert component_id in found
    assert found[categories_view.GROUP_ID].list == category_panel.GROUP_SUGGESTIONS_ID
    options = found[category_panel.GROUP_SUGGESTIONS_ID].children
    assert [option.value for option in options] == ["Car", "Home"]


def test_the_page_makes_no_database_calls_of_its_own() -> None:
    """Check: the page only calls `finance.categories` (no SQL, no filter Store)."""
    source = CATEGORIES_PAGE.read_text()
    assert "SETTINGS_ID" not in source
    assert "categories.add_category" in source
    assert "categories.set_group" in source
    assert "categories.delete_category" in source
    assert categories.CategoryError is not None


def page_module() -> object:
    """Helper: the page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.categories"]["module"]]


def click(monkeypatch: pytest.MonkeyPatch, form: str, name: str, value: object = 1):
    """Helper: click a link of the panel; gives the form it opens."""
    page = page_module()
    clicked = SimpleNamespace(triggered_id={"form": form}, triggered=[{"value": value}])
    monkeypatch.setattr(page, "ctx", clicked)
    return page.open_form([value], name)


def test_add_move_describe_and_delete_a_category(data_page: object) -> None:
    """Check: through the page's callbacks."""
    page = page_module()

    _message, rows, name, _meaning = page.add_category_from_form(1, "Toys", "Fun", "")
    assert name == ""
    assert "Toys" in text_of(rows)

    message, rows = page.save_group(1, "Toys", "Play")
    assert category_panel.CATEGORY_SAVED_MESSAGE in text_of(message)
    assert "Play" in text_of(rows)
    _message, rows = page.save_meaning(1, "Toys", "games")
    assert "games" in text_of(rows)

    message, rows = page.save_group(1, "Toys", "  ")
    assert "enter a group" in text_of(message)
    assert rows is dash.no_update

    message, rows = page.delete_open_category(1, "Toys")
    assert category_panel.CATEGORY_DELETED_MESSAGE in text_of(message)
    assert "Toys" not in text_of(rows)


@pytest.fixture
def two_groups(data_page: object) -> None:
    """Toys and Games in Hobbies, Cinema in Fun, on the page's own database."""
    with open_connection() as connection:
        for name, group in (("Toys", "Hobbies"), ("Games", "Hobbies")):
            categories.add_category(connection, name, group, f"about {name}")
        categories.add_category(connection, "Cinema", "Fun")


def test_one_form_opens_at_a_time(two_groups, monkeypatch) -> None:
    """Check: each link gives its own form, filled in; Cancel closes it."""
    boxes = {
        category_panel.RENAME: (category_panel.NAME_BOX_ID, "Toys"),
        category_panel.MOVE: (category_panel.GROUP_BOX_ID, "Hobbies"),
        category_panel.MEANING: (category_panel.MEANING_BOX_ID, "about Toys"),
        category_panel.RENAME_GROUP: (category_panel.GROUP_NAME_BOX_ID, "Hobbies"),
    }
    for form, (box_id, value) in boxes.items():
        found: dict = {}
        _find_by_id(click(monkeypatch, form, "Toys"), found)
        assert found[box_id].value == value
        others = {box for box, _value in boxes.values()} - {box_id}
        assert not others & set(found)
    assert click(monkeypatch, category_panel.CLOSED, "Toys") is None
    assert click(monkeypatch, category_panel.RENAME, "Gone") is None
    with pytest.raises(PreventUpdate):
        click(monkeypatch, category_panel.RENAME, "Toys", value=None)


def test_rename_opens_the_new_name(two_groups) -> None:
    """Check: on the page; a taken name points to Merge and changes nothing."""
    page = page_module()
    message, rows = page.save_name(1, "Toys", " Models ")
    assert category_panel.CATEGORY_SAVED_MESSAGE in text_of(message)
    found: dict = {}
    _find_by_id(html.Div(rows), found)
    assert found[category_panel.OPEN_NAME_ID].value == "Models"

    message, rows = page.save_name(1, "Models", "games")
    assert "'Games' is already in the list. Use Merge" in message.children
    assert rows is dash.no_update


def test_a_group_is_renamed_or_joined_after_a_question(two_groups) -> None:
    """Check: a group is renamed or joined after a question."""
    page = page_module()
    _message, rows, question = page.save_group_name(1, "Toys", "Hobbies", "Leisure")
    assert question is None
    assert "Leisure" in text_of(rows)

    with open_connection() as connection:
        assert categories.group_names(connection) == ["Fun", "Leisure"]

    message, rows, question = page.save_group_name(1, "Toys", "Leisure", "fun")
    assert (message, rows) == (None, dash.no_update)
    expected = "'Fun' already exists. Put the 2 categories of 'Leisure' in it?"
    assert question.children[0].children == expected
    with open_connection() as connection:
        assert categories.group_names(connection) == ["Fun", "Leisure"]

    page.join_groups(1, "Toys", "Leisure", "Fun")
    with open_connection() as connection:
        assert categories.group_names(connection) == ["Fun"]


def test_the_delete_form_asks_or_says_why_not(two_groups, monkeypatch) -> None:
    """Check: a delete that is refused after all stores nothing."""
    form = click(monkeypatch, category_panel.DELETE_FORM, "Toys")
    assert "Delete 'Toys'? Nothing uses it." in text_of(form)
    with open_connection() as connection:
        rules.add_rule(connection, "SHOP", "Toys")
    form = click(monkeypatch, category_panel.DELETE_FORM, "Toys")
    found: dict = {}
    _find_by_id(form, found)
    assert "used by 1 rule. Merge it into another" in text_of(form)
    assert category_panel.DELETE_ID not in found
    message, rows = page_module().delete_open_category(1, "Toys")
    assert "Can't delete 'Toys'" in message.children
    assert rows is dash.no_update


@pytest.fixture
def rows_to_merge(two_groups) -> int:
    """Two charges and a refund-like row under Toys, one charge under Games."""
    with open_connection() as connection:
        account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
        for month, cents, name in (
            (1, -1099, "Toys"),
            (3, -2001, "Toys"),
            (3, 500, "Toys"),
            (4, -700, "Games"),
        ):
            row_id = records.add_transaction(
                connection, account, datetime.date(2026, month, 5), cents, "USD", "SHOP"
            )
            records.save_correction(connection, row_id, None, "category", name)
        rules.add_rule(connection, "OTHER SHOP", "Toys")
        return account


def backups_made() -> list[Path]:
    """Helper: the copies in the backups folder of the page's own database."""
    return sorted((database._database_path.parent / "backups").glob("*.db"))


def test_the_merge_form_warns_first(two_groups, rows_to_merge, monkeypatch) -> None:
    """Check: the numbers; Cancel and leaving store nothing."""
    page = page_module()
    found: dict = {}
    _find_by_id(click(monkeypatch, category_panel.MERGE, "Toys"), found)
    assert found[category_panel.MERGE_TARGET_ID].options == ["Cinema", "Games"]

    warning = page.show_merge_warning("Games", "Toys")
    lines = [part.children for part in warning.children if isinstance(part, html.P)]
    assert lines == [
        "This moves 3 transactions (Jan 2026 to Mar 2026) and 1 rule to 'Games'.",
        category_panel.SAME_TOTALS_TEXT,
        category_panel.FINAL_TEXT,
    ]
    found = {}
    _find_by_id(warning, found)
    assert found[category_panel.MERGE_CONFIRMED_ID].value == "Games"
    assert category_panel.CLOSED in found
    assert page.show_merge_warning(None, "Toys") is None
    assert "not in the list" in page.show_merge_warning("Gone", "Toys").children
    with open_connection() as connection:
        assert categories.is_listed(connection, "Toys")
    assert backups_made() == []


def test_the_warning_names_the_refund_change(rows_to_merge) -> None:
    """Check: income and spending per currency."""
    with open_connection() as connection:
        settings.set_refund_categories(connection, ["Games"])
        preview = category_changes.preview_merge(connection, "Toys", "Games")
    lines = category_panel.merge_warning_lines("Games", preview)
    assert lines == [
        "This moves 3 transactions (Jan 2026 to Mar 2026) and 1 rule to 'Games'.",
        "Money in under 'Toys' becomes a refund.",
        "Income goes down by 5.00 USD and spending goes down by 5.00 USD.",
        category_panel.FINAL_TEXT,
    ]


def test_the_warning_counts_the_targets_own_rows_when_they_change(
    rows_to_merge,
) -> None:
    """Check: the target becomes a refund, so its money in changes as well."""
    with open_connection() as connection:
        row_id = records.add_transaction(
            connection, rows_to_merge, datetime.date(2026, 6, 5), 900, "USD", "BACK"
        )
        records.save_correction(connection, row_id, None, "category", "Games")
        settings.set_refund_categories(connection, ["Toys"])
        preview = category_changes.preview_merge(connection, "Toys", "Games")
    assert category_panel.merge_warning_lines("Games", preview)[:3] == [
        "This changes 4 transactions (Jan 2026 to Jun 2026) and 1 rule,"
        " counting those already in 'Games'.",
        "Money in under 'Games' becomes a refund.",
        "Income goes down by 9.00 USD and spending goes down by 9.00 USD.",
    ]


def test_merging_makes_a_backup_and_opens_the_other(rows_to_merge) -> None:
    """Check: that the backup still holds the category."""
    message, rows = page_module().merge_open_category(1, "Toys", "Games")
    assert message.children == "Merged 'Toys' into 'Games'."
    found: dict = {}
    _find_by_id(html.Div(rows), found)
    assert found[category_panel.OPEN_NAME_ID].value == "Games"
    [copy] = backups_made()
    assert copy.stem.endswith("before-merge")
    with contextlib.closing(sqlite3.connect(copy)) as connection:
        names = {row[0] for row in connection.execute("SELECT name FROM categories")}
    assert "Toys" in names
    with open_connection() as connection:
        assert not categories.is_listed(connection, "Toys")


@pytest.mark.parametrize(
    "error", [backup.BackupError("no"), sqlite3.OperationalError("busy"), OSError(28)]
)
def test_without_a_backup_nothing_is_merged(rows_to_merge, monkeypatch, error) -> None:
    """Check: a failed backup stops the merge."""

    def fail(*_arguments: object, **_named: object) -> None:
        raise error

    monkeypatch.setattr(backup, "back_up", fail)
    message, rows = page_module().merge_open_category(1, "Toys", "Games")
    assert message.children == category_panel.BACKUP_FAILED_MESSAGE
    assert rows is dash.no_update
    with open_connection() as connection:
        assert categories.is_listed(connection, "Toys")


def test_a_locked_database_is_reported(two_groups, monkeypatch) -> None:
    """Check: a database error gives a plain message, never a broken page."""

    def fail(*_arguments: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(category_changes, "rename_category", fail)
    message, rows = page_module().save_name(1, "Toys", "Models")
    assert message.children == category_panel.SAVE_FAILED_MESSAGE
    assert rows is dash.no_update


def test_buttons_drawn_without_a_click_change_nothing(data_page: object) -> None:
    """Check: Dash also calls a callback when its button first appears."""
    page = page_module()

    assert page.add_category_from_form(None, "A", "B", "") == (dash.no_update,) * 4
    for callback, boxes in (
        (page.save_name, ("B",)),
        (page.save_group, ("B",)),
        (page.save_meaning, ("B",)),
        (page.delete_open_category, ()),
        (page.save_group_name, ("B", "C")),
        (page.join_groups, ("B", "C")),
        (page.merge_open_category, ("B",)),
    ):
        with pytest.raises(PreventUpdate):
            callback(None, "A", *boxes)


def test_the_amount_line_shows_only_with_an_extra_amount(rows_to_merge) -> None:
    """Check: the two amounts apart; no extra rows, no line."""
    page = page_module()
    today = datetime.date.today()
    with open_connection() as connection:
        row_id = records.add_transaction(
            connection, rows_to_merge, today, -41230, "USD", "CLUB"
        )
        extra_categories.save_categories(
            connection, row_id, None, "Cinema", ["Toys"], keep_primary=False
        )
        assert "Last 12 months" not in text_of(page._group_list(connection, "Cinema"))
        shown = text_of(page._group_list(connection, "Toys"))
    assert "412.30" in shown and "Also from other categories" in shown


def amounts_of(**changed: object) -> queries.CategoryAmounts:
    """Helper: amounts with an extra row, and everything not named at zero."""
    values = {
        "currency": "USD",
        "spent_cents": 0,
        "extra_spent_cents": 0,
        "earned_cents": 0,
        "extra_earned_cents": 0,
        "rows_left_out": 0,
        "has_extra_rows": True,
    }
    return queries.CategoryAmounts(**{**values, **changed})


def test_the_words_of_the_amount_line() -> None:
    """Check: each kind of money is named; money in only when there is any."""

    def words(amounts: queries.CategoryAmounts) -> str:
        """The line with ordinary spaces."""
        text = category_panel.amounts_text(amounts)
        return text.replace(category_panel.NO_BREAK_SPACE, " ")

    assert words(amounts_of(has_extra_rows=False, spent_cents=5)) == ""
    assert words(amounts_of(spent_cents=1299, extra_spent_cents=41230)) == (
        "Last 12 months: 12.99 USD. Also from other categories: 412.30 USD."
    )
    assert words(amounts_of(extra_earned_cents=700)) == (
        "Money in, last 12 months: 0.00 USD. Also from other categories: 7.00 USD."
    )
    assert words(amounts_of(extra_spent_cents=100, rows_left_out=2)) == (
        "Last 12 months: 0.00 USD. Also from other categories: 1.00 USD."
        " 2 rows have no exchange rate."
    )
