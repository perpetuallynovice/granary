"""Corrections that only the Map cares about.

These are a row's place, whether it has a location at all, and how each category
is treated.

How it fits the app: the Transactions list and the Locations page call these
functions; the Map reads the results through `v_effective_transactions` and
`queries.get_map_data`. Nothing here changes a Dashboard, People, or Items
figure, because those never look at these columns.

Ideas a beginner needs:

- A "row reference" is a pair `(transaction_id, split_id)`. `split_id` is None
  for a whole bank row and the piece's id for one piece of a split receipt.
- "No location" keeps a row off the Map. It is stored in the column
  `omit_from_map` (1 = off the Map). The row's place is left alone, so a rule
  that depends on the place still gives the same category.
- Raw bank rows are never edited. These corrections live in `overrides` (whole
  rows) and `transaction_splits` (pieces), so a re-uploaded CSV cannot erase
  them.
"""

import sqlite3

from finance import db, deleted_guards, refund_guards
from finance.queries import MAP_MODE_ALWAYS, MAP_MODE_NET_ONLY, MAP_MODE_NEVER

MAP_MODES = (MAP_MODE_ALWAYS, MAP_MODE_NET_ONLY, MAP_MODE_NEVER)

# A row reference: (transaction_id, split_id). split_id is None for a whole row.
RowRef = tuple[int, int | None]


class MapCorrectionError(ValueError):
    """A Map correction was refused; nothing was saved."""


# ---------------------------------------------------------------------------
# Small reads
# ---------------------------------------------------------------------------


def _require_piece_of(
    connection: sqlite3.Connection, transaction_id: int, split_id: int
) -> None:
    """Refuse a piece that does not belong to the given transaction.

    Args:
        connection: An open connection.
        transaction_id: The bank row.
        split_id: The piece that must be one of its pieces.

    Raises:
        MapCorrectionError: If the piece belongs to a different transaction.
    """
    found = connection.execute(
        "SELECT 1 FROM transaction_splits"
        " WHERE split_id = ? AND parent_transaction_id = ?",
        (split_id, transaction_id),
    ).fetchone()
    if found is None:
        raise MapCorrectionError("That piece does not belong to that transaction.")


