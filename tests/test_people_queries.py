"""Tests for the People queries: person totals, paid by month, and transfers.

Invented data only. A row counts toward its `funded_by` person if one is set,
else its `paid_by` person. Every expected figure is worked out by hand.
"""

import dataclasses
import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import add_brokerage_row, raw_refund_link, store_rates
from household import LETTERS, THREE_IDS, TWO, add_set, start_people
from stored_marks import store_mark

from finance import people, queries, records, splits, transfers
from finance.queries import Filters

YEAR = Filters.for_year(2025)
JAN = datetime.date(2025, 1, 10)
FEB = datetime.date(2025, 2, 10)
MAR = datetime.date(2025, 3, 10)

TOTALS_COLUMNS = [
    "person",
    "currency",
    "earned_cents",
    "gift_cents",
    "spent_cents",
    "sent_cents",
    "received_cents",
    "paid_cents",
    "rows_left_out",
    "rows_counted",
]
TRANSFER_COLUMNS = [
    "txn_date",
    "from_person",
    "to_person",
    "from_account_name",
    "to_account_name",
    "out_amount_cents",
    "out_currency",
    "in_amount_cents",
    "in_currency",
    "reporting_amount_cents",
    "reporting_currency",
    "refund_counts_on",
]


@pytest.fixture
def kira(connection, make_typed_account) -> int:
    """An invented USD checking account owned by p1."""
    return make_typed_account("K Checking", "p1", "checking")


@pytest.fixture
def lennox(connection, make_typed_account) -> int:
    """An invented USD checking account owned by p2."""
    return make_typed_account("L Checking", "p2", "checking")


def add(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    category: str | None = "food",
    currency: str = "USD",
) -> int:
    """Helper: add one manual transaction, optionally categorized."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "TEST ROW"
    )
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    return transaction_id


def totals(connection: sqlite3.Connection, filters: Filters = YEAR) -> dict:
    """Helper: person totals as {person: row dict}."""
    frame = queries.get_person_totals(connection, filters)
    return {row["person"]: row for row in frame.to_dict("records")}


def test_p1_then_p2_even_with_no_rows(connection) -> None:
    """Check: two lines, p1 then p2, all zero, with every column."""
    frame = queries.get_person_totals(connection, YEAR)
    assert list(frame.columns) == TOTALS_COLUMNS
    assert list(frame["person"]) == ["p1", "p2"]
    assert frame[TOTALS_COLUMNS[2:]].to_numpy().sum() == 0


def test_paid_is_what_was_spent_whatever_the_old_mark(connection, kira) -> None:
    """Check: spent_cents is the sum of what the marks once told apart."""
    add(connection, kira, JAN, -3000)
    personal = add(connection, kira, JAN, -500)
    store_mark(connection, personal, None, "personal")
    add(connection, kira, JAN, 9000, "salary")
    line = totals(connection)["p1"]
    assert line["spent_cents"] == 3000 + 500
    assert line["paid_cents"] == 3500
    assert line["earned_cents"] == 9000
    assert line["rows_counted"] == 3


def test_funded_by_moves_spending_income_and_refunds(
    connection, kira, make_typed_account
) -> None:
    """Check: funded_by differs from paid_by for a purchase, a deposit, a refund."""
    card = make_typed_account("K Card", "p1", "credit_card")
    purchase = add(connection, card, JAN, -2000)
    deposit = add(connection, kira, JAN, 8000, "salary")
    refund = add(connection, card, FEB, 600)
    for transaction_id in (purchase, deposit, refund):
        records.save_correction(connection, transaction_id, None, "funded_by", "p2")
    figures = totals(connection)
    # The refund (+600) lowers p2's spending: 2000 - 600.
    assert figures["p2"]["paid_cents"] == 1400
    assert figures["p2"]["earned_cents"] == 8000
    assert figures["p1"]["paid_cents"] == 0
    assert figures["p1"]["earned_cents"] == 0


def test_a_refund_larger_than_spending_lowers_the_line(
    connection, make_typed_account
) -> None:
    """Check: paid can go negative."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -1000, "clothing")
    add(connection, card, FEB, 1800, "clothing")
    assert totals(connection)["p1"]["paid_cents"] == -800


def test_a_p1_plus_p2_line_only_when_needed(connection, kira) -> None:
    """Check: a row owned by p1+p2 adds a third line, not before."""
    row = add(connection, kira, JAN, -1200)
    assert list(queries.get_person_totals(connection, YEAR)["person"]) == ["p1", "p2"]
    records.set_override(connection, row, category="food", paid_by="p1+p2")
    figures = totals(connection)
    assert list(figures) == ["p1", "p2", "p1+p2"]
    assert figures["p1+p2"]["paid_cents"] == 1200
    assert figures["p1"]["paid_cents"] == 0


def test_person_filter_is_ignored(connection, kira, lennox) -> None:
    """Check: filters.person never narrows the People figures."""
    add(connection, kira, JAN, -100)
    add(connection, lennox, JAN, -200)
    only_p2 = dataclasses.replace(YEAR, person="p2")
    assert totals(connection, only_p2) == totals(connection, YEAR)
    assert (
        queries.get_who_paid(connection, only_p2).cents
        == queries.get_who_paid(connection, YEAR).cents
    )


def test_pieces_count_once_whatever_their_old_mark(connection, kira) -> None:
    """Check: a split receipt counts once, also when its pieces are marked."""
    receipt = add(connection, kira, JAN, -1000, None)
    pieces = [splits.SplitPiece(-600, "a"), splits.SplitPiece(-400, "b")]
    splits.split_transaction(connection, receipt, pieces)
    piece_id = connection.execute(
        "SELECT split_id FROM v_effective_transactions"
        " WHERE category = 'b' AND split_id IS NOT NULL"
    ).fetchone()[0]
    store_mark(connection, receipt, piece_id, "personal")
    line = totals(connection)["p1"]
    assert line["spent_cents"] == 600 + 400
    assert line["rows_counted"] == 2


def test_odd_cent_foreign_split_adds_up(connection, make_typed_account) -> None:
    """Check: p1 + p2 + p1+p2 equals overall spending and income to the cent."""
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    receipt = add(connection, nzd_p1, JAN, -10000, None, "NZD")
    pieces = [
        splits.SplitPiece(-3333, "a"),
        splits.SplitPiece(-3333, "b"),
        splits.SplitPiece(-3334, "c"),
    ]
    splits.split_transaction(connection, receipt, pieces)
    add(connection, nzd_p2, JAN, -777, "food", "NZD")
    add(connection, nzd_p2, JAN, 4321, "salary", "NZD")
    add(connection, nzd_p1, JAN, 1111, "salary", "NZD")
    mixed = add(connection, nzd_p2, FEB, -999, "food", "NZD")
    records.set_override(connection, mixed, category="food", paid_by="p1+p2")
    store_rates(
        connection,
        {
            ("2025-01-10", "USD"): 1_083_333,
            ("2025-01-10", "NZD"): 1_777_777,
            ("2025-02-10", "USD"): 1_083_333,
            ("2025-02-10", "NZD"): 1_777_777,
        },
    )
    frame = queries.get_person_totals(connection, YEAR)
    spent = queries.get_spending_by_category(connection, YEAR)["spent_cents"].sum()
    earned = queries.get_income_by_source(connection, YEAR)["earned_cents"].sum()
    assert frame["paid_cents"].sum() == spent
    assert frame["earned_cents"].sum() == earned
    assert list(frame["person"]) == ["p1", "p2", "p1+p2"]


