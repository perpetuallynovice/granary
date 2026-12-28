"""Tests for the Rules page helpers (invented data only; no browser)."""

import ast
import datetime
import sqlite3
import sys
from pathlib import Path

import dash
import pandas as pd
import pytest

from app.components import rules_view
from app.components.rules_view import (
    account_choices,
    account_id_for_name,
    place_choices,
    place_id_for_name,
    rule_rows,
)
from finance import places, records, rules

RULES_PAGE = Path(__file__).resolve().parent.parent / "app" / "pages" / "rules.py"


def accounts_frame() -> pd.DataFrame:
    """Helper: a small accounts table."""
    return pd.DataFrame({"account_id": [4, 9], "name": ["K Card", "L Card"]})


def test_rule_rows_gives_plain_values() -> None:
    """Check: one dict per rule, plain Python values, with a row key."""
    frame = pd.DataFrame(
        {
            "rule_id": pd.Series([3], dtype="int64"),
            "pattern": ["UBER"],
            "category": ["transport"],
            "category_group": ["Test travel"],
            "needs_review": pd.Series([True], dtype="bool"),
            "note": ["a note"],
            "account_id": pd.Series([pd.NA], dtype="Int64"),
            "account_name": ["All accounts"],
            "place_id": pd.Series([pd.NA], dtype="Int64"),
            "place_name": ["Anywhere"],
            "rows_decided": pd.Series([2], dtype="int64"),
            "direction": ["Both"],
            "extra_categories": ['["gifts"]'],
        },
        columns=rules.RULE_COLUMNS,
    )
    rows = rule_rows(frame)
    assert rows == [
        {
            "rule_id": 3,
            "pattern": "UBER",
            "category": "transport",
            "category_group": "Test travel",
            "needs_review": True,
            "note": "a note",
            "account_id": None,
            "account_name": "All accounts",
            "place_id": None,
            "place_name": "Anywhere",
            "rows_decided": 2,
            "direction": "Both",
            "row_key": "3",
            "extra_categories": '["gifts"]',
            "extras_count": 1,
            "extras_note": "Also: gifts",
        }
    ]
    assert type(rows[0]["rule_id"]) is int


def test_no_rules_gives_no_rows() -> None:
    """Check: an empty table gives an empty list."""
    empty = pd.DataFrame(columns=rules.RULE_COLUMNS)
    assert rule_rows(empty) == []


def test_account_choices_start_with_all_accounts() -> None:
    """Check: 'All accounts' comes first, then the names in order."""
    assert account_choices(accounts_frame()) == ["All accounts", "K Card", "L Card"]


def test_account_id_for_name() -> None:
    """Check: names map to ids; All accounts is None; unknown names fail."""
    frame = accounts_frame()
    assert account_id_for_name("All accounts", frame) is None
    assert account_id_for_name("L Card", frame) == 9
    with pytest.raises(ValueError):
        account_id_for_name("Nobody", frame)


def test_the_grid_has_the_documented_columns() -> None:
    """Check: the columns, which are editable, and the Category choices."""
    columns = rules_view.rules_grid_columns(accounts_frame(), place_rows(), ["food"])
    assert [column["headerName"] for column in columns] == [
        "Text",
        "Category",
        "Group",
        "Review",
        "Note",
        "Account",
        "Place",
        "Money",
        "Rows decided",
    ]
    by_name = {column["headerName"]: column for column in columns}
    assert by_name["Category"]["cellEditorParams"]["values"] == [
        "food",
        "+ add another",
    ]
    assert by_name["Review"]["cellDataType"] == "boolean"
    assert by_name["Review"]["editable"] is True
    assert by_name["Note"]["editable"] is True
    assert not by_name["Group"].get("editable")
    assert not by_name["Rows decided"].get("editable")


def place_rows() -> list[dict]:
    """Helper: two places shaped like the rows of `places.list_places`."""
    return [
        {"place_id": 5, "name": "Auckland"},
        {"place_id": 2, "name": "New Zealand"},
    ]


def test_place_choices_start_with_anywhere() -> None:
    """Check: 'Anywhere' comes first, then the place names in order."""
    assert place_choices(place_rows()) == ["Anywhere", "Auckland", "New Zealand"]
    assert place_choices([]) == ["Anywhere"]


def test_place_id_for_name() -> None:
    """Check: names map to ids; Anywhere is None; a vanished place fails."""
    assert place_id_for_name("Anywhere", place_rows()) is None
    assert place_id_for_name("New Zealand", place_rows()) == 2
    with pytest.raises(ValueError):
        place_id_for_name("Atlantis", place_rows())


def test_the_place_drop_down_defaults_to_anywhere_and_lists_places() -> None:
    """Check: the grid's Place column offers Anywhere plus every place."""
    columns = rules_view.rules_grid_columns(accounts_frame(), place_rows())
    place_column = next(c for c in columns if c["field"] == "place_name")
    assert place_column["cellEditorParams"]["values"] == [
        "Anywhere",
        "Auckland",
        "New Zealand",
    ]
    assert place_column.get("editable")


