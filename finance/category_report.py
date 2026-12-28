"""A report of each month's income and spending, with checks of the categories.

Run it yourself in Terminal, from the project folder, before and after changing the
category list, and hold the two against each other:

    .venv/bin/python -m finance.category_report
    .venv/bin/python -m finance.category_report --counts-only

Why it exists: a rename must move no figure, and a merge only what its warning said.
Only the real data can show that, and Claude never reads real data. So this prints:

* each month's income and spending, per currency, exactly as they are stored
  (nothing is converted, so a missing exchange rate cannot hide anything);
* three checks, each "OK" or what is wrong:
  1. no row shows its own category as an extra category too;
  2. each month's categories add up to that month's spending on the charts;
  3. every category name in use is in the category list (old names are printed).

It prints no shop, account or person. With `--counts-only` it leaves out amounts,
months and category names too, so the output can be shared.

The report only reads: it opens the database "read-only", which means SQLite refuses
any change, and a mistyped path cannot create a new file.
"""

import argparse
import datetime
import json
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from finance import categories, db, migrations, money, queries
from finance.real_database import REAL_DATABASE_PATH

NO_ROWS_LINE = "No transactions yet."
TWICE_TITLE = "Rows showing their own category as an extra too"
ADD_UP_TITLE = "Months whose categories do not add up to the spending"
UNLISTED_TITLE = "Names in use that are not in the category list"

_ROWS_SQL = (
    "SELECT counts_on, amount_cents, currency, category, money_in_kind,"
    " extra_categories FROM v_effective_transactions"
)

# Every place that names a category (the list in `finance/category_changes.py`, plus
# the settings and the extras).
_NAMES_IN_USE_SQL = (
    "SELECT category AS name FROM rules"
    " UNION SELECT category FROM rule_extra_categories"
    " UNION SELECT category FROM overrides"
    " UNION SELECT category FROM transaction_splits"
    " UNION SELECT category FROM extra_categories"
    " UNION SELECT category FROM category_suggestions"
    " UNION SELECT category FROM category_map_settings"
    " UNION SELECT name FROM refund_categories"
    " UNION SELECT value FROM app_settings WHERE key = 'monthly_default_category'"
)


@dataclass(frozen=True)
class Reading:
    """Everything the report prints, read from one moment of the database.

    Attributes:
        months: `{(month, currency): [income cents, spending cents]}`.
        rows_twice: How many rows show their own category as an extra too.
        wrong_months: The months whose categories do not add up.
        unlisted: The names in use that are not in the list, sorted.
    """

    months: dict[tuple[str, str], list[int]]
    rows_twice: int
    wrong_months: list[str]
    unlisted: list[str]

    @property
    def is_good(self) -> bool:
        """True when all three checks passed."""
        return not (self.rows_twice or self.wrong_months or self.unlisted)


def _month_totals(rows: list[dict]) -> dict[tuple[str, str], list[int]]:
    """Add up income and spending per month and currency.

    Args:
        rows: Rows of the view.

    Returns:
        `{(month, currency): [income cents, spending cents]}`. A refund lowers
        spending, as on the charts. A refund linked to its purchase counts in the
        purchase's month (`counts_on`).
    """
    totals: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        sums = totals.setdefault((row["counts_on"][:7], row["currency"]), [0, 0])
        if queries.counts_as_income(row):
            sums[0] += row["amount_cents"]
        elif queries.counts_as_spending(row):
            # Money out is stored as a negative amount, so the sign is turned round.
            sums[1] -= row["amount_cents"]
    return totals


def _month_filters(month: str) -> queries.Filters:
    """Build the date range of one month, written like `2026-03`."""
    first_day = datetime.date.fromisoformat(f"{month}-01")
    # Day 1 plus 31 days is always in the next month.
    next_month = (first_day + datetime.timedelta(days=31)).replace(day=1)
    return queries.Filters(first_day, next_month - datetime.timedelta(days=1))


def _wrong_months(connection: sqlite3.Connection, months: list[str]) -> list[str]:
    """Find months where the category chart and the monthly chart disagree.

    Args:
        connection: A read-only connection.
        months: The months to check.

    Returns:
        The months whose categories do not add up to the month's spending. Both
        figures come from the app's own chart functions, in the same currency.
    """
    wrong = []
    for month in months:
        filters = _month_filters(month)
        by_category = queries.get_spending_by_category(connection, filters)
        monthly = queries.get_monthly_figures(connection, filters)
        if int(by_category["spent_cents"].sum()) != int(monthly["spent_cents"].sum()):
            wrong.append(month)
    return wrong


