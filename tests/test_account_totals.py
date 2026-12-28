"""Tests for the Account Totals figures.

They check `finance/account_totals.py` against sums worked out by hand. All data is
invented.
"""

import datetime
import sqlite3

import pytest
from household import IDS, TWO
from sample_totals import AS_OF

from finance import (
    account_totals,
    balance_history,
    db,
    fx,
    queries,
    sample_data,
    sample_redesign,
)
from finance.account_totals import CashAccount


@pytest.fixture(scope="module")
def household(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole sample household, shared by the tests that only read it."""
    connection = db.connect(tmp_path_factory.mktemp("accounts") / "sample.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    return connection


# --- Invented accounts, rates and histories ---------------------------------------

Day = datetime.date
TODAY = Day(2026, 12, 25)

CHECKING = CashAccount(1, "K Checking", "p1", "checking")
SAVINGS = CashAccount(2, "K Savings", "p1", "savings")
EURO = CashAccount(3, "L Town Giro", "p2", "checking")
SHARED_ACCOUNT = CashAccount(4, "Both", "p1+p2", "checking")


def history(
    account: CashAccount,
    values: list[tuple[datetime.date, int]],
    currency: str = "USD",
    how: str = balance_history.HOW_SAVED,
    proven: bool = True,
    is_brokerage: bool = False,
) -> balance_history.AccountHistory:
    """Helper: a history of known values only, with no rows between them."""
    known = [
        balance_history.KnownValue(day, cents, currency, how, proven)
        for day, cents in values
    ]
    return balance_history.make_history(
        account.account_id, currency, is_brokerage, known, {}
    )


def rates(*days: datetime.date, usd: int = 1_100_000) -> fx.RateBook:
    """Helper: one dollar rate per euro on each of the days (millionths)."""
    return fx.RateBook({"USD": sorted(days)}, {"USD": [usd] * len(days)})


def cents_of(bar: account_totals.Bar) -> list[int | None]:
    """Helper: each piece's dollars, in the order of the accounts."""
    return [piece.cents for piece in bar.pieces]


# --- The day each bar stands for --------------------------------------------------


def test_weeks_end_on_sunday_also_over_new_year() -> None:
    """Check: a week over New Year is one week."""
    found = account_totals.bar_days(Day(2026, 12, 21), Day(2027, 1, 10), "week", TODAY)
    # Today is Friday: the week that is not over yet stands for today.
    assert found.days == (TODAY,)

    later = Day(2027, 2, 1)
    found = account_totals.bar_days(Day(2026, 12, 28), Day(2027, 1, 10), "week", later)
    assert found.days == (Day(2027, 1, 10), Day(2027, 1, 3))


def test_a_range_inside_one_week_has_one_bar_on_its_last_day() -> None:
    """Check: edge case, "To" cuts the week short."""
    found = account_totals.bar_days(Day(2026, 12, 8), Day(2026, 12, 9), "week", TODAY)
    assert found.days == (Day(2026, 12, 9),)


def test_to_inside_a_month_uses_to_and_the_future_uses_today() -> None:
    """Check: "To" inside a month uses "To", and the future uses today."""
    found = account_totals.bar_days(Day(2026, 9, 1), Day(2026, 11, 15), "month", TODAY)
    assert found.days == (Day(2026, 11, 15), Day(2026, 10, 31), Day(2026, 9, 30))

    found = account_totals.bar_days(Day(2026, 11, 1), Day(2027, 6, 30), "month", TODAY)
    assert found.days == (TODAY, Day(2026, 11, 30))


def test_from_in_the_future_gives_no_bars() -> None:
    """Check: edge case."""
    found = account_totals.bar_days(Day(2027, 1, 1), Day(2027, 3, 1), "month", TODAY)
    assert found.days == ()


def test_exactly_60_weeks_stay_weeks_and_61_become_months() -> None:
    """Check: exactly 60 weeks stay weeks and 61 become months."""
    last_sunday = Day(2026, 12, 20)
    monday_of_60 = last_sunday - datetime.timedelta(weeks=60) + datetime.timedelta(1)

    found = account_totals.bar_days(monday_of_60, last_sunday, "week", TODAY)
    assert (found.size, found.wanted_size, len(found.days)) == ("week", "week", 60)

    one_more = monday_of_60 - datetime.timedelta(days=1)
    found = account_totals.bar_days(one_more, last_sunday, "week", TODAY)
    assert (found.size, found.wanted_size) == ("month", "week")


def test_61_months_become_years() -> None:
    """Check: 61 months become years."""
    found = account_totals.bar_days(Day(2021, 12, 1), TODAY, "month", TODAY)
    assert (found.size, found.wanted_size) == ("year", "month")
    assert found.days[:2] == (TODAY, Day(2025, 12, 31))
    assert len(found.days) == 6


def test_never_more_than_60_bars_even_in_years() -> None:
    """Check: a range far longer than anybody has data for."""
    found = account_totals.bar_days(Day(1900, 1, 1), TODAY, "week", TODAY)
    assert found.size == "year"
    assert len(found.days) == 60
    assert found.days[0] == TODAY


# --- The bars -----------------------------------------------------------------------


def test_each_account_is_converted_at_the_bars_rate_and_then_added() -> None:
    """Check: 100.01 euros at 1.10 is 110.011, which is 11001 cents."""
    day = Day(2026, 11, 30)
    histories = {
        1: history(CHECKING, [(day, 12_345)]),
        3: history(EURO, [(day, 10_001)], currency="EUR"),
    }

    (bar,) = account_totals.make_bars([CHECKING, EURO], histories, (day,), rates(day))

    assert cents_of(bar) == [12_345, 11_001]
    assert bar.total_cents == 23_346


def test_an_overdrawn_account_lowers_the_total() -> None:
    """Check: an overdrawn account lowers the total."""
    day = Day(2026, 11, 30)
    histories = {
        1: history(CHECKING, [(day, -12_055)]),
        2: history(SAVINGS, [(day, 100_000)]),
    }

    (bar,) = account_totals.make_bars(
        [CHECKING, SAVINGS], histories, (day,), rates(day)
    )

    assert bar.total_cents == 87_945


def test_a_bar_before_the_first_day_has_no_figure_for_that_account() -> None:
    """Check: nothing is invented."""
    histories = {
        1: history(CHECKING, [(Day(2026, 11, 1), 100)]),
        2: history(SAVINGS, [(Day(2026, 10, 1), 200), (Day(2026, 11, 1), 200)]),
    }
    days = (Day(2026, 10, 31),)

    (bar,) = account_totals.make_bars(
        [CHECKING, SAVINGS], histories, days, rates(days[0])
    )

    first, second = bar.pieces
    assert (first.cents, first.why_missing) == (None, "not_yet")
    assert (second.cents, second.why_missing) == (200, None)
    assert bar.total_cents == 200


def test_after_the_last_day_the_last_figure_is_converted_at_the_bars_rate() -> None:
    """Check: after the last day the last figure is converted at the bar's rate."""
    known = Day(2026, 11, 3)
    bar_day = Day(2026, 12, 25)
    histories = {3: history(EURO, [(known, 10_000)], currency="EUR")}
    book = fx.RateBook({"USD": [known, bar_day]}, {"USD": [1_100_000, 1_200_000]})

    (bar,) = account_totals.make_bars([EURO], histories, (bar_day,), book)

    (piece,) = bar.pieces
    assert (piece.cents, piece.known_on) == (12_000, known)


def test_a_typed_zero_closes_an_account() -> None:
    """Check: a typed zero closes an account."""
    histories = {
        1: history(
            CHECKING,
            [(Day(2026, 5, 1), 500), (Day(2026, 6, 1), 0)],
            how=balance_history.HOW_TYPED,
        )
    }

    (bar,) = account_totals.make_bars(
        [CHECKING], histories, (Day(2026, 12, 25),), rates()
    )

    assert cents_of(bar) == [0]
    assert bar.total_cents == 0


def test_a_missing_rate_leaves_the_account_out_and_says_why() -> None:
    """Check: a rate 8 days old is too old; nothing is guessed."""
    day = Day(2026, 11, 30)
    histories = {
        1: history(CHECKING, [(day, 100)]),
        3: history(EURO, [(day, 10_000)], currency="EUR"),
    }
    old = day - datetime.timedelta(days=8)

    (bar,) = account_totals.make_bars([CHECKING, EURO], histories, (day,), rates(old))

    assert bar.pieces[1].why_missing == "no_rate"
    assert bar.total_cents == 100


def test_estimated_and_unproven_figures_are_marked() -> None:
    """Check: estimated and unproven figures are marked."""
    day = Day(2026, 11, 30)
    histories = {
        1: history(CHECKING, [(day, 100)], how=balance_history.HOW_TYPED),
        2: history(SAVINGS, [(day, 200)], proven=False),
    }

    (bar,) = account_totals.make_bars(
        [CHECKING, SAVINGS], histories, (day,), rates(day)
    )

    first, second = bar.pieces
    assert (first.is_estimate, first.is_proven) == (True, True)
    assert (second.is_estimate, second.is_proven) == (False, False)


def test_a_bar_before_any_account_has_a_figure_is_not_drawn() -> None:
    """Check: a bar before any account has a figure is not drawn."""
    histories = {1: history(CHECKING, [(Day(2026, 11, 1), 100)])}
    days = (Day(2026, 11, 30), Day(2026, 10, 31))

    bars = account_totals.make_bars([CHECKING], histories, days, rates())

    assert [bar.day for bar in bars] == [Day(2026, 11, 30)]


def test_a_bar_with_no_exchange_rate_at_all_stays_and_has_no_total() -> None:
    """Check: "$0" would be a guess; dropping the bar would hide the gap."""
    day = Day(2026, 11, 30)
    histories = {3: history(EURO, [(day, 10_000)], currency="EUR")}

    (bar,) = account_totals.make_bars([EURO], histories, (day,), rates())

    assert bar.total_cents is None


# --- Accounts that start later ---------------------------------------------------

MONTHS = (Day(2026, 11, 30), Day(2026, 10, 31), Day(2026, 9, 30))
KIRA_ACCOUNTS = [CHECKING, SAVINGS]


def late(accounts: list, histories: dict, days: tuple = MONTHS) -> list:
    """Helper: the late starts of the bars drawn for these accounts."""
    bars = account_totals.make_bars(accounts, histories, days, rates(*days))
    return account_totals.late_starts(bars, accounts, histories, TWO)


def test_one_account_that_starts_later_is_named_once() -> None:
    """Check: one account that starts later is named once."""
    histories = {
        1: history(CHECKING, [(Day(2026, 11, 2), 100)]),
        2: history(SAVINGS, [(Day(2026, 1, 1), 200)]),
    }

    assert late(KIRA_ACCOUNTS, histories) == [
        account_totals.LateStart(1, Day(2026, 11, 2))
    ]


def test_accounts_that_all_start_together_are_not_late() -> None:
    """A person with no figure at all is said on the bar instead."""
    histories = {
        1: history(CHECKING, [(Day(2026, 11, 2), 100)]),
        2: history(SAVINGS, [(Day(2026, 11, 20), 200)]),
        3: history(EURO, [(Day(2026, 1, 1), 300)], currency="EUR"),
    }

    assert late([*KIRA_ACCOUNTS, EURO], histories) == []


def test_a_second_account_that_starts_later_still_is_named_too() -> None:
    """Check: a second account that starts later still is named too."""
    third = CashAccount(5, "K Extra", "p1", "savings")
    histories = {
        1: history(CHECKING, [(Day(2026, 10, 2), 100)]),
        2: history(SAVINGS, [(Day(2026, 1, 1), 200)]),
        5: history(third, [(Day(2026, 11, 2), 300)]),
    }

    found = late([CHECKING, SAVINGS, third], histories)

    assert [one.account_id for one in found] == [1, 5]


def test_an_account_that_is_not_shown_is_not_named() -> None:
    """An account hidden with long-term savings is simply not in the list."""
    histories = {
        2: history(SAVINGS, [(Day(2026, 1, 1), 200)]),
    }

    assert late([SAVINGS], histories) == []


def test_bars_that_all_lie_after_the_first_day_name_nothing() -> None:
    """Every account has a figure in every bar."""
    histories = {
        1: history(CHECKING, [(Day(2026, 1, 1), 100)]),
        2: history(SAVINGS, [(Day(2026, 1, 1), 200)]),
    }

    assert late(KIRA_ACCOUNTS, histories) == []


# --- A person's money --------------------------------------------------------------


def person_pieces(histories: dict, accounts: list) -> tuple:
    """Helper: one bar for these accounts, and its sums per person."""
    day = Day(2026, 11, 30)
    (bar,) = account_totals.make_bars(accounts, histories, (day,), rates(day))
    return bar, account_totals.people_of(bar, accounts, TWO)


def test_the_people_add_up_to_the_same_total_as_the_accounts() -> None:
    """Check: with a shared account that is never divided."""
    day = Day(2026, 11, 30)
    accounts = [CHECKING, SAVINGS, EURO, SHARED_ACCOUNT]
    histories = {
        1: history(CHECKING, [(day, 101)]),
        2: history(SAVINGS, [(day, 202)], how=balance_history.HOW_TYPED),
        3: history(EURO, [(day, 10_001)], currency="EUR", proven=False),
        4: history(SHARED_ACCOUNT, [(day, 7)]),
    }

    bar, people = person_pieces(histories, accounts)

    assert [one.person for one in people] == ["p1", "p2", "p1+p2"]
    kira, lennox, shared = people
    assert (kira.sure_cents, kira.estimated_cents, kira.is_proven) == (101, 202, True)
    assert (lennox.sure_cents, lennox.is_proven) == (11_001, False)
    assert shared.sure_cents == 7
    everything = sum(one.sure_cents + one.estimated_cents for one in people)
    assert everything == bar.total_cents


def test_a_person_without_cash_accounts_is_left_out() -> None:
    """Check: edge case."""
    histories = {1: history(CHECKING, [(Day(2026, 11, 30), 100)])}

    _bar, people = person_pieces(histories, [CHECKING])

    assert [one.person for one in people] == ["p1"]


def test_a_person_without_any_figure_yet_is_marked_missing() -> None:
    """Check: a person without any figure yet is marked missing."""
    histories = {
        1: history(CHECKING, [(Day(2026, 11, 30), 100)]),
        3: history(EURO, [(Day(2026, 12, 1), 100)], currency="EUR"),
    }

    _bar, people = person_pieces(histories, [CHECKING, EURO])

    assert [one.is_missing for one in people] == [False, True]


@pytest.mark.parametrize(
    ("count", "size"),
    [(1, "tall"), (14, "tall"), (15, "medium"), (30, "medium"), (31, "thin")],
)
def test_the_three_sizes_of_bars(count: int, size: str) -> None:
    """Check: the three sizes of bars."""
    assert account_totals.bar_size_class(count) == size


# --- The part of a chart that stands for a balance ---------------------------------


def test_a_balance_part_survives_the_browser() -> None:
    """What is written down is read back the same."""
    part = account_totals.BalancePart("p1", 3)

    assert account_totals.BalancePart.from_point(part.as_point(), TWO) == part
    person = account_totals.BalancePart("p1+p2")
    assert account_totals.BalancePart.from_point(person.as_point(), TWO) == person


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "balance",
        {},
        {"kind": "spending", "person": "p1"},
        {"kind": "balance"},
        {"kind": "balance", "person": "X"},
        {"kind": "balance", "person": 3},
        {"kind": "balance", "person": "p1", "account_id": "3"},
        {"kind": "balance", "person": "p1", "account_id": True},
        {"kind": "balance", "person": "p1", "account_id": 0},
        {"kind": "balance", "person": "p1", "extra": 1},
    ],
)
def test_a_damaged_balance_part_is_nothing(data: object) -> None:
    """Whatever the browser sends, it is not trusted."""
    assert account_totals.BalancePart.from_point(data, TWO) is None


