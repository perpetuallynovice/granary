"""Tests for the category list (invented data only)."""

import datetime

import pytest
from conftest import clear_categories, effective_row, insert_remembered

from finance import (
    categories,
    extra_categories,
    map_corrections,
    records,
    rules,
    splits,
)


@pytest.fixture
def empty_list(connection):
    """The connection with the seeded test category list removed."""
    clear_categories(connection)
    return connection


def test_add_category_stores_name_group_and_meaning(empty_list) -> None:
    """Check: a new category keeps its group and its meaning (both trimmed)."""
    categories.add_category(empty_list, " Fun ", " Play ", " things for fun ")
    row = empty_list.execute("SELECT * FROM categories").fetchone()
    assert tuple(row) == ("Fun", "Play", "things for fun")


def test_add_category_without_a_meaning_stores_none(empty_list) -> None:
    """Check: a blank meaning is stored as NULL, not as empty text."""
    categories.add_category(empty_list, "Fun", "Play", "   ")
    meaning = empty_list.execute("SELECT meaning FROM categories").fetchone()[0]
    assert meaning is None


@pytest.mark.parametrize(
    ("name", "group", "fragment"),
    [
        ("Fun", "Play", "already in the list"),
        ("fun", "Play", "already in the list"),
        ("transfer", "Play", "built in"),
        ("Uncategorized", "Play", "built in"),
        ("", "Play", "enter a name"),
        ("   ", "Play", "enter a name"),
        ("Games", "", "enter a group"),
        ("Games", "  ", "enter a group"),
        ("Games", "transfer", "built-in heading"),
        ("Games", "No group", "built-in heading"),
        ("+ Add another", "Play", "choice in the drop-downs"),
    ],
)
def test_add_category_refuses_bad_input_and_stores_nothing(
    empty_list, name: str, group: str, fragment: str
) -> None:
    """Check: each refusal is a CategoryError that says why; the list is unchanged."""
    categories.add_category(empty_list, "Fun", "Play")
    with pytest.raises(categories.CategoryError, match=fragment):
        categories.add_category(empty_list, name, group)
    assert categories.category_names(empty_list) == {"Fun"}


def test_names_and_is_listed(empty_list) -> None:
    """Check: category_names and is_listed read the list (exact capitals)."""
    categories.add_category(empty_list, "Fun", "Play")
    categories.add_category(empty_list, "Rent", "Home")
    assert categories.category_names(empty_list) == {"Fun", "Rent"}
    assert categories.is_listed(empty_list, "Fun")
    assert not categories.is_listed(empty_list, "fun")
    assert not categories.is_listed(empty_list, "transfer")


def test_group_names_are_distinct_and_sorted(empty_list) -> None:
    """Check: each group appears once, in alphabetical order."""
    categories.add_category(empty_list, "Rent", "Home")
    categories.add_category(empty_list, "Fun", "play")
    categories.add_category(empty_list, "Gas", "Car")
    categories.add_category(empty_list, "Repairs", "Home")
    assert categories.group_names(empty_list) == ["Car", "Home", "play"]


def test_choices_are_ordered_by_group_then_name(empty_list) -> None:
    """Check: choices follow group then name; special names come last on request."""
    categories.add_category(empty_list, "Rent", "Home")
    categories.add_category(empty_list, "Fun", "Play")
    categories.add_category(empty_list, "Gas", "Car")
    categories.add_category(empty_list, "Repairs", "Home")
    plain = categories.category_choices(empty_list, include_special=False)
    assert plain == ["Gas", "Rent", "Repairs", "Fun"]
    with_special = categories.category_choices(empty_list)
    assert with_special == [*plain, "transfer", "uncategorized"]


def test_unlisted_message_names_the_category() -> None:
    """Check: the message says which name is missing and where to add it."""
    message = categories.unlisted_message("Boats")
    assert message.startswith("Category: 'Boats' is not in the category list.")
    assert "Categories page" in message


# --- Editing the list ------------------------------------------------------------


