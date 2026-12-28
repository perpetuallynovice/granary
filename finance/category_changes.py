"""Rename a category or a group, and merge two categories into one.

How it fits the app: the Categories page calls these. The list itself (add, move,
describe, delete) is in `finance/categories.py`; the changes here also reach every
other table that names a category: rules, choices made by hand, pieces of a receipt,
extra categories, suggestions, and the settings of the Map and the Settings page.

Two words for a beginner:

- A *transaction* is a group of database changes that is kept as a whole or undone
  as a whole. Every change here is one transaction, so a failure half way can never
  leave a rule naming a category that is gone.
- A *foreign key* makes the database refuse a name that is not in the category list.

What is never changed: the bank's own rows, the bank's own category text, and the
history of a split receipt (it records what was true then).
"""

import sqlite3
from dataclasses import dataclass

from finance import categories, change_preview, db, group_colors
from finance.categories import CategoryError
from finance.change_preview import ChangeSummary

# Every place, outside the list and the settings, that names a category in a column
# called `category`. SQL cannot take a table's name as a `?`, so each statement is
# written out. `tests/test_category_changes.py` fails if a new table is forgotten.
_RENAME_EVERYWHERE_SQL = (
    "UPDATE rules SET category = :new WHERE category = :old",
    "UPDATE overrides SET category = :new WHERE category = :old",
    "UPDATE transaction_splits SET category = :new WHERE category = :old",
    "UPDATE category_suggestions SET category = :new WHERE category = :old",
    # Income in a brokerage account.
    "UPDATE brokerage_marks SET category = :new WHERE category = :old",
)
_RENAME_MAP_SETTING_SQL = (
    "UPDATE category_map_settings SET category = :new WHERE category = :old"
)

# When two categories become one, a list of extras may hold both. The old one is then
# dropped, and the rest renamed. `IS` compares two empty (NULL) piece numbers as equal.
_MERGE_EXTRAS_SQL = (
    "DELETE FROM extra_categories AS e WHERE e.category = :old AND EXISTS ("
    " SELECT 1 FROM extra_categories AS other WHERE other.category = :new"
    " AND other.transaction_id = e.transaction_id AND other.split_id IS e.split_id)",
    "UPDATE extra_categories SET category = :new WHERE category = :old",
    "DELETE FROM rule_extra_categories AS e WHERE e.category = :old AND EXISTS ("
    " SELECT 1 FROM rule_extra_categories AS other"
    " WHERE other.category = :new AND other.rule_id = e.rule_id)",
    "UPDATE rule_extra_categories SET category = :new WHERE category = :old",
    # A rule never lists its own category as an extra too. (On a row the view leaves
    # it out by itself, because a row's category can also come from a rule.)
    "DELETE FROM rule_extra_categories WHERE category = :new AND rule_id IN"
    " (SELECT rule_id FROM rules WHERE category = :new)",
)

_COUNT_RULES_SQL = (
    "SELECT COUNT(*) FROM rules AS r WHERE r.category = :name OR EXISTS ("
    " SELECT 1 FROM rule_extra_categories AS e"
    " WHERE e.rule_id = r.rule_id AND e.category = :name)"
)

CAPITALS_IN_USE_MESSAGE = (
    "'{name}', written like that, is already used by some transactions or settings."
    " Rename this category to something else, add '{name}' to the list, then merge the"
    " two."
)
NAME_IN_USE_MESSAGE = (
    "'{name}' is already used by some transactions or settings, though it is not in"
    " the list. Add it to the list first, then use Merge to join the two."
)


@dataclass(frozen=True)
class MergePreview:
    """What a merge would do, for the warning shown before it.

    Attributes:
        summary: The transactions that change, and income and spending.
        rule_count: How many rules name the category that goes away, as their
            category or as an extra.
        becomes_refund: The one of the two whose money in starts to count as a
            refund because the other's already does, or None.
    """

    summary: ChangeSummary
    rule_count: int
    becomes_refund: str | None


