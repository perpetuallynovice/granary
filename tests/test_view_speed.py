"""A speed check for `v_effective_transactions` (invented data only).

The view works out every row's category (hand choice, transfer, rule, monthly
charge) each time it is read, so it must stay fast on a realistic household.
This test builds 10,000 invented rows and 70 invented rules, then times one
full read of the view.

One full read takes about 0.15 s on an ordinary Mac, and 0.32 s with every column. With
20,000 rows, 500 of them deleted, it takes 0.57 to 0.70 s. The limit below is a
generous 2 seconds, so a slow or busy computer does not fail the test, but a view that
became many times slower would.

One thing learned on the way: SQLite uses a *partial index* (an index of only some rows)
only when a query says the same condition in the same words. When the view asked for
`source IN (...)` while the index said `source <> 'claude'`, a read took four times as
long. Keep the two texts the same.
"""

import datetime
import sqlite3
import time

import pytest

from app.components import review_actions, review_card
from app.components.review_view import ReviewView
from finance import (
    db,
    queries,
    records,
    refund_suggestions,
    review_queue,
)

# Every test in this file fails when something takes too long.
pytestmark = pytest.mark.stopwatch

ROW_COUNT = 10_000
# A household after some years, with a good number of deleted rows.
LONG_ROW_COUNT = 20_000
DELETED_COUNT = 500
RULE_COUNT = 70
CLAUDE_EVERY_NTH_ROW = 10
LINK_COUNT = 30
# The next card has to be there before somebody waits for it.
MAX_NEXT_CARD_SECONDS = 1.0
# About 2 x the measured 0.26 s baseline would be 0.52 s. Computers differ, so
# the test allows much more; it only guards against a runaway slowdown.
MAX_READ_SECONDS = 2.0
FIRST_DAY = datetime.date(2025, 1, 1)


def _fill_rows_and_rules(
    connection: sqlite3.Connection, account_id: int, row_count: int = ROW_COUNT
) -> None:
    """Insert the invented rows and rules with plain parameterized SQL."""
    with db.write_transaction(connection):
        rows = [
            (
                account_id,
                (FIRST_DAY + datetime.timedelta(days=index % 365)).isoformat(),
                -(100 + index),
                "USD",
                f"SHOP{index % 150} PURCHASE {index}",
            )
            for index in range(row_count)
        ]
        connection.executemany(
            "INSERT INTO transactions (account_id, txn_date, amount_cents,"
            " currency, description, source)"
            " VALUES (?, ?, ?, ?, ?, 'manual')",
            rows,
        )
        # A Claude suggestion on every tenth row, so the view's
        # second join on `category_suggestions` is part of what is timed.
        suggestions = [
            (row_number, "groceries", "Invented shop", 1, "name", "2026-11-19T10:00:00")
            for row_number in range(1, row_count + 1, CLAUDE_EVERY_NTH_ROW)
        ]
        connection.executemany(
            "INSERT INTO category_suggestions (transaction_id, category, source,"
            " note, knows_merchant, deciding_clue, saved_at)"
            " VALUES (?, ?, 'claude', ?, ?, ?, ?)",
            suggestions,
        )
        # Every tenth rule is limited to money out, so the
        # direction test is part of what is timed.
        rules = [
            (f"SHOP{number}", "groceries", "out" if number % 10 == 0 else None)
            for number in range(RULE_COUNT)
        ]
        connection.executemany(
            "INSERT INTO rules (pattern, category, direction) VALUES (?, ?, ?)", rules
        )


def _link_refunds(connection: sqlite3.Connection, account_id: int) -> None:
    """Add refunds and link each to one of the first purchases."""
    last_day = FIRST_DAY + datetime.timedelta(days=364)
    for number in range(LINK_COUNT):
        refund = records.add_transaction(
            connection, account_id, last_day, 50, "USD", f"SHOP{number} REFUND"
        )
        connection.execute(
            "INSERT INTO refund_links (refund_transaction_id,"
            " purchase_transaction_id, created_at) VALUES (?, ?, 'now')",
            (refund, 1 + number * 10),
        )


