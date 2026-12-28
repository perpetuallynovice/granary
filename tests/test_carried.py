"""Tests for "Who carried what": the sums, and what is read for them.

The first part tests `finance/carried.py`, which has no database. The second part reads
invented rows. Every expected figure is worked out by hand.
"""

import dataclasses
import datetime
import itertools
import sqlite3
from collections.abc import Callable

import household
import pytest
from conftest import add_brokerage_row, raw_refund_link, store_rates
from investment_stand_in import add_brokerage

from finance import (
    carried,
    cost_for,
    deleted,
    people,
    queries,
    records,
    settings,
    transfers,
)
from finance.refund_choice import ON_ARRIVAL, WITH_PURCHASE

FIRST = datetime.date(2026, 1, 1)
TODAY = datetime.date(2026, 12, 26)
NOW = datetime.datetime(2026, 12, 26, 12, 0)
TWO = household.TWO


def day(month: int, number: int = 10) -> datetime.date:
    """Helper: a day in 2026."""
    return datetime.date(2026, month, number)


# --- The sums ----------------------------------------------------------------------


def many(count: int) -> people.Household:
    """Helper: a household of `count` people with the ids p1, p2 and so on."""
    ids = tuple(f"p{number}" for number in range(1, count + 1))
    persons = tuple(people.Person(one, one.upper(), "green") for one in ids)
    members = {one: (one,) for one in ids}
    return people.Household(persons, {**members, "+".join(ids): ids})


def sums(**changes: object) -> carried.Sums:
    """Helper: sums of nothing, with some of them changed."""
    empty = carried.Sums(0, {}, {}, {}, {}, {})
    return dataclasses.replace(empty, **changes)


@pytest.mark.parametrize(
    "count, cents, expected",
    [
        (2, 10001, [5001, 5000]),
        (3, 10000, [3334, 3333, 3333]),
        (2, -10001, None),
        (3, -1, None),
        (3, 0, [0, 0, 0]),
        (1, 777, [777]),
    ],
)
def test_shares_add_up_and_differ_by_a_cent(count, cents, expected) -> None:
    """Check: odd cents and costs below zero."""
    home = many(count)
    found = list(carried.shares({home.everyone_id: cents}, home).values())
    assert sum(found) == cents
    assert max(found) - min(found) <= 1
    if expected is not None:
        assert found == expected


def test_eleven_people_get_the_odd_cents_in_the_fixed_order() -> None:
    """Check: p2 comes before p10 and p11, however the ids sort as text."""
    home = many(11)
    found = carried.shares({home.everyone_id: 1102}, home)
    assert [one for one, cents in found.items() if cents == 101] == ["p1", "p2"]
    assert sum(found.values()) == 1102


@pytest.mark.parametrize("cents", [101, -101, 100])
def test_another_order_on_screen_moves_no_odd_cent(cents: int) -> None:
    """Check: showing the people the other way round changes nobody's part."""
    home = many(2)
    turned = people.Household(
        home.people[::-1],
        {set_id: members[::-1] for set_id, members in home.members.items()},
    )
    assert turned.person_ids == ("p2", "p1")

    before = carried.shares({home.everyone_id: cents}, home)

    assert carried.shares({home.everyone_id: cents}, turned) == before


def test_each_set_is_divided_once() -> None:
    """Check: what is for one person stays with them, and the rest is divided."""
    found = carried.shares({"p1+p2": 101, "p2": 7}, TWO)
    assert found == {"p1": 51, "p2": 57}


def test_the_example_of_the_spec() -> None:
    """Check: that joint payers and income count in halves."""
    lines = carried.add_up(
        sums(
            spending_cents=2_400_000,
            cost_by_set={"p1+p2": 2_100_000, "p1": 120_000, "p2": 180_000},
            paid_by_set={"p1": 1_400_000, "p2": 960_000, "p1+p2": 40_000},
            moved={"p1": 30_000, "p2": -30_000},
            income_by_set={"p1": 3_800_000, "p2": 3_150_000, "p1+p2": 1_001},
        ),
        TWO,
    )
    assert lines == (
        carried.PersonLine("p1", 1_450_000, 1_170_000, 3_800_501),
        carried.PersonLine("p2", 950_000, 1_230_000, 3_150_500),
    )


