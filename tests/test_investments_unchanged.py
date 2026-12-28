"""Tests that a passed sign check takes one star away and moves no figure.

A star marks a balance whose sign is not proven yet. All data is invented.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
from household import IDS
from sample_totals import AS_OF

from finance import balance_report, db, queries, sample_data, sample_redesign

# Far enough back to reach the oldest typed value of the sample.
DAYS_OF_BARS = 420


@pytest.fixture(scope="module")
def household(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole sample household, shared by the tests that only read it."""
    connection = db.connect(tmp_path_factory.mktemp("unchanged") / "sample.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    return connection


def account_total_bars(connection: sqlite3.Connection, size: str) -> dict:
    """Helper: every bar of Account Totals as plain lists.

    Returns:
        `{day: {"total": cents, account name: [cents, is an estimate, is proven]}}`.
    """
    start = AS_OF - datetime.timedelta(days=DAYS_OF_BARS)
    found = queries.get_account_totals(connection, start, AS_OF, size, True, AS_OF)
    names = {one.account_id: one.name for one in found.accounts}
    bars = {}
    for bar in found.bars:
        pieces = {
            names[piece.account_id]: [piece.cents, piece.is_estimate, piece.is_proven]
            for piece in bar.pieces
        }
        bars[bar.day.isoformat()] = {"total": bar.total_cents, **pieces}
    return bars


# --- Which stars go --------------------------------------------------------------


@pytest.fixture
def copy_file(tmp_path: Path) -> Path:
    """Where the copy is kept; the report opens the file by itself."""
    return tmp_path / "copy.db"


@pytest.fixture
def household_with_a_check(copy_file: Path) -> sqlite3.Connection:
    """The sample, in which K Savings waited on Nov 30 and has passed since."""
    connection = db.connect(copy_file)
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    # The app never changes a saved balance, and a trigger (a rule inside the database)
    # makes sure of it. Only this throwaway copy goes without that rule.
    connection.execute("DROP TRIGGER balance_snapshots_are_read_only")
    changed = connection.execute(
        "UPDATE balance_snapshots SET signs_proven = 0 WHERE as_of_date = '2026-11-30'"
        " AND account_id ="
        " (SELECT account_id FROM accounts WHERE name = 'K Savings')"
    )
    assert changed.rowcount == 1
    # The sample links its accounts after its last balance. Link this one long ago.
    connection.execute(
        "UPDATE account_links SET linked_at = '2025-01-01T00:00:00+00:00' WHERE"
        " account_id = (SELECT account_id FROM accounts WHERE name = 'K Savings')"
    )
    connection.commit()
    return connection


def starred_in_the_report(copy_file: Path) -> set[str]:
    """Give the accounts that have a star anywhere in `finance.balance_report`."""
    starred, title = set(), ""
    for line in balance_report.report_lines(copy_file):
        if line and not line.startswith(" "):
            title = line.split(" (")[0]
        elif "sign not proven" in line:
            starred.add(title)
    return starred


def starred_past_balances(connection: sqlite3.Connection) -> set[str]:
    """Give the accounts that have a star under Past balances."""
    names = dict(connection.execute("SELECT account_id, name FROM accounts").fetchall())
    return {
        names[account_id]
        for account_id, history in queries.get_account_histories(connection).items()
        if any(not one.signs_proven for one in queries.month_end_balances(history))
    }


def test_only_the_star_of_the_passed_check_goes(
    household: sqlite3.Connection,
    household_with_a_check: sqlite3.Connection,
    copy_file: Path,
) -> None:
    """On Overview, under Past balances and in the report. No amount moves."""
    expected = account_total_bars(household, "week")
    assert len(expected) > 10

    assert account_total_bars(household_with_a_check, "week") == expected
    assert starred_past_balances(household_with_a_check) == {"L Card"}
    assert starred_in_the_report(copy_file) == {"L Card"}


def test_without_a_later_check_the_star_stays(
    household_with_a_check: sqlite3.Connection, copy_file: Path
) -> None:
    """Refused since, the same balance has its star again."""
    connection = household_with_a_check
    connection.execute(
        "UPDATE account_links SET sign_status = 'refused' WHERE"
        " account_id = (SELECT account_id FROM accounts WHERE name = 'K Savings')"
    )
    connection.commit()

    bars = account_total_bars(connection, "month")

    assert not bars["2026-11-30"]["K Savings"][2]
    assert starred_past_balances(connection) == {"K Savings", "L Card"}
    assert starred_in_the_report(copy_file) == {"K Savings", "L Card"}
