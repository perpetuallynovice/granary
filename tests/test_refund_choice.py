"""Tests for the refund choice: with their purchase, or when they arrived.

All data is invented.
"""

import dataclasses
import datetime
import re
import sqlite3
from collections.abc import Callable

import pandas as pd
import pytest
from conftest import raw_refund_link, raw_split, store_rates
from household import IDS, PERSON_CHOICES
from sample_totals import AS_OF, FIRST_MONTH, LAST_DAY

from finance import (
    categories,
    db,
    extra_categories,
    items,
    queries,
    records,
    refund_links,
    sample_data,
    sample_redesign,
)
from finance.queries import ChartTarget, Filters
from finance.refund_choice import (
    ON_ARRIVAL,
    REFUND_CHOICES,
    WITH_PURCHASE,
    can_show_refund_choice,
)


@pytest.fixture(scope="module")
def linked_household(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole sample household, with its refund examples linked."""
    household = db.connect(tmp_path_factory.mktemp("choice") / "sample.db")
    db.create_schema(household)
    sample_data.create_sample_household(household, IDS)
    sample_redesign.add_redesign_layer(household, AS_OF)
    sample_redesign.add_refund_examples(household, AS_OF)
    return household


# --- The sample household, both ways -----------------------------------------------

WHOLE_SAMPLE = Filters(FIRST_MONTH, LAST_DAY)

# How spending changes when each refund counts on arrival, worked out by hand from
# `sample_redesign.REFUND_EXAMPLES`, counted from 18 December 2026:
#   the coat    bought 10 Dec 2025 (180.00), money back on 9 Oct 2026
#   the shoes   bought 19 Oct 2026, 40.00 back on 29 Oct and 40.00 on 28 Nov
#   in euros    bought 8 Nov and returned 23 Nov: the same month
#   the receipt bought 24 Oct, 33.33 back on 18 Nov (20.00 Groceries, 13.33 Fun)
CHANGED_MONTHS = {
    "2025-12": 18000,
    "2026-10": -18000 + 4000 + 3333,
    "2026-11": -4000 - 3333,
}
CHANGED_CATEGORIES = {
    ("2025-12", "Other shopping"): 18000,
    ("2026-10", "Other shopping"): -18000 + 4000,
    ("2026-10", "Groceries"): 2000,
    ("2026-10", "Fun"): 1333,
    ("2026-11", "Other shopping"): -4000,
    ("2026-11", "Groceries"): -2000,
    ("2026-11", "Fun"): -1333,
}


def on_arrival(filters: Filters) -> Filters:
    """Helper: the same filters with the other refund choice."""
    return dataclasses.replace(filters, refunds=ON_ARRIVAL)


def differences(first: dict, second: dict) -> dict:
    """Helper: `second - first` for every key where the two differ."""
    found = {}
    for key in first.keys() | second.keys():
        change = second.get(key, 0) - first.get(key, 0)
        if change != 0:
            found[key] = change
    return found


def by_month(connection: sqlite3.Connection, filters: Filters, column: str) -> dict:
    """Helper: one column of the monthly figures, as `{month: cents}`."""
    frame = queries.get_monthly_figures(connection, filters)
    return {row["month"]: int(row[column]) for row in frame.to_dict("records")}


def by_month_and_category(connection: sqlite3.Connection, refunds: str) -> dict:
    """Helper: `{(month, category): spent cents}` of the whole sample."""
    totals = {}
    for month in by_month(connection, WHOLE_SAMPLE, "spent_cents"):
        first_day = datetime.date.fromisoformat(f"{month}-01")
        next_month = (first_day + datetime.timedelta(days=31)).replace(day=1)
        last_day = next_month - datetime.timedelta(days=1)
        filters = Filters(first_day, last_day, refunds=refunds)
        for row in queries.get_spending_by_category(connection, filters).itertuples():
            totals[month, row.category] = int(row.spent_cents)
    return totals


def test_on_arrival_changes_the_months_worked_out_by_hand(linked_household) -> None:
    """Check: these months and no other, and the sum stays the same."""
    usual = by_month(linked_household, WHOLE_SAMPLE, "spent_cents")
    other = by_month(linked_household, on_arrival(WHOLE_SAMPLE), "spent_cents")

    assert differences(usual, other) == CHANGED_MONTHS
    assert sum(usual.values()) == sum(other.values())


def test_on_arrival_lowers_the_purchases_category(linked_household) -> None:
    """Check: the sample's refunds are uncategorized, so they use their purchase's."""
    usual = by_month_and_category(linked_household, WITH_PURCHASE)
    other = by_month_and_category(linked_household, ON_ARRIVAL)

    assert differences(usual, other) == CHANGED_CATEGORIES


@pytest.mark.parametrize("person", PERSON_CHOICES)
def test_income_is_the_same_in_every_month(linked_household, person: str) -> None:
    """Check: a linked refund is never income, for each person choice."""
    filters = dataclasses.replace(WHOLE_SAMPLE, person=person)

    assert by_month(linked_household, filters, "earned_cents") == by_month(
        linked_household, on_arrival(filters), "earned_cents"
    )


def test_a_plain_list_does_not_depend_on_the_choice(linked_household) -> None:
    """Check: a list without a clicked part goes by the bank's dates either way."""
    usual = queries.get_transactions(linked_household, WHOLE_SAMPLE)
    other = queries.get_transactions(linked_household, on_arrival(WHOLE_SAMPLE))

    assert usual.equals(other)


def test_a_clicked_part_opens_the_rows_of_its_figure(linked_household) -> None:
    """Check: for one month: the list goes by the choice and adds up."""
    target = ChartTarget("spending", month="2026-11")
    for refunds in REFUND_CHOICES:
        filters = dataclasses.replace(WHOLE_SAMPLE, refunds=refunds, target=target)
        summary = queries.get_spending_summary(linked_household, filters)
        whole = dataclasses.replace(WHOLE_SAMPLE, refunds=refunds)
        spent = by_month(linked_household, whole, "spent_cents")
        assert summary.spent_cents == spent["2026-11"]


# --- The two views -----------------------------------------------------------------


def test_both_views_hold_the_same_rows(linked_household) -> None:
    """Check: no row is lost or doubled, and every amount is the same."""
    sql = "SELECT transaction_id, split_id, amount_cents, money_in_kind FROM {}"
    first, second = (
        sorted(map(tuple, linked_household.execute(sql.format(view))), key=str)
        for view in ("v_effective_transactions", "v_refunds_when_they_arrived")
    )
    assert first == second


def test_the_second_view_reads_only_the_first(linked_household) -> None:
    """Check: the constitution's rule, every figure comes from the effective view."""
    text = linked_household.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'v_refunds_when_they_arrived'"
    ).fetchone()[0]
    # The words right after FROM and JOIN are the tables and views it reads. The other
    # two are its own named sub-results.
    sources = set(re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", text))

    assert sources == {"v_effective_transactions", "income_categories", "rows"}


# --- One link at a time ------------------------------------------------------------

MARCH = datetime.date(2025, 3, 12)
APRIL = datetime.date(2025, 4, 2)
SPRING = Filters(datetime.date(2025, 3, 1), datetime.date(2025, 4, 30))


@pytest.fixture
def card(make_typed_account: Callable[..., int]) -> int:
    """p1's credit card, in dollars."""
    return make_typed_account("K Card", "p1", "credit_card")


def add(
    connection: sqlite3.Connection,
    account: int,
    day: datetime.date,
    cents: int,
    category: str | None = None,
    currency: str = "USD",
) -> int:
    """Helper: one invented row, with a category set by hand if one is given."""
    row = records.add_transaction(connection, account, day, cents, currency, "EXAMPLE")
    if category is not None:
        records.set_override(connection, row, category=category)
    return row


def arrived(connection: sqlite3.Connection, row: int) -> dict:
    """Helper: one whole row of the view that counts refunds when they arrived."""
    found = connection.execute(
        "SELECT * FROM v_refunds_when_they_arrived WHERE transaction_id = ?", (row,)
    ).fetchall()
    assert len(found) == 1
    return dict(found[0])


def add_linked_refund(
    connection: sqlite3.Connection, card: int, own_category: str | None
) -> int:
    """Helper: a purchase in "shopping" (extra: "gifts") and its linked refund."""
    purchase = add(connection, card, MARCH, -12000, "shopping")
    extra_categories.save_categories(
        connection, purchase, None, "shopping", ["gifts"], keep_primary=True
    )
    refund = add(connection, card, APRIL, 4000, own_category)
    raw_refund_link(connection, (refund, None), (purchase, None))
    return refund


def make_income_category(
    connection: sqlite3.Connection, make_typed_account: Callable[..., int], group: str
) -> None:
    """Helper: a category "wages" in `group`, used by one row of income."""
    categories.add_category(connection, "wages", group)
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, MARCH, 300000, "wages")


