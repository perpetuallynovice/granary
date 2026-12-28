"""Tests for the match score and the pair list (invented data only).

Every line of the score table (`finance/duplicate_pairs.py`) is checked, then
the warning about a third identical charge.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import insert_cross_source_pair

from finance import duplicate_pairs, duplicates

MARK_SQL = (
    "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
    " found_at, status, status_changed_at) VALUES (?, ?, ?, ?, ?)"
)
FOUND = "2026-10-30T09:00:00"


def mark(
    connection: sqlite3.Connection,
    account_id: int,
    *,
    cents: int = -450,
    csv_date: str = "2026-10-01",
    sync_date: str = "2026-10-03",
    currency: str = "USD",
    status: str = duplicates.WAITING,
    found: str = FOUND,
) -> int:
    """Helper: a CSV row and a synced row joined by a mark; returns the mark."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, cents, csv_date, sync_date, currency
    )
    cursor = connection.execute(MARK_SQL, (synced_row, csv_row, found, status, found))
    return int(cursor.lastrowid)


def only_pair(connection: sqlite3.Connection) -> duplicate_pairs.Pair:
    """Helper: the single waiting pair."""
    (pair,) = duplicate_pairs.list_pairs(connection)
    return pair


def add_charge(
    connection: sqlite3.Connection,
    account_id: int,
    date: str,
    cents: int = -450,
    currency: str = "USD",
) -> int:
    """Helper: one more bank row (the possible third charge)."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, cents, date, "2025-01-01", currency
    )
    # The helper always makes two rows; only the first is wanted here.
    connection.execute(
        "DELETE FROM transactions WHERE transaction_id = ?", (synced_row,)
    )
    return csv_row


@pytest.mark.parametrize(
    ("days_apart", "score"),
    [(0, 100), (1, 95), (2, 90), (3, 85), (4, 80), (5, 80), (6, 75), (30, 75)],
)
def test_the_date_points(days_apart: int, score: int) -> None:
    """Check: 25, 20, 15, 10, 5, 5, then nothing."""
    assert duplicate_pairs.match_score(days_apart, "Shop", "Shop", False) == score


@pytest.mark.parametrize(
    "second_text", ["sample shop", "SAMPLESHOP", "Sample  Shop ", "sampleSHOP"]
)
def test_capitals_and_spacing_count_as_the_same_text(second_text: str) -> None:
    """Check: full text points."""
    assert duplicate_pairs.match_score(0, "SAMPLE SHOP", second_text, False) == 100


def test_different_wording_and_a_third_charge_lose_their_points() -> None:
    """Check: the lowest pair is 50."""
    assert duplicate_pairs.match_score(0, "SAMPLE SHOP", "SMPL SHP", False) == 85
    assert duplicate_pairs.match_score(0, "SAMPLE SHOP", "SAMPLE SHOP", True) == 90
    assert duplicate_pairs.match_score(9, "SAMPLE SHOP", "SMPL SHP", True) == 50


def test_the_csv_side_comes_first_and_says_it_is_counted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the pair's two sides, dates and highlights."""
    mark(connection, account_id)

    pair = only_pair(connection)

    assert pair.first.is_csv and not pair.second.is_csv
    assert (pair.first.left_out, pair.second.left_out) == (False, True)
    assert pair.first.txn_date == datetime.date(2026, 10, 1)
    assert pair.second.method_label == "SimpleFIN"
    assert pair.days_apart == 2
    assert pair.dates_differ
    assert pair.texts_differ
    assert pair.third_charge_date is None
    assert pair.score == 50 + 15 + 10
    assert (pair.amount_cents, pair.currency) == (-450, "USD")


def test_the_csv_side_comes_first_when_it_is_the_hidden_one(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a CSV row that arrived second is left out and still on the left."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-01"
    )
    connection.execute(MARK_SQL, (csv_row, synced_row, FOUND, "waiting", FOUND))

    pair = only_pair(connection)

    assert pair.first.is_csv and pair.first.left_out
    assert not pair.second.left_out
    assert not pair.dates_differ


