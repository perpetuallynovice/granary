"""Turn marked brokerage money into rows that a list and a total can use.

`brokerage_marks.py` knows what a deposit or wire was. `queries.py` adds up rows of the
database view `v_effective_transactions`, which holds bank rows only. This file stands
between the two: it writes a marked deposit or wire down as a row with the same columns,
so that every total and every list can treat it like any other.

The number of such a row is its `activity_id` **below zero**. Every list needs a whole
number for each row, and no bank row has one below zero, so the two can never be mixed
up and nothing can be saved for it by mistake.
"""

import sqlite3
from collections.abc import Iterable

from finance import categories, records
from finance.brokerage_marks import GIFT, SENT, Marks, MoneyRow

# What stands in the column `source` of such a row. Bank rows have "bank" or "manual".
SOURCE_BROKERAGE = "brokerage"
# Where a gift came from, in every chart of income. A marked deposit has no other
# category, so it has this one in a list as well.
GIFT_SOURCE = "Gift"

_GROUPS_SQL = "SELECT name, group_name FROM categories"
_BANK_GIFTS_SQL = (
    "SELECT transaction_id, gift_for FROM overrides WHERE gift_for IS NOT NULL"
)
# Columns in which a row without anything special holds a 0.
_ZERO_COLUMNS = (
    "has_split_history",
    "is_monthly",
    "needs_review",
    "omit_from_map",
    "refund_link_on_hold",
    "refund_count",
    "has_no_purchase",
    "kind_is_default",
)


def read_bank_gifts(connection: sqlite3.Connection) -> dict[int, str]:
    """Read which bank rows somebody called a gift.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Transaction -> the set of people it is for. Whether the row still counts as
        income is for the caller to decide: it may be a transfer by now.
    """
    rows = connection.execute(_BANK_GIFTS_SQL)
    return {row["transaction_id"]: row["gift_for"] for row in rows}


def _category_of(money: MoneyRow) -> str:
    """Name the category that a marked row has in a list."""
    if money.state == GIFT:
        return GIFT_SOURCE
    return categories.TRANSFER_NAME if money.state == SENT else money.category


def _as_row(money: MoneyRow, groups: dict[str, str], columns: Iterable[str]) -> dict:
    """Write one marked row down with the columns of the view.

    Args:
        money: A row whose mark counts.
        groups: Category -> its group.
        columns: The columns every row of a list has.

    Returns:
        The row. What a brokerage row has not, such as a place, is None.
    """
    category = _category_of(money)
    built_in = {
        categories.TRANSFER_NAME: categories.TRANSFER_GROUP,
        GIFT_SOURCE: categories.UNCATEGORIZED_GROUP,
    }
    day = money.day.isoformat()
    row = dict.fromkeys(columns) | dict.fromkeys(_ZERO_COLUMNS, 0)
    return row | {
        "transaction_id": -money.activity_id,
        "txn_date": day,
        "counts_on": day,
        "account_id": money.account_id,
        "account_name": money.account_name,
        "account_type": money.account_type,
        "amount_cents": money.cents,
        "original_amount_cents": money.cents,
        "currency": money.currency,
        "description": money.description or money.action,
        "category": category,
        "category_group": groups.get(
            category, built_in.get(category, categories.NO_GROUP)
        ),
        "category_source": "hand",
        "extra_categories": "[]",
        "paid_by": money.owner,
        "money_in_kind": records.INCOME if money.cents > 0 else None,
        "source": SOURCE_BROKERAGE,
        "gift_for": money.gift_for,
        "sent_to": money.sent_to,
    }


def read_income(
    connection: sqlite3.Connection, marks: Marks, columns: Iterable[str]
) -> list[dict]:
    """Give the marked deposits that count, as rows.

    Args:
        connection: An open connection from `db.connect()`.
        marks: From `brokerage_marks.read_marks`.
        columns: The columns every row of a list has.

    Returns:
        One row for each income and each gift.
    """
    return _as_rows(
        connection, columns, (row for row in marks.counting if row.state != SENT)
    )


def read_sent(
    connection: sqlite3.Connection, marks: Marks, columns: Iterable[str]
) -> list[dict]:
    """Give the marked wires that count, as rows.

    Args:
        connection: An open connection from `db.connect()`.
        marks: From `brokerage_marks.read_marks`.
        columns: The columns every row of a list has.

    Returns:
        One row for each wire; `sent_to` is the person who got it.
    """
    return _as_rows(
        connection, columns, (row for row in marks.counting if row.state == SENT)
    )


def _as_rows(
    connection: sqlite3.Connection, columns: Iterable[str], found: Iterable[MoneyRow]
) -> list[dict]:
    """Write several marked rows down."""
    groups = dict(tuple(row) for row in connection.execute(_GROUPS_SQL))
    return [_as_row(money, groups, columns) for money in found]
