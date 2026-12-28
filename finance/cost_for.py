"""Whom a cost is for: what is chosen, what counts without a choice, and saving it.

How it fits the app: a cost shows a line "For" in the Transactions list, a column "For"
in Break up, and a window for several ticked rows. They all ask this file. The view
"Who carried what" reads the result from the database's views, which follow the same
order: what was chosen for the piece, then for the whole receipt, then everybody at the
time the row was stored (`finance/everybody.py`).

Two rules a beginner should know:

- A choice that says the same as what counts anyway is not stored. So a cost "for
  everybody" stays one, and nobody has to clear anything to get back to normal.
- Only a cost has a "For". A transfer moves own money, income is nobody's cost, and a
  refund that is linked to its purchase is for whoever the purchase is for.

The old column `for_whom` ("shared" or "personal") is something else. It is
not read or written here.
"""

import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass

import pandas as pd

from finance import db, deleted_guards, everybody, people, records, refund_guards
from finance.categories import TRANSFER_NAME
from finance.refund_guards import RowRef

# Why a row has no "For" that can be changed.
GONE = "gone"
TRANSFER = "transfer"
IS_INCOME = "income"
LINKED_REFUND = "linked refund"

NOBODY_MESSAGE = "Choose at least one person this cost is for."
REFUSALS = {
    GONE: "That row has changed since. Load the page again.",
    TRANSFER: "A transfer is nobody's cost, so it is for nobody.",
    IS_INCOME: "Income is not a cost, so it is for nobody.",
    LINKED_REFUND: refund_guards.FOLLOWS_PURCHASE_MESSAGE,
}

_ROW_SQL = (
    "SELECT category, amount_cents, money_in_kind, refund_link_id, refund_link_on_hold"
    " FROM v_effective_transactions WHERE transaction_id = ? AND split_id IS ?"
)
# A row and a piece keep their own choice in different tables.
_READ_ROW_SQL = "SELECT for_people FROM overrides WHERE transaction_id = ?"
_READ_PIECE_SQL = "SELECT for_people FROM transaction_splits WHERE split_id = ?"
_STORE_ROW_SQL = (
    "INSERT INTO overrides (transaction_id, for_people) VALUES (?, ?)"
    " ON CONFLICT (transaction_id) DO UPDATE SET for_people = excluded.for_people"
)
_STORE_PIECE_SQL = "UPDATE transaction_splits SET for_people = ? WHERE split_id = ?"


class CostForError(ValueError):
    """The choice was refused and nothing was stored. Its message is for the screen."""


@dataclass(frozen=True)
class ForState:
    """Whom one row is for.

    Attributes:
        person_ids: The people, in their order.
        is_default: True while nothing was chosen for this very row or piece.
        follows_purchase: True for a refund that takes it from its purchase.
    """

    person_ids: tuple[str, ...]
    is_default: bool
    follows_purchase: bool = False


@dataclass(frozen=True)
class _Stored:
    """Everything that is stored about "For", read once for a whole list.

    Attributes:
        rows: Transaction -> the set chosen for it.
        pieces: Piece -> the set chosen for it.
        lines: Who everybody was, from `everybody.read_everybodies`.
        purchases: Refund -> its purchase, both as `(transaction_id, split_id)`.
    """

    rows: dict[int, str]
    pieces: dict[int, str]
    lines: list[everybody.Line]
    purchases: dict[RowRef, RowRef]

    def everybody_for(self, transaction_id: int) -> str:
        """Find who everybody was when a transaction was stored."""
        found = self.lines[0][1]
        for first_number, set_id in self.lines:
            if first_number <= transaction_id:
                found = set_id
        return found

    def default_for(self, row: RowRef) -> str:
        """Say whom a row is for when nothing is chosen for itself."""
        transaction_id, split_id = row
        if split_id is not None and transaction_id in self.rows:
            return self.rows[transaction_id]
        return self.everybody_for(transaction_id)

    def chosen_for(self, row: RowRef) -> str | None:
        """Give what was chosen for this very row or piece, if anything was."""
        transaction_id, split_id = row
        if split_id is None:
            return self.rows.get(transaction_id)
        return self.pieces.get(split_id)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _read_stored(connection: sqlite3.Connection) -> _Stored:
    """Read every choice, who everybody was, and which refund has which purchase."""
    rows = connection.execute(
        "SELECT transaction_id, for_people FROM overrides WHERE for_people IS NOT NULL"
    ).fetchall()
    pieces = connection.execute(
        "SELECT split_id, for_people FROM transaction_splits"
        " WHERE for_people IS NOT NULL"
    ).fetchall()
    links = connection.execute(
        "SELECT refund_transaction_id, refund_split_id, purchase_transaction_id,"
        " purchase_split_id FROM refund_links"
    ).fetchall()
    return _Stored(
        rows={row["transaction_id"]: row["for_people"] for row in rows},
        pieces={row["split_id"]: row["for_people"] for row in pieces},
        lines=everybody.read_everybodies(connection),
        purchases={(link[0], link[1]): (link[2], link[3]) for link in links},
    )


