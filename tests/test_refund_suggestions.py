"""Tests for the likely purchase of a refund (invented data only).

There are three kinds, best first: (a) the same shop with about as much
left, (b) the same shop with more left, (c) another shop with exactly the same amount.
Not all money in gets a suggestion.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import (
    PAYPAL_NO_SHOP,
    insert_claude_suggestion,
    insert_cross_source_pair,
    insert_remembered,
    store_rates,
)

from finance import (
    category_jobs,
    items,
    queries,
    records,
    refund_links,
    refund_suggestions,
    rules,
    splits,
    transfer_search,
    transfers,
)
from finance.refund_suggestions import (
    BIGGER_PURCHASE,
    SAME_AMOUNT,
    SAME_AMOUNT_ELSEWHERE,
    Suggestion,
)

REFUND_DAY = datetime.date(2026, 6, 15)
SHOP = "EXAMPLE SHOES 0423"
SAME_SHOP_AGAIN = "EXAMPLE SHOES 0815"
OTHER_SHOP = "CORNER BAKERY"


@pytest.fixture
def card(make_typed_account: Callable[..., int]) -> int:
    """p1's credit card: money in on it counts as a refund."""
    return make_typed_account("K Card", "p1", "credit_card")


@pytest.fixture
def checking(make_typed_account: Callable[..., int]) -> int:
    """p1's checking account: money in on it counts as income."""
    return make_typed_account("Checking", "p1", "checking")


def add(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    days_before: int = 0,
    text: str = SHOP,
    currency: str = "USD",
) -> int:
    """Helper: one row, a number of days before the refund's date."""
    when = REFUND_DAY - datetime.timedelta(days=days_before)
    return records.add_transaction(connection, account_id, when, cents, currency, text)


def found(connection: sqlite3.Connection, refund: int) -> tuple[int, str] | None:
    """Helper: the suggested purchase and the reason, or None."""
    suggestion = refund_suggestions.find_likely_purchase(connection, (refund, None))
    if suggestion is None:
        return None
    assert suggestion.purchase[1] is None
    return suggestion.purchase[0], suggestion.reason


# --- The three lines, in order -------------------------------------------------------


def test_the_three_lines_come_in_order(connection, card) -> None:
    """Check: the best line wins, however old its purchase is."""
    refund = add(connection, card, 4000)
    assert found(connection, refund) is None
    elsewhere = add(connection, card, -4000, 5, OTHER_SHOP)
    assert found(connection, refund) == (elsewhere, SAME_AMOUNT_ELSEWHERE)
    bigger = add(connection, card, -9000, 50, SAME_SHOP_AGAIN)
    assert found(connection, refund) == (bigger, BIGGER_PURCHASE)
    same = add(connection, card, -4000, 100, SAME_SHOP_AGAIN)
    assert found(connection, refund) == (same, SAME_AMOUNT)


@pytest.mark.parametrize(
    ("purchase_cents", "reason"),
    [
        # 6% of 100.00 is 6.00. Bigger by more than that is line (b), not nothing.
        (-10600, SAME_AMOUNT),
        (-10601, BIGGER_PURCHASE),
        (-9400, SAME_AMOUNT),
        (-9399, None),
    ],
)
def test_the_edge_of_six_percent(connection, card, purchase_cents, reason) -> None:
    """Check: exactly 6% is close and one cent more is not."""
    refund = add(connection, card, 10000)
    purchase = add(connection, card, purchase_cents, 10)
    assert found(connection, refund) == (reason and (purchase, reason))


def test_transfers_keep_their_own_tolerance() -> None:
    """Check: the 6% is for suggestions only."""
    assert refund_suggestions.SUGGESTION_TOLERANCE_BASIS_POINTS == 600
    assert transfer_search.CROSS_CURRENCY_TOLERANCE_BASIS_POINTS == 300


