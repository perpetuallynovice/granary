"""What a change would do to past figures, worked out before it is made.

How it fits the app: some changes move past months (another refund category on the
Settings page, merging two categories, or linking a refund to its purchase), so the
page first shows a warning with the exact numbers. This file works them out for every
kind of change.

It does so by really making the change inside a database *transaction* (a group of
changes that is kept or undone as a whole), reading the view before and after, and
then undoing it. So the warning is worked out by the very same rules as the real
figures and can never disagree with them.
"""

import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from finance import queries

# A row's key in the view: its transaction, and its piece when the receipt was
# broken up (None for a whole row).
RowKey = tuple[int, int | None]

INCOME = "income"
SPENDING = "spending"


@dataclass(frozen=True)
class CurrencyChange:
    """What a change would do to the amounts of one currency, in whole cents.

    Attributes:
        currency: The currency code, such as `USD`. Currencies are never mixed.
        income_change_cents: How much income goes up (or down, when negative).
        spending_change_cents: How much spending goes up (or down).
        moved_cents: The size of all amounts that get another category.
    """

    currency: str
    income_change_cents: int
    spending_change_cents: int
    moved_cents: int


@dataclass(frozen=True)
class ChangeSummary:
    """What a change would do to past figures.

    Attributes:
        transaction_count: How many transactions change. A broken-up receipt
            counts once, however many of its pieces change. 0 means that no past
            figure moves, so the setting can be saved without asking.
        first_month: The earliest changed month (`YYYY-MM`), or None.
        last_month: The latest changed month, or None.
        lines: One `CurrencyChange` per currency, sorted by currency code.
        extras_changed_count: How many MORE transactions only change in their extra
            categories. No month's total uses extras, so they are not in the count
            above.
    """

    transaction_count: int
    first_month: str | None
    last_month: str | None
    lines: tuple[CurrencyChange, ...]
    extras_changed_count: int = 0


@dataclass(frozen=True)
class MonthChange:
    """How one month's income or spending in one category would change.

    Attributes:
        month: `YYYY-MM`.
        category: The category.
        kind: `income` or `spending`.
        change_cents: How much it goes up, or down when negative.
        currency: The reporting currency, or the row's own when it has no exchange rate.
        is_converted: False when there was no rate, so the change is in the row's own
            currency and the charts leave it out.
    """

    month: str
    category: str
    kind: str
    change_cents: int
    currency: str
    is_converted: bool


@contextmanager
def _always_undone(connection: sqlite3.Connection) -> Iterator[None]:
    """Run a block of changes and undo every one of them at the end.

    The opposite of `db.write_transaction`, which keeps the changes. The write
    lock is taken at once, so no sync can add rows between the two readings.

    Args:
        connection: An open connection from `db.connect()`.

    Yields:
        Nothing; run the trial inside the `with` block.
    """
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        connection.execute("ROLLBACK")


def preview(
    connection: sqlite3.Connection, make_change: Callable[[], None]
) -> ChangeSummary:
    """Make a change, compare the figures before and after, and undo it.

    Args:
        connection: An open connection from `db.connect()`.
        make_change: A function that checks and makes the change. It must not open
            a transaction of its own.

    Returns:
        What would change.
    """
    with _always_undone(connection):
        before = _read_rows(connection)
        make_change()
        after = _read_rows(connection)
    return _compare(before, after)


def rows_before_and_after(
    connection: sqlite3.Connection,
    make_change: Callable[[], None],
    transaction_ids: Iterable[int],
    currency: str,
) -> tuple[list[dict], list[dict]]:
    """Make a change to a few rows, read them before and after it, and undo it.

    Args:
        connection: An open connection from `db.connect()`.
        make_change: A function that checks and makes the change. It must not open
            a transaction of its own.
        transaction_ids: The bank rows the change can influence. Only these are read,
            so a long list of transactions does not make the window slow.
        currency: The reporting currency.

    Returns:
        The rows as they are, and as they would be; both from `queries.get_rows_of`.
    """
    ids = sorted(set(transaction_ids))
    with _always_undone(connection):
        before = queries.get_rows_of(connection, ids, currency)
        make_change()
        after = queries.get_rows_of(connection, ids, currency)
    return before, after


