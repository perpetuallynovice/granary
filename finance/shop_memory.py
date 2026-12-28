"""Shop memory: a shop you have categorized before keeps its category.

How it fits the app: after new rows arrive (a CSV file, a bank sync or a cash entry),
`finance/category_jobs.py` asks this file which rows come from a shop that already has
one clear category. The answers are stored in `category_suggestions` with the source
'memory', and the view (`views.sql`) uses them for rows that no hand choice, transfer or
rule decided. The view decides that again on every read, so a later hand choice or rule
wins at once. This file never writes `transactions` or `overrides`.

Beginner concepts used below:

- Shop memory is a plain lookup table, "this shop, that category": a Python dict. It
  needs no maths and it never guesses. A shop with two different answers is left out.
- The *shop key* (`recurring.merchant_key`) is the shop's name cleaned of store numbers
  and bank boilerplate, so `CORNER BAKERY 0423` and `CORNER BAKERY 0815` are one shop.

What shop memory learns from: categories you chose by hand, and rows a rule settled
(a rule that sends its rows to Review does not count). It never learns from itself, nor
from Claude, so a wrong suggestion cannot spread. What it leaves alone: PayPal rows
that name no shop, because their text says nothing about where the money went.
"""

import sqlite3
from dataclasses import dataclass

from finance import categories, recurring
from finance.merchant_text import PAYPAL_MERCHANT, merchant_text

# The text stored in `category_suggestions.source`. It must match `schema.sql` and
# the view (a test checks this).
MEMORY_SOURCE = "memory"


@dataclass(frozen=True)
class KnownRow:
    """A row with a trusted category: something to learn from.

    Attributes:
        description: The bank's description, as stored.
        category: The category the row has.
        from_hand: True when you chose the category by hand, False when a rule gave it.
    """

    description: str
    category: str
    from_hand: bool


@dataclass(frozen=True)
class Remembered:
    """One row shop memory has an answer for, as it is stored.

    Attributes:
        transaction_id: The bank row (for a piece of a split receipt, the receipt).
        split_id: The piece's id, or None for a whole row.
        category: The category remembered for the row's shop.
    """

    transaction_id: int
    split_id: int | None
    category: str


def _one_answer(hand_names: set[str], rule_names: set[str]) -> str | None:
    """Decide what memory says about one shop, from the categories it was given.

    Args:
        hand_names: The categories you chose by hand for this shop.
        rule_names: The categories rules gave this shop.

    Returns:
        The one category to remember, or None when there is no clear answer.
    """
    # Your own choices come first: exactly one category means it is remembered.
    if hand_names:
        return next(iter(hand_names)) if len(hand_names) == 1 else None

    # With no choice by hand, rules may decide, but only if they all agree.
    return next(iter(rule_names)) if len(rule_names) == 1 else None


def build_memory(rows: list[KnownRow]) -> dict[str, str]:
    """Build the lookup table: which one category each shop has been given.

    Args:
        rows: Rows that already have a trusted category.

    Returns:
        `{shop key: category}` for every shop with one clear answer.
    """
    # Collect the categories each shop was given, by hand and by rule apart.
    hand_by_shop: dict[str, set[str]] = {}
    rule_by_shop: dict[str, set[str]] = {}
    for row in rows:
        shop = recurring.merchant_key(row.description)
        if shop == "":
            continue
        groups = hand_by_shop if row.from_hand else rule_by_shop
        groups.setdefault(shop, set()).add(row.category)

    # Decide each shop on its own.
    memory: dict[str, str] = {}
    for shop in sorted(set(hand_by_shop) | set(rule_by_shop)):
        category = _one_answer(
            hand_by_shop.get(shop, set()), rule_by_shop.get(shop, set())
        )
        if category is not None:
            memory[shop] = category
    return memory


# This reads the view from BEFORE refund links. A linked refund shows its
# purchase's category, but shop memory learns from the refund's own. Otherwise linking a
# refund could change the category of other rows from the same shop.
_READ_ROWS_SQL = (
    "SELECT transaction_id, split_id, description, category, category_source,"
    " rule_id, needs_review FROM v_transactions_before_links"
    " ORDER BY transaction_id, split_id"
)


def _is_known(row: sqlite3.Row, listed: set[str]) -> bool:
    """Say whether a row is something to learn from.

    Args:
        row: A row from `_READ_ROWS_SQL`.
        listed: The names in the category list.

    Returns:
        True for a choice made by hand, or a row settled by a rule, as long as its
        category is in the list. A row Claude settled does not count.
    """
    if row["category"] not in listed:
        return False
    if row["category_source"] == "hand":
        return True
    return row["rule_id"] is not None and row["needs_review"] == 0


def _is_undecided(row: sqlite3.Row) -> bool:
    """Say whether a row may take a remembered category.

    Args:
        row: A row from `_READ_ROWS_SQL`.

    Returns:
        True when no hand choice, transfer or rule decided the row.
    """
    if row["category_source"] in ("hand", "transfer"):
        return False
    return row["rule_id"] is None


def _names_a_shop(description: str) -> bool:
    """Say whether a description names a shop.

    Args:
        description: The bank's description.

    Returns:
        False for a PayPal payment without a shop's name: all of those look alike,
        although the money went to different places.
    """
    return merchant_text(description) != PAYPAL_MERCHANT


def find_remembered(connection: sqlite3.Connection) -> list[Remembered]:
    """Work out which rows come from a shop with one clear category.

    It reads the view once and writes nothing. What was remembered earlier plays no
    part, so running it twice gives the same answer.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One entry per row or piece to fill in, in the order of their ids.
    """
    listed = categories.category_names(connection)
    known: list[KnownRow] = []
    undecided: list[sqlite3.Row] = []
    for row in connection.execute(_READ_ROWS_SQL).fetchall():
        if not _names_a_shop(row["description"]):
            continue
        if _is_known(row, listed):
            from_hand = row["category_source"] == "hand"
            known.append(KnownRow(row["description"], row["category"], from_hand))
        elif _is_undecided(row):
            undecided.append(row)

    # Look up the shop of every undecided row.
    memory = build_memory(known)
    remembered = []
    for row in undecided:
        category = memory.get(recurring.merchant_key(row["description"]))
        if category is not None:
            remembered.append(
                Remembered(row["transaction_id"], row["split_id"], category)
            )
    return remembered


def store_remembered(
    connection: sqlite3.Connection, remembered: list[Remembered]
) -> None:
    """Replace everything shop memory stored before.

    Claude's saved suggestions sit in the same table and are kept: each one cost a
    conversation to get.

    Args:
        connection: An open connection, inside a write transaction, so that a reader
            never sees the old rows gone and the new ones missing.
        remembered: What `find_remembered` found.
    """
    connection.execute(
        "DELETE FROM category_suggestions WHERE source = ?", (MEMORY_SOURCE,)
    )
    connection.executemany(
        "INSERT INTO category_suggestions (transaction_id, split_id, category, source)"
        " VALUES (?, ?, ?, ?)",
        [
            (row.transaction_id, row.split_id, row.category, MEMORY_SOURCE)
            for row in remembered
        ],
    )