def test_set_group_moves_a_category_and_its_rows_follow(connection) -> None:
    """Check: moving a category changes its rows' group at once."""
    clear_categories(connection)
    categories.add_category(connection, "Fun", "Play")
    account = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    row_id = records.add_transaction(
        connection, account, datetime.date(2025, 1, 5), -500, "USD", "SHOP"
    )
    records.save_correction(connection, row_id, None, "category", "Fun")
    assert effective_row(connection, row_id)["category_group"] == "Play"

    categories.set_group(connection, "Fun", "  Leisure ")

    assert effective_row(connection, row_id)["category_group"] == "Leisure"
    assert categories.group_names(connection) == ["Leisure"]


def test_set_group_refuses_an_empty_group_or_unknown_category(connection) -> None:
    """Check: an empty group or a missing category is refused; nothing changes."""
    clear_categories(connection)
    categories.add_category(connection, "Fun", "Play")
    with pytest.raises(categories.CategoryError, match="enter a group"):
        categories.set_group(connection, "Fun", "  ")
    with pytest.raises(categories.CategoryError, match="not in the list"):
        categories.set_group(connection, "Boats", "Play")
    assert categories.group_names(connection) == ["Play"]


def test_set_meaning_stores_and_clears(connection) -> None:
    """Check: a meaning is stored trimmed; empty text clears it."""
    clear_categories(connection)
    categories.add_category(connection, "Fun", "Play")
    categories.set_meaning(connection, "Fun", "  things for fun ")
    stored = connection.execute("SELECT meaning FROM categories").fetchone()[0]
    assert stored == "things for fun"
    categories.set_meaning(connection, "Fun", "   ")
    assert connection.execute("SELECT meaning FROM categories").fetchone()[0] is None
    with pytest.raises(categories.CategoryError, match="not in the list"):
        categories.set_meaning(connection, "Boats", "x")


def test_find_uses_counts_rules_row_choices_pieces_and_map_settings(
    connection,
) -> None:
    """Check: find_uses counts every kind of use of a category."""
    clear_categories(connection)
    categories.add_category(connection, "Fun", "Play")
    account = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    day = datetime.date(2025, 1, 5)
    row_a = records.add_transaction(connection, account, day, -500, "USD", "A")
    row_b = records.add_transaction(connection, account, day, -700, "USD", "B")
    receipt = records.add_transaction(connection, account, day, -1000, "USD", "C")
    records.save_correction(connection, row_a, None, "category", "Fun")
    records.save_correction(connection, row_b, None, "category", "Fun")
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-600, "Fun"), splits.SplitPiece(-400)]
    )
    rules.add_rule(connection, "SHOP", "Fun")
    rules.add_rule(connection, "CAFE", "Fun")
    rules.add_rule(connection, "OTHER", "transfer")
    map_corrections.set_category_map_mode(connection, "Fun", "never")

    assert categories.find_uses(connection, "Fun") == {
        "rules": 2,
        "row choices": 2,
        "split pieces": 1,
        "map settings": 1,
        "marked deposits": 0,
        "extras": 0,
        "suggestions": 0,
    }
    assert categories.find_uses(connection, "Unused") == {
        "rules": 0,
        "row choices": 0,
        "split pieces": 0,
        "map settings": 0,
        "marked deposits": 0,
        "extras": 0,
        "suggestions": 0,
    }


def test_delete_refuses_a_category_in_use_and_says_what_uses_it(connection) -> None:
    """Check: the message lists only the non-zero uses, with plurals."""
    clear_categories(connection)
    categories.add_category(connection, "Fun", "Play")
    account = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    day = datetime.date(2025, 1, 5)
    for index in range(3):
        row_id = records.add_transaction(
            connection, account, day, -100, "USD", f"ROW {index}"
        )
        records.save_correction(connection, row_id, None, "category", "Fun")
    rules.add_rule(connection, "SHOP", "Fun")

    with pytest.raises(categories.CategoryError) as refusal:
        categories.delete_category(connection, "Fun")

    assert str(refusal.value) == (
        "Can't delete 'Fun': used by 1 rule and 3 row choices."
        " Merge it into another category instead."
    )
    assert categories.category_names(connection) == {"Fun"}


