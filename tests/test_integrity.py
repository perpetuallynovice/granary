"""Tests for find_split_mismatches (invented data only)."""

from conftest import raw_insert_piece

from finance.splits import (
    SplitMismatch,
    SplitPiece,
    find_split_mismatches,
    split_transaction,
)


def test_empty_database_has_no_mismatches(connection) -> None:
    """Check: empty database has no mismatches."""
    assert find_split_mismatches(connection) == []


def test_correct_splits_have_no_mismatches(connection, add_txn) -> None:
    """Check: correct splits have no mismatches."""
    expense = add_txn(-8417)
    income = add_txn(250000)
    foreign = add_txn(-1001, currency="USD")
    add_txn(-500)  # unsplit; must never be reported
    split_transaction(connection, expense, [SplitPiece(-5000), SplitPiece(-3417)])
    split_transaction(connection, income, [SplitPiece(240000), SplitPiece(10000)])
    split_transaction(connection, foreign, [SplitPiece(-1), SplitPiece(-1000)])
    assert find_split_mismatches(connection) == []


def test_damaged_record_reported(connection, add_txn) -> None:
    """Check: damaged record reported."""
    damaged = add_txn(-8417)
    raw_insert_piece(connection, damaged, 1, -5000)
    raw_insert_piece(connection, damaged, 2, -3415)
    assert find_split_mismatches(connection) == [
        SplitMismatch(damaged, -8417, -8415, -2)
    ]


def test_only_damaged_one_reported(connection, add_txn) -> None:
    """Check: only damaged one reported."""
    good = add_txn(-1000)
    damaged = add_txn(-8417)
    split_transaction(connection, good, [SplitPiece(-400), SplitPiece(-600)])
    raw_insert_piece(connection, damaged, 1, -5000)
    raw_insert_piece(connection, damaged, 2, -3415)
    reported = find_split_mismatches(connection)
    assert [item.transaction_id for item in reported] == [damaged]