def changes_by_month(
    rows_before: list[dict], rows_after: list[dict]
) -> list[MonthChange]:
    """List each month whose figures differ between two readings of the same rows.

    Args:
        rows_before: From `rows_before_and_after`.
        rows_after: The other half of it.

    Returns:
        One entry per month, category and kind that changes, in the order of the months.
        Money that moves from one place to another gives two entries.
    """
    before = _month_sums(rows_before)
    after = _month_sums(rows_after)
    changes = []
    for key in sorted(before.keys() | after.keys()):
        change_cents = after.get(key, 0) - before.get(key, 0)
        if change_cents == 0:
            continue
        month, category, kind, in_currency, is_converted = key
        changes.append(
            MonthChange(month, category, kind, change_cents, in_currency, is_converted)
        )
    return changes


def _month_sums(rows: list[dict]) -> dict[tuple[str, str, str, str, bool], int]:
    """Add converted rows up by month, category and kind, like the charts do.

    Args:
        rows: Rows from `queries.get_rows_of`.

    Returns:
        Cents by `(month, category, kind, currency, is converted)`. Transfers, which are
        neither income nor spending, are left out.
    """
    sums: dict[tuple[str, str, str, str, bool], int] = {}
    for row in rows:
        is_converted = row["reporting_amount_cents"] is not None
        if is_converted:
            cents, currency = row["reporting_amount_cents"], row["reporting_currency"]
        else:
            cents, currency = row["amount_cents"], row["currency"]

        if queries.counts_as_income(row):
            kind = INCOME
        elif queries.counts_as_spending(row):
            # Money out is stored as a negative amount, so the sign is turned round.
            kind, cents = SPENDING, -cents
        else:
            continue
        key = (row["counts_on"][:7], row["category"], kind, currency, is_converted)
        sums[key] = sums.get(key, 0) + cents
    return sums


def _read_rows(connection: sqlite3.Connection) -> dict[RowKey, dict]:
    """Read every effective row with the columns a change can influence.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The rows as dicts, found by transaction and piece.
    """
    rows = connection.execute(
        "SELECT transaction_id, split_id, counts_on, amount_cents, currency,"
        " category, money_in_kind, extra_categories FROM v_effective_transactions"
    ).fetchall()
    return {(row["transaction_id"], row["split_id"]): dict(row) for row in rows}


def _income_cents(row: dict) -> int:
    """Return what a row adds to income (0 when it is not income)."""
    return row["amount_cents"] if queries.counts_as_income(row) else 0


def _spending_cents(row: dict) -> int:
    """Return what a row adds to spending; a refund adds a negative amount.

    Money out is stored as a negative amount, so the sign is turned round.
    """
    return -row["amount_cents"] if queries.counts_as_spending(row) else 0


def _compare(before: dict[RowKey, dict], after: dict[RowKey, dict]) -> ChangeSummary:
    """Add up the difference between two readings of the same rows.

    Args:
        before: The rows as they are stored now.
        after: The same rows after the change.

    Returns:
        What changed. A row changed when its category or its money-in kind did.
    """
    transaction_ids = set()
    extras_ids = set()
    months = set()
    # Per currency: [income change, spending change, amount moved], in cents.
    totals: dict[str, list[int]] = {}
    for key, old in before.items():
        new = after[key]
        if old["extra_categories"] != new["extra_categories"]:
            extras_ids.add(old["transaction_id"])
        category_changed = old["category"] != new["category"]
        if not category_changed and old["money_in_kind"] == new["money_in_kind"]:
            continue
        transaction_ids.add(old["transaction_id"])
        # The month the row counts in: a linked refund's is its purchase's.
        months.add(old["counts_on"][:7])
        sums = totals.setdefault(old["currency"], [0, 0, 0])
        sums[0] += _income_cents(new) - _income_cents(old)
        sums[1] += _spending_cents(new) - _spending_cents(old)
        if category_changed:
            sums[2] += abs(old["amount_cents"])

    return ChangeSummary(
        transaction_count=len(transaction_ids),
        first_month=min(months, default=None),
        last_month=max(months, default=None),
        lines=tuple(
            CurrencyChange(currency, *totals[currency]) for currency in sorted(totals)
        ),
        # A transaction that also changes its category is counted once, above.
        extras_changed_count=len(extras_ids - transaction_ids),
    )