def test_a_refund_keeps_its_own_spending_category(connection, card) -> None:
    """Check: a refund filed under food lowers food, in its own month."""
    refund = add_linked_refund(connection, card, "food")
    row = arrived(connection, refund)

    assert (row["category"], row["counts_on"]) == ("food", "2025-04-02")
    assert row["extra_categories"] == "[]"
    assert row["money_in_kind"] == "refund"


def test_a_refund_keeps_a_refund_category(connection, card) -> None:
    """Check: "Refunds & Rewards" holds refunds, not income, so it is kept."""
    categories.add_category(connection, "Refunds & Rewards", "Other")
    refund = add_linked_refund(connection, card, "Refunds & Rewards")

    assert arrived(connection, refund)["category"] == "Refunds & Rewards"


def test_an_uncategorized_refund_uses_its_purchases_category(connection, card) -> None:
    """Check: category, group and extras together; the date stays its own."""
    refund = add_linked_refund(connection, card, None)
    row = arrived(connection, refund)
    usual = connection.execute(
        "SELECT * FROM v_effective_transactions WHERE transaction_id = ?", (refund,)
    ).fetchone()

    for column in ("category", "category_group", "extra_categories", "extras_source"):
        assert row[column] == usual[column]
    assert row["category"] == "shopping"
    assert row["extra_categories"] == '["gifts"]'
    assert row["counts_on"] == "2025-04-02"