def test_no_rate_row_is_counted_not_summed(
    connection, kira, make_typed_account
) -> None:
    """Check: rows_left_out and rows_counted include a row with no rate."""
    nzd = make_typed_account("NZ K", "p1", "checking", "NZD")
    add(connection, kira, JAN, -1000)
    add(connection, nzd, JAN, -5000, "food", "NZD")
    line = totals(connection)["p1"]
    assert line["paid_cents"] == 1000
    assert line["rows_left_out"] == 1
    assert line["rows_counted"] == 2


def test_transfers_between_people_move_paid_figures(connection, kira, lennox) -> None:
    """Check: p1 sends 500.00 and p2 sends 100.00 -> p1's paid is up 400.00, p2's down.

    This replaces the old rule "transfers change no paid figure" (decision
    2026-11-21).
    """
    add(connection, kira, JAN, -1000)
    add(connection, lennox, JAN, -700)
    before = totals(connection)
    make_transfer(connection, kira, lennox, JAN, 50000)
    make_transfer(connection, lennox, kira, FEB, 10000)
    after = totals(connection)

    assert (after["p1"]["sent_cents"], after["p1"]["received_cents"]) == (50000, 10000)
    assert (after["p2"]["sent_cents"], after["p2"]["received_cents"]) == (10000, 50000)
    assert after["p1"]["paid_cents"] == before["p1"]["paid_cents"] + 40000
    assert after["p2"]["paid_cents"] == before["p2"]["paid_cents"] - 40000
    for person in ("p1", "p2"):
        assert after[person]["spent_cents"] == before[person]["spent_cents"]
    paid_before = before["p1"]["paid_cents"] + before["p2"]["paid_cents"]
    assert after["p1"]["paid_cents"] + after["p2"]["paid_cents"] == paid_before


def test_person_totals_have_their_columns(connection) -> None:
    """Check: the column order, with sent and received before paid."""
    assert list(queries.get_person_totals(connection, YEAR).columns) == TOTALS_COLUMNS


def test_transfers_between_a_persons_own_accounts_move_nothing(
    connection, kira, lennox, make_typed_account
) -> None:
    """Check: p1 to p1 and p2 to p2 change no paid total."""
    p1_savings = make_typed_account("K Savings", "p1", "savings")
    p2_savings = make_typed_account("L Savings", "p2", "savings")
    make_transfer(connection, kira, p1_savings, JAN, 5000)
    make_transfer(connection, lennox, p2_savings, JAN, 3000)
    for line in totals(connection).values():
        assert (line["sent_cents"], line["received_cents"], line["paid_cents"]) == (
            0,
            0,
            0,
        )


def test_a_joint_account_pair_moves_nothing(
    connection, kira, make_typed_account
) -> None:
    """Check: a pair with a p1+p2 account on either side changes nothing."""
    joint = make_typed_account("Joint", "p1+p2", "checking")
    make_transfer(connection, kira, joint, JAN, 5000)
    make_transfer(connection, joint, kira, FEB, 2000)
    figures = totals(connection)
    for person in ("p1", "p2"):
        assert figures[person]["sent_cents"] == figures[person]["received_cents"] == 0
    assert "p1+p2" not in figures or figures["p1+p2"]["sent_cents"] == 0
    assert "p1+p2" not in figures or figures["p1+p2"]["received_cents"] == 0


def test_a_person_transfer_with_no_rate_moves_nothing_and_is_counted(
    connection, make_typed_account
) -> None:
    """Check: the sender's rows_left_out goes up by one; no money moves."""
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    make_transfer(connection, nzd_p1, nzd_p2, JAN, 5000, "NZD")
    figures = totals(connection)
    assert figures["p1"]["rows_left_out"] == 1
    assert figures["p2"]["rows_left_out"] == 0
    for person in ("p1", "p2"):
        assert figures[person]["sent_cents"] == figures[person]["received_cents"] == 0
        assert figures[person]["paid_cents"] == 0


@pytest.fixture
def usd_wire_to_euro_account(connection, kira_brokerage, make_typed_account) -> int:
    """A confirmed pair: p1's brokerage wires 1,000.00 USD; p2 gets 870.50 EUR.

    Returns the money-in bank row's id. USD is stored at 1 euro = 1.15 USD.
    """
    euro_account = make_typed_account("L Euro", "p2", "checking", "EUR")
    store_rates(connection, {("2025-01-10", "USD"): 1_150_000})
    activity_id = add_brokerage_row(
        connection, kira_brokerage, "2025-01-10", "Wire Sent", -100000
    )
    in_id = records.add_transaction(
        connection, euro_account, datetime.date(2025, 1, 11), 87050, "EUR", "CREDIT"
    )
    pair = transfers.CandidatePair(None, in_id, out_activity_id=activity_id)
    transfers.choose_pair(connection, pair)
    return in_id


def test_the_counted_half_of_a_brokerage_pair_is_the_bank_row(
    connection, usd_wire_to_euro_account
) -> None:
    """Check: the amount moved is the EUR row's 870.50, on the EUR row's date."""
    in_euro = dataclasses.replace(YEAR, currency="EUR")
    frame = queries.get_person_transfers(connection, in_euro)
    assert list(frame["txn_date"]) == ["2025-01-11"]
    assert list(frame["reporting_amount_cents"]) == [87050]
    line = totals(connection, in_euro)
    assert (line["p1"]["sent_cents"], line["p2"]["received_cents"]) == (87050, 87050)


def test_a_foreign_counted_half_converts_at_its_own_date(
    connection, usd_wire_to_euro_account
) -> None:
    """Check: 870.50 EUR on Jan 11 uses the USD rate on or before that day."""
    # 87050 * 1.15 = 100107.5 -> half away from zero -> 100108.
    line = totals(connection)
    assert line["p1"]["sent_cents"] == 100108
    assert line["p2"]["received_cents"] == 100108


def test_odd_cents_of_a_foreign_transfer_add_up_exactly(
    connection, make_typed_account
) -> None:
    """Check: 100.01 NZD converts once, and what p1 sent is what p2 received."""
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    store_rates(
        connection, {("2025-01-10", "USD"): 1_080_000, ("2025-01-10", "NZD"): 1_800_000}
    )
    add(connection, nzd_p1, JAN, -3333, "food", "NZD")
    before = totals(connection)
    make_transfer(connection, nzd_p1, nzd_p2, JAN, 10001, "NZD")
    after = totals(connection)
    # 10001 * 1.08 / 1.8 = 6000.6 -> 6001.
    assert after["p1"]["sent_cents"] == after["p2"]["received_cents"] == 6001
    paid_before = before["p1"]["paid_cents"] + before["p2"]["paid_cents"]
    assert after["p1"]["paid_cents"] + after["p2"]["paid_cents"] == paid_before