def _unlisted_names(connection: sqlite3.Connection) -> list[str]:
    """List the category names in use that the list does not hold."""
    allowed = categories.category_names(connection) | set(categories.SPECIAL_CATEGORIES)
    in_use = {row["name"] for row in connection.execute(_NAMES_IN_USE_SQL)}
    # A row's override can change something else and leave the category empty.
    return sorted(in_use - allowed - {None}, key=str.lower)


def read(connection: sqlite3.Connection) -> Reading:
    """Read the figures and run the checks, all from one moment of the database.

    A bank sync may save new rows while the report runs. Inside one transaction (a
    group of reads that belong together) SQLite keeps showing the database as it was
    at the first read, so the figures always fit each other.

    Args:
        connection: A read-only connection.

    Returns:
        What the report prints.
    """
    connection.execute("BEGIN")
    try:
        return _read_figures(connection)
    finally:
        # Nothing was written; this only ends the transaction.
        connection.rollback()


def _read_figures(connection: sqlite3.Connection) -> Reading:
    """Read everything the report prints, inside `read`'s transaction.

    Args:
        connection: A read-only connection.

    Returns:
        What the report prints.
    """
    rows = [dict(row) for row in connection.execute(_ROWS_SQL)]
    rows_twice = sum(
        1 for row in rows if row["category"] in json.loads(row["extra_categories"])
    )
    totals = _month_totals(rows)
    months = sorted({month for month, _currency in totals})
    return Reading(
        months=totals,
        rows_twice=rows_twice,
        wrong_months=_wrong_months(connection, months),
        unlisted=_unlisted_names(connection),
    )


def _check_line(title: str, count: int, details: list[str]) -> str:
    """Write one check: `title: OK`, or how many are wrong and which."""
    if count == 0:
        return f"{title}: OK"
    named = f" ({', '.join(details)})" if details else ""
    return f"{title}: {count}{named}"


def report_lines(reading: Reading, counts_only: bool = False) -> list[str]:
    """Write the whole report.

    Args:
        reading: What `read` found.
        counts_only: True to leave out amounts, months and names.

    Returns:
        The lines to print.
    """
    lines = []
    if not reading.months:
        lines.append(NO_ROWS_LINE)
    elif counts_only:
        months = {month for month, _currency in reading.months}
        lines.append(f"Months with transactions: {len(months)}")
    else:
        lines.append("Income and spending per month:")
        for (month, currency), sums in sorted(reading.months.items()):
            income, spending = (money.format_money(cents, currency) for cents in sums)
            lines.append(f"  {month}  income {income}, spending {spending}")

    months_named = [] if counts_only else reading.wrong_months
    names = [] if counts_only else reading.unlisted
    lines += [
        _check_line(TWICE_TITLE, reading.rows_twice, []),
        _check_line(ADD_UP_TITLE, len(reading.wrong_months), months_named),
        _check_line(UNLISTED_TITLE, len(reading.unlisted), names),
    ]
    return lines


def main(argv: list[str] | None = None) -> int:
    """Print the report.

    Args:
        argv: The arguments (without the program name); None uses the real ones.

    Returns:
        0 when every check is OK, 1 when one is not or the database could not be
        read.
    """
    parser = argparse.ArgumentParser(
        description="Print each month's totals and check the categories."
        " Changes nothing."
    )
    parser.add_argument("--database", type=Path, default=REAL_DATABASE_PATH)
    parser.add_argument(
        "--counts-only", action="store_true", help="print counts only, for sharing"
    )
    arguments = parser.parse_args(argv)

    try:
        connection = db.connect_for_report(arguments.database)
        try:
            reading = read(connection)
        finally:
            connection.close()
    except (sqlite3.Error, migrations.OldDatabaseError) as error:
        print(f"Could not read the database: {error}", file=sys.stderr)
        return 1

    print("\n".join(report_lines(reading, arguments.counts_only)))
    return 0 if reading.is_good else 1


if __name__ == "__main__":
    sys.exit(main())
