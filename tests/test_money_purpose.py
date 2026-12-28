"""Tests for `finance/money_purpose.py`: dividing an account, to the cent.

Each rule about the math of dividing has a test here. All holdings and amounts
are invented.
"""

import random

import pytest

from finance import money_purpose
from finance.money_purpose import (
    CASH_KEY,
    CURRENT_USE,
    SAVINGS,
    Holding,
    Mark,
    Parts,
)

MONEY = ("symbol", "MMF1")
INDEX = ("symbol", "AAA1")
BOND = ("symbol", "BBB1")
MARKS = {MONEY: CURRENT_USE, INDEX: SAVINGS, BOND: SAVINGS}


def held(key: tuple[str, str], cents: int, cost: int | None = None) -> Holding:
    """Build an invented holding."""
    return Holding(key, f"Invented {key[1]}", key[1], cents, cost_cents=cost)


def the_example(index_cents: int = 420_000) -> list[Holding]:
    """Three invented funds."""
    return [held(MONEY, 350_000), held(INDEX, index_cents), held(BOND, 194_000)]


# --- One percentage --------------------------------------------------------------


@pytest.mark.parametrize(
    ("balance", "percent", "savings", "current_use"),
    [
        (688_001, 60, 412_801, 275_200),
        (688_001, 0, 0, 688_001),
        (688_001, 33, 227_040, 460_961),
        (688_001, 100, 688_001, 0),
        (1, 50, 1, 0),
        (0, 60, 0, 0),
    ],
)
def test_one_percentage(
    balance: int, percent: int, savings: int, current_use: int
) -> None:
    """Both parts are whole cents and add up exactly."""
    assert money_purpose.divide_by_percent(balance, percent) == (savings, current_use)
    assert savings + current_use == balance


# --- Marks ------------------------------------------------------------------------


def test_the_parts_move_as_the_holdings_do() -> None:
    """The index fund rises by $200: savings follows, current use stays."""
    before = money_purpose.divide_by_marks(964_000, the_example(), MARKS)
    after = money_purpose.divide_by_marks(984_000, the_example(440_000), MARKS)

    assert (before.current_use, before.savings) == (350_000, 614_000)
    assert (after.current_use, after.savings) == (350_000, 634_000)


def test_a_holding_without_a_mark_is_not_marked() -> None:
    """It is in neither part, so it is no available cash."""
    marks = {MONEY: CURRENT_USE, INDEX: SAVINGS}

    parts = money_purpose.divide_by_marks(964_000, the_example(), marks)

    assert parts == Parts(current_use=350_000, savings=420_000, not_marked=194_000)


@pytest.mark.parametrize(
    ("mark", "expected"),
    [
        (CURRENT_USE, Parts(current_use=360_000, savings=614_000)),
        (SAVINGS, Parts(current_use=350_000, savings=624_000)),
        (None, Parts(current_use=350_000, savings=614_000, not_marked=10_000)),
    ],
)
def test_cash_that_is_not_listed_goes_where_it_is_marked(
    mark: str | None, expected: Parts
) -> None:
    """$100 more in the balance than in the holdings."""
    marks = MARKS if mark is None else {**MARKS, CASH_KEY: mark}

    assert money_purpose.divide_by_marks(974_000, the_example(), marks) == expected


def test_holdings_worth_more_than_the_balance_lower_not_marked() -> None:
    """The marked parts stay whole, also when the cash is marked."""
    marks = {**MARKS, CASH_KEY: SAVINGS}
    unmarked = {MONEY: CURRENT_USE, INDEX: SAVINGS, CASH_KEY: SAVINGS}

    assert money_purpose.divide_by_marks(963_000, the_example(), marks) == Parts(
        current_use=350_000, savings=614_000, not_marked=-1_000
    )
    assert money_purpose.divide_by_marks(963_000, the_example(), unmarked) == Parts(
        current_use=350_000, savings=420_000, not_marked=193_000
    )