@pytest.mark.parametrize(
    "wrong",
    [
        {"spending_cents": 101},
        {"cost_by_set": {"p1+p2": 99}},
        {"paid_by_set": {"p1": 99}},
        {"moved": {"p1": 1}},
    ],
)
def test_figures_that_do_not_add_up_are_refused(wrong: dict) -> None:
    """Check: one cent is enough."""
    good = sums(spending_cents=100, cost_by_set={"p1+p2": 100}, paid_by_set={"p1": 100})
    carried.add_up(good, TWO)
    with pytest.raises(carried.CarriedError):
        carried.add_up(dataclasses.replace(good, **wrong), TWO)


def test_everybody_is_named_first_and_nothing_is_left_out() -> None:
    """Check: the order of the note, without what adds up to 0."""
    given = sums(
        cost_by_set={"p2": 5, "p1": 0, "p1+p2": 3},
        everybody_by_set={"p1+p2": 3, "p1": 0},
    )
    assert carried.in_order(given, TWO) == (
        carried.CostLine("p1+p2", True, 3),
        carried.CostLine("p2", False, 5),
    )


# --- What is read ------------------------------------------------------------------


@pytest.fixture
def home(connection, make_typed_account) -> sqlite3.Connection:
    """p1 and p2 with a card and a checking account each, and a starting day."""
    for person in household.IDS:
        make_typed_account(f"{household.LETTERS[person]} Card", person, "credit_card")
        make_typed_account(f"{household.LETTERS[person]} Checking", person, "checking")
    settings.set_starting_day(connection, FIRST, TODAY)
    return connection


def add(
    connection: sqlite3.Connection,
    account_name: str,
    when: datetime.date,
    cents: int,
    category: str | None = "food",
    currency: str = "USD",
) -> int:
    """Helper: one invented row on the account of this name."""
    account = connection.execute(
        "SELECT account_id FROM accounts WHERE name = ?", (account_name,)
    ).fetchone()[0]
    row = records.add_transaction(connection, account, when, cents, currency, "ROW")
    if category is not None:
        records.set_override(connection, row, category=category)
    return row


def read(
    connection: sqlite3.Connection,
    refunds: str = WITH_PURCHASE,
    today: datetime.date = TODAY,
) -> carried.Carried | None:
    """Helper: the figures of the view."""
    return queries.get_who_carried_what(connection, "USD", refunds, today)


def figures(connection: sqlite3.Connection, **how: object) -> dict[str, tuple]:
    """Helper: person -> (paid, their costs, income)."""
    return {
        line.person: (line.paid_cents, line.costs_cents, line.income_cents)
        for line in read(connection, **how).lines
    }


def test_costs_go_to_whom_they_are_for(home) -> None:
    """Check: one shared cost and one that p1 paid for p2 alone."""
    add(home, "K Card", day(2), -10001)
    for_p2 = add(home, "K Card", day(3), -3000)
    cost_for.set_for(home, (for_p2, None), ["p2"])
    add(home, "L Checking", day(4), 200000, "salary")
    assert figures(home) == {"p1": (13001, 5001, 0), "p2": (0, 8000, 200000)}
    assert read(home).costs == (
        carried.CostLine("p1+p2", True, 10001),
        carried.CostLine("p2", False, 3000),
    )


def test_no_day_gives_nothing_and_changes_nothing(home) -> None:
    """Check: the choice of whom a cost is for stays."""
    row = add(home, "K Card", day(2), -3000)
    cost_for.set_for(home, (row, None), ["p2"])
    before = read(home)
    settings.set_starting_day(home, None, TODAY)
    assert read(home) is None
    settings.set_starting_day(home, FIRST, TODAY)
    assert read(home) == before


