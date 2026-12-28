"""Categorization rules: "if the description contains this text, use this category".

How it fits the app: a rule is stored in the `rules` table, but it is never
written onto a transaction. `v_effective_transactions` (see `views.sql`)
looks for the best matching rule every time it is read. That has two good
effects: a new rule applies to rows added later with no extra step, and
deleting a rule is a clean undo, because no row was ever changed.

The category of a row comes from the first of these that applies:

1. a change made by hand on the row (an override, or a piece's own category),
2. a confirmed transfer pair (category `transfer`),
3. the best matching rule: one limited to both the row's place and account
   wins, then one limited to the place, then one limited to the account, then
   a general rule; within each, the longer text wins, then the older rule,
4. shop memory: the one category this shop was given before,
5. a suggestion Claude saved for a shop it knows,
6. for a monthly charge that nothing above names, the default category chosen on
   the Settings page (the charge waits on the Review page),
7. otherwise `uncategorized`.

Matching is on WHOLE WORDS, with capitals ignored. The rule `REWE` matches
`REWE MARKT 123` but not `THE OLD BREWERY`, because `REWE` there is only the
middle of a longer word. The longest text wins within a scope, so `SAFEWAY
FUEL` beats `SAFEWAY` for `SAFEWAY FUEL0815`. A rule that ends in a symbol,
such as `AMZ*`, matches as written. `%`, `_`, and `*` in a rule mean only
themselves. The check itself is in `finance/word_match.py`.

A rule can be limited to a *place*. A rule for New Zealand
also applies to rows at Auckland, a city under it, but a rule for Auckland
does not apply to rows that are only known to be in New Zealand. The place of
a row comes from the view, so correcting a row's place can change which rule
decides its category.

A rule also has a review choice (`needs_review`): rows it decides then wait on
the Review page until someone confirms or changes the category. And it has an
optional note saying why it exists. A rule's category must be in the category
list (or be `transfer`).

A rule can also be limited to a *money direction*: money in only,
money out only, or both (the default, which every older rule keeps). So
`BEISPIEL KRANKENKASSE` can be Insurance when money goes out and Refunds &
Rewards when a reimbursement comes in. Among rules that otherwise tie, one with
a direction beats one without.

Rules are checked in two layers. `find_rule_problems` gives plain-English
messages for the screen. If something slips past it, the table's own CHECK
rules and unique index (`schema.sql`) refuse the row anyway.
"""

import sqlite3
from collections.abc import Sequence

import pandas as pd

from finance import categories, db, extra_lists, queries
from finance.records import TRANSFER_CATEGORY, UNCATEGORIZED_CATEGORY

UNCATEGORIZED_RULE_MESSAGE = (
    "Category: 'uncategorized' cannot be a rule's category. Delete the rule instead."
)
EMPTY_TEXT_MESSAGE = "Text: enter the text to find in descriptions."
EMPTY_CATEGORY_MESSAGE = "Category: enter a category."
DUPLICATE_RULE_MESSAGE = (
    "A rule with this text already exists for this account and place."
)
UNKNOWN_ACCOUNT_MESSAGE = "Account: choose an account from the list."
UNKNOWN_PLACE_MESSAGE = "Place: choose a place from the list."
BAD_DIRECTION_MESSAGE = "Money: choose Both, In or Out."

# What a rule's money direction is stored as: NULL (None) for both, or one of
# these two texts. The labels are what screens show.
DIRECTION_IN = "in"
DIRECTION_OUT = "out"
DIRECTION_LABELS = {None: "Both", DIRECTION_IN: "In", DIRECTION_OUT: "Out"}

ALL_ACCOUNTS_LABEL = "All accounts"
ANYWHERE_LABEL = "Anywhere"

RULE_COLUMNS = [
    "rule_id",
    "pattern",
    "category",
    "category_group",
    "needs_review",
    "note",
    "account_id",
    "account_name",
    "place_id",
    "place_name",
    "rows_decided",
    "direction",
    # The extra categories the rule gives, as a JSON list (text).
    "extra_categories",
]
# A rule for all accounts (or anywhere) has no `account_id` (or `place_id`), so
# those columns use pandas' nullable `Int64` (capital I), which allows a gap
# without becoming a float.
_RULE_DTYPES = {
    "rule_id": "int64",
    "account_id": "Int64",
    "place_id": "Int64",
    "rows_decided": "int64",
    "needs_review": "bool",
}