@pytest.mark.parametrize("name", ["Phone", "Refunds & Rewards"])
def test_delete_refuses_a_category_a_setting_names(connection, name: str) -> None:
    """Check: refused even when nothing uses it; it says where to go."""
    clear_categories(connection)
    categories.add_category(connection, name, "Subs")
    connection.execute("UPDATE app_settings SET value = 'Phone'")
    with pytest.raises(categories.CategoryError, match="Settings page") as refusal:
        categories.delete_category(connection, name)
    assert name in str(refusal.value)
    assert categories.is_listed(connection, name)


def test_delete_removes_an_unused_category(connection) -> None:
    """Check: an unused category is deleted; a missing one is refused."""
    clear_categories(connection)
    categories.add_category(connection, "Climbing", "Fun")
    categories.delete_category(connection, "Climbing")
    assert categories.category_names(connection) == set()
    with pytest.raises(categories.CategoryError, match="not in the list"):
        categories.delete_category(connection, "Climbing")


def test_list_categories_gives_counts_ordered_by_group_then_name(connection) -> None:
    """Check: name, group, meaning, rules_using, rows_using; ordered."""
    clear_categories(connection)
    categories.add_category(connection, "Rent", "Home", "monthly rent")
    categories.add_category(connection, "Gas", "Car")
    categories.add_category(connection, "Fuel", "Car")
    account = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    row_id = records.add_transaction(
        connection, account, datetime.date(2025, 1, 5), -500, "USD", "A"
    )
    records.save_correction(connection, row_id, None, "category", "Gas")
    rules.add_rule(connection, "SHOP", "Gas")

    frame = categories.list_categories(connection)

    assert list(frame.columns) == [
        "name",
        "group_name",
        "meaning",
        "rules_using",
        "rows_using",
    ]
    assert list(frame["name"]) == ["Fuel", "Gas", "Rent"]
    assert list(frame["rules_using"]) == [0, 1, 0]
    assert list(frame["rows_using"]) == [0, 1, 0]
    assert frame.iloc[2]["meaning"] == "monthly rent"
    assert str(frame["rules_using"].dtype) == "int64"


def test_every_refusal_leaves_the_table_unchanged(connection) -> None:
    """Check: a refused change writes nothing."""
    clear_categories(connection)
    categories.add_category(connection, "Fun", "Play", "keep")
    before = [tuple(r) for r in connection.execute("SELECT * FROM categories")]
    for call in (
        lambda: categories.set_group(connection, "Fun", ""),
        lambda: categories.set_group(connection, "Nope", "X"),
        lambda: categories.delete_category(connection, "Nope"),
        lambda: categories.add_category(connection, "fun", "Other"),
    ):
        with pytest.raises(categories.CategoryError):
            call()
    after = [tuple(r) for r in connection.execute("SELECT * FROM categories")]
    assert after == before


# --- The view's literals and columns -------------------------------------------

# How many columns the view shows. Twenty of them are the `own_...` columns: what a
# linked refund would show without its link. Whoever adds a column changes this number,
# and so notices a helper column that was meant to stay inside, like
# `kind_before_category`.
VIEW_COLUMN_COUNT = 81


def test_the_view_columns_are_unchanged(connection) -> None:
    """Check: no helper column leaks out of the view, and none went missing."""
    columns = [
        row[1]
        for row in connection.execute("PRAGMA table_info(v_effective_transactions)")
    ]
    assert len(columns) == VIEW_COLUMN_COUNT
    assert "kind_before_category" not in columns
    # The helper for choosing a list of extras stays inside too.
    assert "extras_from" not in columns
    assert columns[columns.index("has_split_history") + 1] == "money_in_kind"


def test_delete_counts_extras_and_suggestions(connection) -> None:
    """Check: a row's or rule's extra or a suggestion blocks a delete."""
    account = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    day = datetime.date(2025, 1, 5)
    row_id = records.add_transaction(connection, account, day, -500, "USD", "A")
    extra_categories.save_categories(
        connection, row_id, None, "food", ["gifts"], keep_primary=True
    )
    rules.add_rule(connection, "GYM", "food", extras=["gifts"])
    insert_remembered(connection, row_id, "gifts")

    with pytest.raises(categories.CategoryError, match="2 extras and 1 suggestion"):
        categories.delete_category(connection, "gifts")
    assert categories.is_listed(connection, "gifts")