# --- Read from the database --------------------------------------------------------


def totals(
    connection: sqlite3.Connection, with_long_term: bool = True
) -> account_totals.AccountTotals:
    """Helper: the sample household's monthly bars of the year."""
    return queries.get_account_totals(
        connection, Day(2026, 1, 1), AS_OF, "month", with_long_term, AS_OF
    )


def balance_that_stood(
    connection: sqlite3.Connection, account_id: int, day: datetime.date
) -> int:
    """Helper: the month-end balance that stands on a day, converted on that day."""
    month_ends = queries.get_month_end_balances(connection, account_id)
    stood = next(one for one in month_ends if one.day <= day)
    return fx.convert_on_date(
        connection, stood.balance_cents, stood.currency, day, "USD"
    )


def test_every_piece_is_the_month_end_balance_of_the_balance_history(
    household: sqlite3.Connection,
) -> None:
    """Check: to the cent, and every total is the sum of its pieces."""
    found = totals(household)
    assert len(found.bars) == 12

    for bar in found.bars:
        for piece in bar.pieces:
            if piece.cents is None:
                assert piece.why_missing == "not_yet"
                continue
            assert piece.cents == balance_that_stood(
                household, piece.account_id, bar.day
            )
        shown = [piece.cents for piece in bar.pieces if piece.cents is not None]
        assert bar.total_cents == sum(shown)