class RuleError(ValueError):
    """A rule was refused; nothing was saved. The message is written for the screen."""


# `IS` is like `=` but also treats two NULLs as equal, so a rule for "anywhere"
# (NULL place) is a duplicate of another "anywhere" rule. `IS NOT ?` is true
# when the ids differ, and also when one side is NULL, so passing None for
# `rule_id` (a brand-new rule) matches every existing rule.
_DUPLICATE_SQL = (
    "SELECT 1 FROM rules"
    " WHERE lower(pattern) = lower(?) AND account_id IS ? AND place_id IS ?"
    " AND direction IS ? AND rule_id IS NOT ?"
)
_ACCOUNT_EXISTS_SQL = "SELECT 1 FROM accounts WHERE account_id = ?"
_PLACE_EXISTS_SQL = "SELECT 1 FROM places WHERE place_id = ?"
# The group comes from the category list. A rule may also give `transfer`,
# which is not listed, and an old rule may name a category that was never
# listed; those fall back the same way the view does (`finance/views.sql`).
_LIST_RULES_SQL = (
    "SELECT r.rule_id, r.pattern, r.category, r.needs_review, r.note,"
    " CASE WHEN r.category = ? THEN ? ELSE COALESCE(c.group_name, ?) END"
    " AS category_group,"
    " r.account_id, a.name AS account_name, r.place_id, p.name AS place_name,"
    " r.direction,"
    " (SELECT json_group_array(e.category ORDER BY e.position, e.category)"
    "  FROM rule_extra_categories AS e WHERE e.rule_id = r.rule_id)"
    " AS extra_categories"
    " FROM rules AS r LEFT JOIN accounts AS a ON a.account_id = r.account_id"
    " LEFT JOIN places AS p ON p.place_id = r.place_id"
    " LEFT JOIN categories AS c ON c.name = r.category"
)
_UPDATE_RULE_SQL = (
    "UPDATE rules SET pattern = ?, category = ?, account_id = ?, place_id = ?,"
    " needs_review = ?, note = ?, direction = ? WHERE rule_id = ?"
)


def _text_problems(pattern: str) -> list[str]:
    """Check the text to find.

    Args:
        pattern: The already-trimmed text.

    Returns:
        A message if it is empty, else an empty list.
    """
    if pattern == "":
        return [EMPTY_TEXT_MESSAGE]
    return []


def _category_problems(connection: sqlite3.Connection, category: str) -> list[str]:
    """Check the category a rule gives.

    A rule may give any listed category, or `transfer` (which is built in and
    not in the list). It may never give `uncategorized`.

    Args:
        connection: An open connection from `db.connect()`.
        category: The already-trimmed category.

    Returns:
        A message if the category is empty, `uncategorized`, or not in the
        category list; else an empty list.
    """
    if category == "":
        return [EMPTY_CATEGORY_MESSAGE]
    if category.lower() == UNCATEGORIZED_CATEGORY:
        return [UNCATEGORIZED_RULE_MESSAGE]
    if category == TRANSFER_CATEGORY or categories.is_listed(connection, category):
        return []
    return [categories.unlisted_message(category)]


def _account_problems(
    connection: sqlite3.Connection, account_id: int | None
) -> list[str]:
    """Check that a rule's account exists.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account, or None for a general rule.

    Returns:
        A message if the account does not exist, else an empty list.
    """
    if account_id is None:
        return []
    found = connection.execute(_ACCOUNT_EXISTS_SQL, (account_id,)).fetchone()
    if found is None:
        return [UNKNOWN_ACCOUNT_MESSAGE]
    return []