def test_all_holdings_worth_nothing_leave_only_cash() -> None:
    """The balance, if any, is "Cash not listed"."""
    holdings = [held(INDEX, 0), held(BOND, 0)]

    parts = money_purpose.divide_by_marks(5_000, holdings, {CASH_KEY: CURRENT_USE})

    assert parts == Parts(current_use=5_000)
    assert money_purpose.divide_by_marks(0, holdings, {}) == Parts()
    assert money_purpose.worth_something(holdings) == []


def test_parts_always_add_up() -> None:
    """Many invented accounts, with odd cents and holdings above the balance."""
    chance = random.Random(46)
    for _ in range(500):
        holdings = [
            held(
                ("symbol", f"F{number}"), chance.choice([0, chance.randint(1, 999_999)])
            )
            for number in range(chance.randint(0, 6))
        ]
        balance = chance.randint(0, 2_000_000)
        marks = {
            key: chance.choice([CURRENT_USE, SAVINGS])
            for key in [*(holding.key for holding in holdings), CASH_KEY]
            if chance.random() > 0.4
        }

        assert money_purpose.divide_by_marks(balance, holdings, marks).total == balance
        percent = chance.randint(0, 100)
        assert sum(money_purpose.divide_by_percent(balance, percent)) == balance


# --- What a holding is known by ------------------------------------------------------


@pytest.mark.parametrize(
    ("symbol", "name", "key"),
    [
        (" AAA1 ", "Invented Fund", ("symbol", "AAA1")),
        ("", " Invented Money Fund ", ("name", "Invented Money Fund")),
        ("  ", "", ("name", "Unnamed holding")),
    ],
)
def test_holding_key(symbol: str, name: str, key: tuple[str, str]) -> None:
    """The symbol without spaces around it, else the name."""
    assert money_purpose.holding_key(symbol, name) == key


def test_the_same_symbol_twice_is_one_holding() -> None:
    """Values, shares and costs are added; one missing cost makes it unknown."""
    first = Holding(INDEX, "Invented", "AAA1", 100, 5, 80)
    second = Holding(INDEX, "Invented", "AAA1", 201, 7, 90)
    without_cost = Holding(INDEX, "Invented", "AAA1", 1, 1, 0)

    assert money_purpose.join_holdings([first, held(BOND, 1), second]) == [
        Holding(INDEX, "Invented", "AAA1", 301, 12, 170),
        held(BOND, 1),
    ]
    [joined] = money_purpose.join_holdings([first, without_cost])
    assert joined.cost_cents is None


@pytest.mark.parametrize(
    ("value", "cost", "gain"),
    [(120, 100, 20), (90, 100, -10), (120, None, None), (120, 0, None), (0, 100, None)],
)
def test_gain_since_bought(value: int, cost: int | None, gain: int | None) -> None:
    """No gain is given without a cost, or for a holding worth $0.00."""
    [holding] = money_purpose.join_holdings([held(INDEX, value, cost)])

    assert holding.gain_cents == gain


# --- Marks that end ----------------------------------------


def test_a_mark_ends_when_the_holding_was_worth_nothing_after_it() -> None:
    """BBB1: marked, then $0.00 (row 20), then $25. The old mark does not return."""
    marks = {BOND: Mark(SAVINGS, 10), INDEX: Mark(SAVINGS, 10)}

    assert money_purpose.ended_marks(marks, [(BOND, 20)]) == {BOND}


def test_a_mark_made_after_that_counts() -> None:
    """A mark saved at row 21 is newer than the zero at row 20."""
    assert money_purpose.ended_marks({BOND: Mark(SAVINGS, 21)}, [(BOND, 20)]) == set()


def test_a_sold_holding_and_cash_keep_their_marks() -> None:
    """Sold means not listed, so there is no row; cash is no holding."""
    marks = {BOND: Mark(SAVINGS), CASH_KEY: Mark(CURRENT_USE)}

    assert money_purpose.ended_marks(marks, []) == set()
    assert money_purpose.ended_marks(marks, [(CASH_KEY, 9), (INDEX, 9)]) == set()