def test_cards_are_left_out_and_long_term_only_joins_when_asked(
    household: sqlite3.Connection,
) -> None:
    """Check: cards are left out and long term only joins when asked."""
    with_it = {one.name for one in totals(household).accounts}
    without = {one.name for one in totals(household, with_long_term=False).accounts}

    assert with_it - without == {"K Roth"}
    assert not any("Card" in name for name in with_it)
    # The shades are chosen from all of them, so they do not change with the switch.
    assert totals(household, with_long_term=False).all_accounts == (
        totals(household).all_accounts
    )


def test_the_sample_names_the_late_account_and_the_one_without_a_balance(
    household: sqlite3.Connection,
) -> None:
    """Check: the sample names the late account and the one without a balance."""
    found = totals(household)
    names = {one.account_id: one.name for one in found.accounts}

    assert [names[one.account_id] for one in found.late_starts] == ["L Town Giro"]
    assert found.without_balance == ("L NZ Account",)


def test_the_chart_can_be_shown_only_with_a_known_balance(
    household: sqlite3.Connection, connection: sqlite3.Connection
) -> None:
    """Check: the chart can be shown only with a known balance."""
    assert queries.can_show_account_totals(household)
    assert not queries.can_show_account_totals(connection)


def test_an_account_name_is_looked_up(household: sqlite3.Connection) -> None:
    """For the label of a selected account."""
    first = totals(household).accounts[0]

    assert queries.get_account_name(household, first.account_id) == first.name
    assert queries.get_account_name(household, 999) is None