def rename_category(connection: sqlite3.Connection, name: str, new_name: str) -> str:
    """Give a category another name, everywhere it is used.

    No figure moves: the same rows count under the new name, in past months too.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category to rename.
        new_name: Its new name. A change of capitals only is allowed.

    Returns:
        The new name as stored (trimmed).

    Raises:
        CategoryError: If the category is not listed, or the new name is empty,
            built in, another category's, or used somewhere without being in the
            list. Nothing is stored.
    """
    clean_name = categories.clean_text(new_name)
    with db.write_transaction(connection):
        categories.require_listed(connection, name)
        problem = _new_name_problem(connection, name, clean_name)
        if problem is not None:
            raise CategoryError(problem)

        # A saved suggestion must always name a listed category. While the list is
        # renamed and the suggestions are not yet, that is briefly untrue, so the
        # check waits until the end. The setting switches itself off again there.
        connection.execute("PRAGMA defer_foreign_keys = ON")
        # A trigger (a rule inside the database, `schema.sql`) makes the Settings
        # page follow; the extras follow through their foreign keys.
        connection.execute(
            "UPDATE categories SET name = ? WHERE name = ?", (clean_name, name)
        )
        for statement in (*_RENAME_EVERYWHERE_SQL, _RENAME_MAP_SETTING_SQL):
            connection.execute(statement, {"old": name, "new": clean_name})
    return clean_name


def _new_name_problem(
    connection: sqlite3.Connection, name: str, new_name: str | None
) -> str | None:
    """Check the new name of a category.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category's name now.
        new_name: The trimmed new name, or None if nothing was typed.

    Returns:
        A screen message if the name cannot be used, else None.
    """
    problem = categories.built_in_name_problem(new_name)
    if problem is not None:
        return problem
    taken = connection.execute(
        "SELECT name FROM categories WHERE lower(name) = lower(?) AND name <> ?",
        (new_name, name),
    ).fetchone()
    if taken is not None:
        return f"'{taken['name']}' is already in the list. Use Merge to join the two."
    # Break up and Cash entry accept a typed name that is not in the list. Renaming to
    # such a name would silently join the two, and could move income or spending.
    if new_name != name and categories.is_used(connection, new_name):
        # The list cannot hold two names that differ only in capitals, so "add it,
        # then merge" would not work for those.
        only_capitals = new_name.lower() == name.lower()
        message = CAPITALS_IN_USE_MESSAGE if only_capitals else NAME_IN_USE_MESSAGE
        return message.format(name=new_name)
    return None


# --- Groups -----------------------------------------------------------------------


def find_group(
    connection: sqlite3.Connection, name: str, not_this: str | None = None
) -> str | None:
    """Find a group by its name, ignoring capitals.

    Args:
        connection: An open connection from `db.connect()`.
        name: The name to look for.
        not_this: A group to leave out: the one being renamed.

    Returns:
        The group's name as it is written in the list, or None.
    """
    for group_name in categories.group_names(connection):
        if group_name != not_this and group_name.lower() == name.strip().lower():
            return group_name
    return None


def count_in_group(connection: sqlite3.Connection, name: str) -> int:
    """Count the categories of a group.

    Args:
        connection: An open connection from `db.connect()`.
        name: The group.

    Returns:
        How many categories are in it (0 when there is no such group).
    """
    found = connection.execute(
        "SELECT COUNT(*) FROM categories WHERE group_name = ?", (name,)
    )
    return found.fetchone()[0]


def rename_group(
    connection: sqlite3.Connection,
    name: str,
    new_name: str,
    join: bool = False,
    color_number: int | None = None,
) -> None:
    """Give a group another name, or color, or both; all its categories follow.

    Args:
        connection: An open connection from `db.connect()`.
        name: The group to rename.
        new_name: Its new name.
        join: Must be True when another group already has that name, because the
            two then become one and cannot be told apart again.
        color_number: The color it takes, or None to leave the colors as they are. If
            another group has that color, the two swap. A joined group has no color of
            its own any more, so then this is ignored.

    Raises:
        CategoryError: If there is no such group, the new name is empty or
            reserved, it is taken and `join` is False, or there is no such color.
            Nothing is stored.
    """
    clean_name = categories.clean_text(new_name)
    problem = categories.group_problem(clean_name)
    if problem is not None:
        raise CategoryError(problem)

    with db.write_transaction(connection):
        if count_in_group(connection, name) == 0:
            raise CategoryError(f"Group: '{name}' is not there any more.")
        other = find_group(connection, clean_name, not_this=name)
        if other is not None and not join:
            raise CategoryError(f"Group: '{other}' already exists.")
        # Joining keeps the other group's own capitals.
        connection.execute(
            "UPDATE categories SET group_name = ? WHERE group_name = ?",
            (other or clean_name, name),
        )
        # The group keeps its color under the new name.
        group_colors.rename(connection, name, other or clean_name)
        if color_number is None or other is not None:
            return
        try:
            group_colors.choose(connection, clean_name, color_number)
        except group_colors.GroupColorError as error:
            raise CategoryError(str(error)) from error


