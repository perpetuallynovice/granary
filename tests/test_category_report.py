"""Tests for the category report (`finance/category_report.py`).

The report is only ever run here on invented databases in the test's own folder,
never on `data/finance.db`.
"""

import sqlite3
from pathlib import Path

import pytest
from conftest import TEST_DATE, seed_test_categories
from household import start_people

from finance import (
    category_changes,
    category_report,
    db,
    extra_categories,
    records,
    settings,
)


@pytest.fixture
def invented_file(tmp_path: Path) -> Path:
    """An invented database file with rows in two currencies, closed again."""
    path = tmp_path / "invented.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    seed_test_categories(connection)
    settings.set_refund_categories(connection, ["gifts"])
    account = records.add_account(connection, "SECRET CARD", "Test Bank", "p1", "USD")
    for cents, currency, category in (
        (-10001, "USD", "food"),
        (250000, "USD", "misc"),
        (1999, "USD", "gifts"),
        (-3050, "EUR", "food"),
        (-77700, "USD", "transfer"),
    ):
        row_id = records.add_transaction(
            connection, account, TEST_DATE, cents, currency, "SECRET SHOP"
        )
        records.save_correction(connection, row_id, None, "category", category)
    extra_categories.save_categories(connection, 1, None, "food", ["x"], True)
    connection.close()
    return path


def run(path: Path, *arguments: str) -> int:
    """Helper: run the command on an invented file."""
    return category_report.main(["--database", str(path), *arguments])


def change(path: Path, statement: str) -> None:
    """Helper: change the file by plain SQL, past every check of the app."""
    connection = sqlite3.connect(path)
    connection.execute(statement)
    connection.commit()
    connection.close()


def test_the_figures_and_three_good_checks(invented_file, capsys) -> None:
    """Check: a refund lowers spending, a transfer is in neither."""
    before = invented_file.read_bytes()
    assert run(invented_file) == 0
    output = capsys.readouterr().out
    month = TEST_DATE.isoformat()[:7]
    assert f"  {month}  income 0.00 EUR, spending 30.50 EUR\n" in output
    assert f"  {month}  income 2,500.00 USD, spending 80.02 USD\n" in output
    assert output.count(": OK\n") == 3
    assert "SECRET" not in output
    assert invented_file.read_bytes() == before


def test_a_rename_prints_the_same_report(invented_file, capsys) -> None:
    """Check: what somebody does by hand, the report before and after a rename."""
    run(invented_file)
    before = capsys.readouterr().out
    connection = db.connect(invented_file)
    category_changes.rename_category(connection, "food", "Eating")
    connection.close()
    run(invented_file)
    assert capsys.readouterr().out == before


def test_old_names_are_listed_and_fail_the_check(invented_file, capsys) -> None:
    """Check: a name that is no longer in the list, in a rule and as the default."""
    change(invented_file, "UPDATE overrides SET category = 'Old' WHERE category='misc'")
    change(invented_file, "UPDATE app_settings SET value = 'Older'")
    assert run(invented_file) == 1
    output = capsys.readouterr().out
    assert f"{category_report.UNLISTED_TITLE}: 2 (Old, Older)" in output

    assert run(invented_file, "--counts-only") == 1
    output = capsys.readouterr().out
    assert f"{category_report.UNLISTED_TITLE}: 2\n" in output


def test_counts_only_shows_no_amount_month_or_name(invented_file, capsys) -> None:
    """Check: the output that may be shared."""
    run(invented_file, "--counts-only")
    output = capsys.readouterr().out
    assert "Months with transactions: 1" in output
    for private in ("USD", "EUR", "2026", ".", "food", "SECRET"):
        assert private not in output


def test_the_other_checks_say_what_is_wrong() -> None:
    """Check: both sentences, with made-up results (the app cannot cause them)."""
    reading = category_report.Reading({}, 2, ["2026-03"], [])
    lines = category_report.report_lines(reading)
    assert not reading.is_good
    assert lines == [
        category_report.NO_ROWS_LINE,
        f"{category_report.TWICE_TITLE}: 2",
        f"{category_report.ADD_UP_TITLE}: 1 (2026-03)",
        f"{category_report.UNLISTED_TITLE}: OK",
    ]


def test_a_month_that_does_not_add_up_is_found(invented_file, monkeypatch) -> None:
    """Check: the second check really compares the two charts."""
    real = category_report.queries.get_spending_by_category

    def one_cent_more(connection: sqlite3.Connection, filters: object) -> object:
        frame = real(connection, filters)
        frame.loc[0, "spent_cents"] += 1
        return frame

    monkeypatch.setattr(
        category_report.queries, "get_spending_by_category", one_cent_more
    )
    assert run(invented_file) == 1


def test_a_missing_file_is_refused(tmp_path, capsys) -> None:
    """Check: a mistyped path makes no file, and the message says what to do."""
    missing = tmp_path / "missing.db"
    assert run(missing) == 1
    assert not missing.exists()
    assert "open the app once" in capsys.readouterr().err


def test_a_sync_during_the_report_does_not_disturb_it(
    invented_file, monkeypatch
) -> None:
    """Check: rows saved between two reads are not seen, so no false alarm."""
    real = category_report.queries.get_monthly_figures

    def sync_first(connection: sqlite3.Connection, filters: object) -> object:
        """Stand in for a bank sync that saves between the two reads."""
        change(
            invented_file, "UPDATE transactions SET amount_cents = amount_cents - 100"
        )
        return real(connection, filters)

    monkeypatch.setattr(category_report.queries, "get_monthly_figures", sync_first)
    connection = db.connect_read_only(invented_file)
    try:
        assert category_report.read(connection).wrong_months == []
    finally:
        connection.close()