def _follows_purchase(record: dict) -> bool:
    """Say whether a row of a list is a refund whose link works."""
    # An empty cell of a table read with pandas is "not a number", not None.
    return pd.notna(record["refund_link_id"]) and not record["refund_link_on_hold"]


def read_states(
    connection: sqlite3.Connection, records_shown: Iterable[dict]
) -> dict[RowRef, ForState]:
    """Say for each row of a list whom it is for.

    The list's own query is left alone, and the big view is not read a second time: a
    few small tables hold all there is to know.

    Args:
        connection: An open connection from `db.connect()`.
        records_shown: The rows, each with `transaction_id`, `split_id`,
            `refund_link_id` and `refund_link_on_hold`.

    Returns:
        One entry per row that can have a "For": no transfer and no income.
    """
    household = people.read_household(connection)
    stored = _read_stored(connection)
    states = {}
    for record in records_shown:
        if _is_transfer(record) or _is_income(record):
            continue
        split_id = record["split_id"]
        row = (
            int(record["transaction_id"]),
            None if pd.isna(split_id) else int(split_id),
        )
        follows = _follows_purchase(record)
        source = stored.purchases[row] if follows else row
        chosen = stored.chosen_for(source)
        states[row] = ForState(
            household.members_of(chosen or stored.default_for(source)),
            is_default=chosen is None,
            follows_purchase=follows,
        )
    return states


def _is_transfer(record: dict | sqlite3.Row) -> bool:
    """Say whether a row moves own money."""
    return record["category"] == TRANSFER_NAME


def _is_income(record: dict | sqlite3.Row) -> bool:
    """Say whether a row is money in that counts as income."""
    return record["amount_cents"] > 0 and record["money_in_kind"] == records.INCOME


def why_not(connection: sqlite3.Connection, row: RowRef) -> str | None:
    """Say why a row's "For" cannot be changed, if it cannot.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row or piece.

    Returns:
        `GONE` (deleted, broken up or never there), `TRANSFER`, `IS_INCOME` or
        `LINKED_REFUND`; None when it can be changed.
    """
    shown = connection.execute(_ROW_SQL, row).fetchone()
    if shown is None:
        return GONE
    if _is_transfer(shown):
        return TRANSFER
    if shown["refund_link_id"] is not None and not shown["refund_link_on_hold"]:
        return LINKED_REFUND
    return IS_INCOME if _is_income(shown) else None


def read_own(connection: sqlite3.Connection, row: RowRef) -> str | None:
    """Give the set of people that was chosen for this very row or piece.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row or piece.

    Returns:
        The id of the set, or None when nothing was chosen.
    """
    transaction_id, split_id = row
    if split_id is None:
        found = connection.execute(_READ_ROW_SQL, (transaction_id,)).fetchone()
    else:
        found = connection.execute(_READ_PIECE_SQL, (split_id,)).fetchone()
    return None if found is None else found["for_people"]


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------


def set_for(
    connection: sqlite3.Connection, row: RowRef, person_ids: Collection[str]
) -> None:
    """Choose whom a row or a piece is for.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row or piece.
        person_ids: One or more people. The same people as without a choice clear it.

    Raises:
        CostForError: If nobody is named, or the row is no cost of its own.
        PeopleError: (a `ValueError`) If somebody is not in the household.
    """
    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, row[0], CostForError)
        reason = why_not(connection, row)
        if reason is not None:
            raise CostForError(REFUSALS[reason])
        store_own(connection, row, set_to_store(connection, row, person_ids))


def set_to_store(
    connection: sqlite3.Connection, row: RowRef, person_ids: Collection[str]
) -> str | None:
    """Turn chosen people into what is stored for a row: a set, or nothing.

    Args:
        connection: A connection with an open transaction, because a set that is not
            there yet is made here.
        row: The row, or a piece. For a new piece only its transaction matters.
        person_ids: The chosen people.

    Returns:
        The id of the set, or None when it says the same as the default.

    Raises:
        CostForError: If nobody is named.
        PeopleError: (a `ValueError`) If somebody is not in the household.
    """
    if not person_ids:
        raise CostForError(NOBODY_MESSAGE)
    set_id = people.ensure_set(connection, person_ids)
    return None if set_id == _read_stored(connection).default_for(row) else set_id


def store_own(connection: sqlite3.Connection, row: RowRef, set_id: str | None) -> None:
    """Write a row's own choice exactly as given, or clear it.

    Args:
        connection: A connection with an open transaction.
        row: The row or piece.
        set_id: The id of a stored set of people, or None for no choice.
    """
    transaction_id, split_id = row
    if split_id is not None:
        connection.execute(_STORE_PIECE_SQL, (set_id, split_id))
        return
    if set_id is None and not records.has_override(connection, transaction_id):
        return
    connection.execute(_STORE_ROW_SQL, (transaction_id, set_id))
    if set_id is None:
        records.drop_empty_override(connection, transaction_id)