def test_a_pair_crossing_new_year_counts_in_the_year_of_the_money_out(
    connection, kira, lennox
) -> None:
    """Check: a bank-to-bank pair belongs to the year of its money-out half."""
    make_transfer(connection, kira, lennox, datetime.date(2025, 12, 31), 3000)
    assert totals(connection)["p1"]["sent_cents"] == 3000
    assert totals(connection, Filters.for_year(2026))["p1"]["sent_cents"] == 0


def test_undoing_a_person_transfer_takes_the_transfer_part_back_out(
    connection, kira, lennox
) -> None:
    """Check: rejecting the pair removes sent and received from both lines.

    The two rows are then ordinary rows again, so p1's row counts as spending
    and p2's as income; what matters here is that no transfer part is left.
    """
    make_transfer(connection, kira, lennox, JAN, 5000)
    during = totals(connection)
    assert during["p1"]["paid_cents"] == 5000
    assert during["p2"]["paid_cents"] == -5000

    pair_id = next(iter(queries.read_confirmed_pairs(connection)))
    transfers.reject_pair(connection, pair_id)
    after = totals(connection)
    for person in ("p1", "p2"):
        assert after[person]["sent_cents"] == after[person]["received_cents"] == 0
        line = after[person]
        assert line["paid_cents"] == line["spent_cents"]
    assert after["p1"]["paid_cents"] == 5000  # p1's row is plain spending now
    assert after["p2"]["paid_cents"] == 0  # p2's row is plain income now


# --- Paid by month ---------------------------------------------------------


def paid_months(connection: sqlite3.Connection, person: str) -> list[int]:
    """Helper: what one person paid in each month of the year."""
    found = queries.get_who_paid(connection, YEAR)
    return [found.cents[person][month] for month in found.months]


def test_who_paid_counts_a_funded_row_for_the_funding_person(connection, kira) -> None:
    """Check: a funded row appears under the funding person."""
    row = add(connection, kira, JAN, -900)
    records.save_correction(connection, row, None, "funded_by", "p2")
    assert sum(paid_months(connection, "p2")) == 900
    assert sum(paid_months(connection, "p1")) == 0


def test_who_paid_shows_shared_money_on_its_own_line(connection, kira) -> None:
    """Check: a p1+p2 row counts for neither person, and is not lost."""
    row = add(connection, kira, JAN, -1200)
    records.set_override(connection, row, category="food", paid_by="p1+p2")
    add(connection, kira, JAN, -300)
    assert sum(paid_months(connection, "p1+p2")) == 1200
    assert sum(paid_months(connection, "p1")) == 300


# --- Person-to-person transfers --------------------------------------------


def make_transfer(
    connection: sqlite3.Connection,
    from_account: int,
    to_account: int,
    when: datetime.date,
    cents: int,
    currency: str = "USD",
    days_later: int = 1,
) -> None:
    """Helper: add a money-out and a money-in row and detect them as a pair."""
    add(connection, from_account, when, -cents, None, currency)
    arrival = when + datetime.timedelta(days=days_later)
    add(connection, to_account, arrival, cents, None, currency)
    transfers.detect_transfers(connection)


def test_transfers_in_both_directions(connection, kira, lennox) -> None:
    """Check: p1-to-p2 and p2-to-p1 pairs are both listed, positive amounts."""
    make_transfer(connection, kira, lennox, JAN, 5000)
    make_transfer(connection, lennox, kira, FEB, 1200)
    frame = queries.get_person_transfers(connection, YEAR)
    assert list(frame.columns) == TRANSFER_COLUMNS
    assert list(frame["from_person"]) == ["p1", "p2"]
    assert list(frame["to_person"]) == ["p2", "p1"]
    assert list(frame["from_account_name"]) == ["K Checking", "L Checking"]
    assert list(frame["to_account_name"]) == ["L Checking", "K Checking"]
    assert list(frame["reporting_amount_cents"]) == [5000, 1200]
    assert list(frame["out_amount_cents"]) == [5000, 1200]
    assert list(frame["in_amount_cents"]) == [5000, 1200]
    assert set(frame["reporting_currency"]) == {"USD"}
    assert list(frame["txn_date"]) == ["2025-01-10", "2025-02-10"]


def test_same_owner_pair_is_not_listed(connection, kira, make_typed_account) -> None:
    """Check: a transfer between two of p1's accounts is not person-to-person."""
    savings = make_typed_account("K Savings", "p1", "savings")
    make_transfer(connection, kira, savings, JAN, 5000)
    assert queries.get_person_transfers(connection, YEAR).empty


def test_hand_marked_transfer_is_not_listed(connection, kira, lennox) -> None:
    """Check: rows marked transfer by hand have no partner, so are not listed."""
    add(connection, kira, JAN, -5000, "transfer")
    add(connection, lennox, JAN, 5000, "transfer")
    assert queries.get_person_transfers(connection, YEAR).empty


def test_pair_crossing_new_year_is_listed_once(connection, kira, lennox) -> None:
    """Check: the pair belongs to the year of its money-out row."""
    make_transfer(connection, kira, lennox, datetime.date(2025, 12, 31), 3000)
    in_2025 = queries.get_person_transfers(connection, YEAR)
    in_2026 = queries.get_person_transfers(connection, Filters.for_year(2026))
    assert len(in_2025) == 1
    assert in_2026.empty


def test_no_rate_transfer_has_a_missing_amount(connection, make_typed_account) -> None:
    """Check: a foreign transfer with no rate shows a missing (not zero) amount."""
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    make_transfer(connection, nzd_p1, nzd_p2, JAN, 5000, "NZD")
    frame = queries.get_person_transfers(connection, YEAR)
    assert len(frame) == 1
    assert pd.isna(frame["reporting_amount_cents"].iloc[0])
    assert str(frame["reporting_amount_cents"].dtype) == "Int64"


def test_foreign_transfer_is_converted(connection, make_typed_account) -> None:
    """Check: with a rate, the amount is converted and positive."""
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    make_transfer(connection, nzd_p1, nzd_p2, JAN, 10000, "NZD")
    store_rates(
        connection, {("2025-01-10", "USD"): 1_080_000, ("2025-01-10", "NZD"): 1_800_000}
    )
    frame = queries.get_person_transfers(connection, YEAR)
    assert list(frame["reporting_amount_cents"]) == [6000]


def test_transfers_ignore_the_person_filter(connection, kira, lennox) -> None:
    """Check: filters.person does not hide a transfer."""
    make_transfer(connection, kira, lennox, JAN, 5000)
    only_p1 = dataclasses.replace(YEAR, person="p1")
    assert len(queries.get_person_transfers(connection, only_p1)) == 1


def test_a_brokerage_half_is_listed_as_from_the_brokerage_account(
    connection, usd_wire_to_euro_account
) -> None:
    """Check: p1's brokerage wire to p2 is listed p1 to p2, and both amounts show."""
    frame = queries.get_person_transfers(connection, YEAR)
    assert len(frame) == 1
    line = frame.iloc[0]
    assert (line["from_person"], line["to_person"]) == ("p1", "p2")
    assert line["from_account_name"] == "K Brokerage"
    assert line["to_account_name"] == "L Euro"
    assert (line["out_amount_cents"], line["out_currency"]) == (100000, "USD")
    assert (line["in_amount_cents"], line["in_currency"]) == (87050, "EUR")
    assert line["reporting_amount_cents"] == 100108
    assert line["reporting_currency"] == "USD"