@pytest.mark.parametrize(
    ("text", "last_day", "reason"),
    [(SHOP, 365, SAME_AMOUNT), (OTHER_SHOP, 90, SAME_AMOUNT_ELSEWHERE)],
)
def test_how_far_back_it_looks(connection, card, text, last_day, reason) -> None:
    """Check: a year for the same shop and 90 days for another one."""
    refund = add(connection, card, 4000)
    add(connection, card, -4000, last_day + 1, text)
    assert found(connection, refund) is None
    purchase = add(connection, card, -4000, last_day, text)
    assert found(connection, refund) == (purchase, reason)


def test_the_newest_wins_and_the_future_never(connection, card) -> None:
    """Check: a purchase after its refund is not suggested; the same day is."""
    refund = add(connection, card, 4000)
    add(connection, card, -4000, 30)
    newest = add(connection, card, -4000, 0)
    add(connection, card, -4000, -1)
    assert found(connection, refund) == (newest, SAME_AMOUNT)


def test_line_c_needs_exactly_the_same_amount_and_currency(connection, card) -> None:
    """Check: another shop with one cent more, or in euros, is not suggested."""
    refund = add(connection, card, 4000)
    add(connection, card, -4001, 5, OTHER_SHOP)
    add(connection, card, -4000, 5, OTHER_SHOP, "EUR")
    assert found(connection, refund) is None


def test_a_text_without_a_shop_is_never_the_same_shop(connection, card) -> None:
    """Check: two bare PayPal rows may be two different shops."""
    refund = add(connection, card, 4000, text=PAYPAL_NO_SHOP)
    add(connection, card, -9000, 5, PAYPAL_NO_SHOP)
    assert found(connection, refund) is None
    numbers = add(connection, card, 5000, text="12345")
    add(connection, card, -9000, 5, "12345")
    assert found(connection, numbers) is None


# --- What is left --------------------------------------------------------------------


def test_what_is_left_decides(connection, card) -> None:
    """Check: with earlier refunds taken off."""
    purchase = add(connection, card, -10000, 100)
    first = add(connection, card, 6000, 50)
    assert found(connection, first) == (purchase, BIGGER_PURCHASE)
    refund_links.link(connection, (first, None), (purchase, None))

    # 40.00 is left, so a refund of 40.00 fits exactly.
    second = add(connection, card, 4000)
    assert found(connection, second) == (purchase, SAME_AMOUNT)
    refund_links.link(connection, (second, None), (purchase, None))
    third = add(connection, card, 100)
    assert found(connection, third) is None


def test_a_broken_up_purchase_is_suggested_whole(connection, card) -> None:
    """Check: the pieces are added together, without a piece that is a transfer."""
    receipt = add(connection, card, -10000, 10)
    pieces = splits.split_transaction(
        connection,
        receipt,
        [
            splits.SplitPiece(-5000, "groceries"),
            splits.SplitPiece(-4000, "household"),
            splits.SplitPiece(-1000, "transfer"),
        ],
    )
    refund = add(connection, card, 9000)
    assert found(connection, refund) == (receipt, SAME_AMOUNT)
    left = refund_suggestions.money_left(connection, (receipt, pieces[1]))
    assert left.left_cents == 4000
    assert refund_suggestions.money_left(connection, (receipt, pieces[2])) is None

    # A piece of a refund gets its own suggestion.
    back = add(connection, card, 9500)
    first, _ = splits.split_transaction(
        connection, back, [splits.SplitPiece(9000), splits.SplitPiece(500)]
    )
    suggestion = refund_suggestions.find_likely_purchase(connection, (back, first))
    assert suggestion == Suggestion((receipt, None), "2026-06-05", SAME_AMOUNT)


def test_a_piece_below_zero_does_not_hide_the_others(connection, card) -> None:
    """Check: too much came back for one piece; the other piece is still suggested."""
    receipt = add(connection, card, -10000, 10)
    pieces = splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    earlier = add(connection, card, 10500)
    refund_links.link(connection, (earlier, None), (receipt, pieces[1]))
    whole = refund_suggestions.money_left(connection, (receipt, None))
    assert whole.left_cents == 6000
    piece = refund_suggestions.money_left(connection, (receipt, pieces[1]))
    assert piece.left_cents == -6500
    assert found(connection, add(connection, card, 6000)) == (receipt, SAME_AMOUNT)