# --- Merge ------------------------------------------------------------------------


def preview_merge(
    connection: sqlite3.Connection, source: str, target: str
) -> MergePreview:
    """Work out what merging two categories would change. Nothing is stored.

    Args:
        connection: An open connection from `db.connect()`.
        source: The category that would go away.
        target: The category it would become.

    Returns:
        The numbers for the warning.

    Raises:
        CategoryError: If the two cannot be merged.
    """
    summary = change_preview.preview(
        connection, lambda: _merge(connection, source, target)
    )
    rule_count = connection.execute(_COUNT_RULES_SQL, {"name": source}).fetchone()[0]
    return MergePreview(
        summary, rule_count, _becomes_refund(connection, source, target)
    )


def merge_categories(connection: sqlite3.Connection, source: str, target: str) -> None:
    """Make one category out of two: everything named `source` becomes `target`.

    This cannot be undone from the data, because afterwards nothing says which rows
    were `source`. So the page makes a backup first (`app/database.py`).

    Args:
        connection: An open connection from `db.connect()`.
        source: The category that goes away.
        target: The category it becomes. It keeps its own group and meaning.

    Raises:
        CategoryError: If the two cannot be merged. Nothing is stored.
    """
    with db.write_transaction(connection):
        _merge(connection, source, target)


def _becomes_refund(
    connection: sqlite3.Connection, source: str, target: str
) -> str | None:
    """Say which of the two starts to count as a refund when they are merged."""
    rows = connection.execute(
        "SELECT name FROM refund_categories WHERE name IN (?, ?)", (source, target)
    ).fetchall()
    # Both or neither: nothing changes.
    if len(rows) != 1:
        return None
    return target if rows[0]["name"] == source else source


def _merge(connection: sqlite3.Connection, source: str, target: str) -> None:
    """Check and make a merge, inside the caller's database transaction.

    Args:
        connection: A connection with an open transaction.
        source: The category that goes away.
        target: The category it becomes.

    Raises:
        CategoryError: If a name is built in or not listed, or both are the same.
            The caller's transaction then undoes everything.
    """
    for name in (source, target):
        problem = categories.built_in_name_problem(name)
        if problem is not None:
            raise CategoryError(problem)
        categories.require_listed(connection, name)
    if source == target:
        raise CategoryError(f"Category: '{source}' cannot be merged into itself.")

    names = {"old": source, "new": target}
    _merge_settings(connection, names)
    for statement in (*_RENAME_EVERYWHERE_SQL, *_MERGE_EXTRAS_SQL):
        connection.execute(statement, names)
    # Nothing names it any more, so it can go.
    connection.execute("DELETE FROM categories WHERE name = ?", (source,))
    group_colors.give_missing_numbers(connection)


def _merge_settings(connection: sqlite3.Connection, names: dict[str, str]) -> None:
    """Move what the Settings page and the Map say about the old category.

    Args:
        connection: A connection with an open transaction.
        names: `old` is the category that goes away, `new` the one it becomes.
    """
    # If either counts as a refund, both do. Dropping the mark instead could turn
    # refunds of past months into income.
    connection.execute(
        "INSERT OR IGNORE INTO refund_categories (name)"
        " SELECT :new FROM refund_categories WHERE name = :old",
        names,
    )
    connection.execute("DELETE FROM refund_categories WHERE name = :old", names)
    connection.execute(
        "UPDATE app_settings SET value = :new"
        " WHERE key = 'monthly_default_category' AND value = :old",
        names,
    )
    # The Map keeps the new category's own setting when it has one.
    connection.execute(
        "DELETE FROM category_map_settings WHERE category = :old AND EXISTS"
        " (SELECT 1 FROM category_map_settings WHERE category = :new)",
        names,
    )
    connection.execute(_RENAME_MAP_SETTING_SQL, names)
