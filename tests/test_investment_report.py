"""Tests for the report of the Investments figures (`finance/investment_report.py`).

It is only ever run here on invented databases in the test's own folder.
"""

import datetime
import re
from pathlib import Path

import pytest
from household import start_people
from investment_stand_in import add_brokerage, load_file, save_day, type_value

from finance import db, investment_report

TODAY = datetime.date(2026, 12, 25)
FUNDS = [
    ("AAA1", "Invented Index Fund", 400_000, 300_000),
    ("BBB1", "Invented Bond Fund", 100_000, None),
]
ROWS = [
    ("2026-01-05", "Bank Interest", "", "", "$1.00"),
    ("2026-02-02", "Funds Received", "", "", "$1,500.00"),
    ("2026-05-04", "Invented Action", "", "", "$5.00"),
]


@pytest.fixture
def invented_file(tmp_path: Path) -> Path:
    """An invented database file with two brokerage accounts, closed again."""
    path = tmp_path / "invented.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    first = add_brokerage(connection)
    type_value(connection, first, "2026-01-15", 300_000)
    save_day(connection, first, "2026-04-01", 480_000, FUNDS)
    save_day(connection, first, "2026-12-24", 500_000, FUNDS)
    load_file(connection, first, ROWS, runs_through="2026-12-24")
    add_brokerage(connection, "K Roth", is_long_term=True)
    connection.close()
    return path


def test_the_full_report(invented_file: Path) -> None:
    """Every figure of the page, with cents, for both accounts."""
    text = "\n".join(investment_report.report_lines(invented_file, TODAY))

    assert "What the money is for: $5,000.00\n    Not divided yet: $5,000.00" in text
    assert "2026-12-24  $5,000.00  saved" in text
    assert "2026-01-15  $3,000.00  typed" in text
    assert "Money added: $1,500.00" in text
    assert "Market movement: $300.00" in text
    assert "Not sorted, 2026-04-01 to 2026-12-24: $200.00" in text
    assert "Invented Action" in text
    assert "Schwab files: 2026-01-05 to 2026-12-24" in text
    assert "Holdings: 2, without a cost: 1" in text
    assert "K Roth\n  What the money is for: no value yet" in text


def test_counts_only_prints_no_name_amount_or_date(invented_file: Path) -> None:
    """The output can be shared."""
    lines = investment_report.report_lines(invented_file, TODAY, counts_only=True)
    text = "\n".join(lines)

    assert lines[0] == (
        "account 1: known values 3 (typed 1, sign not proven 0); stretches not sorted"
        " 1; stretches in no file 0; holdings 2, without a cost 1, not marked 0"
    )
    for secret in ("p1 ", "Roth", "Brokerage", "Invented", "AAA1", "$", "2026", ".00"):
        assert secret not in text
    assert not re.search(r"\d{3,}", text)


def test_the_database_is_not_changed(invented_file: Path) -> None:
    """It opens the file read-only."""
    before = invented_file.read_bytes()
    assert investment_report.main(["--database", str(invented_file)]) == 0
    assert invented_file.read_bytes() == before


def test_a_missing_file_is_an_error_not_a_new_file(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """A mistyped path creates nothing."""
    path = tmp_path / "missing.db"
    assert investment_report.main(["--database", str(path)]) == 1
    assert "Could not read the database" in capsys.readouterr().err
    assert not path.exists()


def test_a_database_without_accounts(tmp_path: Path) -> None:
    """The report says there is nothing."""
    path = tmp_path / "empty.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    connection.close()
    assert investment_report.report_lines(path, TODAY) == [
        investment_report.NO_ACCOUNTS
    ]


def test_every_unproven_amount_is_marked(tmp_path: Path) -> None:
    """The parts and what is not sorted carry the mark too."""
    path = tmp_path / "unproven.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-20", 1_000)
    save_day(connection, account_id, "2026-12-24", -500)
    connection.close()

    text = "\n".join(investment_report.report_lines(path, TODAY))

    mark = investment_report.NOT_PROVEN
    assert f"Not divided yet: -$5.00{mark}" in text.replace("\u2212", "-")
    assert f"2026-12-20 to 2026-12-24: -$15.00{mark}" in text.replace("\u2212", "-")


def test_the_reasons_for_missing_figures(tmp_path: Path) -> None:
    """A missing rate and a file without a complete day are not called "none"."""
    path = tmp_path / "reasons.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    depot = add_brokerage(connection, "L Depot", "p2", "EUR")
    save_day(connection, depot, "2026-12-23", 90, FUNDS, currency="EUR")
    load_file(connection, depot, ROWS, runs_through="2026-12-24")
    fresh = add_brokerage(connection)
    row = ("2026-12-25", "Bank Interest", "", "", "$1.00")
    load_file(connection, fresh, [row], loaded="2026-12-25")
    # No rate either, but its file is not the reason.
    second = add_brokerage(connection, "L Depot 2", "p2", "EUR")
    save_day(connection, second, "2026-12-23", 90, currency="EUR")
    deposit = ("2026-12-25", "Funds Received", "", "", "$1.00")
    load_file(connection, second, [deposit], loaded="2026-12-25")
    mixed = add_brokerage(connection, "K Roth")
    save_day(connection, mixed, "2026-12-23", 90, FUNDS, fund_currency="EUR")
    connection.close()

    lines = investment_report.report_lines(path, TODAY)

    no_rate = investment_report.NO_RATE
    start = lines.index("L Depot")
    assert lines[start + 1 : start + 6] == [
        f"  What the money is for: {no_rate}",
        f"  Known values: {no_rate}",
        f"  Added or grown: {no_rate}",
        f"  Schwab files: {no_rate}",
        f"  Holdings: {no_rate}",
    ]
    no_day = "  Schwab files: loaded, but no complete day known yet"
    assert lines[lines.index("K Brokerage") + 4] == no_day
    assert lines[lines.index("L Depot 2") + 4] == no_day
    assert f"  Holdings: {investment_report.OTHER_CURRENCY}" in lines
    assert lines[-1] == "Accounts left out, no exchange rate: 2"
