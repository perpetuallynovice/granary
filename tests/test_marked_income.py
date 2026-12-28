"""Tests: marked brokerage deposits as income.

The most important thing here is that no amount counts twice, whatever is loaded, marked
or paired first, and that no figure on Investments ever moves. All data is invented.
"""

import dataclasses
import datetime
import itertools
import sqlite3

import outside_money_household as outside
import pytest
import whole_answers
from conftest import add_brokerage_row, store_rates

from finance import brokerage_marks as marks
from finance import (
    brokerage_moves,
    categories,
    claude_suggestions,
    deleted,
    queries,
    transfers,
)
from finance.brokerage_marks import Choice
from finance.queries import ChartTarget, Filters

YEAR = Filters.for_year(2026)
SHOWN_IN = dataclasses.replace(YEAR, show=queries.SHOW_MONEY_IN)


@pytest.fixture
def home(connection: sqlite3.Connection) -> tuple[sqlite3.Connection, outside.Rows]:
    """The household with money outside the bank accounts, and a category for wages."""
    rows = outside.build(connection)
    categories.add_category(connection, "Pay", "Money")
    return connection, rows


def income(connection: sqlite3.Connection, filters: Filters = YEAR) -> int:
    """Helper: all income of the year, after checking that every figure agrees."""
    total = queries.get_money_summary(connection, filters).in_cents
    by_source = queries.get_income_by_source(connection, filters)
    by_month = queries.get_income_by_month(connection, filters)
    listed = queries.get_money_in_summary(connection, filters)
    assert int(by_source["earned_cents"].sum()) == total
    assert int(by_month.pieces["earned_cents"].sum()) == total
    assert listed.income_cents == total
    if filters.person == queries.EVERYONE:
        people = queries.get_person_totals(connection, filters)
        assert int((people["earned_cents"] + people["gift_cents"]).sum()) == total
    return total


def ids_in_list(connection: sqlite3.Connection, filters: Filters) -> list[int]:
    """Helper: the numbers of the rows a list shows."""
    return queries.get_transactions(connection, filters)["transaction_id"].tolist()


def test_marked_income_counts_once_everywhere(home) -> None:
    """Check: every income figure, for the owner, and the list behind it."""
    connection, rows = home
    before = income(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))

    assert income(connection) == before + 200_000
    assert income(connection, dataclasses.replace(YEAR, person="p1")) == 300_000
    assert income(connection, dataclasses.replace(YEAR, person="p2")) == 200_000
    months = queries.get_monthly_figures(connection, YEAR).set_index("month")
    assert months.loc["2026-02", "earned_cents"] == 400_000

    part = ChartTarget(
        queries.TARGET_INCOME, month="2026-02", person="p1", source="Pay"
    )
    behind = dataclasses.replace(SHOWN_IN, target=part)
    assert ids_in_list(connection, behind) == [-rows.wages]
    assert queries.get_money_in_summary(connection, behind).income_cents == 200_000
    assert ids_in_list(connection, SHOWN_IN).count(-rows.wages) == 1

    row = queries.get_transactions(connection, behind).iloc[0]
    assert (row["source"], row["category"], row["category_group"]) == (
        "brokerage",
        "Pay",
        "Money",
    )
    # Spending and what each person paid stay as they were.
    marks.remove_mark(connection, rows.wages)
    assert income(connection) == before


