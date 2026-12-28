"""Tests: marked money and bank rows that somebody sorted by hand.

Before marks existed, giving the bank deposit a category was the only way to see such
income. So the same wages can have a category in checking and a mark in the brokerage
account. They must count once, in every order. All data is invented.
"""

import dataclasses
import sqlite3

import outside_money_household as outside
import pytest
from conftest import add_brokerage_row, effective_row, store_rates

from app.components.transactions_grid import HELD_BACK_NOTE, transaction_rows
from finance import brokerage_marks as marks
from finance import brokerage_moves, categories, people, queries, splits, transfers
from finance.brokerage_marks import Choice
from finance.queries import Filters

YEAR = Filters.for_year(2026)
WAGES = 200_000


@pytest.fixture
def home(connection: sqlite3.Connection) -> tuple[sqlite3.Connection, dict[str, int]]:
    """The household, and the numbers of its accounts."""
    accounts = outside.build(connection).accounts
    categories.add_category(connection, "salary", "Money")
    return connection, accounts


def income(connection: sqlite3.Connection) -> int:
    """Helper: the household's income of the year."""
    return queries.get_money_summary(connection, YEAR).in_cents


def add_wages(connection: sqlite3.Connection, accounts: dict[str, int]) -> int:
    """Helper: wages of October in p1's brokerage account, wired on the next day."""
    broker = accounts["K Broker"]
    wages = add_brokerage_row(connection, broker, "2026-10-05", "Funds Received", WAGES)
    add_brokerage_row(connection, broker, "2026-10-06", "Wire Sent", -150_000)
    return wages


def mark_wages(connection: sqlite3.Connection, row: int) -> None:
    """Helper: say that a deposit was income."""
    marks.mark(connection, row, Choice(marks.INCOME, category="salary"))


def only_choice(connection: sqlite3.Connection) -> transfers.CandidatePair:
    """Helper: the one pair that waits on Transfers."""
    (pair,) = transfers.current_candidates(connection).ambiguous
    return pair


@pytest.mark.parametrize("order", ["category first", "mark first"])
def test_wages_with_a_category_in_checking_count_once(home, order: str) -> None:
    """Check: the deposit waits, and confirming settles it."""
    connection, accounts = home
    before = income(connection)
    wages = add_wages(connection, accounts)
    if order == "mark first":
        mark_wages(connection, wages)
    bank = outside.bank_row(
        connection, accounts["K Checking"], "2026-10-07", 150_000, "salary"
    )
    if order == "category first":
        # Without a mark nothing asks: a category by hand beats detection.
        assert transfers.current_candidates(connection).ambiguous == []
        assert income(connection) == before + 150_000
        mark_wages(connection, wages)

    assert income(connection) == before + WAGES
    assert transfers.detect_transfers(connection, outside.NOW).pairs_added == 0
    pair = only_choice(connection)
    assert pair.in_transaction_id == bank
    transfers.choose_pair(connection, pair, outside.NOW)
    assert income(connection) == before + WAGES
    assert effective_row(connection, bank)["category"] == "transfer"
    assert marks.read_marks(connection).held_back == frozenset()


def test_not_a_transfer_lets_both_count(home) -> None:
    """Check: a real salary of the same size keeps its category."""
    connection, accounts = home
    before = income(connection)
    mark_wages(connection, add_wages(connection, accounts))
    bank = outside.bank_row(
        connection, accounts["K Checking"], "2026-10-07", 150_000, "salary"
    )
    transfers.reject_candidate(connection, only_choice(connection), outside.NOW)
    assert income(connection) == before + WAGES + 150_000
    assert effective_row(connection, bank)["category"] == "salary"


def test_a_broken_up_deposit_waits_too(home) -> None:
    """Check: all its pieces; it can only be a transfer once it is whole again."""
    connection, accounts = home
    before = income(connection)
    mark_wages(connection, add_wages(connection, accounts))
    bank = outside.bank_row(connection, accounts["K Checking"], "2026-10-07", 150_000)
    pieces = [splits.SplitPiece(50_001, "salary"), splits.SplitPiece(99_999, "salary")]
    splits.split_transaction(connection, bank, pieces)
    assert income(connection) == before + WAGES
    pair = only_choice(connection)
    with pytest.raises(transfers.TransferError, match="broken up"):
        transfers.choose_pair(connection, pair, outside.NOW)
    assert only_choice(connection) == pair
    transfers.reject_candidate(connection, pair, outside.NOW)
    assert income(connection) == before + WAGES + 150_000