def test_only_the_days_from_the_first_to_today(home) -> None:
    """Check: the day before does not count, the first day and today do."""
    for when, cents in (
        (datetime.date(2025, 12, 31), -100),
        (FIRST, -20),
        (TODAY, -4),
        (TODAY + datetime.timedelta(days=1), -1000),
    ):
        add(home, "K Card", when, cents)
    assert figures(home)["p1"][0] == 24
    settings.set_starting_day(home, TODAY, TODAY)
    assert figures(home)["p1"][0] == 4


def test_money_sent_changes_paid_only(home) -> None:
    """Check: 300 from p1 to p2."""
    add(home, "K Card", day(2), -100000)
    before = figures(home)
    add(home, "K Checking", day(5), -30000, None)
    add(home, "L Checking", day(5), 30000, None)
    transfers.detect_transfers(home)
    after = figures(home)
    assert after["p1"] == (before["p1"][0] + 30000, *before["p1"][1:])
    assert after["p2"] == (before["p2"][0] - 30000, *before["p2"][1:])


def test_a_joint_account_counts_in_halves(home, make_typed_account) -> None:
    """Check: costs and income, and the note about it."""
    add(home, "K Card", day(2), -100)
    assert not read(home).has_joint_costs
    make_typed_account("Joint", "p1+p2", "checking")
    add(home, "Joint", day(2), -5001)
    add(home, "Joint", day(2), 7000, "salary")
    assert read(home).has_joint_costs
    assert figures(home) == {"p1": (2601, 2551, 3500), "p2": (2500, 2550, 3500)}


def test_a_refund_follows_its_purchase_out_of_the_days(home) -> None:
    """Check: the edge case; only the money that went to somebody else counts."""
    purchase = add(home, "K Card", datetime.date(2025, 12, 20), -10000)
    refund = add(home, "L Card", day(1), 10000)
    raw_refund_link(home, (refund, None), (purchase, None))
    assert figures(home) == {"p1": (10000, 0, 0), "p2": (-10000, 0, 0)}
    # Counted when it arrived, it is a refund of p2's, for whom the purchase was.
    on_arrival = figures(home, refunds=ON_ARRIVAL)
    assert on_arrival == {"p1": (0, -5000, 0), "p2": (-10000, -5000, 0)}


def test_a_returned_purchase_of_one_person_costs_nobody_anything(home) -> None:
    """Check: with both ways to count refunds."""
    purchase = add(home, "L Card", day(2), -10000)
    cost_for.set_for(home, (purchase, None), ["p2"])
    refund = add(home, "L Card", day(3), 10000)
    raw_refund_link(home, (refund, None), (purchase, None))
    for choice in (WITH_PURCHASE, ON_ARRIVAL):
        assert figures(home, refunds=choice) == {"p1": (0, 0, 0), "p2": (0, 0, 0)}


def test_what_has_no_rate_is_left_out_and_counted(home) -> None:
    """Check: costs apart from other amounts."""
    add(home, "K Card", day(2), -100)
    add(home, "K Card", day(2), -5000, "food", "EUR")
    add(home, "K Checking", day(2), 9000, "salary", "EUR")
    found = read(home)
    assert (found.costs_left_out, found.others_left_out) == (1, 1)
    assert figures(home)["p1"] == (100, 50, 0)
    store_rates(home, {("2026-02-10", "USD"): 1_100_000})
    found = read(home)
    assert (found.costs_left_out, found.others_left_out) == (0, 0)
    assert figures(home)["p1"] == (5600, 2800, 9900)


