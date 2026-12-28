"""Tests for the money cases of `queries.get_money_streams` (invented data).

The key promise: the "in" streams of the Sankey always add up to EXACTLY the "out"
streams, in whole cents. Every expected figure is worked out by hand.
"""

import dataclasses
import datetime
import sqlite3

import pytest
from conftest import store_rates

from finance import queries, records, splits
from finance.queries import Filters

YEAR = Filters.for_year(2025)
JAN = datetime.date(2025, 1, 10)
FEB = datetime.date(2025, 2, 10)


@pytest.fixture
def checking(connection, make_typed_account) -> int:
    """An invented USD checking account owned by p1."""
    return make_typed_account("Checking", "p1", "checking")


@pytest.fixture
def card(connection, make_typed_account) -> int:
    """An invented USD credit card owned by p1."""
    return make_typed_account("Card", "p1", "credit_card")


def add(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    category: str,
    currency: str = "USD",
) -> int:
    """Helper: add one categorized manual transaction."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "TEST ROW"
    )
    records.set_override(connection, transaction_id, category=category)
    return transaction_id


def flow(
    connection: sqlite3.Connection, filters: Filters = YEAR, by_group: bool = False
) -> list[tuple]:
    """Helper: the streams as [(side, kind, name, cents)] and a balance check."""
    found = queries.get_money_streams(
        connection, filters, by_source=True, by_group=by_group
    )
    rows = [
        (one.side, one.kind, one.name, one.cents)
        for one in (*found.all_incoming, *found.all_outgoing)
    ]
    money_in = sum(cents for side, _, _, cents in rows if side == "in")
    money_out = sum(cents for side, _, _, cents in rows if side == "out")
    assert money_in == money_out == found.total_cents
    assert all(cents > 0 for _, _, _, cents in rows)
    return rows


def test_income_above_spending_gives_a_savings_band(connection, checking) -> None:
    """Check: 5000 in, 3000 out leaves a "Kept" stream of 2000."""
    add(connection, checking, JAN, 5000, "salary")
    add(connection, checking, JAN, -3000, "rent")
    assert flow(connection) == [
        ("in", "income", "salary", 5000),
        ("out", "spending", "rent", 3000),
        ("out", "kept", "Kept", 2000),
    ]


def test_spending_above_income_draws_from_savings(connection, checking) -> None:
    """Check: 2000 in, 5000 out needs 3000 "From savings" on the left."""
    add(connection, checking, JAN, 2000, "salary")
    add(connection, checking, JAN, -5000, "rent")
    assert flow(connection) == [
        ("in", "income", "salary", 2000),
        ("in", "from_savings", "From savings", 3000),
        ("out", "spending", "rent", 5000),
    ]


def test_no_income_at_all(connection, checking) -> None:
    """Check: only spending gives a "From savings" band that covers it."""
    add(connection, checking, JAN, -700, "rent")
    assert flow(connection) == [
        ("in", "from_savings", "From savings", 700),
        ("out", "spending", "rent", 700),
    ]


def test_refund_above_spending(connection, checking, card) -> None:
    """Check: a category below zero becomes a "Refunds above spending" source."""
    add(connection, checking, JAN, 10000, "salary")
    add(connection, checking, JAN, -4000, "rent")
    add(connection, card, JAN, -1000, "clothing")
    add(connection, card, FEB, 1800, "clothing")  # clothing nets to -800
    # Spent = 4000 - 800 = 3200; savings = 10000 - 3200 = 6800.
    assert flow(connection) == [
        ("in", "income", "salary", 10000),
        ("in", "refunds_above_spending", "Refunds above spending", 800),
        ("out", "spending", "rent", 4000),
        ("out", "kept", "Kept", 6800),
    ]


def test_refund_only(connection, card) -> None:
    """Check: only a refund gives the refund band and an equal Savings band."""
    add(connection, card, JAN, 900, "clothing")
    assert flow(connection) == [
        ("in", "refunds_above_spending", "Refunds above spending", 900),
        ("out", "kept", "Kept", 900),
    ]


def test_a_refund_below_spending_has_no_refund_band(connection, card) -> None:
    """Check: a refund smaller than the purchase just lowers the category."""
    add(connection, card, JAN, -1000, "clothing")
    add(connection, card, FEB, 400, "clothing")
    assert flow(connection) == [
        ("in", "from_savings", "From savings", 600),
        ("out", "spending", "clothing", 600),
    ]


def test_a_net_zero_category_is_left_out(connection, card) -> None:
    """Check: a purchase fully refunded leaves no band of 0."""
    add(connection, card, JAN, -1000, "clothing")
    add(connection, card, FEB, 1000, "clothing")
    assert flow(connection) == []


def test_same_name_in_both_columns_stays_separate(connection, checking) -> None:
    """Check: an income source and a category can share a name (two rows)."""
    add(connection, checking, JAN, 3000, "uncategorized")
    add(connection, checking, JAN, -1000, "uncategorized")
    assert flow(connection) == [
        ("in", "income", "uncategorized", 3000),
        ("out", "spending", "uncategorized", 1000),
        ("out", "kept", "Kept", 2000),
    ]


def test_a_real_category_called_other_is_safe(connection, checking) -> None:
    """Check: a category named "Other" is just a category, not the grouped band."""
    add(connection, checking, JAN, -500, "Other")
    assert flow(connection)[-1] == ("out", "spending", "Other", 500)


def test_odd_cent_foreign_split_balances(connection, make_typed_account) -> None:
    """Check: a 3-way NZD split with odd cents still balances after conversion."""
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    receipt = records.add_transaction(connection, nzd, JAN, -10000, "NZD", "RECEIPT")
    pieces = [
        splits.SplitPiece(-3333, "a"),
        splits.SplitPiece(-3333, "b"),
        splits.SplitPiece(-3334, "c"),
    ]
    splits.split_transaction(connection, receipt, pieces)
    add(connection, nzd, JAN, 7777, "salary", "NZD")
    store_rates(
        connection,
        {("2025-01-10", "USD"): 1_083_333, ("2025-01-10", "NZD"): 1_777_777},
    )
    rows = flow(connection)  # flow() itself asserts in == out
    spent = sum(c for side, kind, _, c in rows if kind == "spending")
    # The pieces add up to the converted receipt, 100.00 NZD -> 60.94 USD.
    assert spent == 6094


def test_a_no_rate_row_is_never_summed(connection, make_typed_account) -> None:
    """Check: a row with no exchange rate adds nothing to any band."""
    usd = make_typed_account("US", "p1", "checking")
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    add(connection, usd, JAN, -1000, "rent")
    add(connection, nzd, JAN, -5000, "rent", "NZD")
    add(connection, nzd, JAN, 9000, "salary", "NZD")
    assert flow(connection) == [
        ("in", "from_savings", "From savings", 1000),
        ("out", "spending", "rent", 1000),
    ]


def test_person_filter_narrows_the_flow(connection, make_typed_account) -> None:
    """Check: person p2 sees only rows paid by p2."""
    kira = make_typed_account("K Checking", "p1", "checking")
    lennox = make_typed_account("L Checking", "p2", "checking")
    add(connection, kira, JAN, 9000, "salary")
    add(connection, lennox, JAN, 4000, "salary")
    add(connection, lennox, JAN, -1500, "rent")
    only_p2 = dataclasses.replace(YEAR, person="p2")
    assert flow(connection, only_p2) == [
        ("in", "income", "salary", 4000),
        ("out", "spending", "rent", 1500),
        ("out", "kept", "Kept", 2500),
    ]


def test_a_transfer_changes_nothing(connection, checking, card) -> None:
    """Check: transfers appear in no band."""
    add(connection, checking, JAN, 5000, "salary")
    before = flow(connection)
    add(connection, checking, JAN, -2000, "transfer")
    add(connection, card, JAN, 2000, "transfer")
    assert flow(connection) == before


def test_split_pieces_count_once(connection, card) -> None:
    """Check: a split receipt's pieces are counted once, not with the parent."""
    receipt = records.add_transaction(connection, card, JAN, -12000, "USD", "R")
    pieces = [splits.SplitPiece(-10000, "groceries"), splits.SplitPiece(-2000, "home")]
    splits.split_transaction(connection, receipt, pieces)
    assert flow(connection) == [
        ("in", "from_savings", "From savings", 12000),
        ("out", "spending", "groceries", 10000),
        ("out", "spending", "home", 2000),
    ]


