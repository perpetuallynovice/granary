"""A stand-in for a bank sync, for tests only. No network, no real data.

A real sync (`finance/sync/`) reads a reply from a bank-data service and makes
a list of `SyncedRow`. The code that stores and matches such rows knows no
service, so its tests need rows that LOOK like a sync's: a service's own ID on
every row, dates that can differ from the CSV's by a day or two, and text written
differently ("Starbucks" against "STARBUCKS #123 SEATTLE"). This module makes them from
invented values.

Nothing in `finance/` pretends to be a service; this file lives in `tests/`.
"""

import datetime

from finance.sync_rows import SyncedRow

# A synced row may be a day or two off the CSV's date. Cycling through these
# shifts gives a mix of 0, 1 and 2 days.
DATE_SHIFTS = (0, 1, 2)


def synced_row(
    transaction_id: str,
    txn_date: datetime.date,
    amount_cents: int,
    description: str,
    currency: str = "USD",
    is_posted: bool = True,
) -> SyncedRow:
    """Build one invented synced row.

    Args:
        transaction_id: The invented service ID of the row.
        txn_date: The row's date.
        amount_cents: The signed amount in whole cents.
        description: The row's text.
        currency: The currency code (default USD).
        is_posted: False for a pending row.

    Returns:
        The row, as a bank-data reader would hand it over.
    """
    return SyncedRow(
        transaction_id=transaction_id,
        txn_date=txn_date,
        amount_cents=amount_cents,
        currency=currency,
        description=description,
        is_posted=is_posted,
    )


def as_synced(
    csv_rows: list[tuple[datetime.date, int, str]],
    id_prefix: str,
    shift_days: tuple[int, ...] = DATE_SHIFTS,
    rename: str = "Synced",
) -> list[SyncedRow]:
    """Turn invented CSV-style rows into the same purchases as a sync reports.

    Each date moves by one of `shift_days` (taken in turn) and each text is
    rewritten, so the copy cannot be recognised by its fingerprint.

    Args:
        csv_rows: `(date, amount in cents, description)` tuples.
        id_prefix: Start of each invented service ID ("sf" gives "sf-1").
        shift_days: How many days later each row's date becomes, in turn.
        rename: Text put before the original description's first word.

    Returns:
        One `SyncedRow` per input row, in the same order.
    """
    synced = []
    for position, (txn_date, amount_cents, description) in enumerate(csv_rows):
        shift = shift_days[position % len(shift_days)]
        first_word = description.split()[0].title()
        synced.append(
            synced_row(
                f"{id_prefix}-{position + 1}",
                txn_date + datetime.timedelta(days=shift),
                amount_cents,
                f"{rename} {first_word}",
            )
        )
    return synced