def test_a_deleted_cost_counts_nowhere(home) -> None:
    """Check: in no figure and no note; restored, everything is as before."""
    add(home, "K Card", day(2), -100)
    row = add(home, "L Card", day(3), -5000)
    cost_for.set_for(home, (row, None), ["p1"])
    before = read(home)
    gone = deleted.delete(home, [row], NOW)
    assert figures(home) == {"p1": (100, 50, 0), "p2": (0, 50, 0)}
    assert read(home).costs == (carried.CostLine("p1+p2", True, 100),)
    deleted.restore(home, gone, NOW)
    assert read(home) == before


def test_a_deleted_purchase_or_refund_leaves_the_other_by_itself(home) -> None:
    """Check: a linked pair; nothing counts as sent while its link rests."""
    purchase = add(home, "K Card", day(2), -10000)
    refund = add(home, "L Card", day(3), 10000)
    cost_for.set_for(home, (purchase, None), ["p1"])
    raw_refund_link(home, (refund, None), (purchase, None))
    before = read(home)
    assert figures(home) == {"p1": (10000, 0, 0), "p2": (-10000, 0, 0)}

    gone = deleted.delete(home, [refund], NOW)
    assert figures(home) == {"p1": (10000, 10000, 0), "p2": (0, 0, 0)}
    deleted.restore(home, gone, NOW)

    # Without its purchase the refund is p2's own, and for everybody.
    gone = deleted.delete(home, [purchase], NOW)
    assert figures(home) == {"p1": (0, -5000, 0), "p2": (-10000, -5000, 0)}
    deleted.restore(home, gone, NOW)
    assert read(home) == before


def test_a_new_person_shares_only_what_comes_later(home) -> None:
    """Check: two meanings of "everybody" stand side by side."""
    add(home, "K Card", day(2), -10000)
    third = people.add_person(home, "Tarek", "indigo").person_id
    add(home, "K Card", day(3), -9000)
    found = read(home)
    assert [line.costs_cents for line in found.lines] == [8000, 8000, 3000]
    assert [(one.is_everybody, one.cents) for one in found.costs] == [
        (True, 10000),
        (True, 9000),
    ]
    assert found.costs[-1].set_id == found.everybody_now
    assert found.lines[-1].person == third

    # The first two people, chosen now, are not "everybody" any more.
    chosen = add(home, "K Card", day(4), -500)
    cost_for.set_for(home, (chosen, None), ["p1", "p2"])
    assert carried.CostLine("p1+p2", False, 500) in read(home).costs
    # A refund that arrives today still belongs to the everybody of its purchase.
    old = home.execute("SELECT MIN(transaction_id) FROM transactions").fetchone()[0]
    refund = add(home, "K Card", day(5), 1000)
    raw_refund_link(home, (refund, None), (old, None))
    for choice in (WITH_PURCHASE, ON_ARRIVAL):
        costs = read(home, choice).costs
        assert carried.CostLine("p1+p2", True, 9000) in costs


@pytest.mark.parametrize("refunds", [WITH_PURCHASE, ON_ARRIVAL])
def test_every_kind_of_row_adds_up(every_kind: tuple, refunds: str) -> None:
    """Check: with one row of every kind; else `add_up` would refuse."""
    connection, _rows = every_kind
    settings.set_starting_day(connection, datetime.date(2000, 1, 1), TODAY)
    found = read(connection, refunds)
    totals = queries.get_who_paid(
        connection,
        queries.Filters(datetime.date(2000, 1, 1), TODAY, refunds=refunds),
    )
    spending = sum(totals.total_cents(payer) for payer in totals.payers)
    assert sum(line.paid_cents for line in found.lines) == spending
    assert sum(line.costs_cents for line in found.lines) == spending
    assert spending != 0


# --- Money of brokerage accounts ---------------------------------------------------


@pytest.fixture
def brokerages(home) -> tuple[int, int]:
    """Two invented brokerage accounts, one of each person."""
    return add_brokerage(home, "K Broker", "p1"), add_brokerage(home, "L Broker", "p2")


