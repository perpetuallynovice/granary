"""Tests for the database layer: schema, settings, and table rules."""

import sqlite3

import pytest

from finance import db, records

TABLES = ["accounts", "uploads", "transactions", "overrides", "rules"]

# An invented fingerprint: 64 hex characters, the length of a real SHA-256 hash.
FINGERPRINT = "f" * 64
OTHER_FINGERPRINT = "e" * 64


def table_names(connection: sqlite3.Connection) -> set[str]:
    """Helper: table names."""
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {row["name"] for row in rows}


def insert_upload(connection: sqlite3.Connection, account_id: int, **values) -> int:
    """Insert an upload row by raw SQL, with overridable defaults; return its id."""
    row = {
        "first_date": "2026-10-01",
        "last_date": "2026-10-02",
        "rows_added": 1,
        "duplicates_skipped": 0,
    }
    row.update(values)
    cursor = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, first_date,"
        " last_date, rows_added, duplicates_skipped)"
        " VALUES (?, '2026-10-30T09:15:00Z', 'x.csv', ?, ?, ?, ?)",
        (
            account_id,
            row["first_date"],
            row["last_date"],
            row["rows_added"],
            row["duplicates_skipped"],
        ),
    )
    return cursor.lastrowid


def test_create_schema_twice_keeps_data(connection: sqlite3.Connection) -> None:
    """Check: create schema twice keeps data."""
    connection.execute(
        "INSERT INTO accounts (name, bank, owner, currency) VALUES (?, ?, ?, ?)",
        ("Keep me", "Bank", "p1", "NZD"),
    )
    db.create_schema(connection)
    count = connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    assert count == 1


def test_connection_settings(connection: sqlite3.Connection) -> None:
    """Check: connection settings."""
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_expected_tables_exist(connection: sqlite3.Connection) -> None:
    """Check: expected tables exist."""
    names = table_names(connection)
    assert "transaction_splits" in names
    for table in TABLES:
        assert table in names
    # Items, transfers and exchange rates.
    for table in ["transfer_pairs", "fx_rates"]:
        assert table in names
    for table in ["items", "item_links"]:
        assert table in names
    # The Map.
    for table in [
        "places",
        "stays",
        "airports",
        "flights",
        "flight_links",
        "omit_links",
        "category_map_settings",
    ]:
        assert table in names
    assert "locations" not in names
    # Whom a cost is for, and from which day it is added up, are here too.
    for table in ["everybody_since", "carried_since"]:
        assert table in names


def test_write_transaction_commits(connection: sqlite3.Connection) -> None:
    """Check: write transaction commits."""
    with db.write_transaction(connection):
        records.add_account(connection, "A", "B", "p2", "NZD")
    assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1


def test_write_transaction_rolls_back_and_reraises(
    connection: sqlite3.Connection,
) -> None:
    """Check: write transaction rolls back and reraises."""
    with pytest.raises(RuntimeError):
        with db.write_transaction(connection):
            records.add_account(connection, "A", "B", "p2", "NZD")
            raise RuntimeError("boom")
    assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_strict_column_refuses_fractional_amount(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: strict column refuses fractional amount."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO transactions (account_id, txn_date, amount_cents,"
            " currency, description, source)"
            " VALUES (?, '2026-10-01', ?, 'NZD', 'x', 'manual')",
            (account_id, 12.37),
        )


def test_upload_last_date_before_first_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: upload last date before first refused."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_upload(
            connection, account_id, first_date="2026-10-05", last_date="2026-10-01"
        )


@pytest.mark.parametrize("column", ["rows_added", "duplicates_skipped"])
def test_upload_negative_counts_refused(
    connection: sqlite3.Connection, account_id: int, column: str
) -> None:
    """Check: upload negative counts refused."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_upload(connection, account_id, **{column: -1})


def test_upload_non_iso_date_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: upload non iso date refused."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_upload(connection, account_id, first_date="01/10/2026")


def test_upload_with_null_dates_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: upload with null dates accepted."""
    insert_upload(connection, account_id, first_date=None, last_date=None)


