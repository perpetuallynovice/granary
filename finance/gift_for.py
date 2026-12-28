"""Income of a bank account that was a gift: for whom, and saving it.

How it fits the app: a row of income has the line "Gift for" in the Transactions list.
What is chosen there is stored in the row's `overrides`. `queries.py` then counts the
money as a gift: still income, but shown apart from what somebody earned, and in equal
parts for the people it is for. A deposit in a brokerage account gets its mark on the
page "Brokerage money" instead (`finance/brokerage_marks.py`).

Three rules a beginner should know:

- The people are stored **as chosen**, also when they are everybody. Somebody who joins
  the household later did not get a gift of last year.
- A gift is one amount for the whole row. The pieces of a broken-up row all follow it.
- What was chosen stays stored when the row becomes a transfer or a refund. It has no
  effect then, and works again when the row is income again.
"""

import sqlite3
from collections.abc import Collection, Iterable

from finance import db, deleted_guards, marked_rows, people, records
from finance.categories import TRANSFER_NAME

NOT_INCOME_MESSAGE = "Only income can be a gift."
NOBODY_MESSAGE = "Choose whom this was a gift for."

_ROW_SQL = (
    "SELECT category, amount_cents, money_in_kind FROM v_effective_transactions"
    " WHERE transaction_id = ?"
)
_STORE_SQL = (
    "INSERT INTO overrides (transaction_id, gift_for) VALUES (?, ?)"
    " ON CONFLICT (transaction_id) DO UPDATE SET gift_for = excluded.gift_for"
)


class GiftError(ValueError):
    """The choice was refused and nothing was stored. Its message is for the screen."""


def _is_income(row: dict | sqlite3.Row) -> bool:
    """Say whether a row is money in that counts as income."""
    is_income_row = row["amount_cents"] > 0 and row["money_in_kind"] == records.INCOME
    return is_income_row and row["category"] != TRANSFER_NAME


def read_states(
    connection: sqlite3.Connection, records_shown: Iterable[dict]
) -> dict[int, tuple[str, ...]]:
    """Say for each row of a list whom it is a gift for.

    Args:
        connection: An open connection from `db.connect()`.
        records_shown: The rows, each with `transaction_id`, `category`,
            `amount_cents`, `money_in_kind` and `source`.

    Returns:
        Transaction -> the people, in their order; nobody when it is no gift. Only rows
        that can be a gift are named: income of a bank account.
    """
    household = people.read_household(connection)
    gifts = marked_rows.read_bank_gifts(connection)
    found = {}
    for row in records_shown:
        if not _is_income(row) or row["source"] == marked_rows.SOURCE_BROKERAGE:
            continue
        number = int(row["transaction_id"])
        set_id = gifts.get(number)
        found[number] = household.members_of(set_id) if set_id else ()
    return found


def set_own_gift(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Say that a row of income was a gift, in a household of one.

    There the list asks only "yes or no". Whom the gift was for is decided here and not
    in the browser, because somebody may have joined since the list was opened.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.

    Raises:
        GiftError: If there are more people now, or the row is no income.
    """
    household = people.read_household(connection)
    only_person = people.people_or_only_one(household, [])
    if not only_person:
        raise GiftError(NOBODY_MESSAGE)
    set_gift(connection, transaction_id, only_person)


def set_gift(
    connection: sqlite3.Connection, transaction_id: int, person_ids: Collection[str]
) -> None:
    """Say that a row of income was a gift, or that it was none.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row. All its pieces follow it.
        person_ids: Whom it is for; nobody means that it is no gift.

    Raises:
        GiftError: If the row is no income.
        PeopleError: (a `ValueError`) If somebody is not in the household.
    """
    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id, GiftError)
        shown = connection.execute(_ROW_SQL, (transaction_id,)).fetchall()
        if not any(_is_income(row) for row in shown):
            raise GiftError(NOT_INCOME_MESSAGE)
        if person_ids:
            set_id = people.ensure_set(connection, person_ids)
            connection.execute(_STORE_SQL, (transaction_id, set_id))
        elif records.has_override(connection, transaction_id):
            connection.execute(_STORE_SQL, (transaction_id, None))
            records.drop_empty_override(connection, transaction_id)