def _require_transaction(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Refuse a transaction id that does not exist.

    Args:
        connection: An open connection.
        transaction_id: The bank row.

    Raises:
        MapCorrectionError: If there is no such row.
    """
    found = connection.execute(
        "SELECT 1 FROM transactions WHERE transaction_id = ?", (transaction_id,)
    ).fetchone()
    if found is None:
        raise MapCorrectionError("That transaction no longer exists.")


def _require_row(connection: sqlite3.Connection, row: RowRef) -> None:
    """Check that a row reference points at a real row or piece.

    Args:
        connection: An open connection.
        row: `(transaction_id, split_id)`.

    Raises:
        MapCorrectionError: If the row or piece does not exist or mismatches.
    """
    transaction_id, split_id = row
    _require_transaction(connection, transaction_id)
    if split_id is not None:
        _require_piece_of(connection, transaction_id, split_id)


def _refuse_if_it_follows_a_purchase(
    connection: sqlite3.Connection, row: RowRef, field: str
) -> None:
    """Refuse to correct what a linked refund takes from its purchase.

    Args:
        connection: An open connection, inside a write transaction.
        row: `(transaction_id, split_id)`.
        field: `place` or `omit_from_map`.

    Raises:
        MapCorrectionError: If the refund's link works, saying what to do instead.
    """
    refusal = refund_guards.refusal_for_edit(connection, row, field)
    if refusal is not None:
        raise MapCorrectionError(refusal)


def _is_off_the_map(connection: sqlite3.Connection, row: RowRef) -> bool:
    """Say whether a row or piece is set to "No location".

    A piece with no setting of its own follows its receipt's.

    Args:
        connection: An open connection.
        row: `(transaction_id, split_id)`.

    Returns:
        True if the Map would leave this row out because of that setting.
    """
    transaction_id, split_id = row
    receipt_box = connection.execute(
        "SELECT omit_from_map FROM overrides WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    box = None if receipt_box is None else receipt_box[0]
    if split_id is not None:
        own_box = connection.execute(
            "SELECT omit_from_map FROM transaction_splits WHERE split_id = ?",
            (split_id,),
        ).fetchone()[0]
        box = own_box if own_box is not None else box
    return bool(box)


# ---------------------------------------------------------------------------
# Place correction
# ---------------------------------------------------------------------------


def _require_place(connection: sqlite3.Connection, place_id: int) -> None:
    """Refuse a place id that does not exist.

    Args:
        connection: An open connection.
        place_id: The place to look for.

    Raises:
        MapCorrectionError: If there is no such place.
    """
    found = connection.execute(
        "SELECT 1 FROM places WHERE place_id = ?", (place_id,)
    ).fetchone()
    if found is None:
        raise MapCorrectionError("That place does not exist.")


def set_place(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    place_id: int | None,
) -> None:
    """Correct where a row (or one piece of a split receipt) happened.

    Clearing (`place_id=None`) removes the correction. A cleared piece goes
    back to its receipt's correction if there is one, and otherwise to the
    payer's stay. Choosing either way also puts a "No location"
    row back on the Map.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.
        split_id: The piece, or None for the whole row.
        place_id: The place, or None to clear the correction.

    Raises:
        MapCorrectionError: For an unknown place, a piece of another row, a deleted
            row, or a refund that takes its place from its purchase.
    """
    row = (transaction_id, split_id)
    _require_row(connection, row)
    if place_id is not None:
        _require_place(connection, place_id)

    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id, MapCorrectionError)
        _refuse_if_it_follows_a_purchase(connection, row, "place")
        _write_place(connection, row, place_id)

        # Only write when the row is off the Map, so an ordinary row keeps no
        # setting of its own. A piece gets its own 0, which beats its receipt.
        if _is_off_the_map(connection, row):
            _write_off_the_map(connection, row, False)


def _write_place(
    connection: sqlite3.Connection, row: RowRef, place_id: int | None
) -> None:
    """Store the place correction of one row or piece.

    Args:
        connection: An open connection, inside a write transaction.
        row: `(transaction_id, split_id)`.
        place_id: The place, or None to clear the correction.
    """
    transaction_id, split_id = row
    if split_id is not None:
        connection.execute(
            "UPDATE transaction_splits SET place_id = ? WHERE split_id = ?",
            (place_id, split_id),
        )
        return
    # An "upsert": insert the override, or update it if the row has one.
    connection.execute(
        "INSERT INTO overrides (transaction_id, place_id) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET place_id = excluded.place_id",
        (transaction_id, place_id),
    )


# ---------------------------------------------------------------------------
# No location
# ---------------------------------------------------------------------------


def _write_off_the_map(
    connection: sqlite3.Connection, row: RowRef, off_the_map: bool
) -> None:
    """Store the "No location" setting on one row or piece.

    Taking a piece back stores 0, not NULL, so the piece can beat a receipt
    that is off the Map.

    Args:
        connection: An open connection, inside a write transaction.
        row: `(transaction_id, split_id)`.
        off_the_map: True for "No location".
    """
    transaction_id, split_id = row
    value = 1 if off_the_map else 0
    if split_id is not None:
        connection.execute(
            "UPDATE transaction_splits SET omit_from_map = ? WHERE split_id = ?",
            (value, split_id),
        )
        return
    connection.execute(
        "INSERT INTO overrides (transaction_id, omit_from_map) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET"
        " omit_from_map = excluded.omit_from_map",
        (transaction_id, value),
    )


def set_no_location(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> None:
    """Keep a row (or one piece) off the Map. Its place is not touched.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.
        split_id: The piece, or None for the whole row.

    Raises:
        MapCorrectionError: For an unknown or deleted row, a piece of another row,
            or a refund that takes this from its purchase.
    """
    row = (transaction_id, split_id)
    _require_row(connection, row)
    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id, MapCorrectionError)
        _refuse_if_it_follows_a_purchase(connection, row, "omit_from_map")
        if not _is_off_the_map(connection, row):
            _write_off_the_map(connection, row, True)


# ---------------------------------------------------------------------------
# Category setting
# ---------------------------------------------------------------------------


def set_category_map_mode(
    connection: sqlite3.Connection, category: str, map_mode: str
) -> None:
    """Choose how the Map treats a whole category.

    Args:
        connection: An open connection from `db.connect()`.
        category: The category's exact text, as the category filter matches it.
        map_mode: `always`, `net_only`, or `never`.

    Raises:
        MapCorrectionError: For an unknown mode or an empty category.
    """
    if map_mode not in MAP_MODES:
        raise MapCorrectionError("Choose always, net only, or never.")
    if not category or not category.strip():
        raise MapCorrectionError("Choose a category.")
    with db.write_transaction(connection):
        connection.execute(
            "INSERT INTO category_map_settings (category, map_mode) VALUES (?, ?)"
            " ON CONFLICT (category) DO UPDATE SET map_mode = excluded.map_mode",
            (category, map_mode),
        )