def test_a_pair_with_no_csv_side_keeps_the_older_row_first(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: two bank services; each side names its own."""
    mark(connection, account_id)
    connection.execute(
        "UPDATE uploads SET method = 'enable_banking' WHERE method = 'csv'"
    )

    pair = only_pair(connection)

    assert pair.first.method_label == "Enable Banking"
    assert pair.second.method_label == "SimpleFIN"
    assert not pair.first.is_csv and not pair.second.is_csv


def test_a_pair_kept_both_leaves_neither_side_out(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: "kept both" counts the two rows."""
    mark(connection, account_id, status=duplicates.KEPT_BOTH)

    (pair,) = duplicate_pairs.list_pairs(connection, (duplicates.KEPT_BOTH,))

    assert not pair.first.left_out and not pair.second.left_out


def test_a_pair_more_than_5_days_apart_shows_the_real_number(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: matched on the booking day, so no date points."""
    mark(connection, account_id, sync_date="2026-10-09")

    pair = only_pair(connection)

    assert pair.days_apart == 8
    assert pair.score == 50 + 10


def test_a_euro_pair_stays_in_euros(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: nothing is converted."""
    mark(connection, account_id, currency="EUR")

    assert only_pair(connection).currency == "EUR"


@pytest.mark.parametrize("date", ["2026-09-26", "2026-10-02", "2026-10-08"])
def test_a_third_charge_within_5_days_of_either_row_warns(
    connection: sqlite3.Connection, account_id: int, date: str
) -> None:
    """Check: before, between and after, to the edge of the window."""
    mark(connection, account_id)
    add_charge(connection, account_id, date)

    pair = only_pair(connection)

    assert pair.third_charge_date == datetime.date.fromisoformat(date)
    assert pair.score == 50 + 15
    assert duplicate_pairs.without_warning([pair]) == []


def test_the_nearest_third_charge_is_the_one_named(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: two candidates, the closer date is shown."""
    mark(connection, account_id)
    add_charge(connection, account_id, "2026-10-08")
    add_charge(connection, account_id, "2026-10-04")

    assert only_pair(connection).third_charge_date == datetime.date(2026, 10, 4)


@pytest.mark.parametrize(
    ("date", "cents", "currency"),
    [
        ("2026-09-25", -450, "USD"),
        ("2026-10-09", -450, "USD"),
        ("2026-10-02", -451, "USD"),
        ("2026-10-02", 450, "USD"),
        ("2026-10-02", -450, "EUR"),
    ],
)
def test_a_different_charge_or_one_far_away_does_not_warn(
    connection: sqlite3.Connection,
    account_id: int,
    date: str,
    cents: int,
    currency: str,
) -> None:
    """Check: the date, the signed amount and the currency all have to fit."""
    mark(connection, account_id)
    add_charge(connection, account_id, date, cents, currency)

    pair = only_pair(connection)

    assert pair.third_charge_date is None
    assert duplicate_pairs.without_warning([pair]) == [pair]


def test_another_accounts_charge_does_not_warn(
    connection: sqlite3.Connection,
    account_id: int,
    make_account: Callable[[str], int],
) -> None:
    """Check: a third charge is on the same account."""
    mark(connection, account_id)
    add_charge(connection, make_account("capital_one_360_checking"), "2026-10-02")

    assert only_pair(connection).third_charge_date is None


def test_the_hidden_row_of_another_pair_is_not_a_third_charge(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: two real purchases in both sources warn only about counted rows."""
    mark(connection, account_id, csv_date="2026-10-01", sync_date="2026-10-01")
    mark(connection, account_id, csv_date="2026-10-02", sync_date="2026-10-02")

    newer, older = duplicate_pairs.list_pairs(connection)

    # Each sees the other pair's counted CSV row, never its hidden synced one.
    assert newer.third_charge_date == datetime.date(2026, 10, 1)
    assert older.third_charge_date == datetime.date(2026, 10, 2)


def test_pairs_are_listed_newest_found_first_across_states(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the decided list mixes confirmed and kept pairs by time found."""
    old = mark(
        connection,
        account_id,
        cents=-100,
        status=duplicates.KEPT_BOTH,
        found="2026-10-01T09:00:00",
    )
    new = mark(
        connection,
        account_id,
        cents=-200,
        status=duplicates.CONFIRMED,
        found="2026-10-02T09:00:00",
    )

    pairs = duplicate_pairs.list_pairs(
        connection, (duplicates.CONFIRMED, duplicates.KEPT_BOTH)
    )

    assert [pair.mark_id for pair in pairs] == [new, old]
    assert duplicate_pairs.list_pairs(connection) == []
