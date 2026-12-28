"""The two ways to count a linked refund, and when the choice between them is shown.

A linked refund is money that came back for a purchase. It can lower spending in two
months, and both are fair questions:

* **with its purchase** (the usual way): the purchase's month shows what the thing cost
  in the end;
* **when it arrived**: the refund's own month shows how the money really moved.

Overview has one switch for this. Both ways count each refund once, so over all dates
together they give the same total. The two ways are two database views, described in
`finance/views.sql`; `finance/queries.py` picks one by `Filters.refunds`.

This module holds only the choice itself. It imports nothing from `queries`, because
`queries` imports it.
"""

import datetime
import sqlite3
from collections.abc import Sequence

WITH_PURCHASE = "with_purchase"
ON_ARRIVAL = "on_arrival"
REFUND_CHOICES = (WITH_PURCHASE, ON_ARRIVAL)

# A link on hold does nothing, so it moves no figure and is left out. `txn_date` is the
# day the refund arrived; for a working link `counts_on` is the day of its purchase.
_WORKING_LINK_DATES_SQL = (
    "SELECT txn_date, counts_on FROM v_effective_transactions"
    " WHERE refund_link_id IS NOT NULL AND refund_link_on_hold = 0"
)


def can_show_refund_choice(
    connection: sqlite3.Connection,
    date_ranges: Sequence[tuple[datetime.date, datetime.date]],
) -> bool:
    """Say whether the switch could change a figure in any of these dates.

    A refund's own day and its purchase's day both matter: with either one inside a
    range, the two choices can give that range different figures.

    Args:
        connection: An open connection from `db.connect()`.
        date_ranges: The first and last day of each chart that follows the switch.

    Returns:
        True when a working link has one of its two days in one of the ranges.
    """
    if not date_ranges:
        return False
    for row in connection.execute(_WORKING_LINK_DATES_SQL).fetchall():
        for text in (row["txn_date"], row["counts_on"]):
            day = datetime.date.fromisoformat(text)
            if any(first <= day <= last for first, last in date_ranges):
                return True
    return False
