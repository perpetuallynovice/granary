"""Tests for the extra sample layer. All data is invented."""

import datetime
import sqlite3
from pathlib import Path

import pytest
from household import IDS, start_people

from finance import (
    data_status,
    db,
    queries,
    real_database,
    refund_suggestions,
    sample_data,
    sample_redesign,
    splits,
)
from finance.sync import consents, links

AS_OF = datetime.date(2026, 12, 18)


def build(path: Path, as_of: datetime.date) -> sqlite3.Connection:
    """Helper: both layers in a new database."""
    connection = db.connect(path)
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, as_of)
    return connection


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """One full sample, shared by the tests that only read it."""
    return build(tmp_path_factory.mktemp("sample") / "full.db", AS_OF)


def count(connection: sqlite3.Connection, sql: str, *values: object) -> int:
    """Helper: run a `SELECT COUNT(*)`."""
    return connection.execute(sql, values).fetchone()[0]


def test_there_is_something_for_every_page(built: sqlite3.Connection) -> None:
    """Check: at least one of everything the pages can show."""
    owners = dict(
        built.execute(
            "SELECT name, owner FROM accounts WHERE currency = 'EUR'"
        ).fetchall()
    )
    assert owners == {"L Town Giro": "p2", "L Euro Savings": "p2", "L Euro Card": "p2"}
    assert count(built, "SELECT COUNT(*) FROM investment_activity") == 15
    # The app fetches no share prices any more.
    assert count(built, "SELECT COUNT(*) FROM security_prices") == 0
    assert count(built, "SELECT COUNT(DISTINCT currency) FROM fx_rates") == 2
    assert (
        count(built, "SELECT COUNT(*) FROM possible_duplicates WHERE status='waiting'")
        == 3
    )
    assert (
        count(
            built,
            "SELECT COUNT(*) FROM possible_duplicates WHERE status='confirmed'",
        )
        == 1
    )
    assert (
        count(
            built,
            "SELECT COUNT(*) FROM category_suggestions WHERE source = 'claude'",
        )
        == 4
    )
    assert splits.find_split_mismatches(built) == []


def test_review_has_settled_and_waiting_notes(built: sqlite3.Connection) -> None:
    """Check: some of Claude's notes apply themselves and some still wait."""
    settled = count(
        built,
        "SELECT COUNT(*) FROM v_effective_transactions"
        " WHERE category_source = 'claude'",
    )
    waiting = count(
        built, "SELECT COUNT(*) FROM v_effective_transactions WHERE needs_review = 1"
    )

    assert settled == 2
    assert waiting >= 4


def test_flights_cover_every_map_case(built: sqlite3.Connection) -> None:
    """Check: upcoming, half-flown and five flights on one route."""
    today = AS_OF.isoformat()
    year_on = AS_OF.replace(year=AS_OF.year + 1).isoformat()

    assert (
        count(built, "SELECT COUNT(*) FROM flights WHERE depart_date > ?", today) == 2
    )
    assert (
        count(
            built,
            "SELECT COUNT(*) FROM flights WHERE depart_date < ? AND return_date > ?",
            today,
            today,
        )
        == 1
    )
    assert (
        count(
            built,
            "SELECT COUNT(*) FROM flights WHERE origin_code = 'AKL'"
            " AND destination_code = 'SYD' AND depart_date > '2026-01-01'",
        )
        == 5
    )
    assert (
        count(built, "SELECT COUNT(*) FROM flights WHERE depart_date > ?", year_on) == 0
    )


def test_no_money_row_is_dated_after_as_of(built: sqlite3.Connection) -> None:
    """Check: nothing from the future, on any table of money."""
    today = AS_OF.isoformat()

    assert (
        count(built, "SELECT COUNT(*) FROM transactions WHERE txn_date > ?", today) == 0
    )
    assert (
        count(
            built,
            "SELECT COUNT(*) FROM investment_activity WHERE activity_date > ?",
            today,
        )
        == 0
    )


def test_the_same_date_gives_the_same_data(tmp_path: Path) -> None:
    """Check: the same date gives the same data."""
    tables = ["transactions", "overrides", "possible_duplicates", "flights", "uploads"]
    results = []
    for name in ("one.db", "two.db"):
        connection = build(tmp_path / name, AS_OF)
        # Table names come from the fixed list above.
        results.append(
            [
                [tuple(r) for r in connection.execute(f"SELECT * FROM {t} ORDER BY 1")]
                for t in tables
            ]
        )
        connection.close()

    assert results[0] == results[1]


@pytest.mark.parametrize(
    "as_of", [datetime.date(2027, 1, 3), datetime.date(2026, 7, 1)]
)
def test_early_in_a_year_or_a_month(tmp_path: Path, as_of: datetime.date) -> None:
    """Check: edge cases, January and the first day of the recent months."""
    connection = build(tmp_path / "edge.db", as_of)

    assert (
        count(
            connection,
            "SELECT COUNT(*) FROM transactions WHERE txn_date > ?",
            as_of.isoformat(),
        )
        == 0
    )
    connection.close()


def test_refuses_an_as_of_before_the_basic_sample_ends(tmp_path: Path) -> None:
    """Check: the two layers never overlap."""
    connection = db.connect(tmp_path / "early.db")
    db.create_schema(connection)
    start_people(connection)

    with pytest.raises(ValueError, match="or later"):
        sample_redesign.add_redesign_layer(connection, datetime.date(2026, 6, 30))
    connection.close()


