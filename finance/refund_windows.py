"""What the refund windows on the Transactions page show, and which one opens.

How it fits the app: an opened row has a "Refund" line and an "Item" line. This file
decides which window the Refund line opens (`window_for`), and gathers what the two
refund windows show: the row that was clicked, the purchase that was picked with its
pieces, and the likely purchase. It only reads. Linking itself is
`finance/refund_links.py`.

The same rule writes the words on the line and opens the window, so the two agree. The
click still asks again (`window_of`), because the list on the screen may be old.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

import pandas as pd

from finance import categories, refund_suggestions
from finance.refund_guards import RowRef
from finance.refund_suggestions import MoneyLeft

# Which window belongs to a row.
REFUND_WINDOW = "refund"
LINKED_WINDOW = "linked"
RESALE_WINDOW = "resale"

_ROW_SQL = (
    "SELECT * FROM v_effective_transactions WHERE transaction_id = ? AND split_id IS ?"
)
# A whole receipt has no row of its own in the view, so any of its rows will do for its
# date, account and text.
_ANY_ROW_OF_SQL = (
    "SELECT * FROM v_effective_transactions WHERE transaction_id = ?"
    " ORDER BY piece_number"
)


@dataclass(frozen=True)
class PurchaseChoice:
    """One answer to "What came back?".

    Attributes:
        row: The whole receipt (None for the piece), or one of its pieces.
        amount_cents: What it cost, a negative number. For the whole receipt this is
            the sum of its pieces, without one that is a transfer.
        currency: Its currency.
        category: The piece's category; None for the whole receipt.
        notes: The piece's note, if it has one.
    """

    row: RowRef
    amount_cents: int
    currency: str
    category: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class PickedPurchase:
    """A purchase as the refund window shows it.

    Attributes:
        txn_date: Its date, `YYYY-MM-DD`.
        account_name: Its account.
        description: The bank's text.
        amount_cents: The whole amount, also for a broken-up receipt.
        currency: Its currency.
        choices: What can have come back: one entry for an ordinary row; the whole
            receipt and each piece for a broken-up one.
    """

    txn_date: str
    account_name: str
    description: str
    amount_cents: int
    currency: str
    choices: tuple[PurchaseChoice, ...]


def read_row(connection: sqlite3.Connection, row: RowRef) -> dict | None:
    """Read one row of the view.

    Args:
        connection: An open connection from `db.connect()`.
        row: `(transaction_id, split_id)`.

    Returns:
        Its columns, or None when there is no such row (any more).
    """
    found = connection.execute(_ROW_SQL, row).fetchone()
    return None if found is None else dict(found)


def window_for(row: Mapping[str, object], has_suggestion: bool) -> str:
    """Say which window belongs to a row's refund line. The first that fits decides.

    A row that also belongs to an item opens the item's window from its own "Item"
    line, so an item never hides the refund.

    Args:
        row: A row of the view, as a dict (a missing value is None or pandas' NA).
        has_suggestion: True when `refund_suggestions` found a likely purchase for it.

    Returns:
        `REFUND_WINDOW`, `LINKED_WINDOW`, or `RESALE_WINDOW` (the one for items, which
        also serves money out).
    """
    if pd.notna(row["refund_link_id"]):
        return LINKED_WINDOW
    if row["refund_count"] > 0:
        return LINKED_WINDOW
    is_refund = (
        row["amount_cents"] > 0
        and row["money_in_kind"] == "refund"
        and row["category"] != categories.TRANSFER_NAME
    )
    return REFUND_WINDOW if is_refund or has_suggestion else RESALE_WINDOW


def window_of(connection: sqlite3.Connection, row: RowRef) -> str | None:
    """Say which window a click on a row opens now.

    Args:
        connection: An open connection from `db.connect()`.
        row: `(transaction_id, split_id)`.

    Returns:
        As `window_for`, or None when the row is gone.
    """
    found = read_row(connection, row)
    if found is None:
        return None
    suggestion = refund_suggestions.find_likely_purchase(connection, row)
    return window_for(found, suggestion is not None)


def describe_purchase(
    connection: sqlite3.Connection, refund: RowRef, purchase: RowRef
) -> PickedPurchase | None:
    """Read what the refund window shows about a purchase.

    Args:
        connection: An open connection from `db.connect()`.
        refund: The money in. When it is a piece itself, it cannot be shared over a
            whole receipt, so that choice is left out.
        purchase: The row, or any piece of it, or the whole receipt.

    Returns:
        The purchase with its choices, or None when it is gone.
    """
    found = connection.execute(_ANY_ROW_OF_SQL, (purchase[0],)).fetchall()
    if not found:
        return None
    first = found[0]
    whole_cents = first["original_amount_cents"]
    currency = first["currency"]

    # A piece that is a transfer (cash back, say) is not part of the purchase.
    counted = [row for row in found if row["category"] != categories.TRANSFER_NAME]
    choices = []
    is_broken_up = first["split_id"] is not None
    if not is_broken_up:
        choices.append(PurchaseChoice((purchase[0], None), whole_cents, currency))
    elif refund[1] is None and counted:
        cost_cents = sum(row["amount_cents"] for row in counted)
        choices.append(PurchaseChoice((purchase[0], None), cost_cents, currency))
    if is_broken_up:
        choices += [
            PurchaseChoice(
                row=(purchase[0], piece["split_id"]),
                amount_cents=piece["amount_cents"],
                currency=currency,
                category=piece["category"],
                notes=piece["notes"],
            )
            for piece in counted
        ]
    return PickedPurchase(
        txn_date=first["txn_date"],
        account_name=first["account_name"],
        description=first["description"],
        amount_cents=whole_cents,
        currency=currency,
        choices=tuple(choices),
    )


def first_choice(
    connection: sqlite3.Connection, refund: RowRef, purchase: RowRef
) -> RowRef | None:
    """Say which answer to "What came back?" is chosen when a purchase is picked.

    Args:
        connection: An open connection from `db.connect()`.
        refund: The money in.
        purchase: What was suggested or picked.

    Returns:
        The purchase itself, or None when it is not one of the choices: a whole receipt
        for a refund that is a piece. Then the person has to choose.
    """
    shown = describe_purchase(connection, refund, purchase)
    if shown is None:
        return None
    return purchase if purchase in [one.row for one in shown.choices] else None


def money_left(connection: sqlite3.Connection, row: RowRef) -> MoneyLeft | None:
    """Say what a purchase still counts as, for the linked window.

    Args:
        connection: An open connection from `db.connect()`.
        row: The purchase, or the refund: then its purchase is looked up.

    Returns:
        What is left, or None when the row is in no link.
    """
    found = connection.execute(
        "SELECT purchase_transaction_id, purchase_split_id FROM refund_links"
        " WHERE refund_transaction_id = ? AND refund_split_id IS ?",
        row,
    ).fetchone()
    purchase = row if found is None else (found[0], found[1])
    return refund_suggestions.money_left(connection, purchase)