def _place_problems(connection: sqlite3.Connection, place_id: int | None) -> list[str]:
    """Check that a rule's place exists.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place, or None for a rule that applies anywhere.

    Returns:
        A message if the place does not exist, else an empty list.
    """
    if place_id is None:
        return []
    found = connection.execute(_PLACE_EXISTS_SQL, (place_id,)).fetchone()
    if found is None:
        return [UNKNOWN_PLACE_MESSAGE]
    return []


def _direction_problems(direction: str | None) -> list[str]:
    """Check a rule's money direction.

    Args:
        direction: None (both), `DIRECTION_IN` or `DIRECTION_OUT`.

    Returns:
        A message if it is anything else, else an empty list.
    """
    if direction in DIRECTION_LABELS:
        return []
    return [BAD_DIRECTION_MESSAGE]


def direction_from_label(label: str | None) -> str | None:
    """Turn a drop-down choice (Both / In / Out) into the stored direction.

    Args:
        label: One of the `DIRECTION_LABELS` values, or None.

    Returns:
        None for "Both" (or None), else `DIRECTION_IN` or `DIRECTION_OUT`.

    Raises:
        ValueError: If the label is not one of the three choices.
    """
    for stored, shown in DIRECTION_LABELS.items():
        if shown == (label or DIRECTION_LABELS[None]):
            return stored
    raise ValueError(BAD_DIRECTION_MESSAGE)


def _duplicate_problems(
    connection: sqlite3.Connection,
    pattern: str,
    account_id: int | None,
    place_id: int | None,
    direction: str | None,
    rule_id: int | None,
) -> list[str]:
    """Check that no other rule has the same text in the same scope.

    A rule's scope is its account, its place and its money direction. The same
    text may have one rule for each different scope.

    Args:
        connection: An open connection from `db.connect()`.
        pattern: The already-trimmed text.
        account_id: The rule's account, or None for a general rule.
        place_id: The rule's place, or None for anywhere.
        direction: The rule's money direction, or None for both.
        rule_id: The rule being edited, so it is not its own duplicate.

    Returns:
        A message if another rule matches, else an empty list.
    """
    if pattern == "":
        return []
    found = connection.execute(
        _DUPLICATE_SQL, (pattern, account_id, place_id, direction, rule_id)
    ).fetchone()
    if found is None:
        return []
    return [DUPLICATE_RULE_MESSAGE]


def general_rule_exists(connection: sqlite3.Connection, pattern: str) -> bool:
    """Say whether a general rule (any account, anywhere) has this text.

    The starting-rules loader uses this to skip a line already loaded, with
    the same duplicate check the Rules page uses.

    Args:
        connection: An open connection from `db.connect()`.
        pattern: The rule's text (capitals ignored).

    Returns:
        True if a rule with no account and no place has this text.
    """
    problems = _duplicate_problems(
        connection,
        pattern,
        account_id=None,
        place_id=None,
        direction=None,
        rule_id=None,
    )
    return len(problems) > 0


def find_rule_problems(
    connection: sqlite3.Connection,
    pattern: str | None,
    category: str | None,
    account_id: int | None,
    rule_id: int | None = None,
    place_id: int | None = None,
    direction: str | None = None,
) -> list[str]:
    """List everything wrong with a rule, in plain English.

    Args:
        connection: An open connection from `db.connect()`.
        pattern: The text to find in descriptions.
        category: The category the rule gives.
        account_id: The one account the rule is for, or None for all.
        rule_id: The rule being edited (None for a new rule).
        place_id: The one place the rule is for, or None for anywhere.
        direction: The money direction, or None for both.

    Returns:
        One message per problem; an empty list means the rule may be saved.
    """
    clean_pattern = (pattern or "").strip()
    clean_category = (category or "").strip()

    problems = _text_problems(clean_pattern)
    problems += _category_problems(connection, clean_category)
    problems += _account_problems(connection, account_id)
    problems += _place_problems(connection, place_id)
    problems += _direction_problems(direction)
    problems += _duplicate_problems(
        connection, clean_pattern, account_id, place_id, direction, rule_id
    )
    return problems


