"""The category list: every category that exists, each inside a group.

How it fits the app: a *category* is the label on a spending or income row
("Groceries"). A *group* is the heading above several categories ("Food").
A group exists only because some category names it; there is no separate
list of groups. The list lives in the `categories` table (`schema.sql`),
and `v_effective_transactions` joins it to give every row a `category_group`.

Two names are special and are NOT in the list, because they are built in:

- `transfer`: money moved between the household's own accounts. It is left
  out of spending and income.
- `uncategorized`: "no category yet", or a hand choice that says "leave this
  one alone".

Both are lowercase on purpose, and the database refuses them (in any
capitals) as listed category names.

Only the functions in this file and in `finance/category_changes.py` (rename and
merge, which change many tables at once) write to `categories`. Pages call them and
show the message of any `CategoryError`, which is written for the screen.
"""

import sqlite3

import pandas as pd

from finance import db, group_colors

# The group the first-time loader (`finance/category_load.py`) gives the income
# categories it finds. Nothing else uses it: whether money in is income never
# depends on the group.
INCOME_GROUP = "Income"

# The group shown for rows whose category is not in the list. These three
# must match the literals in `finance/views.sql` (a test checks it).
NO_GROUP = "No group"
TRANSFER_GROUP = "Transfer"
UNCATEGORIZED_GROUP = "Uncategorized"

TRANSFER_NAME = "transfer"
UNCATEGORIZED_NAME = "uncategorized"
SPECIAL_CATEGORIES = (TRANSFER_NAME, UNCATEGORIZED_NAME)

# Headings the app itself shows, so no category may be put in a group with that name
# (in any capitals): its money would look like transfers or like unsorted rows.
RESERVED_GROUPS = (TRANSFER_GROUP, UNCATEGORIZED_GROUP, NO_GROUP)

# The last choice of every Category drop-down. It is a command, not a
# category: choosing it opens the window for several categories. It is written here so
# that no category can ever be given this name.
ADD_ANOTHER_LABEL = "+ add another"

ADD_ANOTHER_MESSAGE = (
    f"Category: '{ADD_ANOTHER_LABEL}' is a choice in the drop-downs, not a name."
)

UNLISTED_CATEGORY_MESSAGE = (
    "Category: '{name}' is not in the category list. "
    "Add it on the Categories page first."
)


class CategoryError(ValueError):
    """A category change was refused and nothing was stored.

    The message is written for the screen.
    """


def category_names(connection: sqlite3.Connection) -> set[str]:
    """Read the names of every listed category.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The set of names exactly as stored (the special names are not in it).
    """
    rows = connection.execute("SELECT name FROM categories").fetchall()
    return {row["name"] for row in rows}


def is_listed(connection: sqlite3.Connection, name: str) -> bool:
    """Say whether a category name is in the list (capitals must match).

    Args:
        connection: An open connection from `db.connect()`.
        name: The category name to look for.

    Returns:
        True if the list holds exactly this name.
    """
    found = connection.execute(
        "SELECT 1 FROM categories WHERE name = ?", (name,)
    ).fetchone()
    return found is not None


def unlisted_message(name: str) -> str:
    """Write the screen message for a category that is not in the list.

    Args:
        name: The refused category name.

    Returns:
        The message, with the name filled in.
    """
    return UNLISTED_CATEGORY_MESSAGE.format(name=name)


def category_choices(
    connection: sqlite3.Connection, include_special: bool = True
) -> list[str]:
    """List the categories for a drop-down, ordered by group then name.

    Args:
        connection: An open connection from `db.connect()`.
        include_special: Whether to add `transfer` and `uncategorized` at the
            end (a row may be given either by hand).

    Returns:
        The category names in display order.
    """
    rows = connection.execute(
        "SELECT name FROM categories ORDER BY lower(group_name), lower(name)"
    ).fetchall()
    choices = [row["name"] for row in rows]
    if include_special:
        choices.extend(SPECIAL_CATEGORIES)
    return choices