def test_row_order_and_ties(connection, checking) -> None:
    """Check: largest first, equal amounts by name; "Kept" comes last."""
    add(connection, checking, JAN, 100, "b-pay")
    add(connection, checking, JAN, 100, "a-pay")
    add(connection, checking, JAN, 400, "big-pay")
    add(connection, checking, JAN, -50, "zeta")
    add(connection, checking, JAN, -50, "alpha")
    rows = flow(connection)
    assert [name for _, _, name, _ in rows] == [
        "big-pay",
        "a-pay",
        "b-pay",
        "alpha",
        "zeta",
        "Kept",
    ]


def test_no_rows_gives_no_streams(connection) -> None:
    """Check: nothing to show."""
    assert flow(connection) == []


# --- Spending by group -----------------------------------------------------------


def test_by_group_only_the_spending_side_changes(connection, make_typed_account):
    """Check: spending streams are groups, income is unchanged, totals match."""
    checking = make_typed_account("Checking", "p1", "checking")
    for cents, category in [(-4000, "groceries"), (-1000, "dining"), (-2500, "gifts")]:
        add(connection, checking, JAN, cents, category)
    add(connection, checking, JAN, 20000, "salary")

    by_category = flow(connection)
    by_group = flow(connection, by_group=True)

    def spending(rows: list[tuple]) -> list[tuple]:
        return [(name, cents) for _, kind, name, cents in rows if kind == "spending"]

    assert sorted(name for name, _ in spending(by_category)) == [
        "dining",
        "gifts",
        "groceries",
    ]
    assert spending(by_group) == [("Test food", 5000), ("Test things", 2500)]
    assert by_category[0] == by_group[0] == ("in", "income", "salary", 20000)
    assert sum(row[3] for row in by_category) == sum(row[3] for row in by_group)