def unexplained(connection: sqlite3.Connection) -> tuple[int, int]:
    """Helper: deposits and wires that the view names."""
    found = read(connection)
    return found.deposits, found.wires


def test_deposits_and_wires_are_counted_not_added(home, brokerages) -> None:
    """Check: dividends, trades and older rows are no such money."""
    first, _second = brokerages
    before = figures(home)
    add_brokerage_row(home, first, "2026-02-01", "Funds Received", 200000)
    add_brokerage_row(home, first, "2026-02-02", "MoneyLink Deposit", 100)
    add_brokerage_row(home, first, "2026-02-03", "Wire Sent", -5000)
    add_brokerage_row(home, first, "2026-02-04", "Cash Dividend", 300, "AAA")
    add_brokerage_row(home, first, "2026-02-05", "Buy", -900, "AAA", 10000)
    add_brokerage_row(home, first, "2025-12-31", "Funds Received", 77)
    assert unexplained(home) == (2, 1)
    assert figures(home) == before


def test_a_move_between_two_brokerage_accounts_is_explained(home, brokerages) -> None:
    """Check: two opposite journals of a day; the same account does not explain it."""
    first, second = brokerages
    add_brokerage_row(home, first, "2026-02-01", "Journal", -5000)
    add_brokerage_row(home, second, "2026-02-01", "Journal", 5000)
    assert unexplained(home) == (0, 0)
    add_brokerage_row(home, second, "2026-02-01", "Journal", 5000)
    assert unexplained(home) == (1, 0)
    add_brokerage_row(home, second, "2026-02-01", "Journal", -5000)
    assert unexplained(home) == (1, 1)
    add_brokerage_row(home, first, "2026-02-02", "Journal", -5000)
    assert unexplained(home) == (1, 2)


def test_moves_through_a_middle_account_are_explained(home, brokerages) -> None:
    """Check: from C to B and from B to A on one day, in every order of the rows."""
    first, second = brokerages
    third = add_brokerage(home, "K Broker 2", "p1")
    rows = [(first, 5000), (second, 5000), (third, -5000), (second, -5000)]
    for number, order in enumerate(itertools.permutations(rows), start=1):
        when = (FIRST + datetime.timedelta(days=number)).isoformat()
        for account, cents in order:
            add_brokerage_row(home, account, when, "Journal", cents)
    assert unexplained(home) == (0, 0)


def test_a_confirmed_pair_is_explained_also_without_its_bank_half(
    home, brokerages
) -> None:
    """Check: a deleted bank half does not turn the deposit into an unknown one."""
    first, _second = brokerages
    sent = add(home, "K Checking", day(2, 1), -5000, None)
    arrived = add_brokerage_row(home, first, "2026-02-02", "Funds Received", 5000)
    assert unexplained(home) == (1, 0)
    transfers.choose_pair(
        home, transfers.CandidatePair(sent, None, in_activity_id=arrived)
    )
    assert unexplained(home) == (0, 0)
    deleted.delete(home, [sent], NOW)
    assert unexplained(home) == (0, 0)


def test_a_clock_that_went_back_breaks_nothing(home) -> None:
    """Check: a starting day after "today" still gives figures, of that one day."""
    settings.set_starting_day(home, TODAY, TODAY)
    yesterday = TODAY - datetime.timedelta(days=1)
    assert read(home, today=yesterday).first_day == TODAY


def test_it_uses_the_rows_it_is_given(home) -> None:
    """Check: Overview shares one read of the rows among its charts."""
    add(home, "K Card", day(2), -100)
    asked = []

    def reader(connection: sqlite3.Connection, filters: queries.Filters) -> list:
        """Read as usual, and note that it was asked."""
        asked.append(filters)
        return queries.read_converted_rows(connection, filters)

    given: Callable = reader
    queries.get_who_carried_what(home, "USD", WITH_PURCHASE, TODAY, given)
    assert len(set(asked)) == 1