def test_no_mark_changes_an_investment_figure_or_a_balance(home) -> None:
    """Check: with every kind of mark at once."""
    connection, rows = home
    before = outside.investments_and_balances(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    marks.mark(connection, rows.gift, Choice(marks.GIFT, gift_for=["p1"]))
    marks.mark(connection, rows.joint_gift, Choice(marks.GIFT, gift_for=["p1", "p2"]))
    marks.mark(connection, rows.wire, Choice(marks.SENT, sent_to="p2"))
    marks.mark(connection, rows.joint_wire, Choice(marks.SENT, sent_to="p1"))
    assert outside.investments_and_balances(connection) == before
    assert before


def test_everything_is_as_before_once_the_marks_are_gone(home) -> None:
    """Check: a mark leaves nothing behind."""
    connection, rows = home
    before = outside.collect(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    marks.mark(connection, rows.wire, Choice(marks.SENT, sent_to="p2"))
    assert outside.collect(connection) != before
    marks.remove_mark(connection, rows.wages)
    marks.remove_mark(connection, rows.wire)
    assert outside.collect(connection) == before


def _filters_to_compare() -> list[Filters]:
    """Helper: every filter that can hide a row, alone and in pairs."""
    changes = [
        {"person": "p1"},
        {"person": "p2"},
        {"account_id": 1},
        {"category": "Pay"},
        {"category": "food"},
        {"category_group": "Money"},
        {"category_group": "Test food"},
        {"search": "  FUNDS "},
        {"search": "pay"},
        {"search": "nothing"},
        {"show": queries.SHOW_MONEY_IN},
        {"show": queries.SHOW_MONEY_OUT},
        {"start_date": datetime.date(2026, 2, 2)},
        {"start_date": datetime.date(2026, 2, 3)},
        {"end_date": datetime.date(2026, 2, 2)},
        {"end_date": datetime.date(2026, 2, 1)},
    ]
    pairs = [one | two for one, two in itertools.combinations(changes, 2)]
    found = []
    for change in [{}, *changes, *pairs]:
        try:
            found.append(dataclasses.replace(YEAR, **change))
        except ValueError:  # The first day would be after the last one.
            continue
    return found


def test_a_marked_row_passes_the_same_filters_as_a_bank_row(home) -> None:
    """Check: the Python test and the SQL text agree on a row with the same facts."""
    connection, rows = home
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    marked = marks.list_money_rows(connection)
    text = next(row for row in marked if row.activity_id == rows.wages)
    twin = outside.bank_row(
        connection,
        rows.accounts["K Checking"],
        "2026-02-02",
        200_000,
        "Pay",
        text=text.description or text.action,
    )
    for filters in _filters_to_compare():
        if filters.account_id is not None:
            continue
        shown = ids_in_list(connection, filters)
        assert (twin in shown) == (-rows.wages in shown), filters
    for name, is_shown in (("K Broker", True), ("K Checking", False)):
        filters = dataclasses.replace(YEAR, account_id=rows.accounts[name])
        assert (-rows.wages in ids_in_list(connection, filters)) == is_shown


# --- Never twice -------------------------------------------------------------------


def _steps(connection: sqlite3.Connection, rows: outside.Rows) -> dict[str, object]:
    """Helper: wages arrive at the broker, then the same money goes to checking."""
    broker, bank = rows.accounts["K Broker 2"], rows.accounts["K Checking"]
    made: dict[str, int] = {}

    def load_wages() -> None:
        made["wages"] = add_brokerage_row(
            connection, broker, "2026-08-03", "Funds Received", 123_457
        )

    def load_wire() -> None:
        made["wire"] = add_brokerage_row(
            connection, broker, "2026-08-05", "Wire Sent", -123_457
        )

    def load_bank() -> None:
        made["bank"] = outside.bank_row(connection, bank, "2026-08-06", 123_457)

    def mark() -> None:
        marks.mark(connection, made["wages"], Choice(marks.INCOME, category="Pay"))

    return {
        "wages": load_wages,
        "wire": load_wire,
        "bank": load_bank,
        "mark": mark,
        "pair": lambda: transfers.detect_transfers(connection, outside.NOW),
    }


ORDERS = [
    order
    for order in itertools.permutations(("wages", "wire", "bank", "mark", "pair"))
    if order.index("wages") < order.index("mark")
]


@pytest.mark.parametrize("order", ORDERS, ids="-".join)
def test_wages_that_move_on_to_checking_count_once(home, order) -> None:
    """Check: in every order, and never more than once on the way."""
    connection, rows = home
    before = income(connection)
    steps = _steps(connection, rows)
    for number, name in enumerate(order, start=1):
        steps[name]()
        # Before the wire is loaded nobody can know where the bank deposit came from
        # (see the next test). From then on, nothing may count twice for a moment.
        if "wire" in order[:number]:
            assert income(connection) - before in (0, 123_457), name
    steps["pair"]()
    assert income(connection) == before + 123_457


def test_a_deposit_that_is_loaded_before_its_wire_is_corrected_later(home) -> None:
    """Check: nobody can see the link before the wire is there; then it counts once."""
    connection, rows = home
    before = income(connection)
    steps = _steps(connection, rows)
    for name in ("wages", "mark", "bank"):
        steps[name]()
    assert income(connection) == before + 2 * 123_457
    assert marks.count_unexplained(connection)[1] == 2
    steps["wire"]()
    assert income(connection) == before + 123_457
    steps["pair"]()
    assert income(connection) == before + 123_457


def _money_from_checking(connection: sqlite3.Connection, rows: outside.Rows) -> int:
    """Helper: the bank row that is the other half of the wages, after all."""
    bank = rows.accounts["L Checking"]
    return outside.bank_row(connection, bank, "2026-02-01", -200_000)


def test_a_marked_deposit_waits_for_a_decision(home) -> None:
    """Check: it is never paired by itself; confirming removes the mark."""
    connection, rows = home
    before = income(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    bank = _money_from_checking(connection, rows)
    result = transfers.detect_transfers(connection, outside.NOW)
    assert (result.pairs_added, result.choices_waiting) == (0, 1)
    assert income(connection) == before
    assert [r.activity_id for r in marks.read_marks(connection).resting] == [rows.wages]

    transfers.choose_pair(
        connection,
        transfers.CandidatePair(bank, None, in_activity_id=rows.wages),
        outside.NOW,
    )
    assert not brokerage_moves.has_marks(connection)
    assert income(connection) == before
    with pytest.raises(marks.MarkError, match="half of a transfer"):
        marks.mark(connection, rows.wages, Choice(marks.GIFT, gift_for=["p1"]))


def test_a_rejected_pair_lets_the_mark_count(home) -> None:
    """Check: "not a pair" is a decision too."""
    connection, rows = home
    before = income(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    bank = _money_from_checking(connection, rows)
    pair = transfers.CandidatePair(bank, None, in_activity_id=rows.wages)
    transfers.reject_candidate(connection, pair, outside.NOW)
    assert income(connection) == before + 200_000


def test_a_row_that_may_be_a_transfer_cannot_be_marked_yet(home) -> None:
    """Check: the decision comes first."""
    connection, rows = home
    _money_from_checking(connection, rows)
    with pytest.raises(marks.MarkError, match="Decide that on Transfers"):
        marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))


def test_deleting_and_restoring_a_possible_half(home) -> None:
    """Check: a deleted row is no candidate, so the mark counts; restored, it rests."""
    connection, rows = home
    before = income(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    bank = _money_from_checking(connection, rows)
    assert income(connection) == before
    deleted.delete(connection, [bank], outside.NOW)
    assert income(connection) == before + 200_000
    deleted.restore(connection, [bank])
    assert income(connection) == before


def test_a_transfer_with_a_deleted_half_counts_nowhere(home) -> None:
    """Check: neither half is income, and restoring needs no new decision."""
    connection, rows = home
    before = income(connection)
    states = {row.activity_id: row for row in marks.list_money_rows(connection)}
    assert states[rows.deleted_deposit].state == marks.TRANSFER
    gone = connection.execute("SELECT transaction_id FROM deleted_transactions")
    deleted.restore(connection, [gone.fetchone()[0]])
    assert income(connection) == before
    states = {row.activity_id: row for row in marks.list_money_rows(connection)}
    assert states[rows.deleted_deposit].other_account == "L Checking"


def test_a_bank_deposit_is_held_back_while_its_other_half_is_open(home) -> None:
    """Check: it stays in the plain list, and in no figure of income."""
    connection, rows = home
    marks.mark(connection, rows.wire, Choice(marks.SENT, sent_to="p2"))
    before = income(connection)
    bank = outside.bank_row(
        connection, rows.accounts["L Checking"], "2026-04-16", 300_000, None
    )
    assert income(connection) == before
    assert marks.read_marks(connection).halves_of_marked == {bank}
    assert bank in ids_in_list(connection, SHOWN_IN)
    part = ChartTarget(queries.TARGET_INCOME, person="p2")
    behind = dataclasses.replace(SHOWN_IN, target=part)
    assert bank not in ids_in_list(connection, behind)
    # The wire rests as well, so nothing is counted as sent until somebody decides.
    assert queries.get_person_transfers(connection, YEAR).empty
    transfers.choose_pair(
        connection,
        transfers.CandidatePair(None, bank, out_activity_id=rows.wire),
        outside.NOW,
    )
    sent = queries.get_person_transfers(connection, YEAR)
    assert sent["reporting_amount_cents"].tolist() == [300_000]
    assert income(connection) == before


# --- Around it ---------------------------------------------------------------------


def test_another_currency_is_converted_on_the_day_of_the_deposit(home) -> None:
    """Check: without a rate it is named as left out, once."""
    connection, rows = home
    before = income(connection)
    row = add_brokerage_row(
        connection,
        rows.accounts["K Broker"],
        "2026-07-07",
        "Funds Received",
        1_001,
        currency="EUR",
    )
    marks.mark(connection, row, Choice(marks.INCOME, category="Pay"))
    assert income(connection) == before
    assert queries.get_money_summary(connection, YEAR).rows_left_out == 1
    store_rates(connection, {("2026-07-07", "USD"): 1_100_000})
    assert income(connection) == before + 1_101


def test_the_map_names_marked_income_among_what_has_no_place(home) -> None:
    """Check: the Map still adds up to the same income as everything else."""
    connection, rows = home
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    data = queries.get_map_data(connection, YEAR, queries.LEVEL_CITY, outside.TODAY)
    on_map = int(data.bubbles["income_cents"].sum())
    assert on_map + int(data.left_out["income_cents"].sum()) == income(connection)


def test_nothing_of_it_reaches_claude(home) -> None:
    """Check: the lists that the MCP server shows stay the same."""
    connection, rows = home

    def shown() -> str:
        """Everything the server can show."""
        waiting = claude_suggestions.list_waiting_rows(connection, 1, False)
        return whole_answers.as_text(waiting)

    outside.bank_row(connection, rows.accounts["K Card"], "2026-02-02", -777)
    before = shown()
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    marks.mark(connection, rows.gift, Choice(marks.GIFT, gift_for=["p1"]))
    assert shown() == before
    assert "-7.77" in before
