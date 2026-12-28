"""Items: things bought and possibly resold, such as a van or a couch.

An item groups the transactions that belong together (what you paid, what you
sold it for) so the app can show cost, proceeds, and net across years.

Why links live in the `item_links` table and not on the transaction: raw bank
rows are never edited, so the link is stored beside the row, the same way an
override holds a category. Linking never touches `transactions`.

An item's status (`held` or `sold`) is set by the user, not worked out from
its sales, because an item can be sold in parts and only the user knows when
it is really gone.

A link belongs to one whole row, or to one PIECE of a split receipt (so a
supermarket bill can have one piece linked to the van and the rest not). The
database refuses links that do not fit (a sale on money out, a link on one
half of a transfer); the checks here give friendlier messages first.

All SQL is parameterized: values are passed separately with `?`.
"""

import sqlite3

import pandas as pd

from finance import db, deleted_guards, refund_guards
from finance.money import (
    parse_typed_cents,
    require_whole_cents,
    typed_amount_advice,
)
from finance.records import CURRENCY_PATTERN, is_in_confirmed_pair

HELD = "held"
SOLD = "sold"
ITEM_STATUSES = (HELD, SOLD)

# What a linked transaction is for. Purchase, cost, and fee are money spent on
# the item; a sale is money received from selling it.
PURCHASE = "purchase"
COST = "cost"
FEE = "fee"
SALE = "sale"
ITEM_ROLES = (PURCHASE, COST, FEE, SALE)


class ItemError(ValueError):
    """A plain-language refusal about an item or a link; nothing changed."""


def _check_estimate(cents: int | None, currency: str | None) -> None:
    """Check that an estimated resale value has both an amount and a currency.

    Args:
        cents: The estimate in whole cents, or None.
        currency: The estimate's currency code, or None.

    Raises:
        ValueError: If only one of the two is given.
        TypeError: If the amount is not a whole number of cents.
    """
    if (cents is None) != (currency is None):
        raise ValueError(
            "estimated_resale_cents and estimated_resale_currency go together: "
            "give both or neither"
        )
    if cents is not None:
        require_whole_cents(cents, "estimated_resale_cents")