def test_a_cross_currency_pair_with_no_rate_is_listed_with_a_missing_amount(
    connection, kira_brokerage, make_typed_account
) -> None:
    """Check: no rate into the reporting currency shows 'no rate', not zero."""
    euro_account = make_typed_account("L Euro", "p2", "checking", "EUR")
    store_rates(connection, {("2025-01-10", "USD"): 1_150_000})
    activity_id = add_brokerage_row(
        connection, kira_brokerage, "2025-01-10", "Wire Sent", -100000
    )
    in_id = records.add_transaction(
        connection, euro_account, datetime.date(2025, 1, 11), 87050, "EUR", "CREDIT"
    )
    transfers.choose_pair(
        connection, transfers.CandidatePair(None, in_id, out_activity_id=activity_id)
    )
    in_nzd = dataclasses.replace(YEAR, currency="NZD")
    frame = queries.get_person_transfers(connection, in_nzd)
    assert len(frame) == 1
    assert pd.isna(frame["reporting_amount_cents"].iloc[0])


def test_same_person_and_joint_pairs_are_not_listed(
    connection, kira, make_typed_account
) -> None:
    """Check: p1 to p1 and p1 to p1+p2 never appear in the list."""
    p1_savings = make_typed_account("K Savings", "p1", "savings")
    joint = make_typed_account("Joint", "p1+p2", "checking")
    make_transfer(connection, kira, p1_savings, JAN, 5000)
    make_transfer(connection, kira, joint, FEB, 2000)
    assert queries.get_person_transfers(connection, YEAR).empty


def test_empty_transfers_keep_their_columns(connection) -> None:
    """Check: no pairs gives an empty frame with every column."""
    frame = queries.get_person_transfers(connection, YEAR)
    assert frame.empty
    assert list(frame.columns) == TRANSFER_COLUMNS


# --- A clicked point on the "paid so far" chart (drill-down) -------------------
#
# A People target lists the spending rows that count toward one person in one
# month, using the chart's own rule: the person who FUNDED a row, else the one
# who paid. The filter bar's person is switched off, because the chart ignores it.


def people_target(person: str, month: str = "2025-01") -> queries.ChartTarget:
    """Helper: the target a click on `person`'s point for `month` makes."""
    return queries.ChartTarget(
        queries.TARGET_SPENDING, month=month, counted_person=person
    )


def listed_ids(connection: sqlite3.Connection, filters: Filters) -> set[int]:
    """Helper: the ids of the rows a narrowed list shows."""
    frame = queries.get_transactions(connection, filters)
    return {int(value) for value in frame["transaction_id"]}


def with_target(
    target: queries.ChartTarget, filters: Filters = YEAR, **changes: object
) -> Filters:
    """Helper: `filters` narrowed to `target` (Show stays All)."""
    return dataclasses.replace(filters, target=target, **changes)


def test_a_people_list_holds_only_that_persons_rows_for_the_month(
    connection, kira, lennox
) -> None:
    """Check: only p1's January spending, nothing of p2's or of March."""
    jan_p1 = add(connection, kira, JAN, -2000)
    add(connection, lennox, JAN, -3000)
    add(connection, kira, MAR, -1000)

    filters = with_target(people_target("p1"))
    assert listed_ids(connection, filters) == {jan_p1}
    assert queries.get_spending_summary(connection, filters).spent_cents == 2000


def test_a_row_paid_by_p1_and_funded_by_p2_is_in_p2s_list(
    connection, make_typed_account, kira
) -> None:
    """Check: the funder counts, not the card owner."""
    card = make_typed_account("K Card", "p1", "credit_card")
    funded_by_p2 = add(connection, card, JAN, -4000)
    records.save_correction(connection, funded_by_p2, None, "funded_by", "p2")
    own = add(connection, kira, JAN, -500)

    assert listed_ids(connection, with_target(people_target("p2"))) == {funded_by_p2}
    assert listed_ids(connection, with_target(people_target("p1"))) == {own}


def test_a_joint_row_is_in_neither_persons_list(connection, kira) -> None:
    """Check: a p1+p2 row has no line on the chart."""
    joint = add(connection, kira, JAN, -7000)
    records.set_override(connection, joint, category="food", paid_by="p1+p2")

    assert listed_ids(connection, with_target(people_target("p1"))) == set()
    assert listed_ids(connection, with_target(people_target("p2"))) == set()


def test_a_refund_is_listed_and_lowers_the_total(
    connection, make_typed_account
) -> None:
    """Check: a refund of p1's in the month is in the list."""
    card = make_typed_account("K Card", "p1", "credit_card")
    purchase = add(connection, card, JAN, -5000)
    refund = add(connection, card, datetime.date(2025, 1, 20), 1200)

    filters = with_target(people_target("p1"))
    assert listed_ids(connection, filters) == {purchase, refund}
    assert queries.get_spending_summary(connection, filters).spent_cents == 3800


def test_transfers_and_income_are_never_in_a_people_list(
    connection, kira, lennox
) -> None:
    """Check: only spending rows are listed."""
    purchase = add(connection, kira, JAN, -2000)
    add(connection, kira, JAN, 90000, "salary")
    add(connection, kira, JAN, -15000, "transfer")

    assert listed_ids(connection, with_target(people_target("p1"))) == {purchase}


@pytest.mark.parametrize("filter_person", ["everyone", "p1", "p2"])
def test_the_filter_bars_person_does_not_change_a_people_list(
    connection, kira, lennox, filter_person: str
) -> None:
    """Check: the list and total are the same whoever the bar shows."""
    add(connection, kira, JAN, -2000)
    add(connection, lennox, JAN, -3000)

    everyone = with_target(people_target("p1"))
    narrowed = with_target(people_target("p1"), person=filter_person)
    assert listed_ids(connection, narrowed) == listed_ids(connection, everyone)
    assert (
        queries.get_spending_summary(connection, narrowed).spent_cents
        == queries.get_spending_summary(connection, everyone).spent_cents
        == 2000
    )


def test_a_custom_range_lists_only_rows_inside_the_month_and_the_range(
    connection, kira
) -> None:
    """Check: a range that starts mid-month cuts the point exactly like the chart."""
    early = add(connection, kira, datetime.date(2025, 1, 5), -1000)
    late = add(connection, kira, datetime.date(2025, 1, 25), -2500)
    add(connection, kira, datetime.date(2025, 2, 3), -700)

    range_filters = Filters(datetime.date(2025, 1, 15), datetime.date(2025, 3, 31))
    filters = with_target(people_target("p1"), range_filters)
    assert listed_ids(connection, filters) == {late}
    assert early not in listed_ids(connection, filters)

    total = queries.get_spending_summary(connection, filters).spent_cents
    chart = queries.get_who_paid(connection, range_filters)
    assert total == chart.cents["p1"]["2025-01"] == 2500


# --- The shared reader of confirmed pairs ------------------------------------


