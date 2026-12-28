"""Which rows the Review page shows, in which order, and with what suggestion.

How it fits the app: the Review page is a list and, in Review Mode, one card at a time.
Both read `read_queue`, so they can never disagree: the card is simply the first row of
the list. This file only reads. Saving a choice is `finance/review_choices.py`.

Two kinds of question are asked on the page:

- **Which category?** For rows that wait for a decision, and, when asked for, for rows
  that Claude decided by itself.
- **Which purchase does this refund belong to?** For money that came in and for which
  the app has a likely purchase (`finance/refund_suggestions.py`).

A word for a beginner: a *queue* is a line of things to deal with, one after the other.
"Delay" sends a row to the end of the line. Which rows were delayed is not in the
database; the caller passes their keys.
"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from finance import categories, extra_lists, queries, records, refund_suggestions
from finance.refund_guards import RowRef

# The three choices above the list, as the page's address writes them.
SHOW_ALL = "all"
SHOW_MONEY_IN = "money-in"
SHOW_REFUNDS = "refunds"
SHOW_CHOICES = (SHOW_ALL, SHOW_MONEY_IN, SHOW_REFUNDS)

# Where a suggested category comes from.
FROM_CLAUDE = "claude"
FROM_RULE = "rule"
FROM_MONTHLY = "monthly"

_COUNT_OWN_SQL = (
    "SELECT COUNT(*) FROM v_effective_transactions"
    " WHERE category_source = 'claude' AND amount_cents > ?"
)
# Smaller than any real amount, so "more than this" lets every row through.
_ANY_AMOUNT = -(2**62)

# All rows of a bank row carry the same text, so DISTINCT leaves one line for each.
_DESCRIPTIONS_SQL = (
    "SELECT DISTINCT transaction_id, description FROM v_effective_transactions"
    " WHERE transaction_id IN (SELECT value FROM json_each(?))"
)


@dataclass(frozen=True)
class Suggestion:
    """The category a row could get.

    Attributes:
        category: Its name.
        source: `claude`, `rule` (the rule that sent the row to Review) or `monthly`
            (the category for monthly charges).
        other: The rule's category, only when Claude suggests a different one.
    """

    category: str
    source: str
    other: str | None = None


@dataclass(frozen=True)
class LikelyPurchase:
    """The purchase a refund probably belongs to.

    Attributes:
        row: The purchase; a broken-up receipt as a whole (None for the piece).
        description: The bank's text of the purchase.
        txn_date: Its date, `YYYY-MM-DD`.
        reason: As in `refund_suggestions.Suggestion`.
    """

    row: RowRef
    description: str
    txn_date: str
    reason: str


@dataclass(frozen=True)
class ReviewRow:
    """One row of the Review page.

    Attributes:
        row: `(transaction_id, split_id)`.
        row_key: The same as text, such as `7` or `9-3`.
        piece_number: Which piece of a broken-up receipt it is, or None.
        piece_count: How many pieces that receipt has, or None.
        txn_date: The bank's date, `YYYY-MM-DD`.
        description: The bank's text.
        amount_cents: The amount in its own currency; money out is negative.
        currency: That currency.
        converted_cents: The amount in the default currency, for sorting only; None
            without an exchange rate.
        place_name: Where it happened, or None.
        account_name: Its account.
        notes: The row's own note, or None.
        category: Its category now (perhaps `uncategorized`).
        extra_categories: Its extra categories now.
        is_own_decision: True when Claude decided it, so it does not wait.
        is_delayed: True when this browser tab sent it to the end.
        suggestion: The suggested category, or None.
        reason: Why it waits: `rule`, `monthly`, `none`; None when it does not.
        rule_pattern: The text of the rule that sent it here, or None.
        claude_note: What Claude says about the shop, or None.
        how_decided: How Claude decided, in its words; None for an older suggestion.
        claude_clue: What decided it, as a code; used when `how_decided` is missing.
        likely_purchase: On Refunds, the purchase; otherwise None.
    """

    row: RowRef
    row_key: str
    piece_number: int | None
    piece_count: int | None
    txn_date: str
    description: str
    amount_cents: int
    currency: str
    converted_cents: int | None
    place_name: str | None
    account_name: str
    notes: str | None
    category: str
    extra_categories: tuple[str, ...]
    is_own_decision: bool
    is_delayed: bool
    suggestion: Suggestion | None
    reason: str | None
    rule_pattern: str | None
    claude_note: str | None
    how_decided: str | None
    claude_clue: str | None
    likely_purchase: LikelyPurchase | None = None


def read_queue(
    connection: sqlite3.Connection,
    show: str,
    with_own: bool,
    delayed: Sequence[str] = (),
    oldest_first: bool = False,
) -> list[ReviewRow]:
    """List the rows to review, in the order they are to be looked at.

    Dates and a person are never asked for: a waiting row must not be hidden by them.

    Args:
        connection: An open connection from `db.connect()`.
        show: One of `SHOW_CHOICES`.
        with_own: True to add the rows Claude decided by itself. Ignored on Refunds.
        delayed: The keys of the delayed rows, the one delayed first at the front.
        oldest_first: True to start with the oldest date. Delayed rows are not
            turned round: they stay last, in the order they were delayed.

    Returns:
        Newest first (or oldest first), then the delayed rows in their own order.
    """
    if show == SHOW_REFUNDS:
        rows = _refund_rows(connection, delayed)
    else:
        rows = [
            _review_row(row, delayed)
            for row in queries.read_rows_to_review(connection, with_own)
            if show == SHOW_ALL or row["amount_cents"] > 0
        ]
    first = [row for row in rows if not row.is_delayed]
    if oldest_first:
        # Sorting keeps rows of one day in the order they had, so the pieces of a
        # receipt do not swap places.
        first.sort(key=lambda row: row.txn_date)
    last = [row for row in rows if row.is_delayed]
    last.sort(key=lambda row: delayed.index(row.row_key))
    return first + last


def count_waiting(rows: Sequence[ReviewRow]) -> int:
    """Count the rows that wait, without those Claude decided by itself.

    Args:
        rows: What `read_queue` returned.

    Returns:
        How many of them wait for a decision.
    """
    return sum(1 for row in rows if not row.is_own_decision)


def count_own_decisions(connection: sqlite3.Connection, show: str) -> int:
    """Count the rows Claude decided by itself, for the number beside the tick box.

    Args:
        connection: An open connection from `db.connect()`.
        show: `SHOW_ALL` or `SHOW_MONEY_IN`.

    Returns:
        How many rows the box would add.
    """
    more_than_cents = 0 if show == SHOW_MONEY_IN else _ANY_AMOUNT
    return int(connection.execute(_COUNT_OWN_SQL, (more_than_cents,)).fetchone()[0])


def _refund_rows(
    connection: sqlite3.Connection, delayed: Sequence[str]
) -> list[ReviewRow]:
    """List the money in for which the app has a likely purchase.

    These are exactly the rows that carry "Refund?" on Transactions, because both ask
    `refund_suggestions.find_for_rows`.

    Args:
        connection: An open connection from `db.connect()`.
        delayed: The keys of the delayed rows.

    Returns:
        The rows, newest first.
    """
    rows = queries.read_money_in(connection)
    found = refund_suggestions.find_for_rows(connection, rows)
    ids = json.dumps(sorted({one.purchase[0] for one in found.values()}))
    texts = dict(connection.execute(_DESCRIPTIONS_SQL, (ids,)).fetchall())
    refunds = []
    for row in rows:
        likely = found.get((row["transaction_id"], row["split_id"]))
        if likely is None:
            continue
        purchase = LikelyPurchase(
            likely.purchase, texts[likely.purchase[0]], likely.txn_date, likely.reason
        )
        refunds.append(_review_row(row, delayed, purchase))
    return refunds


def _review_row(
    row: dict, delayed: Sequence[str], purchase: LikelyPurchase | None = None
) -> ReviewRow:
    """Turn one row of the view into a row of the page.

    Args:
        row: The view's columns, with the converted amount.
        delayed: The keys of the delayed rows.
        purchase: The likely purchase, on Refunds.

    Returns:
        The row.
    """
    row_key = records.format_row_id(row["transaction_id"], row["split_id"])
    return ReviewRow(
        row=(row["transaction_id"], row["split_id"]),
        row_key=row_key,
        piece_number=row["piece_number"],
        piece_count=row["piece_count"],
        txn_date=row["txn_date"],
        description=row["description"],
        amount_cents=row["amount_cents"],
        currency=row["currency"],
        converted_cents=row["reporting_amount_cents"],
        place_name=row["place_name"],
        account_name=row["account_name"],
        notes=row["notes"],
        category=row["category"],
        extra_categories=extra_lists.names_from_json(row["extra_categories"]),
        # On Refunds the question is the purchase, whoever decided the category.
        is_own_decision=purchase is None and row["category_source"] == "claude",
        is_delayed=row_key in delayed,
        suggestion=None if purchase is not None else _suggestion_of(row),
        reason=row["review_reason"],
        rule_pattern=row["rule_pattern"],
        claude_note=row["claude_note"],
        how_decided=row["claude_how_decided"],
        claude_clue=row["claude_clue"],
        likely_purchase=purchase,
    )


def _suggestion_of(row: dict) -> Suggestion | None:
    """Choose the one suggestion to show for a row.

    Claude's comes first. Without one it is the category the row has while it waits:
    from the rule that asks for review, or the one for monthly charges.

    Args:
        row: The view's columns.

    Returns:
        The suggestion, or None. `uncategorized` means "nobody knows", so it is never
        a suggestion: accepting it would file the row without a category.
    """
    current = row["category"]
    has_current = current != categories.UNCATEGORIZED_NAME
    from_rule = row["review_reason"] == FROM_RULE
    if row["claude_category"] is not None:
        differs = from_rule and has_current and current != row["claude_category"]
        return Suggestion(
            row["claude_category"], FROM_CLAUDE, current if differs else None
        )
    if not has_current:
        return None
    return Suggestion(current, FROM_RULE if from_rule else FROM_MONTHLY)