@pytest.mark.parametrize("group", ["Income", "Work"])
def test_a_refund_in_an_income_category_uses_its_purchases(
    connection, card, make_typed_account, group: str
) -> None:
    """Check: what counts is how the category is used, whatever its group is."""
    make_income_category(connection, make_typed_account, group)
    refund = add_linked_refund(connection, card, "wages")
    row = arrived(connection, refund)

    assert row["category"] == "shopping"
    assert row["extra_categories"] == '["gifts"]'
    assert row["money_in_kind"] == "refund"


def test_one_row_of_income_does_not_make_food_an_income_category(
    connection, card, make_typed_account
) -> None:
    """Check: a category with as much spending as income counts as spending."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, MARCH, 500, "food")
    add(connection, card, MARCH, -500, "food")
    refund = add_linked_refund(connection, card, "food")

    assert arrived(connection, refund)["category"] == "food"


def test_a_refund_keeps_a_category_that_is_no_longer_listed(connection, card) -> None:
    """Check: the edge case of an old name; it shows under "No group"."""
    refund = add_linked_refund(connection, card, None)
    connection.execute("PRAGMA foreign_keys = OFF")
    records.set_override(connection, refund, category="old name")
    row = arrived(connection, refund)

    assert (row["category"], row["category_group"]) == ("old name", "No group")


def test_a_refund_into_checking_is_not_income(connection, card, make_typed_account):
    """Check: without the link this money would be income."""
    checking = make_typed_account("Checking", "p1", "checking")
    purchase = add(connection, card, MARCH, -6500, "food")
    refund = add(connection, checking, APRIL, 6500)
    unlinked = by_month(connection, on_arrival(SPRING), "earned_cents")
    assert unlinked["2025-04"] == 6500

    raw_refund_link(connection, (refund, None), (purchase, None))

    filters = on_arrival(SPRING)
    assert by_month(connection, filters, "earned_cents")["2025-04"] == 0
    assert by_month(connection, filters, "spent_cents") == {
        "2025-03": 6500,
        "2025-04": -6500,
    }


def test_a_partial_refund_lowers_its_own_month(connection, card) -> None:
    """Check: 40.00 back of 120.00, counted both ways."""
    add_linked_refund(connection, card, None)

    assert by_month(connection, SPRING, "spent_cents") == {
        "2025-03": 8000,
        "2025-04": 0,
    }
    assert by_month(connection, on_arrival(SPRING), "spent_cents") == {
        "2025-03": 12000,
        "2025-04": -4000,
    }


def test_a_euro_refund_is_converted_at_its_own_date(
    connection, make_typed_account
) -> None:
    """Check: the rate is the refund's day's under both choices, so the sums agree."""
    euro_card = make_typed_account("Euro Card", "p2", "credit_card", "EUR")
    store_rates(
        connection,
        {("2025-03-12", "USD"): 1_100_000, ("2025-04-02", "USD"): 1_200_000},
    )
    purchase = add(connection, euro_card, MARCH, -10000, "shopping", "EUR")
    refund = add(connection, euro_card, APRIL, 10000, None, "EUR")
    raw_refund_link(connection, (refund, None), (purchase, None))

    assert by_month(connection, SPRING, "spent_cents") == {
        "2025-03": 11000 - 12000,
        "2025-04": 0,
    }
    assert by_month(connection, on_arrival(SPRING), "spent_cents") == {
        "2025-03": 11000,
        "2025-04": -12000,
    }


def test_a_link_on_hold_changes_nothing(connection, card) -> None:
    """Check: a refund that is a transfer now counts the same both ways."""
    refund = add_linked_refund(connection, card, None)
    records.set_override(connection, refund, category="transfer")

    assert by_month(connection, SPRING, "spent_cents") == by_month(
        connection, on_arrival(SPRING), "spent_cents"
    )


def test_a_thing_that_was_sold_changes_nothing(connection, card, make_typed_account):
    """Check: "I sold something" is income in its own month both ways."""
    checking = make_typed_account("Checking", "p1", "checking")
    bought = add(connection, card, MARCH, -50000, "shopping")
    sold = add(connection, checking, APRIL, 30000)
    item = items.add_item(connection, "Example bike")
    items.link_transaction(connection, bought, item, "purchase")
    items.link_transaction(connection, sold, item, "sale")

    for column in ("spent_cents", "earned_cents"):
        assert by_month(connection, SPRING, column) == by_month(
            connection, on_arrival(SPRING), column
        )


def test_the_person_and_the_group_filter_follow_the_choice(
    connection, card, make_typed_account
) -> None:
    """Check: p2's refund of p1's purchase is p1's usually, and p2's when it arrived."""
    p2_card = make_typed_account("L Card", "p2", "credit_card")
    purchase = add(connection, card, MARCH, -12000, "shopping")
    refund = add(connection, p2_card, APRIL, 4000, "food")
    raw_refund_link(connection, (refund, None), (purchase, None))
    for_p2 = dataclasses.replace(SPRING, person="p2")

    assert by_month(connection, for_p2, "spent_cents") == {}
    assert by_month(connection, on_arrival(for_p2), "spent_cents")["2025-04"] == -4000

    # In the test categories "food" has its own group, so the group filter shows
    # whose group the refund is in.
    group = arrived(connection, refund)["category_group"]
    in_group = dataclasses.replace(SPRING, category_group=group, category="food")
    assert by_month(connection, in_group, "spent_cents") == {}
    assert by_month(connection, on_arrival(in_group), "spent_cents")["2025-04"] == -4000


def test_a_refund_shared_over_a_receipt_keeps_each_part(connection, card) -> None:
    """Check: the parts of a shared refund land in their own month, in both parts."""
    purchase = add(connection, card, MARCH, -10000)
    raw_split(connection, purchase, (-6000, "food"), (-4000, "shopping"))
    refund = add(connection, card, APRIL, 3333)
    refund_links.link_purchase(connection, (refund, None), (purchase, None))

    april = Filters(APRIL.replace(day=1), APRIL.replace(day=30), refunds=ON_ARRIVAL)
    spent = queries.get_spending_by_category(connection, april)
    amounts = dict(zip(spent["category"], spent["spent_cents"], strict=True))
    assert amounts == {"food": -2000, "shopping": -1333}


def test_an_unknown_choice_is_refused() -> None:
    """Check: a mistyped choice fails at once instead of counting the usual way."""
    with pytest.raises(ValueError, match="refunds must be one of"):
        Filters(MARCH, APRIL, refunds="sometimes")


# --- When the switch is shown ------------------------------------------------------


def day_range(day: datetime.date) -> list[tuple[datetime.date, datetime.date]]:
    """Helper: one range that holds only this day."""
    return [(day, day)]


def test_the_switch_shows_for_either_day_of_a_working_link(connection, card) -> None:
    """Check: the refund's day, the purchase's day, neither, no ranges."""
    add_linked_refund(connection, card, None)
    other_day = datetime.date(2025, 3, 20)

    assert can_show_refund_choice(connection, day_range(APRIL))
    assert can_show_refund_choice(connection, day_range(MARCH))
    assert not can_show_refund_choice(connection, day_range(other_day))
    assert not can_show_refund_choice(connection, [])
    both = day_range(other_day) + day_range(APRIL)
    assert can_show_refund_choice(connection, both)


def test_a_link_on_hold_does_not_show_the_switch(connection, card) -> None:
    """Check: a link that does nothing does not count."""
    refund = add_linked_refund(connection, card, None)
    records.set_override(connection, refund, category="transfer")

    assert not can_show_refund_choice(connection, day_range(APRIL))
    assert not can_show_refund_choice(connection, day_range(MARCH))


# --- What the charts get beside the rows -------------------------------------------


@pytest.mark.parametrize("refunds", REFUND_CHOICES)
def test_the_summary_equals_the_months_added_up(linked_household, refunds) -> None:
    """Check: money in, out and kept agree with the monthly figures."""
    filters = dataclasses.replace(WHOLE_SAMPLE, refunds=refunds)
    summary = queries.get_money_summary(linked_household, filters)
    saved = by_month(linked_household, filters, "saved_cents")

    assert summary.in_cents == sum(
        by_month(linked_household, filters, "earned_cents").values()
    )
    assert summary.out_cents == sum(
        by_month(linked_household, filters, "spent_cents").values()
    )
    assert summary.kept_cents == sum(saved.values())


def test_the_summary_of_nothing_is_zero(connection) -> None:
    """Check: an empty database gives zeros, not an error."""
    summary = queries.get_money_summary(connection, SPRING)

    assert (summary.in_cents, summary.out_cents, summary.rows_left_out) == (0, 0, 0)


def test_each_category_names_its_group(linked_household) -> None:
    """Check: the categories of a group add up to that group's figure."""
    by_category = queries.get_spending_by_category(linked_household, WHOLE_SAMPLE)
    by_group = queries.get_spending_by_group(linked_household, WHOLE_SAMPLE)

    added_up = by_category.groupby("category_group")["spent_cents"].sum().to_dict()
    figures = dict(
        zip(by_group["category_group"], by_group["spent_cents"], strict=True)
    )
    assert added_up == figures


