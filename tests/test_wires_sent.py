"""Tests: a wire from a brokerage account that was sent to somebody.

It counts like any transfer between two people: up for the sender, down for the
receiver, and the household's total stays. All data is invented.
"""

import dataclasses
import sqlite3

import household
import outside_money_household as outside
import pytest
from conftest import add_brokerage_row, store_rates

from finance import brokerage_marks as marks
from finance import carried, people, queries, transfers
from finance.brokerage_marks import Choice
from finance.queries import ChartTarget, Filters

YEAR = Filters.for_year(2026)


@pytest.fixture
def home(connection: sqlite3.Connection) -> tuple[sqlite3.Connection, outside.Rows]:
    """The household with money outside the bank accounts, nothing marked."""
    return connection, outside.build(connection)


def send(connection: sqlite3.Connection, row: int, person: str) -> None:
    """Helper: mark a wire as sent to somebody."""
    marks.mark(connection, row, Choice(marks.SENT, sent_to=person))


def paid(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: what each person paid, after checking that the two figures agree."""
    totals = queries.get_person_totals(connection, YEAR).set_index("person")
    who_paid = queries.get_who_paid(connection, YEAR)
    for person in ("p1", "p2"):
        assert who_paid.total_cents(person) == int(totals.loc[person, "paid_cents"])
    assert int(totals["paid_cents"].sum()) == int(totals["spent_cents"].sum())
    return {person: int(totals.loc[person, "paid_cents"]) for person in ("p1", "p2")}


def test_a_wire_moves_paid_from_one_to_the_other(home) -> None:
    """Check: in the totals, the months, the list of transfers and the view."""
    connection, rows = home
    before = paid(connection)
    send(connection, rows.wire, "p2")
    after = paid(connection)
    assert after == {"p1": before["p1"] + 300_000, "p2": before["p2"] - 300_000}
    (move,) = queries.get_who_paid(connection, YEAR).moves
    assert (move.month, move.sender, move.receiver, move.cents) == (
        "2026-04",
        "p1",
        "p2",
        300_000,
    )
    (line,) = queries.get_person_transfers(connection, YEAR).to_dict("records")
    assert line["from_account_name"] == "K Broker"
    assert line["to_account_name"] is None
    view = queries.get_who_carried_what(
        connection, "USD", queries.WITH_PURCHASE, outside.TODAY
    )
    assert {line.person: line.paid_cents for line in view.lines} == after


def test_the_list_behind_a_dot_adds_up_to_it(home) -> None:
    """Check: for both people, in the month of the wire and in another one."""
    connection, rows = home
    send(connection, rows.wire, "p2")
    data = queries.get_who_paid(connection, YEAR)
    for person in ("p1", "p2"):
        for month in ("2026-04", "2026-05"):
            target = ChartTarget(
                queries.TARGET_SPENDING, month=month, counted_person=person
            )
            filters = dataclasses.replace(YEAR, target=target)
            summary = queries.get_spending_summary(connection, filters)
            assert summary.paid_cents == data.cents[person][month]
            shown = queries.get_transactions(connection, filters)
            is_there = -rows.wire in shown["transaction_id"].tolist()
            assert is_there == (month == "2026-04")
    # A plain list shows money of the household; a wire that left is none of its costs.
    plain = queries.get_transactions(connection, YEAR)
    assert -rows.wire not in plain["transaction_id"].tolist()


def test_money_sent_to_oneself_or_by_several_moves_nothing(home) -> None:
    """Check: only two different single people move Paid."""
    connection, rows = home
    before = paid(connection)
    send(connection, rows.wire, "p1")
    send(connection, rows.joint_wire, "p2")
    assert paid(connection) == before
    assert queries.get_person_transfers(connection, YEAR).empty
    assert queries.get_who_paid(connection, YEAR).warnings == ()
    view = queries.get_who_carried_what(
        connection, "USD", queries.WITH_PURCHASE, outside.TODAY
    )
    assert view.outside.has_wire
    assert view.outside.warnings == ()


def test_the_other_half_turns_up_later(home) -> None:
    """Check: the account is loaded after all, and the money counts once."""
    connection, rows = home
    before = paid(connection)
    send(connection, rows.wire, "p2")
    sent = {"p1": before["p1"] + 300_000, "p2": before["p2"] - 300_000}
    bank = outside.bank_row(
        connection, rows.accounts["L Checking"], "2026-04-17", 300_000
    )
    transfers.detect_transfers(connection, outside.NOW)
    # Until somebody decides, neither the wire nor the deposit counts.
    assert paid(connection) == before
    assert queries.get_person_transfers(connection, YEAR).empty
    pair = transfers.CandidatePair(None, bank, out_activity_id=rows.wire)
    transfers.choose_pair(connection, pair, outside.NOW)
    assert paid(connection) == sent
    # It is a known account now, so there is nothing to warn about.
    assert queries.get_who_paid(connection, YEAR).warnings == ()


def test_a_wire_that_is_said_not_to_be_that_deposit_counts(home) -> None:
    """Check: "not a pair" leaves the wire sent, and the deposit income."""
    connection, rows = home
    before = paid(connection)
    send(connection, rows.wire, "p2")
    bank = outside.bank_row(
        connection, rows.accounts["L Checking"], "2026-04-17", 300_000
    )
    pair = transfers.CandidatePair(None, bank, out_activity_id=rows.wire)
    transfers.reject_candidate(connection, pair, outside.NOW)
    assert paid(connection)["p2"] == before["p2"] - 300_000


def test_warnings_are_added_up_for_each_two_people(home) -> None:
    """Check: with three people, in their order, and only in the dates."""
    connection, rows = home
    connection.execute(
        "INSERT INTO people (person_id, name, color_family, position)"
        " VALUES ('p3', 'Tarek', 'indigo', 3)"
    )
    household.add_set(connection, "p1", "p2", "p3")
    people.read_household(connection)
    second = add_brokerage_row(
        connection, rows.accounts["K Broker"], "2026-05-02", "Wire Sent", -1_001
    )
    third = add_brokerage_row(
        connection, rows.accounts["L Broker"], "2026-05-03", "Wire Sent", -2_002
    )
    send(connection, rows.wire, "p3")
    send(connection, second, "p3")
    send(connection, third, "p1")
    warned = queries.get_who_paid(connection, YEAR).warnings
    assert warned == (
        carried.WireWarning("p2", "p1", 2_002),
        carried.WireWarning("p1", "p3", 301_001),
    )
    only_may = Filters(YEAR.start_date.replace(month=5), YEAR.end_date)
    assert queries.get_who_paid(connection, only_may).warnings == (
        carried.WireWarning("p2", "p1", 2_002),
        carried.WireWarning("p1", "p3", 1_001),
    )


def test_a_wire_in_another_currency(home) -> None:
    """Check: converted on its day; without a rate it is named, and warns of nothing."""
    connection, rows = home
    row = add_brokerage_row(
        connection,
        rows.accounts["K Broker"],
        "2026-07-07",
        "Wire Sent",
        -1_001,
        currency="EUR",
    )
    before = paid(connection)
    send(connection, row, "p2")
    assert paid(connection) == before
    assert queries.get_who_paid(connection, YEAR).rows_left_out == 1
    assert queries.get_who_paid(connection, YEAR).warnings == ()
    store_rates(connection, {("2026-07-07", "USD"): 1_100_000})
    assert paid(connection)["p2"] == before["p2"] - 1_101