def test_euros_are_compared_at_the_refunds_date(connection, card) -> None:
    """Check: 44.00 USD is 40.00 EUR that day; without a rate nothing is suggested."""
    refund = add(connection, card, 4400)
    purchase = add(connection, card, -4000, 10, currency="EUR")
    assert found(connection, refund) is None
    store_rates(connection, {("2026-06-15", "USD"): 1_100_000})
    assert found(connection, refund) == (purchase, SAME_AMOUNT)


def test_rows_that_are_no_purchase_are_skipped(connection, card, checking) -> None:
    """Check: hidden, paired and "transfer" rows are never suggested."""
    csv_id, synced = insert_cross_source_pair(
        connection, card, -4000, "2026-06-01", "2026-06-02", sync_text=SHOP
    )
    connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at) VALUES (?, ?, 'now', 'confirmed', 'x')",
        (synced, csv_id),
    )
    records.set_override(connection, csv_id, category="transfer")
    # Money out to p1's own card: the two halves of a transfer.
    add(connection, checking, -4000, 20)
    add(connection, card, 4000, 20, "CARD PAYMENT")
    assert transfers.detect_transfers(connection).pairs_added == 1

    refund = add(connection, card, 4000)
    assert found(connection, refund) is None


# --- "No purchase" --------------------------------------------------------------------


def test_no_purchase_is_remembered_until_linked(connection, card) -> None:
    """Check: also after the jobs that follow a sync."""
    purchase = add(connection, card, -4000, 10)
    refund = add(connection, card, 4000)
    refund_links.mark_no_purchase(connection, (refund, None))
    # Said twice, in two windows: still one answer.
    refund_links.mark_no_purchase(connection, (refund, None))
    transfers.detect_transfers(connection)
    category_jobs.run_jobs(connection)
    assert found(connection, refund) is None

    refund_links.clear_no_purchase(connection, (refund, None))
    assert found(connection, refund) == (purchase, SAME_AMOUNT)
    refund_links.mark_no_purchase(connection, (refund, None))
    link_id = refund_links.link(connection, (refund, None), (purchase, None))
    refund_links.unlink(connection, link_id)
    assert found(connection, refund) == (purchase, SAME_AMOUNT)


def test_no_purchase_stays_on_a_kept_piece(connection, card) -> None:
    """Check: the answer follows a piece that gets a new id."""
    add(connection, card, -4000, 10)
    refund = add(connection, card, 5000)
    first, second = splits.split_transaction(
        connection, refund, [splits.SplitPiece(4000), splits.SplitPiece(1000)]
    )
    refund_links.mark_no_purchase(connection, (refund, first))
    pieces = [
        splits.SplitPiece(4000, replaces_split_id=first),
        splits.SplitPiece(600, replaces_split_id=second),
        splits.SplitPiece(400),
    ]
    new_ids = splits.split_transaction(connection, refund, pieces)
    rows = queries.get_effective_transactions(connection)
    marked = [row["split_id"] for row in rows if row["has_no_purchase"]]
    assert marked == [new_ids[0]]


# --- Money in that is only income by default ----------------------------


def test_income_by_default_gets_same_shop_suggestions_only(
    connection, card, checking
) -> None:
    """Check: by the shop and never by the amount alone."""
    refund = add(connection, checking, 4000)
    add(connection, card, -4000, 5, OTHER_SHOP)
    assert found(connection, refund) is None
    bigger = add(connection, card, -9000, 5)
    assert found(connection, refund) == (bigger, BIGGER_PURCHASE)
    same = add(connection, card, -4000, 6)
    assert found(connection, refund) == (same, SAME_AMOUNT)