@pytest.fixture
def kira_brokerage(connection) -> int:
    """An invented USD brokerage account owned by p1."""
    return records.add_account(
        connection,
        "K Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )


def make_half(
    owner: str, cents: int, currency: str = "USD", day: str = "2025-01-10"
) -> queries.PairHalf:
    """Helper: a bank `PairHalf` built by hand."""
    return queries.PairHalf(
        transaction_id=1,
        activity_id=None,
        txn_date=day,
        account_name=f"{owner} account",
        owner=owner,
        amount_cents=cents,
        currency=currency,
    )


def make_pair(out_half: queries.PairHalf, in_half: queries.PairHalf):
    """Helper: a `ConfirmedPair` built by hand."""
    return queries.ConfirmedPair(1, out_half, in_half, "detected")


def test_read_confirmed_pairs_reads_a_bank_to_bank_pair(
    connection, kira, lennox
) -> None:
    """Check: both halves are filled in from the view."""
    make_transfer(connection, kira, lennox, JAN, 5000)
    pairs = queries.read_confirmed_pairs(connection)
    assert len(pairs) == 1
    pair = next(iter(pairs.values()))
    assert pair.out_half.owner == "p1"
    assert pair.in_half.owner == "p2"
    assert pair.out_half.account_name == "K Checking"
    assert pair.in_half.account_name == "L Checking"
    assert (pair.out_half.amount_cents, pair.in_half.amount_cents) == (-5000, 5000)
    assert pair.out_half.txn_date == "2025-01-10"
    assert pair.in_half.txn_date == "2025-01-11"
    assert pair.out_half.currency == pair.in_half.currency == "USD"
    assert pair.made_by == "detected"
    assert not pair.out_half.is_brokerage
    assert pair.out_half.activity_id is None
    assert pair.out_half.transaction_id is not None


def test_read_confirmed_pairs_reads_the_brokerage_half_and_its_owner(
    connection, lennox, kira_brokerage
) -> None:
    """Check: a brokerage money-out half carries its activity id and owner p1."""
    add_brokerage_row(connection, kira_brokerage, "2025-01-10", "Wire Sent", -5000)
    add(connection, lennox, JAN, 5000, None)
    transfers.detect_transfers(connection)
    pair = next(iter(queries.read_confirmed_pairs(connection).values()))
    assert pair.out_half.is_brokerage
    assert pair.out_half.activity_id is not None
    assert pair.out_half.transaction_id is None
    assert pair.out_half.owner == "p1"
    assert pair.in_half.owner == "p2"
    assert pair.counted_half is pair.in_half


def test_read_confirmed_pairs_leaves_out_a_rejected_pair(
    connection, kira, lennox
) -> None:
    """Check: undoing a pair removes it from the reader."""
    make_transfer(connection, kira, lennox, JAN, 5000)
    pair_id = next(iter(queries.read_confirmed_pairs(connection)))
    transfers.reject_pair(connection, pair_id)
    assert queries.read_confirmed_pairs(connection) == {}


def test_counted_half_is_the_bank_row() -> None:
    """Check: the out half counts when it is a bank row."""
    out_half = make_half("p1", -5000)
    pair = make_pair(out_half, make_half("p2", 5000))
    assert pair.counted_half is out_half
    brokerage_out = dataclasses.replace(out_half, transaction_id=None, activity_id=7)
    assert brokerage_out.is_brokerage
    pair = make_pair(brokerage_out, make_half("p2", 5000))
    assert pair.counted_half is pair.in_half


def test_is_cross_currency_only_when_currencies_differ() -> None:
    """Check: same currency is False, different currencies is True."""
    assert not make_pair(
        make_half("p1", -5000), make_half("p2", 5000)
    ).is_cross_currency
    usd_out = make_half("p1", -5000, "USD")
    assert make_pair(usd_out, make_half("p2", 4300, "EUR")).is_cross_currency


@pytest.mark.parametrize(
    ("sender", "receiver", "expected"),
    [
        ("p1", "p2", True),
        ("p2", "p1", True),
        ("p1", "p1", False),
        ("p2", "p2", False),
        ("p1+p2", "p2", False),
        ("p1", "p1+p2", False),
    ],
)
def test_is_person_to_person(sender: str, receiver: str, expected: bool) -> None:
    """Check: only p1-to-p2 and p2-to-p1 count as person to person."""
    pair = make_pair(make_half(sender, -5000), make_half(receiver, 5000))
    assert pair.is_person_to_person(TWO) is expected


# --- Cross-checks over many pairs, ranges and currencies ---------------------------


@pytest.fixture
def busy_household(
    connection, kira, lennox, kira_brokerage, make_typed_account
) -> None:
    """Invented spending and income plus five confirmed p1/p2 pairs over two years.

    The pairs: same currency, crossing New Year, a brokerage half, a
    cross-currency bank pair, and one with no exchange rate at all.
    """
    store_rates(
        connection,
        {
            (day, "USD"): 1_150_000
            for day in ("2025-03-05", "2025-07-01", "2025-12-30", "2026-02-10")
        },
    )
    p2_euro = make_typed_account("L Euro", "p2", "checking", "EUR")
    p1_nzd = make_typed_account("K NZ", "p1", "checking", "NZD")
    p2_nzd = make_typed_account("L NZ", "p2", "checking", "NZD")

    # Ordinary spending and income, some personal, in both years.
    add(connection, kira, datetime.date(2025, 3, 2), -12345)
    add(connection, lennox, datetime.date(2025, 3, 20), -6789)
    add(connection, kira, datetime.date(2025, 9, 9), 250000, "salary")
    personal = add(connection, lennox, datetime.date(2026, 1, 15), -4321)
    store_mark(connection, personal, None, "personal")
    add(connection, kira, datetime.date(2026, 2, 2), -999)

    make_transfer(connection, kira, lennox, datetime.date(2025, 3, 5), 50000)
    make_transfer(
        connection, lennox, kira, datetime.date(2025, 12, 30), 12000, days_later=3
    )
    make_transfer(connection, p1_nzd, p2_nzd, datetime.date(2025, 6, 10), 7777, "NZD")

    # A brokerage wire out, and a euro credit in the next day.
    activity_id = add_brokerage_row(
        connection, kira_brokerage, "2026-02-10", "Wire Sent", -100000
    )
    in_brokerage = records.add_transaction(
        connection, p2_euro, datetime.date(2026, 2, 11), 87050, "EUR", "CREDIT"
    )
    transfers.choose_pair(
        connection,
        transfers.CandidatePair(None, in_brokerage, out_activity_id=activity_id),
    )

    # A cross-currency bank pair: 2,000.00 USD out, 1,740.00 EUR in.
    out_id = add(connection, kira, datetime.date(2025, 7, 1), -200000, None)
    in_id = records.add_transaction(
        connection, p2_euro, datetime.date(2025, 7, 2), 174000, "EUR", "CREDIT"
    )
    transfers.choose_pair(connection, transfers.CandidatePair(out_id, in_id))


CROSS_CHECK_RANGES = {
    "a month": (datetime.date(2025, 3, 1), datetime.date(2025, 3, 31)),
    "a year": (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31)),
    "across New Year": (datetime.date(2025, 12, 1), datetime.date(2026, 1, 31)),
    "all dates": (datetime.date(2000, 1, 1), datetime.date(2030, 12, 31)),
}


