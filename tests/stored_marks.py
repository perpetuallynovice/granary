"""Store an old "shared or personal" mark, the way the app once did.

No screen offers the choice any more and `records.save_correction` refuses it, but old
marks stay in the database for ever. Tests that need such a mark write it here.
"""

import sqlite3


def store_mark(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    mark: str | None,
) -> None:
    """Write a mark on a whole row, or on one piece of a broken-up row.

    Args:
        connection: The test's database.
        transaction_id: The bank row (for a piece, the receipt).
        split_id: The piece, or None for the whole row.
        mark: `shared`, `personal`, or None for no mark.
    """
    if split_id is not None:
        connection.execute(
            "UPDATE transaction_splits SET for_whom = ? WHERE split_id = ?",
            (mark, split_id),
        )
        return
    if mark is None:
        # Taking a mark away must not leave an empty correction behind.
        connection.execute(
            "UPDATE overrides SET for_whom = NULL WHERE transaction_id = ?",
            (transaction_id,),
        )
        return
    connection.execute(
        "INSERT INTO overrides (transaction_id, for_whom) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET for_whom = excluded.for_whom",
        (transaction_id, mark),
    )
