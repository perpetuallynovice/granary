"""Tests for `finance/account_splits.py`: storing a split and reading it back.

They go through every way of dividing an account. The account
holds three things: a money fund, an index fund and a bond fund. All invented.
"""

import sqlite3

import pytest
from investment_stand_in import Fund, add_brokerage, save_day, type_value

from finance import account_splits, records
from finance.account_splits import SplitError
from finance.money_purpose import (
    CASH_KEY,
    CURRENT_USE,
    METHOD_HOLDINGS,
    METHOD_PERCENTAGE,
    SAVINGS,
    HoldingKey,
    Parts,
)

MONEY: HoldingKey = ("name", "Invented Money Fund")
INDEX: HoldingKey = ("symbol", "AAA1")
BOND: HoldingKey = ("symbol", "BBB1")
MARKS = {MONEY: CURRENT_USE, INDEX: SAVINGS, BOND: SAVINGS}


def funds(
    money: int = 350_000, index: int = 420_000, bond: int = 194_000
) -> list[Fund]:
    """The three funds, with their values in cents."""
    return [
        ("", "Invented Money Fund", money, None),
        ("AAA1", "Invented Index Fund", index, 300_000),
        ("BBB1", "Invented Bond Fund", bond, 200_000),
    ]


@pytest.fixture
def brokerage(connection: sqlite3.Connection) -> int:
    """The example account on Dec 23, worth $9,640."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-23", 964_000, funds())
    return account_id


def parts_of(connection: sqlite3.Connection, account_id: int) -> tuple[int, ...]:
    """Give current use, savings, long-term, not marked and not divided."""
    [account] = [
        one
        for one in account_splits.read_accounts(connection)
        if one.account_id == account_id
    ]
    parts = account_splits.divide(account)
    return (
        parts.current_use,
        parts.savings,
        parts.long_term,
        parts.not_marked,
        parts.not_divided,
    )


def mark(connection: sqlite3.Connection, account_id: int, marks: dict) -> None:
    """Save marks, as the window does."""
    account_splits.save_split(connection, account_id, METHOD_HOLDINGS, "", marks)


def rows_in(connection: sqlite3.Connection) -> tuple[int, int]:
    """Count the stored splits and marks."""
    return tuple(
        connection.execute(sql).fetchone()[0]
        for sql in (
            "SELECT COUNT(*) FROM account_splits",
            "SELECT COUNT(*) FROM holding_marks",
        )
    )


# --- Both methods ------------------------------


def test_an_account_without_a_split_is_not_divided(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """The app never picks a split by itself."""
    assert parts_of(connection, brokerage) == (0, 0, 0, 0, 964_000)
    window = account_splits.read_window(connection, brokerage)
    assert (window.method, window.savings_percent) == (METHOD_HOLDINGS, None)
    assert [line.purpose for line in window.lines] == [None, None, None]


def test_marks_are_saved_and_read_back(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """Every amount to the cent; the parts move with the next sync."""
    mark(connection, brokerage, MARKS)

    assert parts_of(connection, brokerage) == (350_000, 614_000, 0, 0, 0)
    save_day(connection, brokerage, "2026-12-24", 984_000, funds(index=440_000))
    assert parts_of(connection, brokerage) == (350_000, 634_000, 0, 0, 0)


def test_one_percentage_is_saved_and_read_back(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """60% of $6,880.01, whatever the account holds."""
    save_day(connection, brokerage, "2026-12-24", 688_001, None)
    account_splits.save_split(connection, brokerage, METHOD_PERCENTAGE, " 60 ", {})

    assert parts_of(connection, brokerage) == (275_200, 412_801, 0, 0, 0)


def test_switching_the_method_keeps_the_other_choices(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """Marks to a percentage and back, and to the percentage once more."""
    mark(connection, brokerage, MARKS)
    account_splits.save_split(connection, brokerage, METHOD_PERCENTAGE, "25", {})
    assert parts_of(connection, brokerage) == (723_000, 241_000, 0, 0, 0)

    window = account_splits.read_window(connection, brokerage)
    kept = {line.key: line.purpose for line in window.lines}
    assert kept == MARKS
    mark(connection, brokerage, kept)

    assert parts_of(connection, brokerage) == (350_000, 614_000, 0, 0, 0)
    assert account_splits.read_window(connection, brokerage).savings_percent == 25


@pytest.mark.parametrize(
    "text", ["", " ", "-1", "101", "33.3", "60%", "abc", None, "²"]
)
def test_a_bad_percentage_stores_nothing(
    connection: sqlite3.Connection, brokerage: int, text: str | None
) -> None:
    """Empty, not a whole number, or outside 0 to 100."""
    with pytest.raises(SplitError) as refusal:
        account_splits.save_split(connection, brokerage, METHOD_PERCENTAGE, text, {})

    assert str(refusal.value) == "Type a whole number from 0 to 100."
    assert rows_in(connection) == (0, 0)


# --- Holdings that come and go ------------------------------


def test_a_new_holding_is_not_marked(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """It has its own part and is not available cash."""
    mark(connection, brokerage, MARKS)
    new_fund = ("CCC1", "Invented New Fund", 10_000, None)
    save_day(connection, brokerage, "2026-12-24", 974_000, [*funds(), new_fund])

    assert parts_of(connection, brokerage) == (350_000, 614_000, 0, 10_000, 0)


def test_a_sold_holding_keeps_its_mark_for_later(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """The money moves to the money fund; bought again, it is savings again."""
    mark(connection, brokerage, MARKS)
    money_and_index = funds(money=544_000)[:2]
    save_day(connection, brokerage, "2026-12-24", 964_000, money_and_index)
    assert parts_of(connection, brokerage) == (544_000, 420_000, 0, 0, 0)

    save_day(connection, brokerage, "2026-12-25", 964_000, funds())
    assert parts_of(connection, brokerage) == (350_000, 614_000, 0, 0, 0)


def test_a_holding_worth_nothing_loses_its_mark_for_good(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """BBB1 at $0.00, then $25: not savings. A new mark counts."""
    mark(connection, brokerage, MARKS)
    save_day(connection, brokerage, "2026-12-24", 770_000, funds(bond=0))
    assert parts_of(connection, brokerage) == (350_000, 420_000, 0, 0, 0)
    window = account_splits.read_window(connection, brokerage)
    # The largest holding stands first.
    assert [line.key for line in window.lines] == [INDEX, MONEY]

    save_day(connection, brokerage, "2026-12-25", 772_500, funds(bond=2_500))
    assert parts_of(connection, brokerage) == (350_000, 420_000, 0, 2_500, 0)

    mark(connection, brokerage, MARKS)
    assert parts_of(connection, brokerage) == (350_000, 422_500, 0, 0, 0)


def test_saving_while_a_holding_is_at_zero_does_not_bring_its_mark_back(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """The window does not show it, so Save leaves its old mark alone."""
    mark(connection, brokerage, MARKS)
    save_day(connection, brokerage, "2026-12-24", 770_000, funds(bond=0))
    mark(connection, brokerage, {MONEY: CURRENT_USE, INDEX: SAVINGS})
    save_day(connection, brokerage, "2026-12-25", 772_500, funds(bond=2_500))

    assert parts_of(connection, brokerage) == (350_000, 420_000, 0, 2_500, 0)


def test_a_symbol_in_two_rows_is_at_zero_only_when_both_are(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """One lot at $0.00 beside one with value does not end the mark."""
    mark(connection, brokerage, MARKS)
    empty_lot = ("BBB1", "Invented Bond Fund", 0, None)
    save_day(connection, brokerage, "2026-12-24", 964_000, [empty_lot, *funds()])

    assert parts_of(connection, brokerage) == (350_000, 614_000, 0, 0, 0)


def test_taking_a_mark_away(connection: sqlite3.Connection, brokerage: int) -> None:
    """The holding is "Not marked yet" again and its row is gone."""
    mark(connection, brokerage, MARKS)
    mark(connection, brokerage, {**MARKS, BOND: None})

    assert parts_of(connection, brokerage) == (350_000, 420_000, 0, 194_000, 0)
    assert rows_in(connection) == (1, 2)


def test_a_holding_that_is_gone_is_refused(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """A sync between opening and saving: nothing is stored, not even the others."""
    save_day(connection, brokerage, "2026-12-24", 770_000, funds()[:2])

    with pytest.raises(SplitError):
        mark(connection, brokerage, MARKS)
    with pytest.raises(SplitError):
        mark(connection, brokerage, {INDEX: "holiday"})

    assert rows_in(connection) == (0, 0)


# --- Cash that is not listed ------------------------------


def test_cash_not_listed_can_be_marked_and_keeps_its_mark(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """Also through a day on which there is none."""
    save_day(connection, brokerage, "2026-12-24", 974_000, funds())
    window = account_splits.read_window(connection, brokerage)
    assert (window.lines[-1].key, window.lines[-1].value_cents) == (CASH_KEY, 10_000)
    mark(connection, brokerage, {**MARKS, CASH_KEY: CURRENT_USE})
    assert parts_of(connection, brokerage) == (360_000, 614_000, 0, 0, 0)

    save_day(connection, brokerage, "2026-12-25", 964_000, funds())
    lines = account_splits.read_window(connection, brokerage).lines
    assert CASH_KEY not in {line.key for line in lines}
    save_day(connection, brokerage, "2026-12-26", 965_000, funds())
    assert parts_of(connection, brokerage) == (351_000, 614_000, 0, 0, 0)


def test_an_empty_list_of_holdings_means_all_is_cash(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """No holdings is an answer; a list that could not be read is not."""
    mark(connection, brokerage, MARKS)
    save_day(connection, brokerage, "2026-12-24", 5_000, [])

    assert parts_of(connection, brokerage) == (0, 0, 0, 5_000, 0)


# --- Days without holdings ------------------------------


@pytest.mark.parametrize(
    ("newest_day", "expected"),
    [
        ("2026-12-24", (350_000, 614_000, 0, 0, 0)),
        ("2026-12-30", (350_000, 614_000, 0, 0, 0)),
        ("2026-12-31", (0, 0, 0, 0, 999_000)),
    ],
)
def test_a_sync_without_holdings_uses_an_earlier_day(
    connection: sqlite3.Connection,
    brokerage: int,
    newest_day: str,
    expected: tuple[int, ...],
) -> None:
    """At most 7 days earlier; after that it is not divided."""
    mark(connection, brokerage, MARKS)
    save_day(connection, brokerage, newest_day, 999_000, None)

    assert parts_of(connection, brokerage) == expected


def test_a_typed_value_is_divided_by_a_percentage_only(
    connection: sqlite3.Connection,
) -> None:
    """A typed value has no holdings. By percentage it is an estimate."""
    account_id = add_brokerage(connection)
    type_value(connection, account_id, "2026-12-01", 100_001)
    mark(connection, account_id, {})
    assert parts_of(connection, account_id) == (0, 0, 0, 0, 100_001)

    account_splits.save_split(connection, account_id, METHOD_PERCENTAGE, "50", {})
    [account] = account_splits.read_accounts(connection)
    parts = account_splits.divide(account)
    assert (parts.savings, parts.current_use) == (50_001, 50_000)
    assert parts.is_typed


def test_of_two_syncs_on_one_day_the_later_counts(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """And a saved value wins over one typed for the same day."""
    save_day(
        connection, brokerage, "2026-12-23", 970_000, funds(money=356_000), hour=18
    )
    type_value(connection, brokerage, "2026-12-23", 1)
    mark(connection, brokerage, MARKS)

    assert parts_of(connection, brokerage) == (356_000, 614_000, 0, 0, 0)


# --- Accounts that cannot be divided ------------------------------


def test_long_term_ignores_a_split_and_keeps_it(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """Taken off by mistake, the account returns to its earlier split."""
    mark(connection, brokerage, MARKS)
    records.set_account_settings(connection, brokerage, "p1", True, None)
    assert parts_of(connection, brokerage) == (0, 0, 964_000, 0, 0)
    with pytest.raises(SplitError):
        account_splits.save_split(connection, brokerage, METHOD_PERCENTAGE, "5", {})
    with pytest.raises(SplitError):
        account_splits.read_window(connection, brokerage)

    records.set_account_settings(connection, brokerage, "p1", False, None)
    assert parts_of(connection, brokerage) == (350_000, 614_000, 0, 0, 0)


def test_other_accounts_are_refused(connection: sqlite3.Connection) -> None:
    """A bank account, an account without a value, one below zero, and none at all."""
    bank = records.add_account(connection, "K Card", "Bank", "p1", "USD")
    empty = add_brokerage(connection)
    below = add_brokerage(connection, "K Margin")
    save_day(connection, below, "2026-12-23", -5_000, [])

    for account_id in (bank, empty, below, 999):
        with pytest.raises(SplitError):
            account_splits.save_split(connection, account_id, "percentage", "50", {})

    assert rows_in(connection) == (0, 0)
    assert parts_of(connection, below) == (0, 0, 0, 0, -5_000)
    assert [one.account_id for one in account_splits.read_accounts(connection)] == [
        empty,
        below,
    ]


def test_an_unknown_method_is_refused(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """Whatever the browser sends."""
    with pytest.raises(SplitError):
        account_splits.save_split(connection, brokerage, "guess", "50", {})


# --- The totals in the window ------------------------------


def test_the_windows_totals_before_saving(
    connection: sqlite3.Connection, brokerage: int
) -> None:
    """They follow the choices, and nothing is stored."""
    window = account_splits.read_window(connection, brokerage)

    by_marks = account_splits.window_parts(window, METHOD_HOLDINGS, 0, {INDEX: SAVINGS})
    by_percent = account_splits.window_parts(window, METHOD_PERCENTAGE, 33, {})

    assert by_marks == Parts(savings=420_000, not_marked=544_000)
    assert by_percent == Parts(savings=318_120, current_use=645_880)
    assert rows_in(connection) == (0, 0)
