"""Helpers that add up the sample household: each month, and each category in it.

Many tests compare these figures before and after a change. All data is invented.
"""

import datetime
import sqlite3

from household import PERSON_CHOICES

from finance import queries
from finance.queries import Filters

AS_OF = datetime.date(2026, 12, 18)

# The sample's first row is in December 2024 and the second layer ends at `AS_OF`.
FIRST_MONTH = datetime.date(2024, 12, 1)
LAST_DAY = datetime.date(2026, 12, 31)


def month_filters(person: str) -> list[Filters]:
    """Helper: one `Filters` for each month of the sample, for one person."""
    filters = []
    first_day = FIRST_MONTH
    while first_day <= LAST_DAY:
        # Day 1 plus 31 days is always in the next month.
        next_month = (first_day + datetime.timedelta(days=31)).replace(day=1)
        last_day = next_month - datetime.timedelta(days=1)
        filters.append(Filters(first_day, last_day, person))
        first_day = next_month
    return filters


def monthly_totals(connection: sqlite3.Connection, person: str) -> dict[str, list[int]]:
    """Helper: `[spent, earned, rows left out]` for each month, in cents."""
    frame = queries.get_monthly_figures(
        connection, Filters(FIRST_MONTH, LAST_DAY, person)
    )
    totals = {}
    for row in frame.itertuples():
        totals[row.month] = [
            int(row.spent_cents),
            int(row.earned_cents),
            int(row.rows_left_out),
        ]
    return totals


def category_totals(
    connection: sqlite3.Connection, person: str
) -> dict[str, dict[str, int]]:
    """Helper: what was spent in each category in each month, in cents."""
    totals = {}
    for filters in month_filters(person):
        frame = queries.get_spending_by_category(connection, filters)
        month = filters.start_date.isoformat()[:7]
        totals[month] = {
            row.category: int(row.spent_cents) for row in frame.itertuples()
        }
    return totals


def all_totals(connection: sqlite3.Connection) -> dict:
    """Helper: every figure that is compared, for everyone and for each person."""
    return {
        person: {
            "months": monthly_totals(connection, person),
            "categories": category_totals(connection, person),
        }
        for person in PERSON_CHOICES
    }
