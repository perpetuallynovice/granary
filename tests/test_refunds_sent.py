"""Tests for a refund that arrived with somebody else.

p1 buys shoes, sends them back, and the money arrives on p2's account. The refund lowers
what p1 paid, and the same amount counts as sent from p1 to p2 on the day it arrived.
Everything is invented, and every figure is worked out by hand.
"""

import dataclasses
import datetime
import sqlite3
from typing import NamedTuple

import pandas as pd
import pytest
import whole_answers
from conftest import raw_refund_link, store_rates

from app.components import transactions_grid
from finance import deleted, people, queries, records, splits, transfers
from finance.queries import Filters
from finance.refund_choice import ON_ARRIVAL

YEAR = Filters.for_year(2025)
MARCH = datetime.date(2025, 3, 12)
MARCH_LATER = datetime.date(2025, 3, 20)
APRIL = datetime.date(2025, 4, 2)
MAY = datetime.date(2025, 5, 5)
NOW = datetime.datetime(2026, 12, 26, 12, 0)


class Cards(NamedTuple):
    """The accounts: one card and one checking account for each person."""

    p1_card: int
    p2_card: int
    p1_checking: int
    p2_checking: int


@pytest.fixture
def cards(connection, make_typed_account) -> Cards:
    """Invented dollar accounts of p1 and p2."""
    return Cards(
        make_typed_account("K Card", "p1", "credit_card"),
        make_typed_account("L Card", "p2", "credit_card"),
        make_typed_account("K Checking", "p1", "checking"),
        make_typed_account("L Checking", "p2", "checking"),
    )


def add(
    connection: sqlite3.Connection,
    account: int,
    day: datetime.date,
    cents: int,
    currency: str = "USD",
) -> int:
    """Helper: one invented row."""
    return records.add_transaction(connection, account, day, cents, currency, "SHOES")


def add_refund(
    connection: sqlite3.Connection,
    cards: Cards,
    bought: datetime.date = MARCH,
    arrived: datetime.date = APRIL,
    currency: str = "USD",
) -> tuple[int, int]:
    """Helper: p1's purchase of 100.00 and its refund on p2's card, linked."""
    purchase = add(connection, cards.p1_card, bought, -10000, currency)
    refund = add(connection, cards.p2_card, arrived, 10000, currency)
    raw_refund_link(connection, (refund, None), (purchase, None))
    return purchase, refund


def paid(connection: sqlite3.Connection, filters: Filters = YEAR) -> dict[str, int]:
    """Helper: what each person paid; the two places that say so must agree."""
    chart = queries.get_who_paid(connection, filters)
    from_chart = {payer: chart.total_cents(payer) for payer in chart.payers}
    table = queries.get_person_totals(connection, filters).to_dict("records")
    assert {line["person"]: line["paid_cents"] for line in table} == from_chart
    return from_chart


def by_month(connection: sqlite3.Connection, person: str) -> dict[str, int]:
    """Helper: a person's months of Who paid that are not zero."""
    months = queries.get_who_paid(connection, YEAR).cents[person]
    return {month: cents for month, cents in months.items() if cents}


def dot(person: str, month: str | None, filters: Filters = YEAR) -> Filters:
    """Helper: the filters of the list behind one dot."""
    target = queries.ChartTarget("spending", month=month, counted_person=person)
    return dataclasses.replace(filters, target=target)


def notes(connection: sqlite3.Connection, filters: Filters) -> dict[int, str]:
    """Helper: `{row: the words beside it}` for a list behind a dot."""
    household = people.read_household(connection)
    rows = queries.get_transactions(connection, filters)
    return {
        int(row["transaction_id"]): transactions_grid.paid_words(
            row["paid_note"], household
        )
        for row in rows.to_dict("records")
    }


def assert_lists_add_up(connection: sqlite3.Connection, filters: Filters) -> None:
    """Helper: every dot of Who paid equals the total of its list."""
    chart = queries.get_who_paid(connection, filters)
    for person in ("p1", "p2"):
        for month in chart.months:
            summary = queries.get_spending_summary(
                connection, dot(person, month, filters)
            )
            assert summary.paid_cents == chart.cents[person][month], (person, month)


def test_the_table_that_was_approved(connection, cards) -> None:
    """Check: p1 100 and p2 -100 together 0; then p2 pays back and both are 0."""
    add_refund(connection, cards)
    assert paid(connection) == {"p1": 10000, "p2": -10000}
    assert by_month(connection, "p1") == {"2025-04": 10000}
    assert by_month(connection, "p2") == {"2025-04": -10000}

    add(connection, cards.p2_checking, MAY, -10000)
    add(connection, cards.p1_checking, MAY, 10000)
    transfers.detect_transfers(connection)
    assert paid(connection) == {"p1": 0, "p2": 0}
    assert_lists_add_up(connection, YEAR)