def _check_item_exists(connection: sqlite3.Connection, item_id: int) -> None:
    """Raise a clear error if there is no such item.

    Args:
        connection: An open connection from `db.connect()`.
        item_id: The item to look for.

    Raises:
        ValueError: If no item has this id.
    """
    row = connection.execute(
        "SELECT 1 FROM items WHERE item_id = ?", (item_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"no item with item_id {item_id}")


def _amount_of(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> int:
    """Read the amount a link is about: the piece's, else the row's.

    Args:
        connection: An open connection.
        transaction_id: The transaction.
        split_id: The piece, or None for the whole row.

    Returns:
        The amount in cents.

    Raises:
        ItemError: If the transaction does not exist, or the piece does not
            belong to it, or the transaction is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id, ItemError)
    if split_id is None:
        row = connection.execute(
            "SELECT amount_cents FROM transactions WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"no transaction with transaction_id {transaction_id}")
        return int(row["amount_cents"])

    row = connection.execute(
        "SELECT amount_cents FROM transaction_splits"
        " WHERE split_id = ? AND parent_transaction_id = ?",
        (split_id, transaction_id),
    ).fetchone()
    if row is None:
        raise ItemError("That piece does not belong to this transaction.")
    return int(row["amount_cents"])


def check_role_fits_direction(role: str, amount_cents: int) -> None:
    """Refuse a sale on money out, or a purchase, cost, or fee on money in.

    Args:
        role: One of `ITEM_ROLES`.
        amount_cents: The amount of the row or piece being linked.

    Raises:
        ItemError: If the role does not fit the direction of the money.
    """
    if role == SALE and amount_cents <= 0:
        raise ItemError("A sale must be money coming in.")
    if role != SALE and amount_cents > 0:
        raise ItemError("A purchase, cost, or fee must be money going out.")


def _check_link_allowed(
    connection: sqlite3.Connection,
    transaction_id: int,
    item_id: int,
    role: str,
    split_id: int | None = None,
) -> None:
    """Check that a transaction (or piece) can be linked to an item in this role.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction to link.
        item_id: The item to link it to.
        role: One of `ITEM_ROLES`.
        split_id: The piece being linked, or None for a whole row.

    Raises:
        ValueError: If the role is unknown, or the item or transaction does
            not exist.
        ItemError: (a `ValueError`) if the row or piece is already linked, a
            split receipt is linked as a whole, the role does not fit the
            direction, the row is half of a transfer, or it is a refund linked to
            its purchase.
    """
    if role not in ITEM_ROLES:
        allowed = ", ".join(ITEM_ROLES)
        raise ValueError(f"role must be one of: {allowed}; got {role!r}")
    _check_item_exists(connection, item_id)
    amount_cents = _amount_of(connection, transaction_id, split_id)

    if split_id is None and _has_pieces(connection, transaction_id):
        raise ItemError(
            "This receipt is broken up. Link its pieces instead of the whole."
        )
    if is_in_confirmed_pair(connection, transaction_id):
        raise ItemError("A row that is part of a transfer cannot be linked.")
    check_role_fits_direction(role, amount_cents)
    if refund_guards.is_linked_refund(connection, (transaction_id, split_id)):
        raise ItemError(
            refund_guards.refusal_for_link(
                connection, transaction_id, refund_guards.RESALE_MESSAGE, split_id
            )
        )

    # `IS ?` matches NULL (a whole row) as well as a piece's id.
    existing = connection.execute(
        "SELECT item_id FROM item_links WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    ).fetchone()
    if existing is not None:
        raise ItemError(
            f"transaction {transaction_id} is already linked to item "
            f"{existing['item_id']}; unlink it first"
        )


def _has_pieces(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a transaction has been broken up into pieces.

    Args:
        connection: An open connection.
        transaction_id: The transaction.

    Returns:
        True if it has at least one piece.
    """
    row = connection.execute(
        "SELECT 1 FROM transaction_splits WHERE parent_transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    return row is not None


def add_item(
    connection: sqlite3.Connection,
    name: str,
    notes: str | None = None,
    estimated_resale_cents: int | None = None,
    estimated_resale_currency: str | None = None,
) -> int:
    """Add an item. It starts as `held`.

    Args:
        connection: An open connection from `db.connect()`.
        name: What it is, such as "Van". Spaces around it are removed. Not
            unique (two couches are allowed).
        notes: Free text, or None.
        estimated_resale_cents: What you expect to sell it for, in whole
            cents, or None. Must be given together with the currency.
        estimated_resale_currency: Three upper-case letters, or None.

    Returns:
        The new `item_id`.

    Raises:
        ItemError: If the name is empty (or only spaces).
        ValueError: If only half an estimate is given.
        TypeError: If the estimate is not whole cents.
        sqlite3.IntegrityError: If the database refuses the row (for example
            a lower-case currency).
    """
    name = name.strip()
    if name == "":
        raise ItemError("An item needs a name.")
    _check_estimate(estimated_resale_cents, estimated_resale_currency)

    cursor = connection.execute(
        "INSERT INTO items (name, notes, estimated_resale_cents,"
        " estimated_resale_currency) VALUES (?, ?, ?, ?)",
        (name, notes, estimated_resale_cents, estimated_resale_currency),
    )
    return int(cursor.lastrowid)


def set_item_status(connection: sqlite3.Connection, item_id: int, status: str) -> None:
    """Mark an item as held or sold.

    Linking a sale does not change the status by itself, because an item can
    be sold in parts.

    Args:
        connection: An open connection from `db.connect()`.
        item_id: The item to change.
        status: `held` or `sold`.

    Raises:
        ValueError: If the status is unknown or the item does not exist.
    """
    if status not in ITEM_STATUSES:
        allowed = ", ".join(ITEM_STATUSES)
        raise ValueError(f"status must be one of: {allowed}; got {status!r}")
    _check_item_exists(connection, item_id)

    connection.execute(
        "UPDATE items SET status = ? WHERE item_id = ?", (status, item_id)
    )


def link_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    item_id: int,
    role: str,
    split_id: int | None = None,
) -> None:
    """Link a transaction (or one piece of a split receipt) to an item.

    The transaction row is never changed. A row, or a piece, can belong to at
    most one item.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction to link.
        item_id: The item it belongs to.
        role: `purchase`, `cost`, `fee`, or `sale`.
        split_id: The piece to link, or None to link the whole row.

    Raises:
        ValueError: If the role is unknown, the item or transaction does not
            exist, or the transaction is already linked. Nothing is stored.
    """
    _check_link_allowed(connection, transaction_id, item_id, role, split_id)
    connection.execute(
        "INSERT INTO item_links (transaction_id, split_id, item_id, role)"
        " VALUES (?, ?, ?, ?)",
        (transaction_id, split_id, item_id, role),
    )


def unlink_transaction(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None = None
) -> bool:
    """Remove the item link of a transaction, or of one piece of it.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction to unlink.
        split_id: The piece to unlink, or None for the whole row.

    Returns:
        True if there was a link to remove, False if there was none.

    Raises:
        ItemError: If the row is a refund that belongs to the item only because its
            purchase does, or if it is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id, ItemError)
    refusal = refund_guards.refusal_for_edit(
        connection, (transaction_id, split_id), "item"
    )
    if refusal is not None:
        raise ItemError(refusal)
    cursor = connection.execute(
        "DELETE FROM item_links WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    )
    return cursor.rowcount > 0


def set_link_role(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    role: str,
) -> None:
    """Change the role of an existing link (for example cost to fee).

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The linked transaction.
        split_id: The linked piece, or None for a whole row.
        role: The new role.

    Raises:
        ValueError: If the role is unknown.
        ItemError: If there is no such link or the role does not fit the
            direction of the money.
    """
    if role not in ITEM_ROLES:
        allowed = ", ".join(ITEM_ROLES)
        raise ValueError(f"role must be one of: {allowed}; got {role!r}")
    amount_cents = _amount_of(connection, transaction_id, split_id)
    check_role_fits_direction(role, amount_cents)

    cursor = connection.execute(
        "UPDATE item_links SET role = ? WHERE transaction_id = ? AND split_id IS ?",
        (role, transaction_id, split_id),
    )
    if cursor.rowcount == 0:
        raise ItemError("That row is not linked to an item.")


def suggested_role(connection: sqlite3.Connection, item_id: int) -> str:
    """Suggest a role for the next money-out row linked to an item.

    Args:
        connection: An open connection from `db.connect()`.
        item_id: The item.

    Returns:
        `purchase` if the item has no purchase yet, otherwise `cost`.
    """
    row = connection.execute(
        "SELECT 1 FROM item_links WHERE item_id = ? AND role = ?",
        (item_id, PURCHASE),
    ).fetchone()
    return COST if row is not None else PURCHASE


def merge_items(
    connection: sqlite3.Connection, keep_item_id: int, remove_item_id: int
) -> int:
    """Combine two items into one, keeping the first.

    Every link of the removed item moves to the kept item. The kept item
    keeps its own name, status, and estimated resale value; the removed
    item's notes are added to the end of the kept item's notes.

    Args:
        connection: An open connection from `db.connect()`.
        keep_item_id: The item that stays.
        remove_item_id: The item that is folded into it and deleted.

    Returns:
        How many links moved.

    Raises:
        ItemError: If both are the same item.
        ValueError: If either item does not exist.
    """
    with db.write_transaction(connection):
        return merge_items_in_open_transaction(connection, keep_item_id, remove_item_id)


def merge_items_in_open_transaction(
    connection: sqlite3.Connection, keep_item_id: int, remove_item_id: int
) -> int:
    """Do the work of `merge_items` inside a write transaction already open.

    `linking.apply_link` merges as one step of a bigger all-or-nothing change,
    and SQLite cannot start a transaction inside another.

    Args:
        connection: An open connection, inside a write transaction.
        keep_item_id: The item that stays.
        remove_item_id: The item that is folded into it and deleted.

    Returns:
        How many links moved.

    Raises:
        ItemError: If both are the same item.
        ValueError: If either item does not exist.
    """
    if keep_item_id == remove_item_id:
        raise ItemError("An item cannot be merged into itself.")
    _check_item_exists(connection, keep_item_id)
    _check_item_exists(connection, remove_item_id)

    removed_notes = connection.execute(
        "SELECT notes FROM items WHERE item_id = ?", (remove_item_id,)
    ).fetchone()["notes"]
    if removed_notes:
        _append_notes(connection, keep_item_id, removed_notes)
    cursor = connection.execute(
        "UPDATE item_links SET item_id = ? WHERE item_id = ?",
        (keep_item_id, remove_item_id),
    )
    connection.execute("DELETE FROM items WHERE item_id = ?", (remove_item_id,))
    return cursor.rowcount


def _append_notes(
    connection: sqlite3.Connection, item_id: int, extra_notes: str
) -> None:
    """Add text to the end of an item's notes, on a new line.

    Args:
        connection: An open connection, inside a write transaction.
        item_id: The item.
        extra_notes: The text to add.
    """
    current = connection.execute(
        "SELECT notes FROM items WHERE item_id = ?", (item_id,)
    ).fetchone()["notes"]
    combined = f"{current}\n{extra_notes}" if current else extra_notes
    connection.execute(
        "UPDATE items SET notes = ? WHERE item_id = ?", (combined, item_id)
    )


def _parse_estimate(text: str | None, default_currency: str) -> tuple:
    """Read estimate text such as `300.00` or `300.00 NZD`.

    Args:
        text: What was typed; empty or None clears the estimate.
        default_currency: The currency used when the text has no code.

    Returns:
        `(cents, currency)`, or `(None, None)` to clear the estimate.

    Raises:
        ItemError: Naming "Estimated resale value" if the text cannot be read.
    """
    if text is None or text.strip() == "":
        return None, None

    amount_text, _, code = text.strip().partition(" ")
    currency = code.strip().upper() or default_currency
    advice = typed_amount_advice(amount_text)
    if advice:
        raise ItemError(f"Estimated resale value: {advice}")
    try:
        cents = parse_typed_cents(amount_text)
    except ValueError as error:
        raise ItemError(
            "Estimated resale value: type an amount such as 300.00 or 300.00 NZD."
        ) from error
    if CURRENCY_PATTERN.fullmatch(currency) is None:
        raise ItemError(
            "Estimated resale value: the currency must be three letters, such as NZD."
        )
    return cents, currency


def update_item(
    connection: sqlite3.Connection,
    item_id: int,
    field: str,
    value: str | None,
    default_currency: str,
) -> None:
    """Change one field of an item: name, status, notes, or estimate.

    No linked row changes.

    Args:
        connection: An open connection from `db.connect()`.
        item_id: The item.
        field: `name`, `status`, `notes`, or `estimate`.
        value: The new text. For `estimate`, `300.00` or `300.00 NZD`; empty
            clears both the amount and the currency.
        default_currency: The currency an estimate without a code means.

    Raises:
        ItemError: With a plain message naming the field, if the value is not
            allowed.
        ValueError: If the item or the field does not exist.
    """
    _check_item_exists(connection, item_id)
    if field == "name":
        new_name = (value or "").strip()
        if new_name == "":
            raise ItemError("Name: an item needs a name.")
        connection.execute(
            "UPDATE items SET name = ? WHERE item_id = ?", (new_name, item_id)
        )
    elif field == "status":
        if value not in ITEM_STATUSES:
            raise ItemError("Status: choose held or sold.")
        set_item_status(connection, item_id, value)
    elif field == "notes":
        notes = (value or "").strip() or None
        connection.execute(
            "UPDATE items SET notes = ? WHERE item_id = ?", (notes, item_id)
        )
    elif field == "estimate":
        cents, currency = _parse_estimate(value, default_currency)
        connection.execute(
            "UPDATE items SET estimated_resale_cents = ?,"
            " estimated_resale_currency = ? WHERE item_id = ?",
            (cents, currency, item_id),
        )
    else:
        raise ValueError(f"unknown item field {field!r}")


def delete_item(connection: sqlite3.Connection, item_id: int) -> int:
    """Delete an item and its links. The rows themselves are untouched.

    Args:
        connection: An open connection from `db.connect()`.
        item_id: The item.

    Returns:
        How many links were removed.

    Raises:
        ValueError: If the item does not exist.
    """
    _check_item_exists(connection, item_id)
    with db.write_transaction(connection):
        cursor = connection.execute(
            "DELETE FROM item_links WHERE item_id = ?", (item_id,)
        )
        connection.execute("DELETE FROM items WHERE item_id = ?", (item_id,))
    return cursor.rowcount


def list_item_choices(connection: sqlite3.Connection) -> pd.DataFrame:
    """List items for a drop-down, with the date each was first bought.

    Two items can share a name (two couches); the first purchase date tells
    them apart.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Columns `item_id`, `name`, `status`, `first_purchase_date` (None when
        nothing is linked as a purchase), ordered by name.
    """
    rows = connection.execute(
        "SELECT i.item_id, i.name, i.status,"
        " (SELECT MIN(v.counts_on) FROM v_effective_transactions AS v"
        "  WHERE v.item_id = i.item_id AND v.item_role = ?)"
        " AS first_purchase_date"
        " FROM items AS i ORDER BY lower(i.name), i.item_id",
        (PURCHASE,),
    ).fetchall()
    return pd.DataFrame(
        [dict(row) for row in rows],
        columns=["item_id", "name", "status", "first_purchase_date"],
    )
