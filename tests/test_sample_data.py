"""Tests for the invented sample household.

Every expected figure below was worked out by hand from the tables in
`finance/sample_data.py`, in whole cents. If a test disagrees with the
code, find out which is wrong by hand before changing either.
"""

import dataclasses
import datetime
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import pytest
from conftest import clear_categories
from household import IDS

from finance import (
    category_jobs,
    db,
    items,
    manual_entries,
    queries,
    records,
    sample_data,
    splits,
    transfers,
)
from finance.queries import EVERYONE, Filters

TODAY = datetime.date(2026, 10, 30)
YEAR_2025 = Filters.for_year(2025)
YEAR_2026 = Filters.for_year(2026)
ALL_SAMPLE_DATES = Filters(datetime.date(2025, 1, 1), datetime.date(2026, 12, 31))
REPO_ROOT = Path(__file__).parent.parent
MAX_QUERY_SECONDS = 1

ALL_TABLES = [
    "accounts",
    "uploads",
    "transactions",
    "overrides",
    "rules",
    "transaction_splits",
    "investment_activity",
    "items",
    "item_links",
    "places",
    "stays",
    "transfer_pairs",
]


def spending(connection: sqlite3.Connection, filters: Filters) -> dict:
    """Helper: spending as {(currency, category): cents}."""
    frame = queries.get_spending_by_category(connection, filters)
    return {(r.currency, r.category): int(r.spent_cents) for r in frame.itertuples()}


def income(connection: sqlite3.Connection, filters: Filters) -> dict:
    """Helper: income as {(currency, source): cents}."""
    frame = queries.get_income_by_source(connection, filters)
    return {(r.currency, r.source): int(r.earned_cents) for r in frame.itertuples()}


def monthly(connection: sqlite3.Connection, filters: Filters, currency: str) -> dict:
    """Helper: monthly figures as {month: (spent, earned, saved)} for a currency."""
    frame = queries.get_monthly_figures(connection, filters)
    frame = frame[frame["currency"] == currency]
    return {
        r.month: (int(r.spent_cents), int(r.earned_cents), int(r.saved_cents))
        for r in frame.itertuples()
    }


def total(figures: dict, currency: str) -> int:
    """Helper: add up one currency of a spending or income dict."""
    return sum(cents for (code, _), cents in figures.items() if code == currency)


# --- Counts ------------------------------------------------------------------


def test_counts_and_summary(connection: sqlite3.Connection) -> None:
    """Check: the counts, by hand from the tables."""
    # The sample seeds its own category list, so start from an empty one.
    clear_categories(connection)
    summary = sample_data.create_sample_household(connection, IDS)
    assert summary == sample_data.SampleSummary(
        accounts=6,
        transactions=278,
        split_pieces=2,
        items=3,
        item_links=7,
        places=7,
        stays=9,
        airports=5,
        flights=4,
        flight_links=4,
        transfer_pairs=54,
    )


