"""The lists of extra categories: reading, checking, swapping and storing them.

How it fits the app: a row has one *primary* category, which every total uses, and
any number of *extra* categories. Three modules write extras:
`extra_categories.py` (the Categories window), `records.py` (picking an extra as the
primary) and `splits.py` (a receipt that is split again); `rules.py` checks a rule's
extras the same way. What they share lives here, so the rules are written once.

Which list counts for a row is decided by the view `v_effective_transactions`
(`finance/views.sql`), not here. It gives the list as *JSON*, a common way to write
a list as text: `["Fun", "Subscriptions"]`.

The functions that write open no database transaction of their own: they are always
one part of a bigger save, which must be kept or undone as a whole.
"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from finance import categories

SPECIAL_EXTRA_MESSAGE = "'{name}' cannot be an extra category."
SAME_AS_MAIN_MESSAGE = "'{name}' is already the main category."
TWICE_MESSAGE = "'{name}' is in the list twice."
NO_EXTRAS_MESSAGE = "'{name}' cannot have extra categories. Take them off first."


class ExtraCategoryError(ValueError):
    """A change to a row's categories was refused and nothing was stored.

    The message is written for the screen.
    """


@dataclass(frozen=True)
class ShownCategories:
    """The categories a row or piece shows now.

    Attributes:
        primary: Its one primary category.
        extras: Its extra categories, in the order they were chosen.
        source: `hand`, `rule`, or None when it has no extras.
    """

    primary: str
    extras: tuple[str, ...]
    source: str | None


def names_from_json(text: str | None) -> tuple[str, ...]:
    """Turn the view's list text into names.

    Args:
        text: Text such as `["Fun"]`, or None.

    Returns:
        The names; empty for no list.
    """
    return tuple(json.loads(text)) if text else ()


def read_shown(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> ShownCategories | None:
    """Read the categories a row or piece shows now.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row (the receipt, for a piece).
        split_id: The piece, or None for a whole row.

    Returns:
        Its categories, or None when the view has no such row (a receipt that is
        split shows only its pieces; a possible duplicate is left out).
    """
    row = connection.execute(
        "SELECT category, extra_categories, extras_source"
        " FROM v_effective_transactions WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    ).fetchone()
    if row is None:
        return None
    return ShownCategories(
        row["category"], names_from_json(row["extra_categories"]), row["extras_source"]
    )


def swapped(
    connection: sqlite3.Connection,
    primary: str,
    extras: Sequence[str],
    new_primary: str,
) -> tuple[str, ...]:
    """Work out the extras after one of them becomes the primary.

    The old primary takes its place in the list, so nothing the row belonged to is
    lost: Fun with the extra Subscriptions becomes Subscriptions with the extra Fun.

    Args:
        connection: An open connection from `db.connect()`.
        primary: The old primary.
        extras: The old extras, with `new_primary` among them.
        new_primary: The extra that becomes the primary.

    Returns:
        The new extras, no name twice. An old primary that cannot be an extra is left
        out: `transfer`, `uncategorized`, and a name that is not in the category list
        (Break up and Cash entry accept one typed by hand).
    """
    names = [primary if name == new_primary else name for name in extras]
    # The built-in names are not in the list either, so one check covers them all.
    kept = [name for name in names if categories.is_listed(connection, name)]
    # A dict keeps its keys once each, in the order they first came.
    return tuple(dict.fromkeys(kept))


def find_problem(
    connection: sqlite3.Connection, primary: str, extras: Sequence[str]
) -> str | None:
    """Say what is wrong with a list of extras.

    Args:
        connection: An open connection from `db.connect()`.
        primary: The primary category they go with.
        extras: The chosen extras.

    Returns:
        A message for the screen, or None when the list may be saved.
    """
    if extras and primary in categories.SPECIAL_CATEGORIES:
        return NO_EXTRAS_MESSAGE.format(name=primary)
    seen = set()
    for name in extras:
        if name in categories.SPECIAL_CATEGORIES:
            return SPECIAL_EXTRA_MESSAGE.format(name=name)
        if name == primary:
            return SAME_AS_MAIN_MESSAGE.format(name=name)
        if name in seen:
            return TWICE_MESSAGE.format(name=name)
        if not categories.is_listed(connection, name):
            return categories.unlisted_message(name)
        seen.add(name)
    return None


def read_hand_list(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> tuple[str, ...] | None:
    """Read the list set by hand on exactly this row or piece.

    Unlike `read_shown`, it says nothing about lists that come from elsewhere (a
    rule, or the receipt a piece belongs to).

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.

    Returns:
        The stored names (possibly none), or None when no list was set here.
    """
    if split_id is None:
        marked = connection.execute(
            "SELECT 1 FROM overrides WHERE transaction_id = ? AND extras_by_hand = 1",
            (transaction_id,),
        ).fetchone()
    else:
        marked = connection.execute(
            "SELECT 1 FROM transaction_splits"
            " WHERE split_id = ? AND extras_by_hand = 1",
            (split_id,),
        ).fetchone()
    if marked is None:
        return None
    rows = connection.execute(
        "SELECT category FROM extra_categories"
        " WHERE transaction_id = ? AND split_id IS ? ORDER BY position, extra_id",
        (transaction_id, split_id),
    )
    return tuple(row["category"] for row in rows)


def store_hand_list(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    names: Sequence[str],
) -> None:
    """Put a hand-made list in place of whatever was set on this row or piece.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.
        names: The checked names; none at all means "this row has no extras".
    """
    clear_hand_list(connection, transaction_id, split_id)
    for position, name in enumerate(names, start=1):
        connection.execute(
            "INSERT INTO extra_categories (transaction_id, split_id, category,"
            " position) VALUES (?, ?, ?, ?)",
            (transaction_id, split_id, name, position),
        )
    # The mark is what makes an empty list count (see `schema.sql`).
    if split_id is None:
        connection.execute(
            "INSERT INTO overrides (transaction_id, extras_by_hand) VALUES (?, 1)"
            " ON CONFLICT (transaction_id) DO UPDATE SET extras_by_hand = 1",
            (transaction_id,),
        )
    else:
        connection.execute(
            "UPDATE transaction_splits SET extras_by_hand = 1 WHERE split_id = ?",
            (split_id,),
        )


def clear_hand_list(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> None:
    """Forget the list set by hand on this row or piece, and its mark.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.
    """
    connection.execute(
        "DELETE FROM extra_categories WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    )
    if split_id is None:
        connection.execute(
            "UPDATE overrides SET extras_by_hand = 0 WHERE transaction_id = ?",
            (transaction_id,),
        )
    else:
        connection.execute(
            "UPDATE transaction_splits SET extras_by_hand = 0 WHERE split_id = ?",
            (split_id,),
        )