def group_names(connection: sqlite3.Connection) -> list[str]:
    """List the groups that have at least one category.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Each group once, sorted without regard to capitals.
    """
    rows = connection.execute(
        "SELECT DISTINCT group_name FROM categories ORDER BY lower(group_name)"
    ).fetchall()
    return [row["group_name"] for row in rows]


def clean_text(text: str | None) -> str | None:
    """Trim text; empty or missing text becomes None.

    Shared by every module that saves typed text (category meanings, rule
    notes, corrections), so "   " and "" are always stored as "nothing".

    Args:
        text: What the user typed, or None.

    Returns:
        The trimmed text, or None when nothing is left.
    """
    if text is None:
        return None
    trimmed = text.strip()
    return trimmed or None


def built_in_name_problem(name: str | None) -> str | None:
    """Say why a category can never have this name, whatever is in the list.

    Args:
        name: The trimmed name, or None if nothing was typed.

    Returns:
        A screen message if the name is empty or built in, else None.
    """
    if name is None:
        return "Category: enter a name."
    if name.lower() in SPECIAL_CATEGORIES:
        return f"Category: '{name}' is built in and cannot be added to the list."
    if is_add_another(name):
        return ADD_ANOTHER_MESSAGE
    return None


def is_add_another(name: str | None) -> bool:
    """Say whether a typed category is really the drop-downs' "+ add another".

    Args:
        name: What was typed, or None.

    Returns:
        True if it is, in any capitals and with any spaces around it.
    """
    return (name or "").strip().lower() == ADD_ANOTHER_LABEL


def group_problem(group_name: str | None) -> str | None:
    """Say why a group cannot have this name.

    Args:
        group_name: The trimmed name, or None if nothing was typed.

    Returns:
        A screen message if the name is empty or reserved, else None.
    """
    if group_name is None:
        return "Group: enter a group."
    if group_name.lower() in [reserved.lower() for reserved in RESERVED_GROUPS]:
        return f"Group: '{group_name}' is a built-in heading. Choose another name."
    return None


def _name_problem(connection: sqlite3.Connection, name: str | None) -> str | None:
    """Check the name of a category to be added.

    Args:
        connection: An open connection from `db.connect()`.
        name: The trimmed name, or None if nothing was typed.

    Returns:
        A screen message if the name cannot be used, else None.
    """
    problem = built_in_name_problem(name)
    if problem is not None:
        return problem
    taken = connection.execute(
        "SELECT name FROM categories WHERE lower(name) = lower(?)", (name,)
    ).fetchone()
    if taken is not None:
        return f"Category: '{taken['name']}' is already in the list."
    return None


def add_category(
    connection: sqlite3.Connection,
    name: str,
    group_name: str,
    meaning: str | None = None,
) -> None:
    """Add one category to the list.

    The checks run here, in Python, so the message is written for the screen.
    The table's own CHECKs are a second line of defence.

    Args:
        connection: An open connection from `db.connect()`.
        name: The new category's name.
        group_name: The group it belongs to (a new name makes a new group).
        meaning: An optional short description.

    Raises:
        CategoryError: If the name is empty, special, or already listed
            (ignoring capitals), or the group is empty or reserved. Nothing is
            stored.
    """
    clean_name = clean_text(name)
    clean_group = clean_text(group_name)
    problem = _name_problem(connection, clean_name) or group_problem(clean_group)
    if problem is not None:
        raise CategoryError(problem)

    with db.write_transaction(connection):
        connection.execute(
            "INSERT INTO categories (name, group_name, meaning) VALUES (?, ?, ?)",
            (clean_name, clean_group, clean_text(meaning)),
        )
        # A new group gets a color of its own.
        group_colors.give_missing_numbers(connection)


_LIST_COLUMNS = ["name", "group_name", "meaning", "rules_using", "rows_using"]

