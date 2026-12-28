"""Small checks about refund links that many other modules need.

A *refund link* says that some money in is a refund of one purchase. A
working link makes the refund take its category, people, place and so on from the
purchase. So those cells of the refund cannot be edited, and a linked row may not
become something that would break the link (a transfer, a resale, a hidden duplicate).

How it fits the app: the modules that edit, split, pair or hide rows ask the questions
here first, to give a message that says what to do. The database's *triggers* (rules it
runs by itself, `schema.sql`) stay the guarantee. Making and removing links is in
`finance/refund_links.py`. These checks are in a file of their own because that one
imports `records` and `splits`, and those two need the checks: two files that import
each other cannot be loaded.
"""

import sqlite3

# A row reference: (transaction_id, split_id). split_id is None for a whole row.
RowRef = tuple[int, int | None]

FOLLOWS_PURCHASE_MESSAGE = (
    "This refund follows its purchase. Change the purchase, or unlink it."
)
BREAK_UP_MESSAGE = (
    "This row is linked to a refund or its purchase. Unlink it before breaking it up."
)
UNDO_BREAK_UP_MESSAGE = (
    "A piece of this row is linked to a refund or its purchase. Unlink it before"
    " undoing the break up."
)
REMOVE_PIECE_MESSAGE = (
    "A piece you removed is linked to a refund or its purchase. Unlink it first."
)
TRANSFER_MESSAGE = (
    "One of these rows is linked to a refund or its purchase. Unlink it first."
)
RESALE_MESSAGE = (
    "This refund is linked to its purchase, so it cannot be a sale. Unlink it first."
)
FLIP_MESSAGE = (
    "This row is linked to a refund or its purchase. Unlink it before changing"
    " between money in and money out."
)

# "Unlink it first" would lead nowhere: the link of a deleted row cannot be opened.
DELETED_LINK_MESSAGE = (
    "This row is linked to a refund or purchase that is deleted. Restore that one"
    " first, then unlink the two."
)

# The cells a linked refund takes from its purchase, by the name the editors use. Its
# note is not here: it stays the refund's own.
INHERITED_FIELDS = frozenset(
    {
        "category",
        "extra_categories",
        "money_in_kind",
        "for_whom",
        "for_people",
        "paid_by",
        "funded_by",
        "place",
        "omit_from_map",
        "flight",
        "item",
    }
)

_IS_LINKED_SQL = (
    "SELECT 1 FROM refund_links"
    " WHERE refund_transaction_id = ?1 OR purchase_transaction_id = ?1"
)
_IS_LINKED_TO_DELETED_SQL = (
    "SELECT 1 FROM refund_links AS l"
    " JOIN deleted_transactions AS gone ON gone.transaction_id"
    " IN (l.refund_transaction_id, l.purchase_transaction_id)"
    " WHERE gone.transaction_id <> ?1"
    " AND ?1 IN (l.refund_transaction_id, l.purchase_transaction_id)"
    # With a piece given, only the links of that piece count.
    " AND (?2 IS NULL OR ?2 IN (l.refund_split_id, l.purchase_split_id))"
)
_IS_LINKED_WHOLE_SQL = (
    "SELECT 1 FROM refund_links"
    " WHERE (refund_transaction_id = ?1 AND refund_split_id IS NULL)"
    " OR (purchase_transaction_id = ?1 AND purchase_split_id IS NULL)"
)
_IS_LINKED_PIECE_SQL = (
    "SELECT 1 FROM refund_links WHERE refund_split_id = ?1 OR purchase_split_id = ?1"
)
# `IS ?` matches NULL (a whole row) as well as a piece's id.
_IS_LINKED_REFUND_SQL = (
    "SELECT 1 FROM refund_links"
    " WHERE refund_transaction_id = ? AND refund_split_id IS ?"
)
_WORKING_LINK_SQL = (
    "SELECT 1 FROM v_effective_transactions"
    " WHERE transaction_id = ? AND split_id IS ?"
    " AND refund_link_id IS NOT NULL AND refund_link_on_hold = 0"
)


def is_linked(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a bank row, or any piece of it, is in a refund link.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.

    Returns:
        True on either side, as the refund or as the purchase.
    """
    found = connection.execute(_IS_LINKED_SQL, (transaction_id,)).fetchone()
    return found is not None


def refusal_for_link(
    connection: sqlite3.Connection,
    transaction_id: int,
    message: str,
    split_id: int | None = None,
) -> str:
    """Say what to do about a link that is in the way.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The linked bank row.
        message: What to say in the usual case, such as `BREAK_UP_MESSAGE`.
        split_id: The piece whose links are in the way, or None for all of the row.

    Returns:
        `message`, or that a deleted row has to be restored before unlinking.
    """
    found = connection.execute(
        _IS_LINKED_TO_DELETED_SQL, (transaction_id, split_id)
    ).fetchone()
    return message if found is None else DELETED_LINK_MESSAGE


def is_linked_whole(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether the WHOLE row (not a piece of it) is in a refund link.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.

    Returns:
        True on either side.
    """
    found = connection.execute(_IS_LINKED_WHOLE_SQL, (transaction_id,)).fetchone()
    return found is not None


def is_linked_piece(connection: sqlite3.Connection, split_id: int) -> bool:
    """Say whether one piece of a broken-up row is in a refund link.

    Args:
        connection: An open connection from `db.connect()`.
        split_id: The piece.

    Returns:
        True on either side.
    """
    found = connection.execute(_IS_LINKED_PIECE_SQL, (split_id,)).fetchone()
    return found is not None


def is_linked_refund(connection: sqlite3.Connection, row: RowRef) -> bool:
    """Say whether this very row or piece is linked as a REFUND.

    Args:
        connection: An open connection from `db.connect()`.
        row: `(transaction_id, split_id)`.

    Returns:
        True for a refund with a purchase, also while the link is on hold.
    """
    return connection.execute(_IS_LINKED_REFUND_SQL, row).fetchone() is not None


def refusal_for_edit(
    connection: sqlite3.Connection, row: RowRef, field: str
) -> str | None:
    """Say why a cell of a linked refund cannot be edited, if it cannot.

    While a link is on hold (one side is a transfer or deleted), the refund
    goes by its own values, so they can be edited. That is also how a link gets off
    hold.

    Args:
        connection: An open connection from `db.connect()`.
        row: `(transaction_id, split_id)` of the edited row.
        field: What is edited: one of `INHERITED_FIELDS`, or anything else.

    Returns:
        A message for the screen, or None when the edit is allowed.
    """
    if field not in INHERITED_FIELDS:
        return None
    # The quick look first: nearly every edited row is in no link at all, and reading
    # the view is much slower.
    if not is_linked_refund(connection, row):
        return None
    works = connection.execute(_WORKING_LINK_SQL, row).fetchone() is not None
    return FOLLOWS_PURCHASE_MESSAGE if works else None