def _refuse_if_problems(problems: list[str]) -> None:
    """Raise `RuleError` with the first problem, if there is one.

    Args:
        problems: The result of `find_rule_problems`.

    Raises:
        RuleError: With the first message.
    """
    if problems:
        raise RuleError(problems[0])


def add_rule(
    connection: sqlite3.Connection,
    pattern: str,
    category: str,
    account_id: int | None = None,
    place_id: int | None = None,
    needs_review: bool = False,
    note: str | None = None,
    direction: str | None = None,
    extras: Sequence[str] = (),
) -> int:
    """Add a rule.

    Args:
        connection: An open connection from `db.connect()`.
        pattern: Text to find in descriptions (capitals ignored).
        category: The category the rule gives.
        account_id: The one account it applies to, or None for all accounts.
        place_id: The one place it applies to (a country also covers its
            cities), or None for anywhere.
        needs_review: True if rows this rule decides should wait on the
            Review page.
        note: Why the rule exists (optional).
        direction: `DIRECTION_IN` or `DIRECTION_OUT` to limit the rule to
            money in or out, or None for both.
        extras: The extra categories its rows also get, in order.

    Returns:
        The new `rule_id`.

    Raises:
        RuleError: If the rule is not allowed; nothing is stored.
    """
    _refuse_if_problems(
        find_rule_problems(
            connection,
            pattern,
            category,
            account_id,
            place_id=place_id,
            direction=direction,
        )
        + _extras_problems(connection, category, extras)
    )

    with db.write_transaction(connection):
        return insert_rule(
            connection,
            pattern,
            category,
            account_id,
            place_id,
            needs_review,
            note,
            direction,
            extras,
        )


def insert_rule(
    connection: sqlite3.Connection,
    pattern: str,
    category: str,
    account_id: int | None = None,
    place_id: int | None = None,
    needs_review: bool = False,
    note: str | None = None,
    direction: str | None = None,
    extras: Sequence[str] = (),
) -> int:
    """Store a rule WITHOUT checking it and WITHOUT opening a transaction.

    `add_rule` checks a rule and then calls this inside its own transaction. Do not
    call it for a rule nobody has checked.

    Args:
        connection: An open connection from `db.connect()`, inside a
            transaction the caller opened.
        pattern: Text to find in descriptions.
        category: The category the rule gives.
        account_id: The one account it applies to, or None for all accounts.
        place_id: The one place it applies to, or None for anywhere.
        needs_review: True if rows it decides should wait on Review.
        note: Why the rule exists (optional).
        direction: `DIRECTION_IN`, `DIRECTION_OUT`, or None for both.
        extras: The extra categories its rows also get, in order.

    Returns:
        The new `rule_id`.
    """
    cursor = connection.execute(
        "INSERT INTO rules (pattern, category, account_id, place_id,"
        " needs_review, note, direction) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            pattern.strip(),
            category.strip(),
            account_id,
            place_id,
            int(needs_review),
            categories.clean_text(note),
            direction,
        ),
    )
    rule_id = int(cursor.lastrowid or 0)
    # A new rule has no old list to replace, so most rules need nothing here.
    if extras:
        _store_extras(connection, rule_id, extras)
    return rule_id


def update_rule(
    connection: sqlite3.Connection,
    rule_id: int,
    pattern: str,
    category: str,
    account_id: int | None,
    place_id: int | None = None,
    needs_review: bool = False,
    note: str | None = None,
    direction: str | None = None,
    extras: Sequence[str] | None = None,
) -> None:
    """Change a rule's text, categories, account, place, review choice, and note.

    Choosing one of the rule's extras as its category swaps the two, as on a row.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule to change.
        pattern: The new text.
        category: The new category.
        account_id: The new account, or None for all accounts.
        place_id: The new place, or None for anywhere.
        needs_review: The new review choice.
        note: The new note, or None for no note.
        direction: The new money direction, or None for both.
        extras: The new extra categories. None (the default) keeps the stored ones,
            so a caller that does not know about extras cannot lose them.

    Raises:
        RuleError: If the rule does not exist or the new values are not
            allowed; nothing is stored.
    """
    _require_rule(connection, rule_id)
    problems = find_rule_problems(
        connection, pattern, category, account_id, rule_id, place_id, direction
    )
    new_extras = _extras_after_edit(connection, rule_id, category.strip(), extras)
    problems += _extras_problems(connection, category, new_extras)
    _refuse_if_problems(problems)

    with db.write_transaction(connection):
        _store_extras(connection, rule_id, new_extras)
        connection.execute(
            _UPDATE_RULE_SQL,
            (
                pattern.strip(),
                category.strip(),
                account_id,
                place_id,
                int(needs_review),
                categories.clean_text(note),
                direction,
                rule_id,
            ),
        )


