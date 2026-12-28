"""Sentences that say what a change would do to past figures.

How it fits the app: the Settings page and a category's Merge form both warn before
past months change. The numbers come from `finance/change_preview.py`; this file only
writes them as text, so both warnings read the same.
"""

import datetime

from app.components.messages import count_text
from finance.change_preview import ChangeSummary, CurrencyChange
from finance.money import format_money


def _month_text(month: str) -> str:
    """Write a month such as `2026-03` as `Mar 2026`."""
    return f"{datetime.date.fromisoformat(month + '-01'):%b %Y}"


def months_text(summary: ChangeSummary) -> str:
    """Write the changed months: `Mar 2026`, or `Mar 2026 to Jun 2026`."""
    months = _month_text(summary.first_month)
    if summary.last_month != summary.first_month:
        months += f" to {_month_text(summary.last_month)}"
    return months


def reach_text(summary: ChangeSummary) -> str:
    """Say how many transactions change, and in which months."""
    count = count_text(summary.transaction_count, "transaction", "transactions")
    return f"This changes past figures: {count}, {months_text(summary)}."


def _movement(cents: int, currency: str) -> str:
    """Write how an amount moves, such as `goes down by 340.00 USD`."""
    direction = "up" if cents > 0 else "down"
    return f"goes {direction} by {format_money(abs(cents), currency)}"


def income_and_spending_line(line: CurrencyChange) -> str:
    """Write what a change of refund categories does to one currency's totals."""
    # A refund lowers income and spending by the same amount, so the two always move
    # together. Categories added and taken off at once can cancel out to zero.
    if line.income_change_cents == 0:
        return f"In {line.currency}, total income and spending stay the same."
    income = _movement(line.income_change_cents, line.currency)
    spending = _movement(line.spending_change_cents, line.currency)
    return f"Income {income} and spending {spending}."