@pytest.mark.parametrize(("pattern", "category"), [("", "food"), ("shop", "")])
def test_rule_empty_values_refused(
    connection: sqlite3.Connection, pattern: str, category: str
) -> None:
    """Check: rule empty values refused."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO rules (pattern, category) VALUES (?, ?)", (pattern, category)
        )


def test_rule_with_no_account_accepted(connection: sqlite3.Connection) -> None:
    """Check: a general rule (no account) is accepted."""
    connection.execute(
        "INSERT INTO rules (pattern, category, account_id)"
        " VALUES ('shop', 'food', NULL)"
    )


def test_bank_transaction_needs_real_upload(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: bank transaction needs real upload."""
    upload_id = insert_upload(connection, account_id)
    sql = (
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source, fingerprint, occurrence)"
        " VALUES (?, ?, '2026-10-01', -100, 'NZD', 'x', 'bank', ?, ?)"
    )
    connection.execute(sql, (account_id, upload_id, FINGERPRINT, 1))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, (account_id, 999, FINGERPRINT, 2))


def test_raw_rows_cannot_be_updated(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: bank rows cannot be updated (manual rows are checked elsewhere)."""
    cursor = connection.execute(
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source, fingerprint, occurrence)"
        " VALUES (?, '2026-10-01', -1237, 'NZD', 'Shop', 'bank', ?, 1)",
        (account_id, FINGERPRINT),
    )
    transaction_id = int(cursor.lastrowid)
    # Fixed statements (no f-strings) so SQL is never built from text.
    updates = [
        ("UPDATE transactions SET amount_cents = ? WHERE transaction_id = ?", -1),
        ("UPDATE transactions SET txn_date = ? WHERE transaction_id = ?", "2026-10-02"),
        ("UPDATE transactions SET description = ? WHERE transaction_id = ?", "Other"),
        ("UPDATE transactions SET currency = ? WHERE transaction_id = ?", "USD"),
        ("UPDATE transactions SET account_id = ? WHERE transaction_id = ?", 1),
    ]
    for sql, new_value in updates:
        with pytest.raises(sqlite3.IntegrityError, match="read-only"):
            connection.execute(sql, (new_value, transaction_id))
    row = connection.execute("SELECT * FROM transactions").fetchone()
    assert (row["amount_cents"], row["txn_date"], row["description"]) == (
        -1237,
        "2026-10-01",
        "Shop",
    )


# --- Bank row identity (fingerprint + occurrence) -------------------------
# These insert rows by raw SQL so the database rules themselves are tested,
# not the Python code that normally fills these columns.


def insert_identity_row(
    connection: sqlite3.Connection,
    account_id: int,
    source: str,
    fingerprint: str | None,
    occurrence: int | None,
) -> None:
    """Insert one transaction with the given source and identity columns.

    Bank rows get a real upload (created here) because the schema requires
    one; manual rows get no upload.
    """
    upload_id = None
    if source == "bank":
        upload_id = insert_upload(connection, account_id)
    connection.execute(
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source, fingerprint, occurrence)"
        " VALUES (?, ?, '2026-10-01', -450, 'NZD', 'Test Cafe', ?, ?, ?)",
        (account_id, upload_id, source, fingerprint, occurrence),
    )


def second_account(connection: sqlite3.Connection) -> int:
    """Add a second invented account and return its id."""
    return records.add_account(connection, "Savings", "Test Bank", "p2", "NZD")


@pytest.mark.parametrize(
    ("source", "fingerprint", "occurrence"),
    [
        ("bank", None, 1),  # bank row without a fingerprint
        ("bank", FINGERPRINT, None),  # bank row without an occurrence
        ("manual", FINGERPRINT, None),  # manual row with a fingerprint
        ("manual", None, 1),  # manual row with an occurrence
        ("bank", FINGERPRINT, 0),  # occurrences start at 1
    ],
)
def test_bad_identity_refused(
    connection: sqlite3.Connection,
    account_id: int,
    source: str,
    fingerprint: str | None,
    occurrence: int | None,
) -> None:
    """Check: identity columns that break the bank/manual rules are refused."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_identity_row(connection, account_id, source, fingerprint, occurrence)


def test_same_bank_row_twice_in_one_account_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the unique index refuses the same row loaded twice."""
    insert_identity_row(connection, account_id, "bank", FINGERPRINT, 1)
    with pytest.raises(sqlite3.IntegrityError):
        insert_identity_row(connection, account_id, "bank", FINGERPRINT, 1)


def test_same_fingerprint_next_occurrence_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: two identical real purchases are both kept (occurrence 1 and 2)."""
    insert_identity_row(connection, account_id, "bank", FINGERPRINT, 1)
    insert_identity_row(connection, account_id, "bank", FINGERPRINT, 2)
    count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 2


def test_same_identity_in_another_account_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the same row in a different account is not a duplicate."""
    insert_identity_row(connection, account_id, "bank", FINGERPRINT, 1)
    other_account_id = second_account(connection)
    insert_identity_row(connection, other_account_id, "bank", FINGERPRINT, 1)
    count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 2


def test_two_manual_rows_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: manual rows (NULL identity) never collide in the unique index."""
    insert_identity_row(connection, account_id, "manual", None, None)
    insert_identity_row(connection, account_id, "manual", None, None)
    count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 2


def test_different_fingerprint_same_occurrence_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: different rows may share occurrence 1."""
    insert_identity_row(connection, account_id, "bank", FINGERPRINT, 1)
    insert_identity_row(connection, account_id, "bank", OTHER_FINGERPRINT, 1)


# --- uploads.pending_skipped -----------------------------------------------


def test_upload_negative_pending_skipped_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a negative pending count is refused."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
            " duplicates_skipped, pending_skipped)"
            " VALUES (?, '2026-10-30T09:15:00Z', 'x.csv', 0, 0, ?)",
            (account_id, -1),
        )


def test_upload_pending_skipped_defaults_to_zero(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: an upload inserted without pending_skipped reads back 0."""
    insert_upload(connection, account_id)
    pending = connection.execute("SELECT pending_skipped FROM uploads").fetchone()[0]
    assert pending == 0


# --- investment_activity (brokerage history) -------------------------------
# Brokerage rows live in their own table, apart from `transactions`, so they
# can never reach spending or income. These tests insert rows by raw SQL so
# the table's own rules are tested.

INSERT_ACTIVITY_SQL = (
    "INSERT INTO investment_activity (account_id, upload_id, activity_date,"
    " as_of_date, action, symbol, description, quantity_ten_thousandths,"
    " price_ten_thousandths, fees_cents, amount_cents, currency, fingerprint,"
    " occurrence)"
    " VALUES (:account_id, :upload_id, :activity_date, :as_of_date, :action,"
    " :symbol, :description, :quantity_ten_thousandths, :price_ten_thousandths,"
    " :fees_cents, :amount_cents, :currency, :fingerprint, :occurrence)"
)


def insert_activity(connection: sqlite3.Connection, account_id: int, **values) -> int:
    """Insert one invented brokerage row, with overridable defaults.

    A real upload is created first because every activity row must come from
    a file. The SQL uses named placeholders (`:name`), which are filled from
    the dictionary, so the statement itself is fixed text.

    Returns:
        The new row's `activity_id`.
    """
    upload_id = insert_upload(connection, account_id)
    row = {
        "account_id": account_id,
        "upload_id": upload_id,
        "activity_date": "2026-10-01",
        "as_of_date": None,
        "action": "Buy",
        "symbol": "TEST",
        "description": "TEST INDEX FUND",
        "quantity_ten_thousandths": 105000,  # 10.5 shares
        "price_ten_thousandths": 1234567,  # $123.4567 per share
        "fees_cents": 0,
        "amount_cents": -129630,
        "currency": "USD",
        "fingerprint": FINGERPRINT,
        "occurrence": 1,
    }
    row.update(values)
    cursor = connection.execute(INSERT_ACTIVITY_SQL, row)
    return cursor.lastrowid


def test_investment_activity_table_exists(connection: sqlite3.Connection) -> None:
    """Check: the brokerage history table is created by the schema."""
    assert "investment_activity" in table_names(connection)


def test_investment_activity_cannot_be_updated(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the read-only trigger blocks an update of any column."""
    activity_id = insert_activity(connection, account_id)
    # Fixed statements (no f-strings) so SQL is never built from text.
    updates = [
        ("UPDATE investment_activity SET action = ? WHERE activity_id = ?", "Sell"),
        (
            "UPDATE investment_activity SET activity_date = ? WHERE activity_id = ?",
            "2026-10-02",
        ),
        (
            "UPDATE investment_activity SET quantity_ten_thousandths = ?"
            " WHERE activity_id = ?",
            1,
        ),
        ("UPDATE investment_activity SET amount_cents = ? WHERE activity_id = ?", 0),
        ("UPDATE investment_activity SET currency = ? WHERE activity_id = ?", "NZD"),
    ]
    for sql, new_value in updates:
        with pytest.raises(
            sqlite3.IntegrityError, match="investment activity is read-only"
        ):
            connection.execute(sql, (new_value, activity_id))
    row = connection.execute("SELECT * FROM investment_activity").fetchone()
    assert (row["action"], row["quantity_ten_thousandths"]) == ("Buy", 105000)


def test_investment_activity_same_identity_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the unique index refuses the same activity row loaded twice."""
    insert_activity(connection, account_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_activity(connection, account_id)


def test_investment_activity_next_occurrence_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: two identical real activity rows are both kept (occurrence 1, 2)."""
    insert_activity(connection, account_id, occurrence=1)
    insert_activity(connection, account_id, occurrence=2)
    count = connection.execute("SELECT COUNT(*) FROM investment_activity").fetchone()
    assert count[0] == 2


@pytest.mark.parametrize(
    "values",
    [
        {"activity_date": "10/01/2026"},  # not ISO
        {"activity_date": "2026-02-30"},  # not a real calendar date
        {"as_of_date": "09/30/2026"},  # "as of" date not ISO
        {"quantity_ten_thousandths": 10.5},  # REAL refused by STRICT
        {"price_ten_thousandths": 123.4567},  # REAL refused by STRICT
        {"currency": "usd"},  # not three capitals
        {"occurrence": 0},  # occurrences start at 1
        {"fingerprint": ""},  # empty fingerprint
        {"upload_id": None},  # every activity row comes from a file
    ],
)
def test_investment_activity_bad_values_refused(
    connection: sqlite3.Connection, account_id: int, values: dict
) -> None:
    """Check: values that break the table's rules are refused."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_activity(connection, account_id, **values)


def test_investment_activity_optional_values_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: an "as of" date, empty symbol, and NULL numbers are allowed.

    A NULL amount means "no cash amount", which is different from 0.
    """
    insert_activity(
        connection,
        account_id,
        as_of_date="2026-09-30",
        symbol="",
        action="Journal",  # an action the app does not know is still stored
        quantity_ten_thousandths=-105000,  # shares can leave the account
        price_ten_thousandths=None,
        fees_cents=None,
        amount_cents=None,
    )
    row = connection.execute("SELECT * FROM investment_activity").fetchone()
    assert row["amount_cents"] is None
    assert row["as_of_date"] == "2026-09-30"


def test_connect_registers_the_rule_matches_function(tmp_path) -> None:
    """Check: SQL can call rule_matches on a plain connection (whole words)."""
    connection = db.connect(tmp_path / "match.db")
    found = connection.execute("SELECT rule_matches('REWE MARKT', 'REWE')").fetchone()
    missed = connection.execute("SELECT rule_matches('BREWER', 'REWE')").fetchone()
    assert found[0] == 1
    assert missed[0] == 0