def set_rule_categories(
    connection: sqlite3.Connection,
    rule_id: int,
    category: str | None,
    extras: Sequence[str],
) -> None:
    """Change only a rule's category and its extras (the Categories window).

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule to change.
        category: The new main category.
        extras: The new extra categories, in order.

    Raises:
        RuleError: If the rule does not exist or a category is not allowed; nothing
            is stored.
    """
    _require_rule(connection, rule_id)
    rule = connection.execute(
        "SELECT pattern, account_id, place_id, needs_review, note, direction"
        " FROM rules WHERE rule_id = ?",
        (rule_id,),
    ).fetchone()
    update_rule(
        connection,
        rule_id,
        rule["pattern"],
        category or "",
        rule["account_id"],
        rule["place_id"],
        needs_review=bool(rule["needs_review"]),
        note=rule["note"],
        direction=rule["direction"],
        extras=extras,
    )


def read_rule_text(connection: sqlite3.Connection, rule_id: int) -> tuple[str, str]:
    """Read a rule's text and its category.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule.

    Returns:
        `(text to find, category)`.

    Raises:
        RuleError: If the rule does not exist.
    """
    _require_rule(connection, rule_id)
    row = connection.execute(
        "SELECT pattern, category FROM rules WHERE rule_id = ?", (rule_id,)
    ).fetchone()
    return row["pattern"], row["category"]


def read_rule_extras(connection: sqlite3.Connection, rule_id: int) -> tuple[str, ...]:
    """Read the extra categories a rule gives.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule.

    Returns:
        Their names, in the order they were chosen.
    """
    rows = connection.execute(
        "SELECT category FROM rule_extra_categories WHERE rule_id = ?"
        " ORDER BY position, category",
        (rule_id,),
    )
    return tuple(row["category"] for row in rows)


def _extras_after_edit(
    connection: sqlite3.Connection,
    rule_id: int,
    category: str,
    extras: Sequence[str] | None,
) -> tuple[str, ...]:
    """Work out a rule's extras after an edit, with the swap done.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule, still as it was before the edit.
        category: Its new category.
        extras: The chosen extras, or None to keep the stored ones.

    Returns:
        The extras to store.
    """
    chosen = read_rule_extras(connection, rule_id) if extras is None else tuple(extras)
    old = connection.execute(
        "SELECT category FROM rules WHERE rule_id = ?", (rule_id,)
    ).fetchone()["category"]
    if category != old and category in chosen:
        return extra_lists.swapped(connection, old, chosen, category)
    return chosen


def _extras_problems(
    connection: sqlite3.Connection, category: str | None, extras: Sequence[str]
) -> list[str]:
    """Check a rule's extra categories.

    Args:
        connection: An open connection from `db.connect()`.
        category: The rule's own category.
        extras: The chosen extras.

    Returns:
        A message if an extra is built in, not listed, given twice, the same as the
        category, or on a `transfer` rule; else an empty list.
    """
    problem = extra_lists.find_problem(connection, (category or "").strip(), extras)
    return [] if problem is None else [problem]


def _store_extras(
    connection: sqlite3.Connection, rule_id: int, extras: Sequence[str]
) -> None:
    """Put a checked list of extras in place of a rule's old one.

    Args:
        connection: An open connection, inside a write transaction.
        rule_id: The rule.
        extras: The checked names, in order.
    """
    connection.execute(
        "DELETE FROM rule_extra_categories WHERE rule_id = ?", (rule_id,)
    )
    for position, name in enumerate(extras, start=1):
        connection.execute(
            "INSERT INTO rule_extra_categories (rule_id, category, position)"
            " VALUES (?, ?, ?)",
            (rule_id, name, position),
        )