@pytest.mark.parametrize("currency", ["USD", "EUR"])
@pytest.mark.parametrize("range_name", list(CROSS_CHECK_RANGES))
def test_paid_totals_always_add_up_to_spending(
    connection, busy_household, range_name: str, currency: str
) -> None:
    """Check: p1 paid + p2 paid equals what p1 and p2 spent, to the cent."""
    start, end = CROSS_CHECK_RANGES[range_name]
    filters = Filters(start, end, currency=currency)
    figures = totals(connection, filters)

    paid = figures["p1"]["paid_cents"] + figures["p2"]["paid_cents"]
    spending = sum(figures[person]["spent_cents"] for person in ("p1", "p2"))
    assert paid == spending


@pytest.mark.parametrize("currency", ["USD", "EUR"])
@pytest.mark.parametrize("range_name", list(CROSS_CHECK_RANGES))
def test_the_paid_gap_moves_by_twice_the_net_amount_sent(
    connection, busy_household, range_name: str, currency: str
) -> None:
    """Check: (p1 paid - p2 paid) minus the same without transfers is 2 x net sent.

    "Without transfers" is what each person spent. The net amount sent p1 to p2 is
    added up here from the list of transfers, independently of the totals.
    """
    start, end = CROSS_CHECK_RANGES[range_name]
    filters = Filters(start, end, currency=currency)
    figures = totals(connection, filters)
    listed = queries.get_person_transfers(connection, filters)

    net_sent_by_p1 = 0
    for line in listed.to_dict("records"):
        if pd.isna(line["reporting_amount_cents"]):
            continue
        sign = 1 if line["from_person"] == "p1" else -1
        net_sent_by_p1 += sign * int(line["reporting_amount_cents"])

    def spending_only(person: str) -> int:
        return figures[person]["spent_cents"]

    gap_with = figures["p1"]["paid_cents"] - figures["p2"]["paid_cents"]
    gap_without = spending_only("p1") - spending_only("p2")
    assert gap_with - gap_without == 2 * net_sent_by_p1


def test_the_busy_household_really_has_the_pairs_it_claims(
    connection, busy_household
) -> None:
    """Check: the fixture holds five confirmed pairs, one of them with no rate."""
    assert len(queries.read_confirmed_pairs(connection)) == 5
    everything = Filters(datetime.date(2000, 1, 1), datetime.date(2030, 12, 31))
    listed = queries.get_person_transfers(connection, everything)
    assert len(listed) == 5
    assert listed["reporting_amount_cents"].isna().sum() == 1


# --- Uncategorized money into checking -----------------------------------------

UNCATEGORIZED_INCOME_COLUMNS = [
    "person",
    "row_count",
    "amount_cents",
    "currency",
    "rows_left_out",
]


def test_three_uncategorized_deposits_are_counted_for_p2(
    connection, lennox, kira
) -> None:
    """3 rows of 1,000.00 on an L checking account are 3 rows / 300000."""
    for day in (JAN, FEB, MAR):
        add(connection, lennox, day, 100000, category=None)
    frame = queries.get_uncategorized_income(connection, YEAR)
    assert list(frame.columns) == UNCATEGORIZED_INCOME_COLUMNS
    assert frame.to_dict("records") == [
        {
            "person": "p2",
            "row_count": 3,
            "amount_cents": 300000,
            "currency": "USD",
            "rows_left_out": 0,
        }
    ]


def test_each_person_gets_their_own_line_and_p1_comes_first(
    connection, lennox, kira
) -> None:
    """Lines are per person, p1 before p2."""
    add(connection, lennox, JAN, 5000, category=None)
    add(connection, kira, JAN, 2500, category=None)
    frame = queries.get_uncategorized_income(connection, YEAR)
    assert frame["person"].tolist() == ["p1", "p2"]
    assert frame["amount_cents"].tolist() == [2500, 5000]


def test_only_uncategorized_checking_income_is_counted(
    connection, lennox, make_typed_account
) -> None:
    """Categorized, refund, transfer, savings and card rows are not counted."""
    savings = make_typed_account("L Savings", "p2", "savings")
    card = make_typed_account("L Card", "p2", "credit_card")
    other = make_typed_account("L Other Checking", "p2", "checking")

    add(connection, lennox, JAN, 1000, category="salary")  # has a category
    refund = add(connection, lennox, JAN, 2000, category=None)
    records.set_money_in_kind(connection, refund, "refund")  # a refund
    add(connection, savings, JAN, 3000, category=None)  # savings
    add(connection, card, JAN, 4000, category=None)  # card (a refund by default)
    add(connection, lennox, JAN, -5000, category=None)  # money out
    pair_out = add(connection, other, JAN, -6000, category=None)
    pair_in = add(connection, lennox, JAN, 6000, category=None)
    transfers.choose_pair(connection, transfers.CandidatePair(pair_out, pair_in))
    assert queries.get_uncategorized_income(connection, YEAR).empty


def test_dates_outside_the_filter_are_not_counted(connection, lennox) -> None:
    """Only rows in the chosen dates count."""
    add(connection, lennox, datetime.date(2024, 12, 31), 1000, category=None)
    add(connection, lennox, JAN, 700, category=None)
    frame = queries.get_uncategorized_income(connection, YEAR)
    assert frame["amount_cents"].tolist() == [700]


def test_no_such_rows_gives_an_empty_table_with_columns(connection, lennox) -> None:
    """No rows, no warning, and the columns are still there."""
    frame = queries.get_uncategorized_income(connection, YEAR)
    assert frame.empty
    assert list(frame.columns) == UNCATEGORIZED_INCOME_COLUMNS


def test_a_row_with_no_rate_is_counted_but_adds_no_money(
    connection, lennox, make_typed_account
) -> None:
    """A foreign row without an exchange rate counts as left out."""
    euro = make_typed_account("L Euro", "p2", "checking", currency="EUR")
    add(connection, euro, JAN, 9000, category=None, currency="EUR")
    frame = queries.get_uncategorized_income(connection, YEAR)
    assert frame.to_dict("records")[0]["row_count"] == 1
    assert frame.to_dict("records")[0]["amount_cents"] == 0
    assert frame.to_dict("records")[0]["rows_left_out"] == 1


def test_person_totals_are_unchanged_by_the_warning(connection, lennox) -> None:
    """The uncategorized rows still count as income, nothing moves."""
    add(connection, lennox, JAN, 100000, category=None)
    totals = queries.get_person_totals(connection, YEAR)
    p2_line = totals[totals["person"] == "p2"].iloc[0]
    assert p2_line["earned_cents"] == 100000


# --- Who paid --------------------------------------------------------------------


def who_paid(
    connection: sqlite3.Connection, filters: Filters = YEAR
) -> queries.WhoPaid:
    """Helper: the figures, checked against the two other places that total them."""
    found = queries.get_who_paid(connection, filters)
    monthly = queries.get_monthly_figures(connection, filters)
    spent = {row.month: int(row.spent_cents) for row in monthly.itertuples()}
    for month in found.months:
        total = sum(found.cents[payer][month] for payer in found.payers)
        assert total == spent.get(month, 0)
    figures = totals(connection, filters)
    for person in people.read_household(connection).person_ids:
        assert sum(found.cents[person].values()) == figures[person]["paid_cents"]
    return found


def month_of(found: queries.WhoPaid, month: str) -> list[int]:
    """Helper: one month's amounts, in the order of the payers."""
    return [found.cents[payer][month] for payer in found.payers]