# How many rules, row choices, and pieces use each category, in one query.
# `COUNT(*)` inside a sub-select is evaluated per category row.
# A deleted transaction is not counted. It still stops its category from being deleted
# (`find_uses` below), or Restore could not bring that category back.
_LIST_SQL = (
    "SELECT c.name, c.group_name, c.meaning,"
    " (SELECT COUNT(*) FROM rules AS r WHERE r.category = c.name) AS rules_using,"
    " (SELECT COUNT(*) FROM overrides AS o WHERE o.category = c.name"
    "  AND o.transaction_id NOT IN (SELECT transaction_id FROM deleted_transactions))"
    " + (SELECT COUNT(*) FROM transaction_splits AS s WHERE s.category = c.name"
    "  AND s.parent_transaction_id"
    "  NOT IN (SELECT transaction_id FROM deleted_transactions))"
    " AS rows_using"
    " FROM categories AS c ORDER BY lower(c.group_name), lower(c.name)"
)

# One query per kind of use. The names are the words used in the refusal
# message; each is (plural, singular, SQL that counts the uses of one name).
_USE_KINDS = [
    ("rules", "rule", "SELECT COUNT(*) FROM rules WHERE category = ?"),
    ("row choices", "row choice", "SELECT COUNT(*) FROM overrides WHERE category = ?"),
    (
        "split pieces",
        "split piece",
        "SELECT COUNT(*) FROM transaction_splits WHERE category = ?",
    ),
    (
        "map settings",
        "map setting",
        "SELECT COUNT(*) FROM category_map_settings WHERE category = ?",
    ),
    # Money that came into a brokerage account and was marked as income.
    (
        "marked deposits",
        "marked deposit",
        "SELECT COUNT(*) FROM brokerage_marks WHERE category = ?",
    ),
    # As one of the extra categories of a row, a piece or a rule.
    (
        "extras",
        "extra",
        "SELECT (SELECT COUNT(*) FROM extra_categories WHERE category = ?1)"
        " + (SELECT COUNT(*) FROM rule_extra_categories WHERE category = ?1)",
    ),
    # Remembered from the shop, or suggested by Claude.
    (
        "suggestions",
        "suggestion",
        "SELECT COUNT(*) FROM category_suggestions WHERE category = ?",
    ),
]

MERGE_INSTEAD_TEXT = "Merge it into another category instead."


def list_categories(connection: sqlite3.Connection) -> pd.DataFrame:
    """List every category with its group, meaning, and how much it is used.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One row per category with `name`, `group_name`, `meaning`,
        `rules_using` (rules naming it), and `rows_using` (row choices plus
        split pieces, without those of deleted transactions), ordered by group then
        name.
    """
    rows = connection.execute(_LIST_SQL).fetchall()
    frame = pd.DataFrame([dict(row) for row in rows], columns=_LIST_COLUMNS)
    return frame.astype({"rules_using": "int64", "rows_using": "int64"})


def require_listed(connection: sqlite3.Connection, name: str) -> None:
    """Refuse a change to a category that is not in the list.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category to be changed.

    Raises:
        CategoryError: If the list does not hold exactly this name.
    """
    if not is_listed(connection, name):
        raise CategoryError(f"Category: '{name}' is not in the list.")


def set_group(connection: sqlite3.Connection, name: str, group_name: str) -> None:
    """Move a category to another group (a new name makes a new group).

    Args:
        connection: An open connection from `db.connect()`.
        name: The category to move.
        group_name: The group to move it to.

    Raises:
        CategoryError: If the category is not listed, or the group is empty or
            reserved. Nothing is stored.
    """
    require_listed(connection, name)
    clean_group = clean_text(group_name)
    problem = group_problem(clean_group)
    if problem is not None:
        raise CategoryError(problem)
    with db.write_transaction(connection):
        connection.execute(
            "UPDATE categories SET group_name = ? WHERE name = ?", (clean_group, name)
        )
        group_colors.give_missing_numbers(connection)