def test_on_arrival_adds_nothing(connection, cards) -> None:
    """Check: there the refund lowers p2's figure by itself, and is not sent as well."""
    add_refund(connection, cards)
    filters = dataclasses.replace(YEAR, refunds=ON_ARRIVAL)
    assert queries.read_refunds_sent(connection, filters) == []
    assert queries.get_person_transfers(connection, filters).empty
    assert paid(connection, filters) == {"p1": 10000, "p2": -10000}
    assert_lists_add_up(connection, filters)


def test_without_the_rule_it_is_as_before(connection, cards) -> None:
    """Check: the report's "before" is the old figure."""
    add_refund(connection, cards)
    before = queries.get_who_paid(connection, YEAR, with_refunds_sent=False)
    assert [before.total_cents(payer) for payer in before.payers] == [0, 0]
    assert before.moves == []
    totals = queries.get_person_totals(connection, YEAR, with_refunds_sent=False)
    assert list(totals["paid_cents"]) == [0, 0]


def test_the_list_behind_each_dot(connection, cards) -> None:
    """Check: the refund stands in both months of p1, and in p2's month of arrival."""
    purchase, refund = add_refund(connection, cards)
    words = "Money of Kira's refund, arrived with Lennox"
    assert notes(connection, dot("p1", "2025-03")) == {purchase: "", refund: ""}
    assert notes(connection, dot("p1", "2025-04")) == {refund: words}
    assert notes(connection, dot("p2", "2025-04")) == {refund: words}
    assert notes(connection, dot("p2", "2025-03")) == {}
    summary = queries.get_spending_summary(connection, dot("p2", "2025-04"))
    assert (summary.received_cents, summary.received_from) == (10000, ("p1",))
    assert_lists_add_up(connection, YEAR)


def test_both_in_one_month(connection, cards) -> None:
    """Check: p1's list shows the refund once and says that it adds nothing."""
    purchase, refund = add_refund(connection, cards, arrived=MARCH_LATER)
    assert by_month(connection, "p1") == {"2025-03": 10000}
    assert notes(connection, dot("p1", "2025-03")) == {
        purchase: "",
        refund: "Money of Kira's refund, arrived with Lennox; adds nothing here",
    }
    assert_lists_add_up(connection, YEAR)


def test_a_search_narrows_the_added_row_too(connection, cards) -> None:
    """Check: a word that the refund does not hold leaves it out of the list."""
    add_refund(connection, cards)
    filters = dataclasses.replace(dot("p2", "2025-04"), search="bread")
    assert notes(connection, filters) == {}


def test_purchase_and_refund_in_different_years(connection, cards) -> None:
    """Check: each year has its own part, and the two years add up to the whole."""
    add_refund(connection, cards, bought=datetime.date(2024, 12, 20))
    last_year = Filters.for_year(2024)
    assert paid(connection, last_year) == {"p1": 0, "p2": 0}
    assert paid(connection) == {"p1": 10000, "p2": -10000}
    assert_lists_add_up(connection, YEAR)
    assert_lists_add_up(connection, last_year)


@pytest.mark.parametrize("who", ["purchase", "refund"])
def test_several_people_on_a_side(connection, cards, who: str) -> None:
    """Check: what several people paid or received together moves nothing."""
    purchase, refund = add_refund(connection, cards)
    if who == "purchase":
        records.set_override(connection, purchase, paid_by="p1+p2")
    else:
        # Written past the guard, which refuses a choice a linked refund inherits.
        connection.execute(
            "INSERT INTO overrides (transaction_id, paid_by) VALUES (?, 'p1+p2')",
            (refund,),
        )
    assert queries.read_refunds_sent(connection, YEAR) == []


def test_who_funded_it_decides_on_both_sides(connection, cards) -> None:
    """Check: a purchase p2 paid back to p1 already is p2's, so nothing is sent."""
    purchase, _refund = add_refund(connection, cards)
    records.save_correction(connection, purchase, None, "funded_by", "p2")
    assert queries.read_refunds_sent(connection, YEAR) == []
    assert paid(connection) == {"p1": 0, "p2": 0}