def _require_rule(connection: sqlite3.Connection, rule_id: int) -> None:
    """Refuse a change to a rule that no longer exists.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule to be changed.

    Raises:
        RuleError: If there is no such rule.
    """
    exists = connection.execute(
        "SELECT 1 FROM rules WHERE rule_id = ?", (rule_id,)
    ).fetchone()
    if exists is None:
        raise RuleError("This rule no longer exists.")


def set_rule_review(
    connection: sqlite3.Connection, rule_id: int, needs_review: bool
) -> None:
    """Turn a rule's review choice on or off.

    Rows are not changed: the view reads the flag every time, so turning it
    off again is a clean undo. A row already decided by hand never comes back
    to the Review page.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule to change.
        needs_review: True to send the rows it decides to the Review page.

    Raises:
        RuleError: If the rule does not exist.
    """
    _require_rule(connection, rule_id)
    with db.write_transaction(connection):
        connection.execute(
            "UPDATE rules SET needs_review = ? WHERE rule_id = ?",
            (int(needs_review), rule_id),
        )


def set_rule_note(
    connection: sqlite3.Connection, rule_id: int, note: str | None
) -> None:
    """Set or clear a rule's note.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule to change.
        note: The new note; None or empty text clears it.

    Raises:
        RuleError: If the rule does not exist.
    """
    _require_rule(connection, rule_id)
    with db.write_transaction(connection):
        connection.execute(
            "UPDATE rules SET note = ? WHERE rule_id = ?",
            (categories.clean_text(note), rule_id),
        )


def delete_rule(connection: sqlite3.Connection, rule_id: int) -> bool:
    """Delete a rule. Every row it decided goes back to what it was before.

    Args:
        connection: An open connection from `db.connect()`.
        rule_id: The rule to delete.

    Returns:
        True if a rule was deleted, False if there was no such rule.
    """
    with db.write_transaction(connection):
        cursor = connection.execute("DELETE FROM rules WHERE rule_id = ?", (rule_id,))
    return cursor.rowcount > 0


def list_rules(
    connection: sqlite3.Connection, filters: queries.Filters
) -> pd.DataFrame:
    """List the rules with how many rows each one decides.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Dates and person; `rows_decided` counts only rows in them.

    Returns:
        One row per rule with the `RULE_COLUMNS`, ordered by lowercase text
        then `rule_id`. `account_name` is "All accounts" for a general rule,
        and `place_name` is "Anywhere" for a rule with no place.
        `rows_decided` counts rows where this rule set the category (a row
        corrected by hand is not counted). `direction` is the label "Both",
        "In" or "Out".
    """
    decided = queries.count_rows_decided_by_rule(connection, filters)

    # Build plain dicts, then sort by lowercase text and id.
    rule_rows = []
    list_parameters = (
        TRANSFER_CATEGORY,
        categories.TRANSFER_GROUP,
        categories.NO_GROUP,
    )
    for row in connection.execute(_LIST_RULES_SQL, list_parameters).fetchall():
        rule_rows.append(
            {
                "rule_id": row["rule_id"],
                "pattern": row["pattern"],
                "category": row["category"],
                "category_group": row["category_group"],
                "needs_review": bool(row["needs_review"]),
                "note": row["note"],
                "account_id": row["account_id"],
                "account_name": row["account_name"] or ALL_ACCOUNTS_LABEL,
                "place_id": row["place_id"],
                "place_name": row["place_name"] or ANYWHERE_LABEL,
                "rows_decided": decided.get(row["rule_id"], 0),
                "direction": DIRECTION_LABELS[row["direction"]],
                "extra_categories": row["extra_categories"],
            }
        )
    rule_rows.sort(key=lambda rule: (rule["pattern"].lower(), rule["rule_id"]))

    return queries.to_frame(rule_rows, RULE_COLUMNS, _RULE_DTYPES)
