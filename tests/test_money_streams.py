"""Tests for the streams of the Sankey chart. All data is invented."""

import dataclasses
import datetime
import sqlite3

import pytest
from conftest import store_rates
from household import IDS, PERSON_CHOICES, TWO
from sample_totals import AS_OF

from finance import db, money_streams, queries, records, sample_data, sample_redesign
from finance.money_streams import Stream
from finance.queries import Filters


@pytest.fixture(scope="module")
def household(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole sample household, shared by the tests that only read it."""
    connection = db.connect(tmp_path_factory.mktemp("streams") / "sample.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    return connection


# --- Joining, order and both sides (made of hand-written streams) --------------------


def income(person: str, cents: int, source: str | None = None) -> Stream:
    """Helper: one income stream."""
    name = source or person
    return Stream("in", "income", name, cents, person=person)


def spending(name: str, cents: int, group: str = "G") -> Stream:
    """Helper: one spending stream."""
    return Stream("out", "spending", name, cents, category_group=group)


def made(incoming: list, outgoing: list) -> money_streams.Streams:
    """Helper: join them, and check that every side adds up to the middle."""
    found = money_streams.make_streams(incoming, outgoing, 0, "USD", TWO)
    for side in (
        found.incoming,
        found.outgoing,
        found.all_incoming,
        found.all_outgoing,
    ):
        assert sum(one.cents for one in side) == found.total_cents
        assert all(one.cents > 0 for one in side)
    return found


def names(streams: tuple) -> list[str]:
    """Helper: the streams' names in order."""
    return [one.name for one in streams]


def test_income_above_spending_is_kept_with_odd_cents() -> None:
    """Check: both sides are equal to the cent."""
    found = made([income("p1", 100_003)], [spending("rent", 33_334)])
    assert names(found.outgoing) == ["rent", "Kept"]
    assert found.outgoing[-1].cents == 66_669
    assert found.total_cents == 100_003
    assert found.is_only_income


def test_spending_above_income_draws_from_savings() -> None:
    """Check: spending above income draws from savings."""
    found = made([income("p1", 2000)], [spending("rent", 5000)])
    assert names(found.incoming) == ["p1", "From savings"]
    assert names(found.outgoing) == ["rent"]
    assert not found.is_only_income


def test_income_only_and_spending_only() -> None:
    """Check: one side has a single stream."""
    assert names(made([income("p1", 500)], []).outgoing) == ["Kept"]
    assert names(made([], [spending("rent", 500)]).incoming) == ["From savings"]
    assert made([], []).total_cents == 0


def test_refunds_above_spending_come_in_on_the_left() -> None:
    """Check: a category below zero is not a stream of its own."""
    found = made([income("p1", 1000)], [spending("rent", 400), spending("toys", -150)])
    assert names(found.incoming) == ["p1", "Refunds above spending"]
    assert names(found.outgoing) == ["rent", "Kept"]
    assert found.total_cents == 1150
    assert not found.is_only_income


@pytest.mark.parametrize("count", [12, 13])
def test_more_than_twelve_categories_are_joined(count: int) -> None:
    """Check: the 11 largest stay, the rest join; "Kept" does not count."""
    outgoing = [spending(f"c{number:02d}", 1000 - number) for number in range(count)]
    found = made([income("p1", 100_000)], outgoing)
    closed = [one for one in found.outgoing if one.kind != "kept"]
    if count == 12:
        assert len(closed) == 12
        assert "Everything else" not in names(closed)
    else:
        assert len(closed) == 12
        assert names(closed)[-1] == "Everything else"
        assert names(closed[-1].holds) == ["c11", "c12"]
        assert closed[-1].cents == 989 + 988
    assert len([one for one in found.all_outgoing if one.kind != "kept"]) == count


@pytest.mark.parametrize("count", [6, 7])
def test_more_than_six_sources_are_joined(count: int) -> None:
    """Check: the income side joins above 6."""
    incoming = [income("p1", 1000 - number, f"s{number}") for number in range(count)]
    found = made(incoming, [])
    assert len(found.incoming) == 6
    assert ("Everything else" in names(found.incoming)) is (count == 7)
    assert len(found.all_incoming) == count


def test_groups_stand_together_and_the_largest_group_is_first() -> None:
    """Check: by group spending and then by category spending."""
    outgoing = [
        spending("a-small", 100, "A"),
        spending("b-big", 900, "B"),
        spending("a-big", 1000, "A"),
    ]
    assert names(made([], outgoing).outgoing) == ["a-big", "a-small", "b-big"]


def test_people_come_in_order_then_shared_each_largest_first() -> None:
    """Check: a source of the same name for two people stays two streams."""
    incoming = [
        income("p1+p2", 9000, "interest"),
        income("p2", 100, "salary"),
        income("p1", 50, "salary"),
        income("p1", 700, "bonus"),
    ]
    found = made(incoming, [])
    assert [(one.person, one.name) for one in found.incoming] == [
        ("p1", "bonus"),
        ("p1", "salary"),
        ("p2", "salary"),
        ("p1+p2", "interest"),
    ]


# --- From rows in the database --------------------------------------------------

YEAR = Filters.for_year(2025)
JAN = datetime.date(2025, 1, 10)


def add(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    category: str,
    currency: str = "USD",
    when: datetime.date = JAN,
) -> int:
    """Helper: add one categorized manual transaction."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "TEST ROW"
    )
    records.set_override(connection, transaction_id, category=category)
    return transaction_id


def test_streams_from_rows(connection, make_typed_account) -> None:
    """Check: euro rows convert, a row without a rate is counted, not added."""
    checking = make_typed_account("K Checking", "p1", "checking")
    euro = make_typed_account("L Euro", "p2", "checking", "EUR")
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    store_rates(connection, {("2025-01-10", "USD"): 1_100_000})
    add(connection, checking, 10_001, "salary")
    add(connection, euro, 1000, "salary", "EUR")
    add(connection, checking, -333, "groceries")
    add(connection, nzd, -100, "rent", "NZD")

    found = queries.get_money_streams(connection, YEAR, by_source=True)

    assert [(one.person, one.name, one.cents) for one in found.incoming] == [
        ("p1", "salary", 10_001),
        ("p2", "salary", 1100),
    ]
    assert found.rows_left_out == 1
    assert found.total_cents == 11_101
    groceries = found.outgoing[0]
    assert (groceries.name, groceries.cents) == ("groceries", 333)
    assert groceries.category_group == "Test food"
    assert groceries.target == queries.ChartTarget(
        "spending", category="groceries", category_group="Test food"
    )


def test_by_person_and_by_group(connection, make_typed_account) -> None:
    """Check: the other two switch values, and a source named like a category."""
    checking = make_typed_account("K Checking", "p1", "checking")
    add(connection, checking, 5000, "food")
    add(connection, checking, -1000, "food")
    add(connection, checking, -500, "dining")
    found = queries.get_money_streams(connection, YEAR, by_group=True)

    assert [(one.name, one.cents) for one in found.incoming] == [("p1", 5000)]
    assert [(one.name, one.cents) for one in found.outgoing] == [
        ("Test food", 1500),
        ("Kept", 3500),
    ]
    assert found.outgoing[0].target == queries.ChartTarget(
        "spending", category_group="Test food"
    )
    by_name = queries.get_money_streams(connection, YEAR, by_source=True)
    assert [one.name for one in by_name.incoming] == ["food"]
    assert "food" in [one.name for one in by_name.outgoing]


@pytest.mark.parametrize("by_source", [False, True])
@pytest.mark.parametrize("by_group", [False, True])
@pytest.mark.parametrize("person", PERSON_CHOICES)
def test_the_sample_streams_agree_with_the_ring(
    household: sqlite3.Connection, by_source: bool, by_group: bool, person: str
) -> None:
    """Check: money in, money out and kept."""
    filters = dataclasses.replace(
        Filters.for_year(AS_OF.year), person=person, end_date=AS_OF
    )
    found = queries.get_money_streams(household, filters, by_source, by_group)
    summary = queries.get_money_summary(household, filters)

    def of_kind(side: tuple, kind: str) -> int:
        return sum(one.cents for one in side if one.kind == kind)

    income_side = found.all_incoming
    refunds = of_kind(income_side, "refunds_above_spending")
    assert of_kind(income_side, "income") == summary.in_cents
    assert of_kind(found.all_outgoing, "spending") - refunds == summary.out_cents
    kept = of_kind(found.all_outgoing, "kept") - of_kind(income_side, "from_savings")
    assert kept == summary.kept_cents


# --- One part month by month ----------------------------------------------------


def test_a_part_month_by_month(connection, make_typed_account) -> None:
    """Check: a month without rows is zero; a refund month is below zero."""
    checking = make_typed_account("K Checking", "p1", "checking")
    card = make_typed_account("L Card", "p2", "credit_card")
    add(connection, checking, -1001, "groceries")
    add(connection, card, -500, "dining", when=datetime.date(2025, 3, 2))
    add(connection, card, 700, "dining", when=datetime.date(2025, 4, 2))
    add(connection, checking, -9999, "rent")
    quarter = Filters(datetime.date(2025, 1, 1), datetime.date(2025, 4, 30))

    group = queries.ChartTarget("spending", category_group="Test food")
    found = queries.get_part_by_month(connection, quarter, group)
    assert found.months == ["2025-01", "2025-02", "2025-03", "2025-04"]
    assert found.cents == [1001, 0, 500, -700]

    one = queries.ChartTarget("spending", category="dining")
    assert queries.get_part_by_month(connection, quarter, one).cents == [
        0,
        0,
        500,
        -700,
    ]
    only_p2 = dataclasses.replace(quarter, person="p2")
    assert queries.get_part_by_month(connection, only_p2, group).cents[0] == 0


@pytest.mark.parametrize("refunds", queries.REFUND_CHOICES)
def test_the_months_of_all_groups_add_up_to_the_monthly_figures(
    household: sqlite3.Connection, refunds: str
) -> None:
    """Check: the focused bars lose and gain nothing."""
    filters = dataclasses.replace(
        Filters.for_year(AS_OF.year), end_date=AS_OF, refunds=refunds
    )
    monthly = queries.get_monthly_figures(household, filters)
    added = dict.fromkeys(monthly["month"], 0)
    for name in queries.get_spending_by_group(household, filters)["category_group"]:
        target = queries.ChartTarget("spending", category_group=name)
        part = queries.get_part_by_month(household, filters, target)
        for month, cents in zip(part.months, part.cents, strict=True):
            added[month] += cents
    assert list(added.values()) == [int(cents) for cents in monthly["spent_cents"]]


def test_a_refunded_category_inside_a_group_changes_only_the_middle(
    connection, make_typed_account
) -> None:
    """Check: by category the refund comes in on the left; by group it lowers Food."""
    checking = make_typed_account("K Checking", "p1", "checking")
    card = make_typed_account("K Card", "p1", "credit_card")
    add(connection, checking, 10_000, "salary")
    add(connection, checking, -500, "groceries")
    add(connection, card, 100, "dining")
    by_category = queries.get_money_streams(connection, YEAR)
    by_group = queries.get_money_streams(connection, YEAR, by_group=True)

    assert by_category.total_cents == 10_100
    assert by_group.total_cents == 10_000
    for found in (by_category, by_group):
        assert found.outgoing[-1].cents == 9_600  # Kept is the same in both.