def test_reading_the_whole_view_is_fast_enough(connection) -> None:
    """Check: one full read with 10,000 rows, 70 rules and 30 links is quick."""
    account_id = records.add_account(connection, "Speed", "Test Bank", "p1", "USD")
    _fill_rows_and_rules(connection, account_id)
    _link_refunds(connection, account_id)

    started = time.perf_counter()
    count = connection.execute(
        "SELECT COUNT(*), SUM(category = 'groceries'), SUM(refund_count)"
        " FROM v_effective_transactions"
    ).fetchone()
    seconds = time.perf_counter() - started

    assert count[0] == ROW_COUNT + LINK_COUNT
    assert count[1] > 0
    assert count[2] == LINK_COUNT
    assert seconds < MAX_READ_SECONDS, f"view read took {seconds:.2f} s"


def test_reading_the_view_with_many_deleted_rows_is_fast_enough(connection) -> None:
    """Check: 500 deleted rows among 20,000."""
    account_id = records.add_account(connection, "Speed", "Test Bank", "p1", "USD")
    _fill_rows_and_rules(connection, account_id, LONG_ROW_COUNT)
    every = LONG_ROW_COUNT // DELETED_COUNT
    with db.write_transaction(connection):
        connection.executemany(
            "INSERT INTO deleted_transactions (transaction_id, deleted_at)"
            " VALUES (?, 'now')",
            [(number,) for number in range(1, LONG_ROW_COUNT + 1, every)],
        )

    started = time.perf_counter()
    count = connection.execute(
        "SELECT COUNT(*), SUM(category = 'groceries') FROM v_effective_transactions"
    ).fetchone()
    seconds = time.perf_counter() - started

    print(f"view read with deleted rows: {seconds:.3f} s")
    assert count[0] == LONG_ROW_COUNT - DELETED_COUNT
    assert count[1] > 0
    assert seconds < MAX_READ_SECONDS, f"view read took {seconds:.2f} s"


def test_finding_the_likely_purchases_of_a_long_list_is_quick(connection) -> None:
    """Check: 300 refunds among 10,000 rows are answered in one read."""
    account_id = records.add_account(
        connection, "Speed", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    _fill_rows_and_rules(connection, account_id)
    last_day = FIRST_DAY + datetime.timedelta(days=364)
    for number in range(300):
        records.add_transaction(
            connection, account_id, last_day, 500 + number, "USD", f"SHOP{number} BACK"
        )
    rows = queries.get_effective_transactions(connection)

    started = time.perf_counter()
    found = refund_suggestions.find_for_rows(connection, rows)
    seconds = time.perf_counter() - started

    assert len(found) > 0
    assert seconds < MAX_READ_SECONDS, f"the suggestions took {seconds:.2f} s"


def test_the_next_card_comes_within_a_second(connection) -> None:
    """Check: saving a choice and drawing the next card."""
    account_id = records.add_account(connection, "Speed", "Test Bank", "p1", "USD")
    _fill_rows_and_rules(connection, account_id)
    # Five of the rules ask for review, so a few hundred rows wait.
    connection.execute("UPDATE rules SET needs_review = 1 WHERE rule_id <= 5")
    connection.commit()
    view = ReviewView(is_cards=True)
    rows = review_queue.read_queue(connection, view.show, view.with_own)
    assert len(rows) > 100
    first = rows[0]

    started = time.perf_counter()
    outcome = review_actions.choose(connection, first.row, first.description, "misc")
    rest = review_queue.read_queue(connection, view.show, view.with_own)
    outcome = review_actions.with_offer(connection, None, first.row, outcome)
    review_card.card_content(connection, view, rest, outcome, len(rows))
    seconds = time.perf_counter() - started

    assert not outcome.is_refused and len(rest) == len(rows) - 1
    assert seconds < MAX_NEXT_CARD_SECONDS, f"the next card took {seconds:.2f} s"