def test_command_refuses_the_real_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no file is created."""
    stand_in = tmp_path / "finance.db"
    monkeypatch.setattr(real_database, "REAL_DATABASE_PATH", stand_in)

    assert sample_data.main([str(stand_in)]) == 1
    assert not stand_in.exists()


def test_command_builds_both_layers(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: the command line adds the redesign rows."""
    path = tmp_path / "sample.db"

    assert sample_data.main([str(path), "--as-of", AS_OF.isoformat()]) == 0
    assert "Redesign rows, counted from 2026-12-18" in capsys.readouterr().out
    assert sample_data.main([str(path)]) == 1


def test_daily_balances_holdings_and_the_roth(built: sqlite3.Connection) -> None:
    """Check: one account shows the "sign not proven" mark."""
    latest = {
        row["name"]: row
        for row in built.execute(
            "SELECT a.name, a.is_long_term, b.* FROM balance_snapshots AS b"
            " JOIN accounts AS a USING (account_id) WHERE b.as_of_date = ?",
            (AS_OF.isoformat(),),
        )
    }
    assert len(latest) == 9
    assert [name for name, row in latest.items() if row["is_long_term"]] == ["K Roth"]
    assert [n for n, row in latest.items() if not row["signs_proven"]] == ["L Card"]
    assert latest["K Card"]["balance_cents"] < 0
    assert count(built, "SELECT COUNT(*) FROM balance_snapshots") == 9 * 60
    assert count(built, "SELECT COUNT(*) FROM holding_snapshots") == 5 * 60
    # Each brokerage balance is what its holdings add up to, every day.
    assert (
        count(
            built,
            "SELECT COUNT(*) FROM balance_snapshots AS b WHERE holding_count > 0"
            " AND balance_cents <> (SELECT SUM(market_value_cents)"
            "   FROM holding_snapshots AS h WHERE h.account_id = b.account_id"
            "   AND h.as_of_date = b.as_of_date)",
        )
        == 0
    )


def test_a_bank_permission_ends_soon(built: sqlite3.Connection) -> None:
    """Check: the warning can be pictured, and nothing syncs itself."""
    now = datetime.datetime.combine(AS_OF, datetime.time(9)).astimezone()
    [warning] = consents.consent_warnings(built, now)
    assert "Sample Sparkasse" in warning.text
    assert "in 10 days" in warning.text

    found = {link.account_name: link for link in links.list_links(built)}
    link = found["L Town Giro"]
    assert link.service == "enable_banking"
    # No sample link ever syncs by itself.
    assert not any(one.automatic_sync for one in found.values())
    assert consents.find_for_account(built, link.service_account_id) is not None


def test_data_management_has_a_sync_to_show(built: sqlite3.Connection) -> None:
    """Check: new rows, a gap, and a sign check still waiting."""
    now = datetime.datetime.combine(AS_OF, datetime.time(15)).astimezone()

    overview = data_status.read_overview(built, False, now)

    assert overview.new_count == len(sample_redesign.NEW_SYNCED_ROWS)
    lines = {line.name: line for line in overview.lines}
    assert lines["K Savings"].dot == data_status.DOT_NEEDS_YOU
    assert lines["L Card"].dot == data_status.DOT_WAITING
    assert "1 more transaction" in lines["L Card"].text
    assert lines["K Checking"].dot == data_status.DOT_OK
    assert [line.name for line in overview.lines if line.dot == "needs_you"] == [
        "K Savings",
        "L Town Giro",
    ]
    assert overview.headline == "2 things need you"


def test_the_refund_examples_show_every_state() -> None:
    """Check: linked ones, one "No purchase", and four to suggest."""
    connection = db.connect(":memory:")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    as_of = datetime.date(2026, 12, 23)
    sample_redesign.add_redesign_layer(connection, as_of)
    link_ids = sample_redesign.add_refund_examples(connection, as_of)

    rows = queries.get_effective_transactions(connection)
    assert len(link_ids) == sum(1 for row in rows if row["refund_link_id"]) == 6
    assert not any(row["refund_link_on_hold"] for row in rows)
    assert sum(row["has_no_purchase"] for row in rows) == 1
    found = refund_suggestions.find_for_rows(connection, rows)
    dates = {
        row["description"]: found[(row["transaction_id"], row["split_id"])].txn_date
        for row in rows
        if (row["transaction_id"], row["split_id"]) in found
    }
    assert dates["SAMPLE LAMP STUDIO"] == "2025-12-28"
    shops = {"SAMPLE BOOK BARN", "SAMPLE GARDEN MARKET", "SAMPLE TICKET OFFICE"}
    assert shops <= set(dates)
    connection.close()


def test_the_review_examples_show_every_state() -> None:
    """Check: each kind of waiting row the Review page can show."""
    connection = db.connect(":memory:")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    sample_redesign.add_refund_examples(connection, AS_OF)
    earlier = queries.get_review_rows(connection)["transaction_id"].tolist()
    added = sample_redesign.add_review_examples(connection, AS_OF)

    waiting = [
        row
        for row in queries.get_review_rows(connection).to_dict("records")
        if row["transaction_id"] not in earlier
    ]
    assert len(waiting) == added
    shops = [refund_suggestions.shop_of(row["description"]) for row in waiting]
    assert shops.count("TEA HARBOUR") == 6
    assert {"CAT CAFE", "CAT HOSPITAL"} <= set(shops)
    assert sum("PayPal" in row["description"] for row in waiting) == 2
    assert sum(row["amount_cents"] > 0 for row in waiting) == 2

    # The rule and Claude name different categories for one row.
    depot = next(row for row in waiting if row["description"] == "SAMPLE DEPOT 118")
    assert depot["suggested_category"] == "Other shopping"
    assert depot["claude_category"] == "Utilities"
    connection.close()