def test_counts_in_the_database(sample_connection: sqlite3.Connection) -> None:
    """Check: accounts, rows, overrides, years, and split integrity."""
    conn = sample_connection

    def count(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    accounts = queries.list_accounts(conn)
    assert list(zip(accounts["name"], accounts["account_type"], strict=True)) == [
        ("K Card", "credit_card"),
        ("K Checking", "checking"),
        ("K Savings", "savings"),
        ("L Card", "credit_card"),
        ("L Checking", "checking"),
        ("L NZ Account", "checking"),
    ]
    assert count("SELECT COUNT(*) FROM transactions") == 278
    assert count("SELECT COUNT(*) FROM transaction_splits") == 2
    assert count("SELECT COUNT(*) FROM v_effective_transactions") == 279
    # 18 monthly phone rows have no override now (a rule names their category).
    assert count("SELECT COUNT(*) FROM overrides") == 256
    assert count("SELECT COUNT(*) FROM overrides WHERE money_in_kind IS NOT NULL") == 1
    assert count("SELECT COUNT(*) FROM items") == 3
    assert count("SELECT COUNT(*) FROM item_links") == 7
    assert count("SELECT COUNT(*) FROM places") == 7
    assert count("SELECT COUNT(*) FROM stays") == 9
    assert count("SELECT COUNT(*) FROM omit_links") == 0
    assert count("SELECT COUNT(*) FROM category_map_settings") == 1
    assert queries.list_years(conn) == [2026, 2025, 2024]
    assert splits.find_split_mismatches(conn) == []


def test_refuses_a_database_with_data(connection: sqlite3.Connection) -> None:
    """Check: real and invented data are never mixed; nothing is written."""
    only_account = records.add_account(connection, "Real", "Bank", "p1", "USD")
    with pytest.raises(ValueError, match="never mix"):
        sample_data.create_sample_household(connection, IDS)
    assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1

    records.add_transaction(
        connection, only_account, datetime.date(2025, 1, 1), -100, "USD", "REAL ROW"
    )
    with pytest.raises(ValueError, match="never mix"):
        sample_data.create_sample_household(connection, IDS)
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_two_runs_are_identical(tmp_path: Path) -> None:
    """Check: two fresh databases hold exactly the same data."""
    contents = []
    for name in ("one.db", "two.db"):
        conn = db.connect(tmp_path / name)
        db.create_schema(conn)
        sample_data.create_sample_household(conn, IDS)
        tables = {}
        for table in ALL_TABLES:
            # Table names come from the fixed list above, never from outside.
            tables[table] = [
                tuple(row)
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            ]
        contents.append(tables)
        conn.close()
    assert contents[0] == contents[1]


def test_every_money_in_row_is_accounted_for(sample_connection) -> None:
    """Check: 98 money-in rows = 55 transfers + 3 refunds + 40 income."""
    # The deposit refund (O22) is dated December 2024, so look from 2024.
    from_2024 = Filters(datetime.date(2024, 1, 1), datetime.date(2026, 12, 31))
    rows = queries.get_transactions(sample_connection, from_2024)
    money_in = rows[rows["amount_cents"] > 0]
    transfers = money_in[money_in["category"] == "transfer"]
    others = money_in[money_in["category"] != "transfer"]
    refunds = others[others["money_in_kind"] == "refund"]
    earned = others[others["money_in_kind"] == "income"]
    assert (len(money_in), len(transfers), len(refunds), len(earned)) == (98, 55, 3, 40)


# --- 2025 figures ------------------------------------------------------------

SPENDING_2025 = {
    ("USD", "Rent"): 2640000,
    ("USD", "Van"): 965000,
    ("USD", "Groceries"): 792000,
    ("USD", "Eating Out"): 336000,
    ("USD", "Utilities"): 216000,
    ("USD", "Gas"): 192000,
    ("USD", "Phone"): 168000,
    ("USD", "Admin & Fees"): 100000,
    ("USD", "Fun"): 45000,
    ("USD", "Other shopping"): 50000,
}
# The NZD account's spending, read with NZD as the reporting currency (so no
# exchange rate is needed). The USD rows have no NZD rate and are left out.
NZD_SPENDING_2025 = {("NZD", "Groceries"): 23025, ("NZD", "Eating Out"): 8550}


def in_nzd(filters: Filters) -> Filters:
    """Helper: the same filters, reporting in NZD."""
    return dataclasses.replace(filters, currency="NZD")


def nonzero(figures: dict) -> dict:
    """Helper: drop categories whose rows were all left out (shown as 0)."""
    return {key: cents for key, cents in figures.items() if cents != 0}


INCOME_2025 = {("USD", "Salary"): 10800000, ("USD", "uncategorized"): 7500}


def test_2025_spending_by_category(sample_connection) -> None:
    """Check: 2025 spending per category, and the USD and NZD totals."""
    figures = spending(sample_connection, YEAR_2025)
    assert figures == SPENDING_2025
    assert total(figures, "USD") == 5504000
    nzd_figures = spending(sample_connection, in_nzd(YEAR_2025))
    assert nonzero(nzd_figures) == NZD_SPENDING_2025
    assert total(nzd_figures, "NZD") == 31575


def test_2025_income_by_source(sample_connection) -> None:
    """Check: 2025 income per source; the NZD deposit is a transfer."""
    figures = income(sample_connection, YEAR_2025)
    assert figures == INCOME_2025
    assert total(figures, "USD") == 10807500


@pytest.mark.parametrize(
    ("person", "spent", "earned"),
    [
        ("p1", 4514000, 5760000),
        ("p2", 990000, 5047500),
        ("everyone", 5504000, 10807500),
    ],
)
def test_2025_by_person(sample_connection, person, spent, earned) -> None:
    """Check: 2025 spending and income per person (USD)."""
    filters = Filters.for_year(2025, person)
    assert total(spending(sample_connection, filters), "USD") == spent
    assert total(income(sample_connection, filters), "USD") == earned


def test_2025_p2_nzd_spending(sample_connection) -> None:
    """Check: p2 also spent NZD 315.75 in 2025."""
    filters = in_nzd(Filters.for_year(2025, "p2"))
    figures = spending(sample_connection, filters)
    assert total(figures, "NZD") == 31575


def test_2025_monthly_usd(sample_connection) -> None:
    """Check: every 2025 month, USD; saved is earned minus spent."""
    special_spent = {
        "2025-03": 1261000,
        "2025-04": 473000,
        "2025-07": 426000,
        "2025-10": 406000,
        "2025-11": 391000,
        "2025-12": 381000,
    }
    expected = {}
    for number in range(1, 13):
        month = f"2025-{number:02d}"
        spent = special_spent.get(month, 361000)
        earned = 907500 if month == "2025-09" else 900000
        expected[month] = (spent, earned, earned - spent)
    assert monthly(sample_connection, YEAR_2025, "USD") == expected
    assert expected["2025-03"][2] == -361000


def test_2025_monthly_nzd(sample_connection) -> None:
    """Check: only August has NZD figures; quiet months are listed as zeros."""
    expected = {f"2025-{number:02d}": (0, 0, 0) for number in range(1, 13)}
    expected["2025-08"] = (31575, 0, -31575)
    assert monthly(sample_connection, in_nzd(YEAR_2025), "NZD") == expected


# --- 2026 figures ------------------------------------------------------------


def test_2026_spending_and_income(sample_connection) -> None:
    """Check: 2026 spending (electronics negative) and income (Resale proceeds)."""
    spent = spending(sample_connection, YEAR_2026)
    assert spent == {
        ("USD", "Rent"): 1320000,
        ("USD", "Groceries"): 390000,
        ("USD", "Eating Out"): 168000,
        ("USD", "Utilities"): 108000,
        ("USD", "Gas"): 96000,
        ("USD", "Phone"): 84000,
        ("USD", "Admin & Fees"): 20000,
        ("USD", "Van"): 12000,
        ("USD", "Other shopping"): -20000,
    }
    assert total(spent, "USD") == 2178000
    earned = income(sample_connection, YEAR_2026)
    assert earned == {("USD", "Salary"): 5400000, ("USD", "Resale proceeds"): 792000}
    assert total(earned, "USD") == 6192000


@pytest.mark.parametrize(
    ("person", "spent", "earned"), [("p1", 1704000, 3630000), ("p2", 474000, 2562000)]
)
def test_2026_by_person(sample_connection, person, spent, earned) -> None:
    """Check: 2026 spending and income per person."""
    filters = Filters.for_year(2026, person)
    assert total(spending(sample_connection, filters), "USD") == spent
    assert total(income(sample_connection, filters), "USD") == earned


def test_2026_monthly(sample_connection) -> None:
    """Check: twelve 2026 months; July to December are zeros; no NZD rows."""
    figures = monthly(sample_connection, YEAR_2026, "USD")
    assert len(figures) == 12
    normal = (361000, 900000, 539000)
    assert figures["2026-01"] == (353000, 900000, 547000)
    assert figures["2026-02"] == (361000, 942000, 581000)
    assert figures["2026-03"] == normal
    assert figures["2026-04"] == (381000, 1650000, 1269000)
    assert figures["2026-05"] == normal
    assert figures["2026-06"] == normal
    for number in range(7, 13):
        assert figures[f"2026-{number:02d}"] == (0, 0, 0)
    assert monthly(sample_connection, YEAR_2026, "NZD") == {}


# --- Items ---------------------------------------------------------------------


def test_item_summary_all_time(sample_connection) -> None:
    """Check: the van, couch, and bike across both years."""
    frame = queries.get_item_summary(sample_connection, today=TODAY)
    rows = {r.name: r for r in frame.itertuples()}
    assert list(frame["name"]) == ["Bike", "Couch", "Van"]
    van, couch, bike = rows["Van"], rows["Couch"], rows["Bike"]

    assert (van.cost_cents, van.proceeds_cents, van.net_cents) == (
        977000,
        750000,
        -227000,
    )
    assert (van.status, van.days_held) == ("sold", 406)
    assert (van.first_purchase_date, van.last_sale_date) == ("2025-03-10", "2026-04-20")

    assert (couch.cost_cents, couch.proceeds_cents, couch.net_cents) == (
        30000,
        42000,
        12000,
    )
    assert (couch.status, couch.days_held) == ("sold", 95)
    assert (couch.first_purchase_date, couch.last_sale_date) == (
        "2025-11-05",
        "2026-02-08",
    )

    assert (bike.cost_cents, bike.proceeds_cents, bike.net_cents) == (45000, 0, -45000)
    assert (bike.status, bike.days_held) == ("held", 377)
    assert bike.first_purchase_date == "2025-10-18"
    assert bike.last_sale_date is None
    assert not frame["sale_before_purchase"].any()


def test_item_summary_limited_to_2025(sample_connection) -> None:
    """Check: counting only 2025 rows leaves the sales out."""
    frame = queries.get_item_summary(sample_connection, YEAR_2025, today=TODAY)
    rows = {r.name: r for r in frame.itertuples()}
    assert (rows["Van"].cost_cents, rows["Van"].proceeds_cents) == (965000, 0)
    assert (rows["Couch"].cost_cents, rows["Couch"].proceeds_cents) == (30000, 0)
    assert (rows["Bike"].cost_cents, rows["Bike"].proceeds_cents) == (45000, 0)


# --- Splits -----------------------------------------------------------------


def test_split_receipt_counts_once_everywhere(sample_connection) -> None:
    """Check: the O2 pieces add to the parent and show the original."""
    receipt_id = sample_connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = ?",
        ("SAMPLE SUPERSTORE",),
    ).fetchone()[0]
    original = queries.get_split_original(sample_connection, receipt_id)
    assert len(original) == 2
    assert list(original["amount_cents"]) == [-10000, -2000]
    assert set(original["original_amount_cents"]) == {-12000}
    assert set(original["piece_count"]) == {2}
    assert original["amount_cents"].sum() == -12000