def test_the_form_has_a_place_drop_down_set_to_anywhere() -> None:
    """Check: the add form carries a Place select whose default is Anywhere."""
    form = rules_view.build_rule_form(["food"], accounts_frame(), place_rows())
    found = []

    def walk(node: object) -> None:
        if getattr(node, "id", None) == rules_view.PLACE_ID:
            found.append(node)
        children = getattr(node, "children", None)
        if isinstance(children, list):
            for child in children:
                walk(child)
        elif children is not None:
            walk(children)

    walk(form)
    assert len(found) == 1
    assert found[0].value == "Anywhere"
    assert [option["value"] for option in found[0].options] == [
        "Anywhere",
        "Auckland",
        "New Zealand",
    ]


def test_the_rules_page_passes_place_id_at_both_save_points() -> None:
    """Check: add_rule and update_rule are each called with a place argument."""
    tree = ast.parse(RULES_PAGE.read_text())
    calls = {
        node.func.attr: node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("add_rule", "update_rule")
    }
    assert set(calls) == {"add_rule", "update_rule"}
    # add_rule(connection, pattern, category, account_id, place_id): 5 arguments.
    assert len(calls["add_rule"].args) == 5
    # update_rule(connection, rule_id, pattern, category, account_id, place_id): 6.
    assert len(calls["update_rule"].args) == 6


def test_a_saved_place_rule_reaches_the_grid(connection) -> None:
    """Check: a place rule added with a drop-down name shows that name in the rows."""
    new_zealand = places.add_place(connection, "New Zealand", -41.0, 174.0)
    rule_place = place_id_for_name("New Zealand", places.list_places(connection))
    assert rule_place == new_zealand
    rules.add_rule(connection, "UBER", "transport", None, rule_place)

    frame = rules.list_rules(connection, rules.queries.Filters.for_year(2025))

    assert rule_rows(frame)[0]["place_name"] == "New Zealand"


def test_the_add_form_has_a_category_drop_down_review_and_note() -> None:
    """Check: the form offers the categories, a Review tick box, and a Note box."""
    form = rules_view.build_rule_form(
        ["food", "transfer"], accounts_frame(), place_rows()
    )
    found = {}

    def walk(node: object) -> None:
        node_id = getattr(node, "id", None)
        if node_id is not None:
            found[node_id] = node
        children = getattr(node, "children", None)
        if isinstance(children, (list, tuple)):
            for child in children:
                walk(child)
        elif children is not None and not isinstance(children, str):
            walk(children)

    walk(form)
    category = found[rules_view.CATEGORY_ID]
    assert [option["value"] for option in category.options] == ["food", "transfer"]
    assert found[rules_view.REVIEW_ID].value is False
    assert rules_view.NOTE_ID in found


def test_the_rules_page_explains_whole_words_and_longest_text() -> None:
    """Check: the intro text mentions whole-word matching and longest text wins."""
    source = RULES_PAGE.read_text()
    assert "whole words" in source
    assert "longest text wins" in source


def test_the_money_column_offers_both_in_and_out() -> None:
    """The Money drop-down is Both / In / Out and is editable."""
    columns = rules_view.rules_grid_columns(accounts_frame(), place_rows(), ["food"])
    money = {column["headerName"]: column for column in columns}["Money"]
    assert money["cellEditorParams"]["values"] == ["Both", "In", "Out"]
    assert money["editable"] is True


def test_the_add_form_has_a_money_choice_that_starts_on_both() -> None:
    """The add-rule form's Money box starts on Both."""
    form = rules_view.build_rule_form(["food"], accounts_frame(), place_rows())
    found = []

    def walk(component) -> None:
        if getattr(component, "id", None) == rules_view.DIRECTION_ID:
            found.append(component)
        children = getattr(component, "children", None)
        if isinstance(children, list):
            for child in children:
                walk(child)
        elif children is not None:
            walk(children)

    walk(form)
    assert len(found) == 1
    assert found[0].value == "Both"
    assert [option["value"] for option in found[0].options] == ["Both", "In", "Out"]


def test_rule_counts_cover_every_date_and_person(
    dash_app: object, connection: sqlite3.Connection
) -> None:
    """Check: the Rules page has no date bar, so nothing may narrow its counts."""
    rules_page = sys.modules[dash.page_registry["pages.rules"]["module"]]
    for owner, day in [
        ("p1", datetime.date(2019, 3, 1)),
        ("p2", datetime.date.today()),
    ]:
        account = records.add_account(
            connection, f"{owner} Card", "Test Bank", owner, "USD"
        )
        records.add_transaction(connection, account, day, -500, "USD", "TEST CAB")
    rules.add_rule(connection, "TEST CAB", "groceries")

    rows = rules_page._current_rule_rows(connection)

    assert [row["rows_decided"] for row in rows] == [2]


def test_the_add_form_sits_behind_add_a_rule(data_page: object) -> None:
    """Check: the form is folded; the table is not."""
    page = sys.modules[dash.page_registry["pages.rules"]["module"]]

    layout = page.layout()

    heading = layout.children[0]
    [fold] = [part for part in heading.children if type(part).__name__ == "Details"]
    assert fold.children[0].children == "Add a rule"
    assert rules_view.PATTERN_ID in str(fold.to_plotly_json())
    assert rules_view.GRID_ID not in str(fold.to_plotly_json())