def test_a_piece_of_a_refund(connection, cards) -> None:
    """Check: only the linked piece is sent, with the piece's own amount."""
    purchase = add(connection, cards.p1_card, MARCH, -10000)
    refund = add(connection, cards.p2_card, APRIL, 10000)
    splits.split_transaction(
        connection,
        refund,
        [splits.SplitPiece(3333, "misc"), splits.SplitPiece(6667, "misc")],
    )
    piece = connection.execute(
        "SELECT split_id FROM v_effective_transactions"
        " WHERE transaction_id = ? AND piece_number = 1",
        (refund,),
    ).fetchone()[0]
    raw_refund_link(connection, (refund, piece), (purchase, None))
    sent = queries.read_refunds_sent(connection, YEAR)
    assert [one.row["reporting_amount_cents"] for one in sent] == [3333]
    assert_lists_add_up(connection, YEAR)


def test_another_currency_uses_the_day_it_arrived(connection, cards) -> None:
    """Check: 100.00 EUR at 1.20 is 120.00 USD, for the sending and the refund."""
    store_rates(
        connection,
        {("2025-03-12", "USD"): 1_100_000, ("2025-04-02", "USD"): 1_200_000},
    )
    add_refund(connection, cards, currency="EUR")
    assert paid(connection) == {"p1": 11000, "p2": -12000}
    assert_lists_add_up(connection, YEAR)


def test_a_refund_without_a_rate_is_left_out_once(connection, cards) -> None:
    """Check: it is named once, though it is spending and money sent."""
    purchase = add(connection, cards.p1_card, MARCH, -10000)
    refund = add(connection, cards.p2_card, APRIL, 10000, "EUR")
    raw_refund_link(connection, (refund, None), (purchase, None))
    assert queries.get_who_paid(connection, YEAR).rows_left_out == 1
    totals = queries.get_person_totals(connection, YEAR)
    assert list(totals["rows_left_out"]) == [1, 0]
    listed = queries.get_person_transfers(connection, YEAR)
    assert pd.isna(listed["reporting_amount_cents"].iloc[0])

    # From April on the purchase is outside the dates, and only the sending is left.
    from_april = Filters(APRIL, datetime.date(2025, 12, 31))
    assert queries.get_who_paid(connection, from_april).rows_left_out == 1


def test_a_link_on_hold_sends_nothing(connection, cards) -> None:
    """Check: a purchase that became a transfer puts the link on hold."""
    purchase, _refund = add_refund(connection, cards)
    records.set_override(connection, purchase, category="transfer")
    assert queries.read_refunds_sent(connection, YEAR) == []


@pytest.mark.parametrize("which", [0, 1])
def test_a_deleted_side_counts_nowhere(connection, cards, which: int) -> None:
    """Check: a deleted purchase or refund sends nothing; restored, all is back."""
    rows = add_refund(connection, cards)
    before = queries.get_who_paid(connection, YEAR)
    gone = deleted.delete(connection, [rows[which]], NOW)
    assert queries.read_refunds_sent(connection, YEAR) == []
    assert queries.get_person_transfers(connection, YEAR).empty
    # A deleted purchase leaves p2 a refund of their own; a deleted refund leaves p1 the
    # purchase.
    expected = {"p1": 0, "p2": -10000} if which == 0 else {"p1": 10000, "p2": 0}
    assert paid(connection) == expected
    assert_lists_add_up(connection, YEAR)
    deleted.restore(connection, gone, NOW)
    assert queries.get_who_paid(connection, YEAR) == before


def test_the_household_total_never_changes(every_kind: tuple) -> None:
    """Check: with one row of every kind, each month's total is as without the rule."""
    connection, _rows = every_kind
    everything = Filters(datetime.date(2000, 1, 1), datetime.date(2030, 12, 31))
    before = queries.get_who_paid(connection, everything, with_refunds_sent=False)
    after = queries.get_who_paid(connection, everything)
    assert [before.month_cents(month) for month in before.months] == [
        after.month_cents(month) for month in after.months
    ]


def test_the_refund_rule_changes_only_who_paid_and_people(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: every figure that changes is one of these kinds.

    The sample has one such refund, "SAMPLE BOOT ROOM" of 100.01. Each choice that
    counts refunds when they arrived is as before.
    """
    connection = whole_answers.build_household(tmp_path / "sample.db")
    asked = {"periods": ("this year",), "currencies": ("USD",)}
    after = whole_answers.collect_figures(connection, **asked)
    monkeypatch.setattr(queries, "read_refunds_sent", lambda _connection, _filters: [])
    before = whole_answers.collect_figures(connection, **asked)
    connection.close()
    changed = {
        name
        for name in after
        if whole_answers.as_text(after[name]) != whole_answers.as_text(before[name])
    }
    kinds = {name.split(":")[0] for name in changed}
    assert kinds == {
        "who paid",
        "person totals",
        "person transfers",
        "paid by p1",
        "paid by p1, total",
        "paid by p2",
        "paid by p2, total",
    }
    assert not [name for name in changed if "on_arrival" in name]
