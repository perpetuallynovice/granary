"""The history of a split receipt: every version ever saved, and how it ended.

A split changes how spending is counted, so it must always be possible to see
that a row was once split, when, and into what pieces. Every successful save
adds one VERSION (1, 2, 3, ...) with the pieces exactly as saved. Replacing
the split, or undoing it, only marks the old version as ended. Nothing is ever
deleted or rewritten: the three history tables are "insert-only", and
triggers in `schema.sql` make the database itself refuse any change.

The history copies the item's NAME (not only its id) into the link rows,
because an item can later be renamed, merged, or deleted, and the history
must still say what a piece was linked to.

`splits.split_transaction` and `splits.undo_split` call `start_version` and
`end_current_version` inside their own database transaction, so a refused
save writes no history. `get_split_history` is what the Break Up window shows.
"""

import sqlite3
from dataclasses import dataclass

CURRENT = "current"
REPLACED = "replaced"
UNDONE = "undone"
END_KINDS = (REPLACED, UNDONE)

# The two moments a version's item links are recorded at.
SAVED_MOMENT = "saved"
ENDED_MOMENT = "ended"


@dataclass(frozen=True)
class HistoryPiece:
    """One piece of one saved version.

    Attributes:
        piece_number: 1, 2, 3 ... as saved.
        amount_cents: The piece's amount (same sign as the receipt).
        currency: The receipt's currency.
        category: As saved, or None.
        notes: As saved, or None.
        for_whom: `shared`, `personal`, or None.
        saved_item_name: The item the piece was linked to when saved, or None.
        saved_item_role: Its role then, or None.
        ended_item_name: The item it was linked to when the version ended, or
            None (also None while the version is current).
        ended_item_role: Its role then, or None.
    """

    piece_number: int
    amount_cents: int
    currency: str
    category: str | None
    notes: str | None
    for_whom: str | None
    saved_item_name: str | None
    saved_item_role: str | None
    ended_item_name: str | None
    ended_item_role: str | None


@dataclass(frozen=True)
class SplitVersion:
    """One saved version of a split.

    Attributes:
        version_number: 1, 2, 3 ... per receipt.
        saved_at: ISO date-time to the second, or None for "not recorded"
            (a split saved before history existed).
        end_kind: `current`, `replaced`, or `undone`.
        ended_at: When it ended, or None while current.
        pieces: The pieces, in order.
    """

    version_number: int
    saved_at: str | None
    end_kind: str
    ended_at: str | None
    pieces: tuple[HistoryPiece, ...]


def current_version_number(connection: sqlite3.Connection, transaction_id: int) -> int:
    """Say which history version is current for a receipt.

    Args:
        connection: An open connection.
        transaction_id: The receipt.

    Returns:
        The current version's number, or 0 when the receipt is not split now
        (never split, or its last split was undone).
    """
    row = connection.execute(
        "SELECT version_number FROM split_versions"
        " WHERE transaction_id = ? AND end_kind IS NULL",
        (transaction_id,),
    ).fetchone()
    return 0 if row is None else int(row["version_number"])