def test_who_paid_lists_every_month_and_follows_funded_by(
    connection, kira, lennox
) -> None:
    """Check: each person's spending, month by month."""
    add(connection, kira, JAN, -1000)
    add(connection, lennox, FEB, -700)
    funded = add(connection, kira, MAR, -250)
    records.save_correction(connection, funded, None, "funded_by", "p2")
    add(connection, kira, FEB, 5000, "salary")

    found = who_paid(connection)

    assert found.payers == ["p1", "p2"]
    assert len(found.months) == 12
    assert month_of(found, "2025-01") == [1000, 0]
    assert month_of(found, "2025-02") == [0, 700]
    assert month_of(found, "2025-03") == [0, 250]
    assert found.moves == []


def test_shared_money_has_its_own_payer_only_when_there_is_some(
    connection, kira
) -> None:
    """Check: shared money has its own payer only when there is some."""
    joint = add(connection, kira, JAN, -7000)
    records.set_override(connection, joint, category="food", paid_by="p1+p2")
    found = who_paid(connection)
    assert found.payers == ["p1", "p2", "p1+p2"]
    assert month_of(found, "2025-01") == [0, 0, 7000]


def test_who_paid_moves_transfers_both_ways(connection, kira, lennox) -> None:
    """Check: up for the sender, down for the receiver, both listed."""
    add(connection, kira, JAN, -1000)
    make_transfer(connection, kira, lennox, JAN, 50000)
    make_transfer(connection, lennox, kira, JAN, 1001)

    found = who_paid(connection)

    assert month_of(found, "2025-01") == [1000 + 50000 - 1001, 1001 - 50000]
    assert found.moves == [
        queries.Move("2025-01", "p1", "p2", 50000),
        queries.Move("2025-01", "p2", "p1", 1001),
    ]


def test_a_month_with_only_a_transfer_is_not_empty(connection, kira, lennox) -> None:
    """Check: one amount above zero, one as far below; the total is zero."""
    make_transfer(connection, kira, lennox, MAR, 5000)
    assert month_of(who_paid(connection), "2025-03") == [5000, -5000]


def test_who_paid_with_two_currencies_and_no_rate(
    connection, make_typed_account
) -> None:
    """Check: odd cents cancel; a transfer without a rate moves nothing."""
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    store_rates(
        connection, {("2025-01-10", "USD"): 1_080_000, ("2025-01-10", "NZD"): 1_800_000}
    )
    make_transfer(connection, nzd_p1, nzd_p2, JAN, 10001, "NZD")
    assert month_of(who_paid(connection), "2025-01") == [6001, -6001]

    connection.execute("DELETE FROM fx_rates")
    found = who_paid(connection)
    assert month_of(found, "2025-01") == [0, 0]
    assert found.rows_left_out == 1


def test_who_paid_over_new_year(connection, kira, lennox) -> None:
    """Check: the pair belongs to the month of its money-out half."""
    make_transfer(connection, kira, lennox, datetime.date(2025, 12, 31), 3000)
    assert month_of(who_paid(connection), "2025-12") == [3000, -3000]
    assert who_paid(connection, Filters.for_year(2026)).months == []


def test_who_paid_takes_the_brokerage_pair_from_the_bank_row(
    connection, usd_wire_to_euro_account
) -> None:
    """Check: only the bank half's amount moves."""
    assert month_of(who_paid(connection), "2025-01") == [100108, -100108]


def test_a_shared_account_pair_moves_nothing(
    connection, kira, make_typed_account
) -> None:
    """Check: a transfer to a shared account is not between two people."""
    joint = make_typed_account("Joint", "p1+p2", "checking")
    make_transfer(connection, kira, joint, JAN, 5000)
    assert who_paid(connection).months == []


def test_an_undone_transfer_moves_nothing(connection, kira, lennox) -> None:
    """Check: rejecting the pair takes the move away."""
    make_transfer(connection, kira, lennox, JAN, 5000)
    pair_id = next(iter(queries.read_confirmed_pairs(connection)))
    transfers.reject_pair(connection, pair_id)
    found = who_paid(connection)
    assert found.moves == []
    assert month_of(found, "2025-01") == [5000, 0]


def test_who_paid_ignores_the_person_filter(connection, kira, lennox) -> None:
    """Check: the chart always shows everybody."""
    add(connection, kira, JAN, -100)
    add(connection, lennox, JAN, -200)
    only_p1 = dataclasses.replace(YEAR, person="p1")
    assert month_of(queries.get_who_paid(connection, only_p1), "2025-01") == [100, 200]


@pytest.mark.parametrize("refunds", queries.REFUND_CHOICES)
@pytest.mark.parametrize("currency", ["USD", "EUR"])
@pytest.mark.parametrize("range_name", list(CROSS_CHECK_RANGES))
def test_who_paid_agrees_with_the_totals(
    connection, busy_household, range_name: str, currency: str, refunds: str
) -> None:
    """Check: months and people, on a busy household."""
    start, end = CROSS_CHECK_RANGES[range_name]
    who_paid(connection, Filters(start, end, currency=currency, refunds=refunds))


# --- The list behind a dot -------------------------------------------------------


def dot(
    connection: sqlite3.Connection, payer: str, month: str = "2025-01"
) -> tuple[queries.SpendingSummary, list[tuple[int, str]]]:
    """Helper: the total and the (cents, note) rows behind one dot."""
    filters = with_target(people_target(payer, month))
    frame = queries.get_transactions(connection, filters)
    listed = [(int(row.amount_cents), row.paid_note) for row in frame.itertuples()]
    return queries.get_spending_summary(connection, filters), listed


def paid(summary: queries.SpendingSummary) -> int:
    """Helper: what the dot shows."""
    return summary.spent_cents + summary.sent_cents - summary.received_cents


def test_the_list_behind_a_dot_has_sent_and_received_transfers(
    connection, kira, lennox
) -> None:
    """Check: sender, receiver, both ways; the receiver's dot is below zero."""
    add(connection, kira, JAN, -800)
    add(connection, lennox, JAN, -600)
    make_transfer(connection, kira, lennox, JAN, 1500)

    summary, listed = dot(connection, "p1")
    assert sorted(listed) == [(-1500, "sent:p2"), (-800, "")]
    assert (summary.spent_cents, summary.sent_cents) == (800, 1500)
    assert paid(summary) == 2300

    summary, listed = dot(connection, "p2")
    assert sorted(listed) == [(-1500, "received:p1"), (-600, "")]
    assert paid(summary) == -900

    make_transfer(connection, lennox, kira, JAN, 200)
    summary, _listed = dot(connection, "p1")
    assert (summary.sent_cents, summary.received_cents) == (1500, 200)
    assert paid(summary) == who_paid(connection).cents["p1"]["2025-01"]


def test_the_list_behind_a_dot_keeps_to_its_month(connection, kira, lennox) -> None:
    """Check: February's transfer is not in January's list."""
    make_transfer(connection, kira, lennox, FEB, 1500)
    assert dot(connection, "p1")[1] == []


def test_the_list_behind_the_shared_dot(connection, kira, lennox) -> None:
    """Check: shared spending, and never a transfer."""
    joint = add(connection, kira, JAN, -7000)
    records.set_override(connection, joint, category="food", paid_by="p1+p2")
    make_transfer(connection, kira, lennox, JAN, 1500)
    summary, listed = dot(connection, "p1+p2")
    assert listed == [(-7000, "")]
    assert paid(summary) == 7000


