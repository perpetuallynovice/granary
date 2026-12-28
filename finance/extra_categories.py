"""Saving a row's primary and extra categories together (the Categories window).

How it fits the app: "+ add another" in a Category drop-down opens a small window
with the row's main (primary) category and its extras. This file reads what the
window shows and saves what it sends back. The lists themselves are kept by
`finance/extra_lists.py`.

Both kinds of category are saved in one database *transaction*: a group of changes
that is stored as a whole or not at all, so a refused extra never leaves a
half-saved row behind.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from finance import categories, db, deleted_guards, extra_lists, records, refund_guards
from finance.extra_lists import ExtraCategoryError

TRANSFER_REFUSAL = "This row is a transfer, and a transfer has no extra categories."
CHOOSE_MAIN_MESSAGE = "Choose a main category first."
ROW_GONE_MESSAGE = "This row changed meanwhile. Close the window and look again."

_ROW_SQL = (
    "SELECT v.description, v.amount_cents, v.currency, v.txn_date, v.category,"
    " r.pattern AS matching_pattern"
    " FROM v_effective_transactions AS v"
    " LEFT JOIN rules AS r ON r.rule_id = v.matching_rule_id"
    " WHERE v.transaction_id = ? AND v.split_id IS ?"
)


@dataclass(frozen=True)
class RowCategories:
    """Everything the Categories window shows about one row or piece.

    Attributes:
        description: The bank's text.
        amount_cents: The amount in the row's own currency.
        currency: That currency's code.
        txn_date: The date, `YYYY-MM-DD`.
        primary: The primary category (it may be `uncategorized`).
        extras: The extra categories shown now.
        source: `hand`, `rule`, or None when there are no extras.
        rule_pattern: The text of the rule that matches the row, or None.
        can_use_rule: True when a list was set by hand on this very row and a rule
            matches it, so "Use the rule's again" makes sense.
        refusal: Why this row's categories cannot be changed here (a transfer, or a
            refund that follows its purchase), or None.
    """

    description: str
    amount_cents: int
    currency: str
    txn_date: str
    primary: str
    extras: tuple[str, ...]
    source: str | None
    rule_pattern: str | None
    can_use_rule: bool
    refusal: str | None


def read_extras(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> RowCategories:
    """Read what the Categories window shows for one row.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row (the receipt, for a piece).
        split_id: The piece, or None for a whole row.

    Returns:
        The row and its categories.

    Raises:
        ExtraCategoryError: If the row no longer exists as shown.
    """
    row = connection.execute(_ROW_SQL, (transaction_id, split_id)).fetchone()
    shown = extra_lists.read_shown(connection, transaction_id, split_id)
    if row is None or shown is None:
        raise ExtraCategoryError(ROW_GONE_MESSAGE)
    hand_list = extra_lists.read_hand_list(connection, transaction_id, split_id)
    return RowCategories(
        description=row["description"],
        amount_cents=row["amount_cents"],
        currency=row["currency"],
        txn_date=row["txn_date"],
        primary=shown.primary,
        extras=shown.extras,
        source=shown.source,
        rule_pattern=row["matching_pattern"],
        can_use_rule=(
            hand_list is not None
            and row["matching_pattern"] is not None
            and _follows_rules(connection, split_id)
        ),
        refusal=_refusal(connection, transaction_id, split_id, shown.primary),
    )


def _follows_rules(connection: sqlite3.Connection, split_id: int | None) -> bool:
    """Say whether a rule's extras could reach this row.

    A piece with a category of its own never takes a rule's extras: the receipt was
    split because only part of it belongs there.

    Args:
        connection: An open connection from `db.connect()`.
        split_id: The piece, or None for a whole row.

    Returns:
        False only for a piece with its own category.
    """
    if split_id is None:
        return True
    piece = connection.execute(
        "SELECT category FROM transaction_splits WHERE split_id = ?", (split_id,)
    ).fetchone()
    return piece["category"] is None


def _refusal(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    primary: str,
) -> str | None:
    """Say why a row's categories cannot be changed in the window, if they cannot.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.
        primary: Its primary category.

    Returns:
        A message for the screen for a transfer and for a refund that takes its
        categories from its purchase, otherwise None.
    """
    follows = refund_guards.refusal_for_edit(
        connection, (transaction_id, split_id), "extra_categories"
    )
    if follows is not None:
        return follows
    is_transfer = primary == categories.TRANSFER_NAME
    if is_transfer or records.is_in_confirmed_pair(connection, transaction_id):
        return TRANSFER_REFUSAL
    return None


def save_categories(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    primary: str | None,
    extras: Sequence[str],
    keep_primary: bool,
) -> None:
    """Save the window's main category and extras, both or neither.

    Choosing one of the extras as the main category swaps the two.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row (the receipt, for a piece).
        split_id: The piece, or None for a whole row.
        primary: The chosen main category.
        extras: The chosen extras, in order.
        keep_primary: True on Transactions, where a main category that was not
            changed stays decided by whatever decided it. False on Review, where
            saving IS the decision, so it is stored as the user's choice.

    Raises:
        ExtraCategoryError: If the row is a transfer, a refund that follows its
            purchase, or gone, or a category may not be used. Nothing is stored.
    """
    with db.write_transaction(connection):
        save_in_open_transaction(
            connection, (transaction_id, split_id), primary, extras, keep_primary
        )


def save_in_open_transaction(
    connection: sqlite3.Connection,
    row: refund_guards.RowRef,
    primary: str | None,
    extras: Sequence[str],
    keep_primary: bool,
) -> None:
    """Do the work of `save_categories` inside a transaction the caller opened.

    The Review page uses it to store several rows in one transaction.

    Args:
        connection: An open connection, inside a write transaction.
        row: The row or piece.
        primary: The chosen main category.
        extras: The chosen extras, in order.
        keep_primary: As in `save_categories`.

    Raises:
        ExtraCategoryError: As in `save_categories`; the caller's transaction then
            rolls everything back.
    """
    deleted_guards.refuse_deleted(connection, row[0], ExtraCategoryError)
    before = extra_lists.read_shown(connection, *row)
    if before is None:
        raise ExtraCategoryError(ROW_GONE_MESSAGE)
    wanted = tuple(extras)
    if primary != before.primary and primary in wanted:
        wanted = extra_lists.swapped(connection, before.primary, wanted, primary)
    refusal = _refusal(connection, *row, before.primary)
    if refusal is not None:
        raise ExtraCategoryError(refusal)
    _refuse_bad_choice(connection, primary, wanted)

    if primary != before.primary or not keep_primary:
        records.store_category(connection, *row, primary)

    # Read again: the new primary may have changed which extras are shown. Extras
    # that already show as wanted stay where they come from (often the rule).
    now = extra_lists.read_shown(connection, *row)
    if now is None or now.extras != wanted:
        extra_lists.store_hand_list(connection, *row, wanted)


def _refuse_bad_choice(
    connection: sqlite3.Connection, primary: str | None, extras: Sequence[str]
) -> None:
    """Refuse categories that may not be saved from the window.

    Args:
        connection: An open connection from `db.connect()`.
        primary: The chosen main category.
        extras: The chosen extras.

    Raises:
        ExtraCategoryError: With the first problem, worded for the screen.
    """
    problem = None
    if not primary or primary in categories.SPECIAL_CATEGORIES:
        problem = CHOOSE_MAIN_MESSAGE
    if problem is None and not categories.is_listed(connection, primary):
        problem = categories.unlisted_message(primary)
    if problem is None:
        problem = extra_lists.find_problem(connection, primary, extras)
    if problem is not None:
        raise ExtraCategoryError(problem)


def use_rule_extras(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> None:
    """Take back a list set by hand, so the row follows its rule again.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row (the receipt, for a piece).
        split_id: The piece, or None for a whole row.

    Raises:
        ExtraCategoryError: If the row is a refund that follows its purchase, or is
            deleted.
    """
    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id, ExtraCategoryError)
        refusal = refund_guards.refusal_for_edit(
            connection, (transaction_id, split_id), "extra_categories"
        )
        if refusal is not None:
            raise ExtraCategoryError(refusal)
        extra_lists.clear_hand_list(connection, transaction_id, split_id)