def set_meaning(connection: sqlite3.Connection, name: str, meaning: str | None) -> None:
    """Set or clear a category's meaning.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category to change.
        meaning: The new meaning; None or empty text clears it.

    Raises:
        CategoryError: If the category is not listed. Nothing is stored.
    """
    require_listed(connection, name)
    with db.write_transaction(connection):
        connection.execute(
            "UPDATE categories SET meaning = ? WHERE name = ?",
            (clean_text(meaning), name),
        )


def find_uses(connection: sqlite3.Connection, name: str) -> dict[str, int]:
    """Count everything that uses a category, except the Settings page.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category name (capitals must match).

    Returns:
        A count for each kind in `_USE_KINDS`, such as `{"rules": 3, ...}`.
    """
    uses = {}
    for label, _singular, sql in _USE_KINDS:
        uses[label] = connection.execute(sql, (name,)).fetchone()[0]
    return uses


def _uses_text(uses: dict[str, int]) -> str:
    """Write the non-zero uses as plain English: `3 rules and 12 row choices`.

    Args:
        uses: The result of `find_uses`.

    Returns:
        The uses joined with commas and a final "and".
    """
    parts = []
    for label, singular, _sql in _USE_KINDS:
        count = uses[label]
        if count == 1:
            parts.append(f"1 {singular}")
        elif count > 1:
            parts.append(f"{count} {label}")
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


def _setting_problem(connection: sqlite3.Connection, name: str) -> str | None:
    """Say which setting names a category, so it cannot be deleted.

    The tables are read here, not through `finance/settings.py`, because that
    file imports this one and Python cannot import in a circle.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category to be deleted.

    Returns:
        A screen message naming the Settings page, or None.
    """
    is_default = connection.execute(
        "SELECT 1 FROM app_settings"
        " WHERE key = 'monthly_default_category' AND value = ?",
        (name,),
    ).fetchone()
    if is_default is not None:
        return (
            f"Can't delete '{name}': it is the default category for monthly"
            " charges. Choose another one on the Settings page first, or merge it"
            " into another category."
        )
    is_refund = connection.execute(
        "SELECT 1 FROM refund_categories WHERE name = ?", (name,)
    ).fetchone()
    if is_refund is not None:
        return (
            f"Can't delete '{name}': money in here counts as a refund. Take it off"
            " that list on the Settings page first, or merge it into another category."
        )
    return None


def is_used(connection: sqlite3.Connection, name: str) -> bool:
    """Say whether anything names a category, listed or not.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category name (capitals must match).

    Returns:
        True if a row, rule, piece, suggestion, extra, or setting uses the name.
    """
    used_by_rows = any(find_uses(connection, name).values())
    return used_by_rows or _setting_problem(connection, name) is not None


def delete_problem(connection: sqlite3.Connection, name: str) -> str | None:
    """Say why a category cannot be deleted.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category.

    Returns:
        A screen message naming what uses it, or None when nothing does.
    """
    setting_problem = _setting_problem(connection, name)
    if setting_problem is not None:
        return setting_problem
    uses_text = _uses_text(find_uses(connection, name))
    if not uses_text:
        return None
    return f"Can't delete '{name}': used by {uses_text}. {MERGE_INSTEAD_TEXT}"


def delete_category(connection: sqlite3.Connection, name: str) -> None:
    """Delete a category that nothing uses.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category to delete.

    Raises:
        CategoryError: If it is not listed, is named on the Settings page, or is
            used by anything `find_uses` counts. The message says what uses it.
            Nothing is stored.
    """
    # The checks run inside the transaction too, so nothing (another browser tab, a
    # sync) can start using the category between a check and the deletion.
    with db.write_transaction(connection):
        require_listed(connection, name)
        problem = delete_problem(connection, name)
        if problem is not None:
            raise CategoryError(problem)
        connection.execute("DELETE FROM categories WHERE name = ?", (name,))
        # With its last category a group is gone, and its color is free again.
        group_colors.give_missing_numbers(connection)