def test_an_ordinary_list_has_no_paid_note(connection, kira, lennox) -> None:
    """Check: only the list behind a dot names transfers."""
    make_transfer(connection, kira, lennox, JAN, 1500)
    assert set(queries.get_transactions(connection, YEAR)["paid_note"]) == {""}


@pytest.mark.parametrize("refunds", queries.REFUND_CHOICES)
@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_every_dot_of_the_busy_household_has_its_list(
    connection, busy_household, currency: str, refunds: str
) -> None:
    """Check: every payer and month."""
    # All dates, so that every kind of transfer in the household is met.
    start, end = CROSS_CHECK_RANGES["all dates"]
    filters = Filters(start, end, currency=currency, refunds=refunds)
    found = queries.get_who_paid(connection, filters)
    for payer in found.payers:
        for month in found.months:
            target = people_target(payer, month)
            summary = queries.get_spending_summary(
                connection, with_target(target, filters)
            )
            assert paid(summary) == found.cents[payer][month]


# --- The people come from the database --------------------------------------------


def test_money_there_and_back_of_every_kind_in_one_month(
    connection, kira, lennox, kira_brokerage, make_typed_account
) -> None:
    """Check: odd cents, a second currency, a broker, no rate, a shared account.

    `who_paid` itself checks that the payers add up to the spending of each month.
    """
    store_rates(
        connection, {("2025-01-10", "USD"): 1_080_000, ("2025-01-10", "NZD"): 1_800_000}
    )
    add(connection, kira, JAN, -1000)
    add(connection, lennox, JAN, -333)
    make_transfer(connection, kira, lennox, JAN, 50001)
    make_transfer(connection, lennox, kira, JAN, 1007)

    # 100.01 in New Zealand dollars is 60.01 in US dollars.
    nzd_p1 = make_typed_account("NZ K", "p1", "checking", "NZD")
    nzd_p2 = make_typed_account("NZ L", "p2", "checking", "NZD")
    make_transfer(connection, nzd_p2, nzd_p1, JAN, 10001, "NZD")
    # Nobody knows what this one is worth, so it moves nothing and is counted.
    chf_p1 = make_typed_account("CH K", "p1", "checking", "CHF")
    chf_p2 = make_typed_account("CH L", "p2", "checking", "CHF")
    make_transfer(connection, chf_p1, chf_p2, JAN, 777, "CHF")
    # Through a brokerage account of p1.
    activity_id = add_brokerage_row(
        connection, kira_brokerage, "2025-01-10", "Wire Sent", -2501
    )
    arrived = add(connection, lennox, JAN, 2501, None)
    transfers.choose_pair(
        connection, transfers.CandidatePair(None, arrived, out_activity_id=activity_id)
    )
    # Into a shared account: nobody can say whose part moved, so it does not count.
    joint = make_typed_account("Joint", "p1+p2", "checking")
    make_transfer(connection, kira, joint, JAN, 9999)

    found = who_paid(connection)

    sent, received = 50001 + 2501, 1007 + 6001
    assert month_of(found, "2025-01") == [
        1000 + sent - received,
        333 - sent + received,
    ]
    assert found.rows_left_out == 1


@pytest.fixture
def three_accounts(connection, make_typed_account) -> dict[str, int]:
    """A household of three with one checking account each."""
    start_people(connection, THREE_IDS)
    return {
        person: make_typed_account(f"{LETTERS[person]} Checking", person, "checking")
        for person in THREE_IDS
    }


def test_money_in_a_ring_among_three(connection, three_accounts) -> None:
    """Check: each is up by what they sent and down by what they received."""
    p1, p2, p3 = (three_accounts[person] for person in THREE_IDS)
    for account, cents in ((p1, 1000), (p2, 200), (p3, 30)):
        add(connection, account, JAN, -cents)
    make_transfer(connection, p1, p2, JAN, 5000)
    make_transfer(connection, p2, p3, JAN, 701)
    make_transfer(connection, p3, p1, JAN, 66)

    found = who_paid(connection)

    assert found.payers == ["p1", "p2", "p3"]
    assert month_of(found, "2025-01") == [
        1000 + 5000 - 66,
        200 + 701 - 5000,
        30 + 66 - 701,
    ]
    pairs = [(move.sender, move.receiver) for move in found.moves]
    assert pairs == [("p1", "p2"), ("p2", "p3"), ("p3", "p1")]
    figures = totals(connection)
    assert list(figures) == ["p1", "p2", "p3"]
    assert (figures["p3"]["sent_cents"], figures["p3"]["received_cents"]) == (66, 701)


def test_every_set_that_paid_has_its_own_line(connection, three_accounts) -> None:
    """Check: a pair among three and all three are two payers, after the people."""
    add_set(connection, "p1", "p2")
    for payer, cents in (("p1+p2+p3", 900), ("p1+p2", 500)):
        row = add(connection, three_accounts["p1"], JAN, -cents)
        records.set_override(connection, row, category="food", paid_by=payer)

    found = who_paid(connection)

    assert found.payers == ["p1", "p2", "p3", "p1+p2", "p1+p2+p3"]
    assert month_of(found, "2025-01") == [0, 0, 0, 500, 900]
    assert list(totals(connection)) == found.payers


def test_the_list_behind_a_dot_names_two_senders(connection, three_accounts) -> None:
    """Check: the people stand in their order, not in that of the letters."""
    make_transfer(connection, three_accounts["p3"], three_accounts["p1"], JAN, 100)
    make_transfer(connection, three_accounts["p2"], three_accounts["p1"], JAN, 200)
    summary, _listed = dot(connection, "p1")
    assert summary.received_from == ("p2", "p3")
    assert paid(summary) == -300 == who_paid(connection).cents["p1"]["2025-01"]


def test_a_household_of_one(connection, make_typed_account) -> None:
    """Check: one payer, nobody to send to, and no shared line."""
    start_people(connection, ("p1",))
    alone = make_typed_account("K Checking", "p1", "checking")
    add(connection, alone, JAN, -1234)
    found = who_paid(connection)
    assert found.payers == ["p1"]
    assert month_of(found, "2025-01") == [1234]
    assert list(totals(connection)) == ["p1"]


def test_a_refund_that_arrived_with_somebody_else(connection, kira, lennox) -> None:
    """Check: a linked refund counts for whoever paid the purchase.

     It arrived on p2's account, so 40.00 also counts as sent from p1 to p2 on that day.
    With the other choice it counts for whoever received it, and
     no money is moved between the two.
    """
    purchase = add(connection, kira, JAN, -10000)
    refund = add(connection, lennox, FEB, 4000)
    raw_refund_link(connection, (refund, None), (purchase, None))

    found = who_paid(connection)
    assert month_of(found, "2025-01") == [6000, 0]
    assert month_of(found, "2025-02") == [4000, -4000]

    arrival = dataclasses.replace(YEAR, refunds=queries.ON_ARRIVAL)
    found = who_paid(connection, arrival)
    assert month_of(found, "2025-01") == [10000, 0]
    assert month_of(found, "2025-02") == [0, -4000]
