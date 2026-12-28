"""Tests for the one-time load of the starting category list and rules.

All files here are invented and written into pytest's temporary folder; the
real `data/categories.csv` and `data/merchant_policies.csv` are never read.
"""

import csv
import datetime
import sqlite3
from pathlib import Path

import pytest
from conftest import clear_categories

from finance import categories, category_load, db, records, rules
from finance.category_load import LoadError

CATEGORIES_HEADER = ["parent", "category", "meaning"]
RULES_HEADER = ["pattern", "category", "review", "note"]
DAY = datetime.date(2025, 6, 15)

CATEGORY_LINES = [
    ["Food", "Groceries", "supermarkets"],
    ["Food", "Eating Out", ""],
    ["Subscriptions", "Phone", "phone bills"],
    ["Subscriptions", "Digital", ""],
]
RULE_LINES = [
    ["SAFEWAY", "Groceries", "no", ""],
    ["SAFEWAY FUEL", "Groceries", "yes", "check this one"],
    ["SAMPLE MOBILE", "Phone", "no", "monthly"],
]


def write_csv(path: Path, header: list[str], lines: list[list[str]]) -> Path:
    """Helper: write an invented CSV file."""
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(lines)
    return path


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    """The two invented starting files."""
    return (
        write_csv(tmp_path / "categories.csv", CATEGORIES_HEADER, CATEGORY_LINES),
        write_csv(tmp_path / "rules.csv", RULES_HEADER, RULE_LINES),
    )


@pytest.fixture
def fresh(connection: sqlite3.Connection) -> sqlite3.Connection:
    """A database whose category list is empty, like a real one before the load."""
    clear_categories(connection)
    return connection