def test_a_marked_wire_and_a_category_in_checking(home) -> None:
    """Check: money sent to p2 that p2's checking already shows as a salary."""
    connection, accounts = home
    before = income(connection)
    wire = add_brokerage_row(
        connection, accounts["K Broker"], "2026-10-06", "Wire Sent", -70_000
    )
    marks.mark(connection, wire, Choice(marks.SENT, sent_to="p2"))
    outside.bank_row(connection, accounts["L Checking"], "2026-10-08", 70_000, "salary")
    assert income(connection) == before
    assert queries.get_who_paid(connection, YEAR).moves == []
    transfers.choose_pair(connection, only_choice(connection), outside.NOW)
    assert income(connection) == before
    (move,) = queries.get_who_paid(connection, YEAR).moves
    assert (move.sender, move.receiver, move.cents) == ("p1", "p2", 70_000)


def test_a_marked_deposit_whose_bank_half_has_a_category(home) -> None:
    """Check: money moved to the brokerage account is no income."""
    connection, accounts = home
    before = income(connection)
    outside.bank_row(
        connection, accounts["K Checking"], "2026-10-05", -80_000, "travel"
    )
    row = add_brokerage_row(
        connection, accounts["K Broker"], "2026-10-06", "Funds Received", 80_000
    )
    mark_wages(connection, row)
    assert income(connection) == before
    transfers.choose_pair(connection, only_choice(connection), outside.NOW)
    assert income(connection) == before
    assert not brokerage_moves.has_marks(connection)


def test_money_that_moved_on_through_a_second_brokerage_account(home) -> None:
    """Check: wages of p2's broker go to p1's by journal, and to a bank in euros."""
    connection, accounts = home
    store_rates(connection, {("2026-10-06", "USD"): 1_000_000})
    first, second = accounts["L Broker"], accounts["K Broker"]
    wages = add_brokerage_row(connection, first, "2026-10-05", "Funds Received", WAGES)
    mark_wages(connection, wages)
    before = income(connection)
    add_brokerage_row(connection, first, "2026-10-05", "Journal", -WAGES)
    add_brokerage_row(connection, second, "2026-10-05", "Journal", WAGES)
    add_brokerage_row(connection, second, "2026-10-06", "Wire Sent", -WAGES)
    bank = outside.bank_row(
        connection, accounts["L Checking"], "2026-10-07", WAGES, currency="EUR"
    )
    assert bank in marks.read_marks(connection).held_back
    assert income(connection) == before


def test_the_list_says_why_a_deposit_does_not_count(home) -> None:
    """Check: the rows and the total above them agree, and the reason is there."""
    connection, accounts = home
    mark_wages(connection, add_wages(connection, accounts))
    bank = outside.bank_row(
        connection, accounts["K Checking"], "2026-10-07", 150_000, "salary"
    )
    held_back = marks.read_marks(connection).held_back
    filters = dataclasses.replace(YEAR, show=queries.SHOW_MONEY_IN)
    found = transaction_rows(
        queries.get_transactions(connection, filters),
        people.read_household(connection),
        queries.SHOW_MONEY_IN,
        held_back=held_back,
    )
    noted = [one["transaction_id"] for one in found if one["income_note"]]
    assert noted == [bank]
    row = next(one for one in found if one["transaction_id"] == bank)
    assert HELD_BACK_NOTE in row["money_in_kind_display"]
    counted = sum(one["amount_cents"] for one in found if not one["income_note"])
    total = queries.get_money_in_summary(connection, filters).income_cents
    assert counted == total


def test_a_year_with_marked_money_only_can_be_chosen(home) -> None:
    """Check: the list of years has it."""
    connection, accounts = home
    row = add_brokerage_row(
        connection, accounts["K Broker"], "2023-10-05", "Funds Received", 5
    )
    assert 2023 not in queries.list_years(connection)
    mark_wages(connection, row)
    assert queries.list_years(connection)[-1] == 2023
