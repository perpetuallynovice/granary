"""The offer to file a shop's other waiting rows the same way.

How it fits the app: after the user has filed the same shop twice by hand under one
category, Review Mode asks whether the shop's other waiting rows should go there too.
This file only decides whether to ask, and about which rows. Nothing is filed here: the
page lists the rows first, and what is ticked is then stored by `review_choices.accept`,
like every other choice.

Which rows are "the same shop"? The first two words of the shop's name, with town, card
number and the like taken away (`recurring.merchant_key`). So `BACKHAUS HAFEN 12` and
`BACKHAUS HAFEN 07` belong together, and "Cat Cafe" and "Cat Hospital" do not. A PayPal
payment that names no shop has none.
"""

import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from finance import categories, db, queries, settings
from finance.refund_guards import RowRef
from finance.refund_suggestions import shop_of

# How many different transactions must have been filed by hand before the app asks.
FILED_BEFORE_ASKING = 2

# Read before refunds follow their purchase, as shop memory does: a refund that is
# linked counts here with the category that was chosen for it, not its purchase's.
_ROW_SQL = (
    "SELECT description, category, category_source, amount_cents"
    " FROM v_transactions_before_links WHERE transaction_id = ? AND split_id IS ?"
)
_FILED_BY_HAND_SQL = (
    "SELECT transaction_id, description, category, amount_cents"
    " FROM v_transactions_before_links WHERE category_source = 'hand'"
)


@dataclass(frozen=True)
class OfferedRow:
    """One waiting row that could be filed the same way.

    Attributes:
        row: `(transaction_id, split_id)`.
        txn_date: Its date, such as `2026-12-11`.
        description: The bank's text.
        amount_cents: Its amount, in cents.
        currency: The amount's currency.
    """

    row: RowRef
    txn_date: str
    description: str
    amount_cents: int
    currency: str


@dataclass(frozen=True)
class SameShopOffer:
    """What the page may ask.

    Attributes:
        shop_key: The shop, as `merchant_key` names it.
        category: The category it was filed under by hand every time.
        rows: The waiting rows, newest first; at least one.
    """

    shop_key: str
    category: str
    rows: tuple[OfferedRow, ...]


def find_offer(
    connection: sqlite3.Connection, filed: RowRef, not_now: Collection[str] = ()
) -> SameShopOffer | None:
    """Decide whether to offer a shop's other rows after one was filed.

    Args:
        connection: An open connection from `db.connect()`.
        filed: The row that was just filed by hand.
        not_now: Shops for which "Not now" was said.

    Returns:
        The offer, or None when one of these is not so: the switch is on; the row is
        filed by hand, under a category of the list, and names a shop; nobody said
        "Not now" or "Don't ask again"; two transactions of that shop were filed by
        hand, with money going the same way; every hand choice for the shop is that one
        category; another row waits.
    """
    if not settings.is_offering_same_shop(connection):
        return None
    row = connection.execute(_ROW_SQL, filed).fetchone()
    if row is None or row["category_source"] != "hand":
        return None
    # "uncategorized" decides nothing, and a transfer is one pair, not a habit.
    if row["category"] in categories.SPECIAL_CATEGORIES:
        return None
    shop_key = shop_of(row["description"])
    if shop_key is None or shop_key in not_now or _is_stopped(connection, shop_key):
        return None
    is_money_in = row["amount_cents"] > 0
    if not _is_filed_often_enough(connection, shop_key, row["category"], is_money_in):
        return None
    waiting = _waiting_rows(connection, shop_key, is_money_in)
    if not waiting:
        return None
    return SameShopOffer(shop_key, row["category"], waiting)


def _is_filed_often_enough(
    connection: sqlite3.Connection, shop_key: str, category: str, is_money_in: bool
) -> bool:
    """Say whether a shop was filed by hand twice, and never under another category.

    Args:
        connection: An open connection from `db.connect()`.
        shop_key: The shop.
        category: The category just chosen.
        is_money_in: Which way the money of the row just filed goes.

    Returns:
        True when the app may ask. Two pieces of one receipt are one transaction. A
        hand choice for money going the other way does not count towards the two, but
        with another category it still means that the shop has no single answer.
    """
    transactions = set()
    for row in connection.execute(_FILED_BY_HAND_SQL):
        if shop_of(row["description"]) != shop_key:
            continue
        if row["category"] != category:
            return False
        if (row["amount_cents"] > 0) == is_money_in:
            transactions.add(row["transaction_id"])
    return len(transactions) >= FILED_BEFORE_ASKING


def _waiting_rows(
    connection: sqlite3.Connection, shop_key: str, is_money_in: bool
) -> tuple[OfferedRow, ...]:
    """List a shop's waiting rows with money going one way, newest first."""
    return tuple(
        OfferedRow(
            row=(row["transaction_id"], row["split_id"]),
            txn_date=row["txn_date"],
            description=row["description"],
            amount_cents=row["amount_cents"],
            currency=row["currency"],
        )
        for row in queries.read_rows_to_review(connection, with_own=False)
        if (row["amount_cents"] > 0) == is_money_in
        and shop_of(row["description"]) == shop_key
    )


# --- "Don't ask again" ----------------------------------------------------------------


def _is_stopped(connection: sqlite3.Connection, shop_key: str) -> bool:
    """Say whether "Don't ask again" was pressed for a shop."""
    found = connection.execute(
        "SELECT 1 FROM shops_not_offered WHERE shop_key = ?", (shop_key,)
    ).fetchone()
    return found is not None


def stop_offering(connection: sqlite3.Connection, shop_key: str) -> bool:
    """Never ask about a shop again, until `offer_again`.

    Args:
        connection: An open connection from `db.connect()`.
        shop_key: The shop. Saying it twice is fine.

    Returns:
        False when it had been said already, so nothing changed.
    """
    with db.write_transaction(connection):
        added = connection.execute(
            "INSERT INTO shops_not_offered (shop_key, created_at) VALUES (?, ?)"
            " ON CONFLICT (shop_key) DO NOTHING",
            (shop_key, db.timestamp(None)),
        )
    return added.rowcount == 1


def offer_again(connection: sqlite3.Connection, shop_keys: Sequence[str]) -> None:
    """Ask about these shops again.

    Args:
        connection: An open connection from `db.connect()`.
        shop_keys: The shops. One that is not on the list is no problem.
    """
    with db.write_transaction(connection):
        connection.executemany(
            "DELETE FROM shops_not_offered WHERE shop_key = ?",
            [(shop_key,) for shop_key in shop_keys],
        )


def list_not_offered(connection: sqlite3.Connection) -> list[str]:
    """List the shops nobody is asked about, in the order of the alphabet.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Their keys.
    """
    rows = connection.execute("SELECT shop_key FROM shops_not_offered ORDER BY 1")
    return [row["shop_key"] for row in rows]