def stored_rules(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every rule as (pattern, category, needs_review, note)."""
    rows = connection.execute(
        "SELECT pattern, category, needs_review, note FROM rules ORDER BY pattern"
    )
    return [tuple(row) for row in rows]


def test_the_first_load_stores_categories_and_rules(fresh, files) -> None:
    """Check: every category and rule is stored with its group, flag, note."""
    summary = category_load.load_starting_data(fresh, *files)

    assert summary.first_load is True
    assert summary.categories_added == 4
    assert summary.rules_added == 3
    assert summary.refused == []
    rows = fresh.execute("SELECT * FROM categories ORDER BY name").fetchall()
    assert [tuple(row) for row in rows] == [
        ("Digital", "Subscriptions", None),
        ("Eating Out", "Food", None),
        ("Groceries", "Food", "supermarkets"),
        ("Phone", "Subscriptions", "phone bills"),
    ]
    assert stored_rules(fresh) == [
        ("SAFEWAY", "Groceries", 0, None),
        ("SAFEWAY FUEL", "Groceries", 1, "check this one"),
        ("SAMPLE MOBILE", "Phone", 0, "monthly"),
    ]


def test_a_rule_naming_an_unlisted_category_is_refused_but_the_rest_load(
    fresh, tmp_path, files
) -> None:
    """Check: the refusal names the file and line; other rules still load."""
    lines = [*RULE_LINES, ["BOATS R US", "Boating", "no", ""]]
    rules_file = write_csv(tmp_path / "bad_rules.csv", RULES_HEADER, lines)

    summary = category_load.load_starting_data(fresh, files[0], rules_file)

    assert summary.rules_added == 3
    assert len(summary.refused) == 1
    assert "bad_rules.csv" in summary.refused[0]
    assert "line 5" in summary.refused[0]
    assert "Boating" in summary.refused[0]


def test_review_other_than_yes_or_no_is_refused_per_line(fresh, tmp_path, files):
    """Check: a review value that is not yes or no refuses only that line."""
    lines = [["GOOD", "Groceries", "yes", ""], ["ODD", "Groceries", "maybe", ""]]
    rules_file = write_csv(tmp_path / "r.csv", RULES_HEADER, lines)

    summary = category_load.load_starting_data(fresh, files[0], rules_file)

    assert summary.rules_added == 1
    assert len(summary.refused) == 1
    assert "line 3" in summary.refused[0]
    assert "yes or no" in summary.refused[0]
    assert stored_rules(fresh) == [("GOOD", "Groceries", 1, None)]


def test_running_twice_adds_and_removes_nothing(fresh, files) -> None:
    """Check: the second run changes nothing."""
    category_load.load_starting_data(fresh, *files)
    before = (
        [tuple(r) for r in fresh.execute("SELECT * FROM categories")],
        stored_rules(fresh),
    )

    second = category_load.load_starting_data(fresh, *files)

    assert second.first_load is False
    assert (second.categories_added, second.rules_added) == (0, 0)
    assert (second.old_rules_removed, second.income_categories_added) == (0, 0)
    after = (
        [tuple(r) for r in fresh.execute("SELECT * FROM categories")],
        stored_rules(fresh),
    )
    assert after == before


def test_edits_made_in_the_app_are_kept_by_a_second_run(fresh, files) -> None:
    """Check: a moved group and a toggled review flag survive a reload."""
    category_load.load_starting_data(fresh, *files)
    categories.set_group(fresh, "Groceries", "Moved Group")
    rule_id = fresh.execute(
        "SELECT rule_id FROM rules WHERE pattern = 'SAFEWAY'"
    ).fetchone()[0]
    rules.set_rule_review(fresh, rule_id, True)

    category_load.load_starting_data(fresh, *files)

    group = fresh.execute(
        "SELECT group_name FROM categories WHERE name = 'Groceries'"
    ).fetchone()[0]
    assert group == "Moved Group"
    assert ("SAFEWAY", "Groceries", 1, None) in stored_rules(fresh)


def test_the_first_load_removes_old_spending_rules_but_keeps_transfer_and_income(
    fresh, files
) -> None:
    """Check: old spending rules go; old `transfer` and income rules stay."""
    account = records.add_account(fresh, "Chk", "Test Bank", "p1", "USD")
    pay = records.add_transaction(fresh, account, DAY, 500000, "USD", "ACME PAYROLL")
    records.set_override(fresh, pay, category="oldsalary")
    fresh.execute("INSERT INTO rules (pattern, category) VALUES ('VENMO', 'transfer')")
    fresh.execute("INSERT INTO rules (pattern, category) VALUES ('ACME', 'oldsalary')")
    fresh.execute("INSERT INTO rules (pattern, category) VALUES ('OLDSHOP', 'oldfood')")

    summary = category_load.load_starting_data(fresh, *files)

    assert summary.old_rules_removed == 1
    assert summary.old_rules_kept == 2
    patterns = {row[0] for row in stored_rules(fresh)}
    assert {"VENMO", "ACME"} <= patterns
    assert "OLDSHOP" not in patterns


def test_income_categories_in_use_are_added_under_income(fresh, files) -> None:
    """Check: an income category in use joins the list under Income."""
    account = records.add_account(fresh, "Chk", "Test Bank", "p1", "USD")
    pay = records.add_transaction(fresh, account, DAY, 500000, "USD", "ACME PAYROLL")
    records.set_override(fresh, pay, category="salary")
    # A spending row's category is not an income category.
    shop = records.add_transaction(fresh, account, DAY, -500, "USD", "SHOP")
    records.set_override(fresh, shop, category="oldfood")

    summary = category_load.load_starting_data(fresh, *files)

    assert summary.income_categories_added == 1
    group = fresh.execute(
        "SELECT group_name FROM categories WHERE name = 'salary'"
    ).fetchone()[0]
    assert group == categories.INCOME_GROUP
    assert not categories.is_listed(fresh, "oldfood")


def test_a_missing_file_changes_nothing(fresh, tmp_path, files) -> None:
    """Check: a missing file raises LoadError before anything is written."""
    with pytest.raises(LoadError, match="missing.csv"):
        category_load.load_starting_data(fresh, files[0], tmp_path / "missing.csv")
    assert categories.category_names(fresh) == set()
    assert stored_rules(fresh) == []


def test_a_wrong_header_changes_nothing(fresh, tmp_path, files) -> None:
    """Check: a file with the wrong header raises LoadError and stores nothing."""
    bad = write_csv(tmp_path / "bad.csv", ["a", "b", "c"], [["1", "2", "3"]])
    with pytest.raises(LoadError, match="header"):
        category_load.load_starting_data(fresh, bad, files[1])
    with pytest.raises(LoadError, match="header"):
        category_load.load_starting_data(fresh, files[0], bad)
    assert categories.category_names(fresh) == set()


def test_the_load_refreshes_the_monthly_findings(fresh, files) -> None:
    """Check: monthly charges are found after the load."""
    account = records.add_account(fresh, "Chk", "Test Bank", "p1", "USD")
    when = datetime.date(2025, 1, 5)
    for _ in range(4):
        records.add_transaction(fresh, account, when, -999, "USD", "STREAMCO PLUS")
        when += datetime.timedelta(days=30)

    category_load.load_starting_data(fresh, *files)

    assert fresh.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0] == 4


def test_main_loads_into_the_given_database_and_prints_a_summary(
    tmp_path, files, capsys
) -> None:
    """Check: `main` returns 0, creates the schema, and prints the summary."""
    database_path = tmp_path / "load.db"

    exit_code = category_load.main(
        ["--database", str(database_path), str(files[0]), str(files[1])]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "Categories added: 4" in output
    assert "Rules added: 3" in output
    connection = db.connect(database_path)
    assert connection.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 4
    connection.close()


def test_main_reports_a_bad_file_and_returns_one(tmp_path, files, capsys) -> None:
    """Check: a missing file gives a clear message and exit code 1."""
    exit_code = category_load.main(
        ["--database", str(tmp_path / "x.db"), str(files[0]), str(tmp_path / "no.csv")]
    )
    assert exit_code == 1
    assert "no.csv" in capsys.readouterr().err