def test_a_suggestion_changes_nothing_until_it_is_linked(
    connection, card, checking
) -> None:
    """Check: the row stays income without a category, and stays on Review."""
    purchase = add(connection, card, -4000, 5)
    refund = add(connection, checking, 4000)
    before = queries.get_effective_transactions(connection)
    review = queries.get_review_rows(connection)
    assert found(connection, refund) == (purchase, SAME_AMOUNT)
    assert queries.get_effective_transactions(connection) == before
    assert queries.get_review_rows(connection).equals(review)
    assert refund in set(review["transaction_id"])

    year = queries.Filters.for_year(2026)
    assert queries.get_money_in_summary(connection, year).income_cents == 4000
    refund_links.link(connection, (refund, None), (purchase, None))
    assert queries.get_money_in_summary(connection, year).income_cents == 0
    assert refund not in set(queries.get_review_rows(connection)["transaction_id"])


def decide_by_rule(connection: sqlite3.Connection, row: int) -> None:
    """Helper: a rule gives the row a category."""
    rules.add_rule(connection, "SHOES 0999", "misc")


def decide_by_hand(connection: sqlite3.Connection, row: int) -> None:
    """Helper: somebody chose a category."""
    records.save_correction(connection, row, None, "category", "misc")


def leave_open_by_hand(connection: sqlite3.Connection, row: int) -> None:
    """Helper: somebody chose "uncategorized", which is a decision too."""
    records.save_correction(connection, row, None, "category", "uncategorized")


def decide_by_memory(connection: sqlite3.Connection, row: int) -> None:
    """Helper: shop memory filled the category in."""
    insert_remembered(connection, row, "misc")


def decide_by_claude(connection: sqlite3.Connection, row: int) -> None:
    """Helper: a suggestion of Claude's counts."""
    insert_claude_suggestion(connection, row, "misc")


def say_income(connection: sqlite3.Connection, row: int) -> None:
    """Helper: somebody chose "income" under "In as"."""
    records.save_correction(connection, row, None, "money_in_kind", "income")


def say_transfer(connection: sqlite3.Connection, row: int) -> None:
    """Helper: the row is a transfer."""
    records.save_correction(connection, row, None, "category", "transfer")


def sell(connection: sqlite3.Connection, row: int) -> None:
    """Helper: the row is what something sold for."""
    item = items.add_item(connection, "Van")
    items.link_transaction(connection, row, item, items.SALE)


@pytest.mark.parametrize(
    "decide",
    [
        decide_by_rule,
        decide_by_hand,
        leave_open_by_hand,
        decide_by_memory,
        decide_by_claude,
        say_income,
        say_transfer,
        sell,
    ],
)
def test_income_that_was_decided_gets_no_suggestion(
    connection, card, checking, decide
) -> None:
    """Check: any decision about the row ends the question."""
    add(connection, card, -4000, 5)
    refund = add(connection, checking, 4000, text="EXAMPLE SHOES 0999")
    assert found(connection, refund) is not None
    decide(connection, refund)
    assert found(connection, refund) is None


def test_income_said_to_be_a_refund_gets_every_line(connection, card, checking) -> None:
    """Check: "unless it counts as a refund": the hand choice opens line (c)."""
    refund = add(connection, checking, 4000)
    elsewhere = add(connection, card, -4000, 5, OTHER_SHOP)
    records.save_correction(connection, refund, None, "money_in_kind", "refund")
    assert found(connection, refund) == (elsewhere, SAME_AMOUNT_ELSEWHERE)


def test_a_whole_list_is_answered_at_once(connection, card, checking) -> None:
    """Check: the list's function agrees with the one for a single row."""
    purchase = add(connection, card, -4000, 5)
    refunds = [add(connection, card, 4000), add(connection, checking, 3000)]
    frame = queries.get_transactions(connection, queries.Filters.for_year(2026))
    suggestions = refund_suggestions.find_for_rows(connection, frame.to_dict("records"))
    assert set(suggestions) == {(row, None) for row in refunds}
    for refund in refunds:
        one = refund_suggestions.find_likely_purchase(connection, (refund, None))
        assert suggestions[(refund, None)] == one
        assert one.purchase == (purchase, None)
    assert refund_suggestions.find_for_rows(connection, []) == {}