def start_version(
    connection: sqlite3.Connection, transaction_id: int, saved_at: str | None
) -> int:
    """Record the receipt's pieces, as they are stored now, as a new version.

    Call this inside the write transaction that stored the pieces and their
    links, after both are in place.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        saved_at: The save time from `db.timestamp`, or None for "not
            recorded".

    Returns:
        The new `version_id`.
    """
    # The next number is one more than the highest ever used for this receipt,
    # so a re-split after an undo continues the count instead of reusing it.
    highest = connection.execute(
        "SELECT COALESCE(MAX(version_number), 0) FROM split_versions"
        " WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()[0]
    cursor = connection.execute(
        "INSERT INTO split_versions (transaction_id, version_number, saved_at)"
        " VALUES (?, ?, ?)",
        (transaction_id, highest + 1, saved_at),
    )
    version_id = int(cursor.lastrowid)

    # Copy the pieces, then the links they started with (with item names).
    connection.execute(
        "INSERT INTO split_version_pieces"
        " (version_id, piece_number, amount_cents, category, notes, for_whom)"
        " SELECT ?, piece_number, amount_cents, category, notes, for_whom"
        " FROM transaction_splits WHERE parent_transaction_id = ?",
        (version_id, transaction_id),
    )
    _record_links(connection, version_id, transaction_id, SAVED_MOMENT)
    return version_id


def _record_links(
    connection: sqlite3.Connection,
    version_id: int,
    transaction_id: int,
    moment: str,
) -> None:
    """Copy the pieces' current item links into the history.

    Args:
        connection: An open connection, inside a write transaction.
        version_id: The version the links belong to.
        transaction_id: The receipt whose pieces are read.
        moment: `saved` or `ended`.
    """
    connection.execute(
        "INSERT INTO split_version_links"
        " (version_id, piece_number, moment, item_id, item_name, role)"
        " SELECT ?, s.piece_number, ?, l.item_id, i.name, l.role"
        " FROM transaction_splits AS s"
        " JOIN item_links AS l ON l.split_id = s.split_id"
        " JOIN items AS i ON i.item_id = l.item_id"
        " WHERE s.parent_transaction_id = ?",
        (version_id, moment, transaction_id),
    )


def end_current_version(
    connection: sqlite3.Connection,
    transaction_id: int,
    end_kind: str,
    ended_at: str,
) -> None:
    """Mark the receipt's current version as replaced or undone.

    Call this BEFORE the old pieces and their links are removed, because the
    links they have right now are recorded as the version's `ended` links.
    Does nothing when there is no current version (for example a receipt
    split by raw SQL, or a never-split row).

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        end_kind: `replaced` or `undone`.
        ended_at: The time from `db.timestamp`.

    Raises:
        ValueError: If `end_kind` is not one of `END_KINDS`.
    """
    if end_kind not in END_KINDS:
        raise ValueError(f"end_kind must be one of {END_KINDS}; got {end_kind!r}")
    row = connection.execute(
        "SELECT version_id FROM split_versions"
        " WHERE transaction_id = ? AND end_kind IS NULL",
        (transaction_id,),
    ).fetchone()
    if row is None:
        return

    _record_links(connection, row["version_id"], transaction_id, ENDED_MOMENT)
    connection.execute(
        "UPDATE split_versions SET end_kind = ?, ended_at = ? WHERE version_id = ?",
        (end_kind, ended_at, row["version_id"]),
    )


def _read_pieces(
    connection: sqlite3.Connection, version_id: int, currency: str
) -> tuple[HistoryPiece, ...]:
    """Read one version's pieces with the item links recorded for them.

    Args:
        connection: An open connection.
        version_id: The version.
        currency: The receipt's currency.

    Returns:
        The pieces in order.
    """
    rows = connection.execute(
        "SELECT p.piece_number, p.amount_cents, p.category, p.notes, p.for_whom,"
        " sv.item_name AS saved_name, sv.role AS saved_role,"
        " en.item_name AS ended_name, en.role AS ended_role"
        " FROM split_version_pieces AS p"
        " LEFT JOIN split_version_links AS sv ON sv.version_id = p.version_id"
        "   AND sv.piece_number = p.piece_number AND sv.moment = ?"
        " LEFT JOIN split_version_links AS en ON en.version_id = p.version_id"
        "   AND en.piece_number = p.piece_number AND en.moment = ?"
        " WHERE p.version_id = ? ORDER BY p.piece_number",
        (SAVED_MOMENT, ENDED_MOMENT, version_id),
    ).fetchall()
    return tuple(
        HistoryPiece(
            piece_number=row["piece_number"],
            amount_cents=row["amount_cents"],
            currency=currency,
            category=row["category"],
            notes=row["notes"],
            for_whom=row["for_whom"],
            saved_item_name=row["saved_name"],
            saved_item_role=row["saved_role"],
            ended_item_name=row["ended_name"],
            ended_item_role=row["ended_role"],
        )
        for row in rows
    )


def get_split_history(
    connection: sqlite3.Connection, transaction_id: int
) -> list[SplitVersion]:
    """Read every version of a receipt's split, newest first.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The receipt.

    Returns:
        The versions, newest first. Empty when the row was never split.
    """
    currency_row = connection.execute(
        "SELECT currency FROM transactions WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if currency_row is None:
        return []

    version_rows = connection.execute(
        "SELECT version_id, version_number, saved_at, end_kind, ended_at"
        " FROM split_versions WHERE transaction_id = ?"
        " ORDER BY version_number DESC",
        (transaction_id,),
    ).fetchall()
    return [
        SplitVersion(
            version_number=row["version_number"],
            saved_at=row["saved_at"],
            end_kind=row["end_kind"] or CURRENT,
            ended_at=row["ended_at"],
            pieces=_read_pieces(connection, row["version_id"], currency_row[0]),
        )
        for row in version_rows
    ]