def test_failed_split_is_reported_naming_o2(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: if the O2 split fails, a RuntimeError names row O2."""
    clear_categories(connection)

    def refuse(*args: object, **kwargs: object) -> list[int]:
        raise ValueError("pretend the pieces did not add up")

    monkeypatch.setattr(splits, "split_transaction", refuse)
    with pytest.raises(RuntimeError, match="O2"):
        sample_data.create_sample_household(connection, IDS)


# --- Adding up, selling later, command line, timing --------------------------


def test_everyone_is_p1_plus_p2(sample_connection) -> None:
    """Check: for both years, everyone equals p1 plus p2."""
    for year in (2025, 2026):
        for report in (spending, income):
            everyone = report(sample_connection, Filters.for_year(year))
            p1_only = report(sample_connection, Filters.for_year(year, "p1"))
            p2_only = report(sample_connection, Filters.for_year(year, "p2"))
            for key, value in everyone.items():
                assert value == p1_only.get(key, 0) + p2_only.get(key, 0)


MONEY_COLUMNS = ["item_id", "cost_cents", "proceeds_cents", "net_cents"]


def test_cash_basis_a_2026_sale_does_not_move_2025(sample_connection) -> None:
    """Check: selling the bike in 2026 leaves every 2025 figure alone."""
    conn = sample_connection

    def frames_2025() -> list[pd.DataFrame]:
        return [
            queries.get_spending_by_category(conn, YEAR_2025),
            queries.get_income_by_source(conn, YEAR_2025),
            queries.get_monthly_figures(conn, YEAR_2025),
            queries.get_transactions(conn, YEAR_2025),
            # Only the money columns: an item's dates and days held look at
            # ALL its rows, so a 2026 sale rightly moves them.
            queries.get_item_summary(conn, YEAR_2025, today=TODAY)[MONEY_COLUMNS],
        ]

    before = frames_2025()
    account_id = conn.execute(
        "SELECT account_id FROM accounts WHERE name = ?", ("K Checking",)
    ).fetchone()[0]
    bike_id = conn.execute(
        "SELECT item_id FROM items WHERE name = ?", ("Bike",)
    ).fetchone()[0]
    sale = records.add_transaction(
        conn, account_id, datetime.date(2026, 7, 1), 50000, "USD", "SAMPLE BIKE BUYER"
    )
    items.link_transaction(conn, sale, bike_id, items.SALE)

    for old, new in zip(before, frames_2025(), strict=True):
        pd.testing.assert_frame_equal(old, new)
    assert income(conn, YEAR_2026)[("USD", "Resale proceeds")] == 842000


def test_the_sample_finds_its_transfer_pairs(sample_connection) -> None:
    """Check: the builder pairs its transfers, and nothing is left to find.

    Three pairs a month (savings, p1's card, p2's card) for 18 months: 36 in
    2025 and 18 in 2026. The NZD transfer (O7, O8) has different amounts on
    each side, so it is not a clear pair. Running detection again, as the
    next upload would, finds nothing new.
    """
    conn = sample_connection
    pair_years = conn.execute(
        "SELECT strftime('%Y', t.txn_date) AS year, COUNT(*) FROM transfer_pairs p"
        " JOIN transactions t ON t.transaction_id = p.out_transaction_id"
        " GROUP BY year"
    ).fetchall()
    assert [tuple(row) for row in pair_years] == [("2025", 36), ("2026", 18)]
    assert transfers.detect_transfers(conn).pairs_added == 0


def test_command_line(tmp_path: Path) -> None:
    """Check: the command creates the sample, then refuses a second run."""
    path = tmp_path / "cli.db"
    command = [sys.executable, "-m", "finance.sample_data", str(path)]
    first = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True)
    assert first.returncode == 0
    assert "278" in first.stdout
    second = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True)
    assert second.returncode == 1
    assert "never mix" in second.stderr


@pytest.mark.stopwatch
def test_every_query_is_fast(sample_connection) -> None:
    """Check: each query runs in under a second on the sample."""
    calls = [
        lambda: queries.get_transactions(sample_connection, YEAR_2025),
        lambda: queries.get_spending_by_category(sample_connection, YEAR_2025),
        lambda: queries.get_income_by_source(sample_connection, YEAR_2025),
        lambda: queries.get_monthly_figures(sample_connection, YEAR_2025),
        lambda: queries.get_item_summary(sample_connection, today=TODAY),
        lambda: queries.list_accounts(sample_connection),
        lambda: queries.list_years(sample_connection),
    ]
    for call in calls:
        started = time.perf_counter()
        call()
        assert time.perf_counter() - started < MAX_QUERY_SECONDS


# --- The Map ------------------------------------------------------------------
#
# Every figure below is worked out by hand from the sample's stays.
# Each row is (days, spend, income, net, weekly average), all in cents.

SPEND_AND_NET_COLUMNS = [
    "days",
    "spend_cents",
    "income_cents",
    "net_cents",
    "weekly_average_cents",
]

CITY_BUBBLES_2025 = {
    EVERYONE: {
        "Queenstown": (3, 238000, 420000, -182000, 555333),
        "Austin": (91, 1104000, 2280000, -1176000, 84923),
        "Wanaka": (7, 79000, 0, 79000, 79000),
        "Portland": (211, 2332000, 5827500, -2595500, 77365),
        "Lisbon": (31, 302000, 480000, -178000, 68194),
    },
    "p1": {
        "Queenstown": (3, 238000, 0, 238000, 555333),
        "Austin": (91, 946000, 1440000, -494000, 72769),
        "Lisbon": (31, 302000, 480000, -178000, 68194),
        "Portland": (181, 1737000, 2880000, -243000, 67177),
        "Wanaka": (7, 0, 0, 0, 0),
    },
    "p2": {
        "Wanaka": (7, 79000, 0, 79000, 79000),
        "Portland": (211, 595000, 2947500, -2352500, 19739),
        "Austin": (61, 158000, 840000, -682000, 18131),
        "Queenstown": (3, 0, 420000, -420000, 0),
    },
}

COUNTRY_BUBBLES_2025 = {
    EVERYONE: {
        "United States": (272, 3436000, 8107500, -3771500, 88426),
        "New Zealand": (10, 317000, 420000, -103000, 221900),
        "Lisbon": (31, 302000, 480000, -178000, 68194),
    },
    "p1": {
        "United States": (272, 2683000, 4320000, -737000, 69048),
        "New Zealand": (10, 238000, 0, 238000, 166600),
        "Lisbon": (31, 302000, 480000, -178000, 68194),
    },
    "p2": {
        "United States": (272, 753000, 3787500, -3034500, 19379),
        "New Zealand": (10, 79000, 420000, -341000, 55300),
    },
}

# {person: {reason: (rows, spending cents, income cents)}}
NOTICES_2025 = {
    EVERYONE: {
        "no_rate": (2, 0, 0),
        "no_place": (15, 549000, 1800000),
        "net_only": (1, 900000, 0),
    },
    "p1": {"no_place": (9, 391000, 960000), "net_only": (1, 900000, 0)},
    "p2": {"no_rate": (2, 0, 0), "no_place": (6, 158000, 840000)},
}

# {person: (spent, earned)} from the Dashboard figures above.
DASHBOARD_2025 = {
    EVERYONE: (5504000, 10807500),
    "p1": (4514000, 5760000),
    "p2": (990000, 5047500),
}


def map_figures(frame: pd.DataFrame) -> dict:
    """Helper: a bubbles frame as {place name: (days, spend, income, net, weekly)}."""
    figures = {}
    for row in frame.itertuples():
        figures[row.place_name] = (
            int(row.days),
            int(row.spend_cents),
            int(row.income_cents),
            int(row.net_cents),
            int(row.weekly_average_cents),
        )
    return figures


def map_data(
    connection: sqlite3.Connection, person: str, level: str, currency: str = "USD"
) -> queries.MapData:
    """Helper: the 2025 Map for a person, with today fixed."""
    filters = Filters.for_year(2025, person)
    filters = dataclasses.replace(filters, currency=currency)
    return queries.get_map_data(connection, filters, level, today=TODAY)


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
def test_map_city_bubbles_2025(sample_connection, person) -> None:
    """Check: each city bubble, in the order of the weekly averages."""
    data = map_data(sample_connection, person, queries.LEVEL_CITY)
    expected = CITY_BUBBLES_2025[person]
    assert map_figures(data.bubbles) == expected
    assert list(data.bubbles["place_name"]) == list(expected)


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
def test_map_country_bubbles_2025(sample_connection, person) -> None:
    """Check: each country bubble matches; Lisbon (no parent) stands alone."""
    data = map_data(sample_connection, person, queries.LEVEL_COUNTRY)
    assert map_figures(data.bubbles) == COUNTRY_BUBBLES_2025[person]


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
def test_map_notices_2025(sample_connection, person) -> None:
    """Check: the notices list exactly these reasons and amounts."""
    data = map_data(sample_connection, person, queries.LEVEL_CITY)
    notices = {
        row.reason: (int(row.rows), int(row.spending_cents), int(row.income_cents))
        for row in data.left_out.itertuples()
    }
    assert notices == NOTICES_2025[person]


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
@pytest.mark.parametrize("level", [queries.LEVEL_CITY, queries.LEVEL_COUNTRY])
def test_map_reconciles_with_the_dashboard(sample_connection, person, level) -> None:
    """Check: bubbles plus notices equal the 2025 Dashboard to the cent."""
    data = map_data(sample_connection, person, level)
    spent = int(data.bubbles["spend_cents"].sum())
    earned = int(data.bubbles["income_cents"].sum())
    for row in data.left_out.itertuples():
        spent += int(row.spending_cents)
        earned += int(row.income_cents)
    assert (spent, earned) == DASHBOARD_2025[person]


def test_map_in_nzd(sample_connection) -> None:
    """Check: reporting in NZD, only the NZD rows have amounts (no rate stored)."""
    cities = map_data(sample_connection, EVERYONE, queries.LEVEL_CITY, "NZD")
    figures = map_figures(cities.bubbles)
    assert figures["Queenstown"] == (3, 8550, 0, 8550, 19950)
    assert figures["Wanaka"] == (7, 23025, 0, 23025, 23025)
    assert figures["Portland"][:2] == (211, 0)

    countries = map_data(sample_connection, EVERYONE, queries.LEVEL_COUNTRY, "NZD")
    # 31,575 x 7 / 10 = 22,102.5 cents: half a cent rounds away from zero.
    assert map_figures(countries.bubbles)["New Zealand"][4] == 22103
    notices = countries.left_out.set_index("reason")
    assert notices.loc["no_rate", "rows"] == 107
    assert int(countries.bubbles["spend_cents"].sum()) == 31575


def test_map_open_stay_counts_through_today(sample_connection) -> None:
    """Check: Lisbon's open stay gives 303 days in 2026; none for p2."""
    year = Filters.for_year(2026)
    data = queries.get_map_data(sample_connection, year, today=TODAY)
    assert map_figures(data.bubbles)["Lisbon"][0] == 303
    p2_year = Filters.for_year(2026, "p2")
    p2_data = queries.get_map_data(sample_connection, p2_year, today=TODAY)
    assert "Lisbon" not in set(p2_data.bubbles["place_name"])


# --- Map corrections in the sample ---------------------------------------------
#
# The sample's December 2024 deposit (O21) and refund (O22) are linked and
# omitted, and `vehicle` is "net only".


def map_2024(
    connection: sqlite3.Connection, person: str, level: str
) -> queries.MapData:
    """Helper: the 2024 Map for a person, with today fixed."""
    filters = Filters.for_year(2024, person)
    return queries.get_map_data(connection, filters, level, today=TODAY)


@pytest.mark.parametrize("person", [EVERYONE, "p1"])
@pytest.mark.parametrize(
    ("level", "place"),
    [(queries.LEVEL_CITY, "Portland"), (queries.LEVEL_COUNTRY, "United States")],
)
def test_2024_omitted_pair_leaves_the_map(
    sample_connection, person, level, place
) -> None:
    """Check: two rows with no location leave the bubble empty, and it says why."""
    data = map_2024(sample_connection, person, level)
    assert map_figures(data.bubbles) == {place: (31, 0, 0, 0, 0)}
    omitted = data.left_out.set_index("reason").loc["omitted"]
    assert (omitted["rows"], omitted["spending_cents"], omitted["income_cents"]) == (
        2,
        150000,
        150000,
    )
    assert list(data.left_out["reason"]) == ["flight", "omitted"]
    flight = data.left_out.set_index("reason").loc["flight"]
    expected = {EVERYONE: (4, 200501), "p1": (2, 114001)}[person]
    assert (flight["rows"], flight["spending_cents"]) == expected


def test_2024_has_no_bubble_for_p2_only_flight_tickets(sample_connection) -> None:
    """Check: p2 has no stay in 2024, so only the flight notice remains."""
    data = map_2024(sample_connection, "p2", queries.LEVEL_CITY)
    assert data.bubbles.empty
    assert list(data.left_out["reason"]) == ["flight"]
    flight = data.left_out.iloc[0]
    assert (flight["rows"], flight["spending_cents"]) == (2, 86500)


def test_the_net_view_still_counts_vehicle_spending(sample_connection) -> None:
    """Check: `net only` leaves O1 out of spend but keeps it in gross and net."""
    data = map_data(sample_connection, EVERYONE, queries.LEVEL_CITY)
    portland = data.bubbles.set_index("place_name").loc["Portland"]
    assert portland["gross_spend_cents"] == 3232000
    assert portland["spend_cents"] == 2332000
    assert (
        portland["net_cents"]
        == portland["gross_spend_cents"] - portland["income_cents"]
    )


# --- Flights in the sample -------------------------------------------------------
#
# Four flights departing in 2025, paid for by tickets dated December 2024.

FLIGHT_SHOWN_2025 = {
    EVERYONE: [("F1", 55000), ("F2", 84001), ("F3", 61500), ("F4", 45000)],
    "p1": [("F1", 27500), ("F2", 42001), ("F4", 45000)],
    "p2": [("F1", 27500), ("F2", 42000), ("F3", 61500)],
}
FLIGHT_ROUTES = {
    "F1": ("AKL", "SYD"),
    "F2": ("PDX", "AKL"),
    "F3": ("AKL", "LAX"),
    "F4": ("PDX", "LIS"),
}


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
def test_2025_flights_show_each_persons_share(sample_connection, person) -> None:
    """Check: each person's share, to the cent."""
    data = queries.get_map_data(
        sample_connection, Filters.for_year(2025, person), today=TODAY
    )
    shown = [
        (
            FLIGHT_ROUTES_REVERSED[(row["origin_code"], row["destination_code"])],
            int(row["shown_cost_cents"]),
        )
        for row in data.flights.to_dict("records")
    ]
    assert shown == FLIGHT_SHOWN_2025[person]


FLIGHT_ROUTES_REVERSED = {route: label for label, route in FLIGHT_ROUTES.items()}


def test_2025_flight_costs_and_sources(sample_connection) -> None:
    """Check: whole costs, cost sources, and that halves add up exactly."""
    data = queries.get_map_data(sample_connection, Filters.for_year(2025), today=TODAY)
    frame = data.flights
    assert list(frame["whole_cost_cents"]) == [55000, 84001, 61500, 45000]
    assert list(frame["cost_source"]) == ["rows", "rows", "rows", "manual"]
    assert list(frame["kind"]) == ["one_way", "round_trip", "one_way", "one_way"]
    assert list(frame["rows_left_out"]) == [0, 0, 0, 0]
    assert 42001 + 42000 == 84001


def test_flight_tickets_leave_every_bubble_but_stay_in_the_dashboard(
    sample_connection,
) -> None:
    """Check: ticket rows are in no bubble, and the Dashboard still counts them."""
    data = queries.get_map_data(sample_connection, Filters.for_year(2024), today=TODAY)
    assert data.bubbles["spend_cents"].sum() == 0
    spending = queries.get_spending_by_category(
        sample_connection, Filters.for_year(2024)
    )
    travel = spending[spending["category"] == "Flights"]
    assert int(travel["spent_cents"].sum()) == 200501


def test_flight_sample_leaves_every_2025_dashboard_figure_alone(
    sample_connection,
) -> None:
    """Check: the tickets are dated 2024, so 2025 does not move."""
    spending = queries.get_spending_by_category(
        sample_connection, Filters.for_year(2025)
    )
    assert "travel" not in set(spending["category"])


# --- The sample uses the category list, groups and Review ----------------------


def test_the_sample_phone_bill_is_monthly_phone_in_subscriptions(
    sample_connection,
) -> None:
    """Check: the mobile rows are found monthly, named by the Phone rule."""
    rows = queries.get_transactions(sample_connection, ALL_SAMPLE_DATES)
    mobile = rows[rows["description"] == "SAMPLE MOBILE AND INTERNET"]
    assert len(mobile) == 18
    assert set(mobile["category"]) == {"Phone"}
    assert set(mobile["category_group"]) == {"Subscriptions"}
    assert set(mobile["category_source"]) == {"monthly"}
    assert set(mobile["is_monthly"]) == {1}
    assert set(mobile["needs_review"]) == {0}


def test_the_sample_superstore_receipt_waits_on_the_review_page(
    sample_connection,
) -> None:
    """Check: the review rule lists the piece no hand choice covers, reason rule."""
    waiting = queries.get_review_rows(sample_connection)
    superstore = waiting[waiting["description"] == "SAMPLE SUPERSTORE"]
    assert len(superstore) == 1
    row = superstore.iloc[0]
    assert (row["suggested_category"], row["suggested_group"]) == ("Groceries", "Food")
    assert row["review_reason"] == "rule"
    assert int(row["amount_cents"]) == -2000


def test_the_sample_review_list_holds_the_uncategorized_money_in(
    sample_connection,
) -> None:
    """Check: uncategorized rows wait whatever the dates, with no suggestion."""
    waiting = queries.get_review_rows(sample_connection)
    assert "MOBILE DEPOSIT" in set(waiting["description"])
    none_rows = waiting[waiting["review_reason"] == "none"]
    assert none_rows["suggested_category"].isna().all()
    assert set(waiting["review_reason"]) <= {"rule", "none"}


def test_every_sample_category_is_in_the_list_or_built_in(sample_connection) -> None:
    """Check: no sample row falls under `No group`."""
    rows = queries.get_transactions(sample_connection, ALL_SAMPLE_DATES)
    older = queries.get_transactions(sample_connection, Filters.for_year(2024))
    groups = set(rows["category_group"]) | set(older["category_group"])
    assert "No group" not in groups
    assert {"Housing", "Food", "Subscriptions", "Income"} <= groups


def test_the_sample_groups_add_up_to_the_same_totals(sample_connection) -> None:
    """Check: the 2026 grand totals are the pre-feature numbers."""
    spent = spending(sample_connection, YEAR_2026)
    assert total(spent, "USD") == 2_178_000
    earned = income(sample_connection, YEAR_2026)
    assert total(earned, "USD") == 6_192_000


# --- the category jobs run on the sample ----------------------------------------


def test_the_fresh_sample_has_both_jobs_recorded(sample_connection) -> None:
    """Building the sample runs both category jobs, and neither needs a warning."""
    rows = sample_connection.execute(
        "SELECT job, outcome FROM category_job_runs ORDER BY job"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("monthly_charges", "done"),
        ("shop_memory", "done"),
    ]
    assert category_jobs.warnings(sample_connection) == []


def test_a_new_row_from_a_sample_merchant_is_remembered(sample_connection) -> None:
    """A new row from a sample merchant gets its category, no Review step."""
    account_id = sample_connection.execute(
        "SELECT account_id FROM accounts WHERE account_type = 'checking' LIMIT 1"
    ).fetchone()[0]
    waiting_before = queries.count_review_rows(sample_connection)
    problems = manual_entries.add_manual_entry_from_form(
        sample_connection,
        "2026-10-01",
        account_id,
        "out",
        "12.50",
        "SAMPLE DINER 0815",
    )
    assert problems == []

    newest = sample_connection.execute(
        "SELECT MAX(transaction_id) FROM transactions"
    ).fetchone()[0]
    row = queries.get_effective_row(sample_connection, newest, None).iloc[0]
    assert (row["category"], row["category_source"]) == ("Eating Out", "remembered")
    assert queries.count_review_rows(sample_connection) == waiting_before
