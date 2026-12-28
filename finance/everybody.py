"""Who "everybody" was, and from which transaction on.

Most costs of a household are for everybody, so a cost stores nothing about it. But
"everybody" changes: somebody joins, somebody moves out. A cost from last year must not
become cheaper for the others because somebody new lives there today.

How it works: the table `everybody_since` is a short list of lines, each with a
transaction number and a set of people. For a transaction, the line with the largest
number that is not above its own counts. The views (`finance/views.sql`) look it up.

Two ideas for a beginner:

- Transactions are numbered in the order in which they were *stored*, not by date. A
  bank file loaded today can hold purchases from last month, and nobody can say for
  which of them somebody new was there already. So everything that is stored after a
  change is for the new everybody, and it can be corrected by hand ("For").
- Deleted transactions keep their number, so they count when the next
  number is worked out, and a restored one has the everybody it had.

`finance/people.py` calls these functions inside its own changes, so a change of the
people and its line here are stored together or not at all. This file therefore knows
nothing about names, colors or how a set is made.
"""

import sqlite3
from collections.abc import Sequence

# A line: the first transaction number it counts for, and the id of a set of people.
Line = tuple[int, str]

FIRST_NUMBER = 1

_COSTS_FOR_EVERYBODY_SQL = (
    "SELECT COUNT(DISTINCT shown.transaction_id) FROM v_effective_transactions AS shown"
    " JOIN person_set_members AS member ON member.set_id = shown.for_people"
    " WHERE member.person_id = ? AND shown.amount_cents < 0"
    " AND shown.category <> 'transfer'"
)


def read_everybodies(connection: sqlite3.Connection) -> list[Line]:
    """Read the lines, from the oldest to the one that counts for new costs.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        `(first transaction number, set of people)` for each line.
    """
    rows = connection.execute(
        "SELECT first_transaction_id, set_id FROM everybody_since"
        " ORDER BY first_transaction_id"
    )
    return [(row["first_transaction_id"], row["set_id"]) for row in rows]


def tidy(lines: Sequence[Line]) -> list[Line]:
    """Put lines in order so that each one says something new.

    Args:
        lines: Lines in the order of their numbers. When two have the same number, the
            later one is the newer one and wins.

    Returns:
        The lines without those that repeat the line before them. The first one starts
        with the first transaction, because every cost must be for somebody.
    """
    kept: list[Line] = []
    for number, set_id in lines:
        # Two changes without a transaction in between: only the last one counts.
        if kept and kept[-1][0] == number:
            kept.pop()
        if kept and kept[-1][1] == set_id:
            continue
        kept.append((number if kept else FIRST_NUMBER, set_id))
    return kept


def store(connection: sqlite3.Connection, lines: Sequence[Line]) -> None:
    """Replace all lines, inside the caller's transaction.

    Args:
        connection: A connection with an open transaction.
        lines: The new lines, in the order of their numbers. Without any, the table is
            empty until the next call; `people.start_household` needs that, because a
            set of people in use cannot be deleted.
    """
    connection.execute("DELETE FROM everybody_since")
    connection.executemany(
        "INSERT INTO everybody_since (first_transaction_id, set_id) VALUES (?, ?)",
        tidy(lines),
    )


def start_new_everybody(connection: sqlite3.Connection, set_id: str) -> None:
    """Let everybody be these people, from the next stored transaction on.

    Args:
        connection: A connection with an open transaction.
        set_id: The set of the people who are there now.
    """
    # Deleted transactions are in this table too, and keep their number.
    [last_number] = connection.execute(
        "SELECT COALESCE(MAX(transaction_id), 0) FROM transactions"
    ).fetchone()
    next_number = last_number + 1
    store(connection, [*read_everybodies(connection), (next_number, set_id)])


def count_costs_for(connection: sqlite3.Connection, person_id: str) -> int:
    """Count the costs that are for somebody, alone or with others.

    Args:
        connection: An open connection.
        person_id: Whom it is about.

    Returns:
        How many purchases and other payments. Transfers, income and deleted
        transactions are not among them, and a broken-up receipt counts once.
    """
    return connection.execute(_COSTS_FOR_EVERYBODY_SQL, (person_id,)).fetchone()[0]