def test_a_query_uses_the_rows_it_is_given(linked_household) -> None:
    """Check: with its own row reader, a query reads no rows itself."""
    asked = []

    def give_nothing(_connection: sqlite3.Connection, filters: Filters) -> list[dict]:
        """Stand in for the reader: note the filters, give no rows."""
        asked.append(filters)
        return []

    for query in (
        queries.get_money_summary,
        queries.get_monthly_figures,
        queries.get_spending_by_category,
        queries.get_spending_by_group,
        queries.get_money_streams,
        queries.get_income_by_month,
        queries.get_person_totals,
        queries.get_uncategorized_income,
        queries.get_who_paid,
        queries.get_map_data,
    ):
        asked.clear()
        query(linked_household, WHOLE_SAMPLE, read_rows=give_nothing)
        assert asked == [WHOLE_SAMPLE], query.__name__


def test_one_row_looks_like_the_list_it_stands_in(linked_household) -> None:
    """Check: after an edit, a row is read again with the refund choice of its list."""
    # A list has a refund choice only when a part of a chart opened it.
    spending = dataclasses.replace(WHOLE_SAMPLE, target=ChartTarget("spending"))
    listed = queries.get_transactions(linked_household, on_arrival(spending))
    linked = listed[listed["refund_link_id"].notna()]
    assert len(linked) > 0
    is_different = False
    for row in linked.to_dict("records"):
        split_id = None if pd.isna(row["split_id"]) else int(row["split_id"])
        key = (linked_household, int(row["transaction_id"]), split_id)
        again = queries.get_effective_row(*key, "USD", "on_arrival").iloc[0]
        plain = queries.get_effective_row(*key).iloc[0]
        assert again["category"] == row["category"]
        assert again["counts_on"] == row["counts_on"]
        is_different = is_different or plain["counts_on"] != again["counts_on"]
    assert is_different
