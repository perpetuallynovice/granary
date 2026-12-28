"""Tests for which rows the Review page shows, and in which order. Invented data."""

import datetime
import sqlite3

import pytest
from conftest import insert_claude_suggestion, insert_remembered

from finance import (
    category_jobs,
    queries,
    records,
    refund_links,
    refund_suggestions,
    review_queue,
    rules,
    settings,
    splits,
)
from finance.review_queue import SHOW_ALL, SHOW_MONEY_IN, SHOW_REFUNDS, Suggestion

JUNE = datetime.date(2026, 6, 10)


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented credit card, where money in is a refund."""
    return records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


def add(
    connection: sqlite3.Connection,
    account: int,
    text: str = "INVENTED SHOP",
    cents: int = -1001,
    days: int = 0,
) -> int:
    """Helper: one invented row, `days` after June 10."""
    day = JUNE + datetime.timedelta(days=days)
    return records.add_transaction(connection, account, day, cents, "USD", text)


def keys(rows: list[review_queue.ReviewRow]) -> list[str]:
    """Helper: the row keys, in order."""
    return [row.row_key for row in rows]


def test_only_waiting_rows_newest_first(connection, card) -> None:
    """Check: a decided row is not there."""
    old = add(connection, card)
    new = add(connection, card, days=3)
    decided = add(connection, card, days=5)
    records.save_correction(connection, decided, None, "category", "groceries")

    rows = review_queue.read_queue(connection, SHOW_ALL, with_own=False)

    assert keys(rows) == [str(new), str(old)]
    assert review_queue.count_waiting(rows) == 2
    assert rows[0].converted_cents == -1001


def test_money_in_shows_only_money_in(connection, card) -> None:
    """Check: money in shows only money in."""
    add(connection, card)
    back = add(connection, card, cents=500)

    rows = review_queue.read_queue(connection, SHOW_MONEY_IN, with_own=False)

    assert keys(rows) == [str(back)]


def test_claudes_own_decisions_join_when_asked(connection, card) -> None:
    """Check: the count beside the box, and what waits does not change."""
    waiting = add(connection, card)
    own = add(connection, card, days=1)
    insert_claude_suggestion(connection, own, "groceries", knows_merchant=True)
    own_in = add(connection, card, cents=700, days=2)
    insert_claude_suggestion(connection, own_in, "dining", knows_merchant=True)

    without = review_queue.read_queue(connection, SHOW_ALL, with_own=False)
    with_own = review_queue.read_queue(connection, SHOW_ALL, with_own=True)

    assert keys(without) == [str(waiting)]
    assert keys(with_own) == [str(own_in), str(own), str(waiting)]
    assert [row.is_own_decision for row in with_own] == [True, True, False]
    assert review_queue.count_waiting(with_own) == 1
    assert review_queue.count_own_decisions(connection, SHOW_ALL) == 2
    assert review_queue.count_own_decisions(connection, SHOW_MONEY_IN) == 1


def test_delayed_rows_come_last_in_their_own_order(connection, card) -> None:
    """Check: a delayed row that is gone is ignored."""
    first, second, third = (add(connection, card, days=day) for day in (3, 2, 1))

    rows = review_queue.read_queue(
        connection, SHOW_ALL, False, delayed=[str(second), "999", str(first)]
    )

    assert keys(rows) == [str(third), str(second), str(first)]
    assert [row.is_delayed for row in rows] == [False, True, True]


def test_which_suggestion_is_shown(connection, card) -> None:
    """Check: Claude first, then the rule, and never `uncategorized`."""
    rules.add_rule(connection, "RULED", "dining", needs_review=True)
    nothing = add(connection, card, "UNKNOWN", days=1)
    by_rule = add(connection, card, "RULED ONE", days=2)
    both = add(connection, card, "RULED TWO", days=3)
    insert_claude_suggestion(connection, both, "misc", knows_merchant=False)
    agreeing = add(connection, card, "RULED THREE", days=4)
    insert_claude_suggestion(connection, agreeing, "dining", knows_merchant=False)
    by_claude = add(connection, card, "OTHER", days=5)
    insert_claude_suggestion(connection, by_claude, "misc", knows_merchant=False)

    rows = review_queue.read_queue(connection, SHOW_ALL, with_own=False)

    found = {row.row[0]: (row.suggestion, row.reason) for row in rows}
    assert found == {
        nothing: (None, "none"),
        by_rule: (Suggestion("dining", "rule"), "rule"),
        both: (Suggestion("misc", "claude", other="dining"), "rule"),
        agreeing: (Suggestion("dining", "claude"), "rule"),
        by_claude: (Suggestion("misc", "claude"), "none"),
    }
    ruled = next(row for row in rows if row.row[0] == both)
    assert ruled.rule_pattern == "RULED"


def test_a_monthly_charge_suggests_the_monthly_category(connection, card) -> None:
    """Check: the monthly default, unless that is `uncategorized`."""
    for month in range(1, 7):
        records.add_transaction(
            connection,
            card,
            datetime.date(2026, month, 5),
            -999,
            "USD",
            "INVENTED STREAMING",
        )
    category_jobs.run_jobs(connection)
    rows = review_queue.read_queue(connection, SHOW_ALL, with_own=False)
    assert {(row.suggestion, row.reason) for row in rows} == {(None, "monthly")}

    settings.set_monthly_default(connection, "utilities")
    rows = review_queue.read_queue(connection, SHOW_ALL, with_own=False)
    assert {row.suggestion for row in rows} == {Suggestion("utilities", "monthly")}


def test_a_remembered_row_does_not_wait(connection, card) -> None:
    """Check: what shop memory filed is not here, with the box ticked or not."""
    row = add(connection, card)
    insert_remembered(connection, row, "groceries")
    assert review_queue.read_queue(connection, SHOW_ALL, with_own=True) == []


def test_pieces_have_their_own_line_and_key(connection, card) -> None:
    """Check: the edge case of a broken-up receipt."""
    receipt = add(connection, card, cents=-3000)
    first, second = splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-1000, "misc"), splits.SplitPiece(-2000)],
    )

    (row,) = review_queue.read_queue(connection, SHOW_ALL, with_own=False)

    assert row.row == (receipt, second) and first != second
    assert (row.row_key, row.piece_number) == (f"{receipt}-{second}", 2)
    assert row.amount_cents == -2000


def test_an_amount_without_a_rate_is_missing_not_guessed(connection) -> None:
    """Check: such a row can still be listed."""
    francs = records.add_account(
        connection, "Francs", "Test Bank", "p2", "CHF", account_type="checking"
    )
    records.add_transaction(connection, francs, JUNE, -500, "CHF", "ALPINE SHOP")
    (row,) = review_queue.read_queue(connection, SHOW_ALL, with_own=False)
    assert (row.amount_cents, row.converted_cents) == (-500, None)


def test_refunds_are_the_rows_with_a_likely_purchase(connection, card) -> None:
    """Check: the same rows as "Refund?" on Transactions, waiting or not."""
    bought = add(connection, card, "HARBOUR HARDWARE 12", -4000)
    waiting = add(connection, card, "HARBOUR HARDWARE 14", 4000, days=9)
    filed = add(connection, card, "HARBOUR HARDWARE 12", 1000, days=8)
    records.save_correction(connection, filed, None, "category", "household")
    add(connection, card, "NO SUCH SHOP", 77, days=7)

    rows = review_queue.read_queue(connection, SHOW_REFUNDS, with_own=True)

    everything = queries.get_effective_transactions(connection)
    marked = refund_suggestions.find_for_rows(connection, everything)
    assert {row.row for row in rows} == set(marked)
    assert keys(rows) == [str(waiting), str(filed)]
    purchase = rows[0].likely_purchase
    assert (purchase.row, purchase.txn_date) == ((bought, None), "2026-06-10")
    assert purchase.description == "HARBOUR HARDWARE 12"
    assert purchase.reason == refund_suggestions.SAME_AMOUNT
    assert all(row.suggestion is None for row in rows)
    assert not any(row.is_own_decision for row in rows)

    # Linked, or answered "No purchase": it leaves.
    refund_links.link(connection, (waiting, None), (bought, None))
    refund_links.mark_no_purchase(connection, (filed, None))
    assert review_queue.read_queue(connection, SHOW_REFUNDS, with_own=False) == []


def test_a_delayed_refund_comes_last(connection, card) -> None:
    """Check: Delay works on Refunds too."""
    add(connection, card, "HARBOUR HARDWARE", -9000)
    first = add(connection, card, "HARBOUR HARDWARE", 4000, days=9)
    second = add(connection, card, "HARBOUR HARDWARE", 1000, days=8)
    rows = review_queue.read_queue(connection, SHOW_REFUNDS, False, [str(first)])
    assert keys(rows) == [str(second), str(first)]


def test_everything_a_row_says_about_itself(connection, card) -> None:
    """Check: the columns the page shows arrive as they are stored."""
    row_id = add(connection, card)
    insert_claude_suggestion(
        connection, row_id, "misc", knows_merchant=False, deciding_clue="place"
    )
    connection.execute("UPDATE category_suggestions SET how_decided = 'By place.'")
    records.save_correction(connection, row_id, None, "notes", "mine")

    (row,) = review_queue.read_queue(connection, SHOW_ALL, with_own=False)

    assert (row.claude_note, row.how_decided, row.claude_clue) == (
        "Invented shop",
        "By place.",
        "place",
    )
    assert (row.account_name, row.notes, row.place_name) == ("Card", "mine", None)
    assert (row.category, row.extra_categories) == ("uncategorized", ())


def test_oldest_first_keeps_delayed_rows_last(connection, card) -> None:
    """Check: 057, only the waiting order turns; delayed rows stay as delayed."""
    newest, middle, older, oldest = (
        add(connection, card, days=day) for day in (4, 3, 2, 1)
    )
    delayed = [str(older), str(newest)]

    rows = review_queue.read_queue(
        connection, SHOW_ALL, False, delayed, oldest_first=True
    )

    assert keys(rows) == [str(oldest), str(middle), str(older), str(newest)]


def test_oldest_first_for_money_in(connection, card) -> None:
    """Check: 057, the same on Money in."""
    old = add(connection, card, cents=500)
    new = add(connection, card, cents=600, days=2)

    rows = review_queue.read_queue(connection, SHOW_MONEY_IN, False, oldest_first=True)

    assert keys(rows) == [str(old), str(new)]


def test_oldest_first_on_the_same_day_keeps_the_usual_order(connection, card) -> None:
    """Check: 057, rows of one day do not swap places."""
    first = add(connection, card)
    second = add(connection, card)

    rows = review_queue.read_queue(connection, SHOW_ALL, False, oldest_first=True)

    assert keys(rows) == [str(first), str(second)]
