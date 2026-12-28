"""Tests of the database's layout: that nothing is missing, and what it refuses.

First the layout is compared with the description in `layout_31.json`, which was written
while the app still made a new database by running 31 upgrade steps one after the other
(`describe_layout.py` says what is compared). Differences are planted on purpose, to
show that the comparison notices each kind.

The rest writes bad rows with plain SQL, past every check in the Python code, to show
that the tables themselves refuse them. All data is invented.
"""

import datetime
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import (
    add_brokerage_row,
    insert_claude_suggestion,
    insert_cross_source_pair,
    insert_remembered,
    raw_split,
)
from describe_layout import LAYOUT_FILE, describe, differences

from finance import (
    db,
    items,
    migrations,
    records,
    rules,
    sync_rows,
)
from finance.sync import snapshots


def saved_layout() -> dict:
    """Helper: the description of layout 31."""
    return json.loads(LAYOUT_FILE.read_text(encoding="utf-8"))


def described(connection: sqlite3.Connection) -> dict:
    """Helper: a description as it looks after being written as JSON and read again."""
    return json.loads(json.dumps(describe(connection)))


def test_a_new_database_has_the_saved_layout(new_app_template) -> None:
    """Every table, column, rule, link, index, trigger, view and starting row."""
    assert differences(saved_layout(), described(new_app_template)) == []


def test_the_saved_layout_is_complete() -> None:
    """The file holds as much as the database did when it was written."""
    saved = saved_layout()

    own_indexes = [
        index
        for table in saved["tables"].values()
        for index in table["indexes"]
        if index["made by"] == "c"
    ]
    assert saved["number"] == 31
    assert len(saved["tables"]) == 60
    assert len(own_indexes) == 81 - 32  # 32 more are made by SQLite itself.
    assert len(saved["triggers"]) == 64
    assert len(saved["views"]) == 4
    assert sum(len(rows) for rows in saved["starting rows"].values()) == 8


# --- Planted differences -----------------------------------------------------------


def rebuilt(template: sqlite3.Connection, old: str, new: str) -> sqlite3.Connection:
    """Helper: build the same database again, with one change in its SQL.

    Args:
        template: A new database.
        old: Text that stands somewhere in its SQL.
        new: What to put there instead.

    Returns:
        A connection to the changed copy, in memory.
    """
    copy = db.connect(":memory:")
    copy.execute("PRAGMA foreign_keys = OFF")
    seen = 0
    for kind in ("table", "index", "rows", "trigger", "view"):
        # The rows go in before the triggers, which would refuse a few of them.
        if kind == "rows":
            _copy_starting_rows(template, copy)
            continue
        # An index SQLite made by itself has no text: it comes back with its table.
        parts = template.execute(
            "SELECT sql FROM sqlite_master WHERE type = ? AND sql IS NOT NULL"
            " ORDER BY rowid",
            (kind,),
        ).fetchall()
        script = "\n".join(f"{sql};" for (sql,) in parts)
        seen += script.count(old)
        copy.executescript(script.replace(old, new))
    assert seen == 1, "the text to change must stand there exactly once"
    copy.execute(f"PRAGMA user_version = {migrations.current_version(template):d}")
    return copy


def _copy_starting_rows(template: sqlite3.Connection, copy: sqlite3.Connection) -> None:
    """Helper: put the rows of a new database into the copy."""
    for table, rows in describe(template)["starting rows"].items():
        marks = ", ".join("?" for _ in rows[0])
        copy.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)


# What is changed -> the old text, the new text, and where the difference must be named.
PLANTED = {
    "a column's type": (
        "available_cents INTEGER,",
        "available_cents TEXT,",
        "tables > balance_snapshots > columns",
    ),
    "a column's name": (
        "last_transaction_id INTEGER NOT NULL",
        "newest_transaction_id INTEGER NOT NULL",
        "tables > outside_estimates > columns",
    ),
    "the order of columns": (
        "typed_at            TEXT NOT NULL,\n    last_transaction_id INTEGER NOT NULL,",
        "last_transaction_id INTEGER NOT NULL,\n    typed_at            TEXT NOT NULL,",
        "tables > outside_estimates > columns",
    ),
    "a column that may be empty": (
        "failed_currencies TEXT NOT NULL",
        "failed_currencies TEXT",
        "tables > rate_fetches > columns",
    ),
    "a default": (
        "status                    TEXT NOT NULL DEFAULT 'held'",
        "status                    TEXT NOT NULL DEFAULT 'sold'",
        "tables > items > columns",
    ),
    "a rule": (
        "CHECK (charge_count >= 3)",
        "CHECK (charge_count >= 2)",
        "tables > monthly_charges > rules",
    ),
    "the name of a rule": (
        "CONSTRAINT rate_is_positive",
        "CONSTRAINT rate_is_above_zero",
        "tables > fx_rates > rules",
    ),
    "a key that must be unique": (
        "key    TEXT NOT NULL UNIQUE",
        "key    TEXT NOT NULL",
        "tables > shortcut_keys > indexes",
    ),
    "a link to another table": (
        "sent_to     TEXT REFERENCES people (person_id)",
        "sent_to     TEXT",
        "tables > brokerage_marks > links",
    ),
    "what a link does on deleting": (
        "rule_id  INTEGER NOT NULL REFERENCES rules (rule_id) ON DELETE CASCADE",
        "rule_id  INTEGER NOT NULL REFERENCES rules (rule_id)",
        "tables > rule_extra_categories > links",
    ),
    "how a text is compared": (
        "shop_key   TEXT PRIMARY KEY",
        "shop_key   TEXT COLLATE NOCASE PRIMARY KEY",
        "tables > shops_not_offered > telling words",
    ),
    "a table that is not strict": (
        "CONSTRAINT due_job_is_known"
        " CHECK (job IN ('shop_memory', 'monthly_charges'))\n) STRICT",
        "CONSTRAINT due_job_is_known"
        " CHECK (job IN ('shop_memory', 'monthly_charges'))\n)",
        "tables > category_jobs_due > options",
    ),
    "a table's row numbers": (
        ") STRICT, WITHOUT ROWID",
        ") STRICT",
        "tables > person_set_members > options",
    ),
    "an index": (
        "CREATE INDEX stays_by_start ON stays (start_date);",
        "",
        "tables > stays > indexes",
    ),
    "which rows an index covers": (
        "ON deleted_transactions (copy_of) WHERE copy_of IS NOT NULL",
        "ON deleted_transactions (copy_of)",
        "tables > deleted_transactions > indexes",
    ),
    "a trigger": (
        "A flight link cannot be changed",
        "A flight link can be changed",
        "triggers > flight_links_cannot_be_updated",
    ),
    "a new table": (
        "CREATE TABLE carried_since",
        "CREATE TABLE one_more (number INTEGER);\nCREATE TABLE carried_since",
        "tables > one_more: is new",
    ),
}


def test_an_unchanged_copy_shows_no_difference(new_app_template) -> None:
    """Otherwise the tests below would prove nothing. Spaces and comments do not count.

    The table keeps its comment inside, so this also shows that one is left out.
    """
    copy = rebuilt(
        new_app_template,
        "CREATE TABLE carried_since (",
        "CREATE TABLE   carried_since ( -- CHECK (nothing)\n",
    )

    assert differences(described(new_app_template), described(copy)) == []


@pytest.mark.parametrize("kind", PLANTED)
def test_a_planted_difference_is_found(new_app_template, kind: str) -> None:
    """Each kind of difference is named, at the place where it was made."""
    old, new, place = PLANTED[kind]

    copy = rebuilt(new_app_template, old, new)

    found = differences(described(new_app_template), described(copy))
    assert any(line.startswith(f"layout > {place}") for line in found), found


# What is done to the copy after it was built -> where the difference must be named.
DONE_LATER = {
    "PRAGMA user_version = 30": "number",
    "DROP TABLE carried_since": "tables > carried_since: is missing",
    "DROP TRIGGER flight_links_cannot_be_updated": "tables > flight_links > triggers",
    "DROP VIEW v_effective_transactions": "views > v_effective_transactions",
    "UPDATE app_switches SET is_on = 0": "starting rows > app_switches",
    "DELETE FROM everybody_since": "starting rows > everybody_since: is missing",
    "INSERT INTO carried_since VALUES (1, '2026-01-01')": "starting rows > carried",
}


@pytest.mark.parametrize("statement", DONE_LATER)
def test_a_later_change_is_found(new_app_template, statement: str) -> None:
    """A changed number, a missing part and another starting row are named too."""
    copy = rebuilt(
        new_app_template, "CREATE TABLE carried_since", "CREATE TABLE carried_since"
    )
    copy.execute(statement)

    found = differences(described(new_app_template), described(copy))
    place = f"layout > {DONE_LATER[statement]}"
    assert any(line.startswith(place) for line in found), found


def test_the_order_of_triggers_and_indexes_counts(new_app_template) -> None:
    """The newest trigger runs first, so another order can give another message."""
    copy = rebuilt(
        new_app_template, "CREATE TABLE carried_since", "CREATE TABLE carried_since"
    )
    for kind, table in (("trigger", "flight_links"), ("index", "stays")):
        name, sql = copy.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = ? AND tbl_name = ?"
            " ORDER BY rowid",
            (kind, table),
        ).fetchone()
        copy.execute(f"DROP {kind} {name}")
        # Without something in its old place, SQLite would put it back there.
        copy.execute(f"CREATE TABLE filler_{kind} (number INTEGER)")
        copy.execute(sql)

    found = differences(described(new_app_template), described(copy))
    assert any("flight_links > triggers" in line for line in found), found
    assert any("stays > indexes" in line for line in found), found


# --- A new database ---

NEW_VIEW_COLUMNS = [
    "account_name",
    "account_type",
    "item_id",
    "item_role",
    "money_in_kind",
    "original_amount_cents",
    "piece_count",
]

# Added to the view: rules, transfers, reporting currency.
STEP_5_VIEW_COLUMNS = [
    "category_source",
    "rule_id",
    "rule_pattern",
    "transfer_pair_id",
    "transfer_partner_id",
    "transfer_made_by",
    "partner_txn_date",
    "partner_account_name",
]


# Added to the view: who funded a row, and the other account
# of a transfer pair.
STEP_7_VIEW_COLUMNS = ["funded_by", "partner_owner"]

# Added to the view: where a row was spent, and flights.
STEP_8_VIEW_COLUMNS = [
    "place_id",
    "place_name",
    "place_source",
    "omit_from_map",
    "flight_id",
]


def column_names(connection: sqlite3.Connection, table: str) -> list[str]:
    """Helper: the column names of a table or view, in order."""
    # Table names cannot be passed as `?` parameters; these come from the
    # test file itself, never from outside.
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return [row["name"] for row in rows]


# The three insert-only tables that remember every split.
HISTORY_TABLES = ["split_versions", "split_version_pieces", "split_version_links"]


def test_fresh_database_has_everything(connection: sqlite3.Connection) -> None:
    """Check: a new database has the newest layout, columns, and tables."""
    assert migrations.current_version(connection) == migrations.LATEST_LAYOUT
    assert "account_type" in column_names(connection, "accounts")
    assert "money_in_kind" in column_names(connection, "overrides")
    assert "name" in column_names(connection, "items")
    assert "role" in column_names(connection, "item_links")
    view_columns = column_names(connection, "v_effective_transactions")
    for column in NEW_VIEW_COLUMNS + STEP_5_VIEW_COLUMNS + STEP_7_VIEW_COLUMNS:
        assert column in view_columns
    for column in STEP_8_VIEW_COLUMNS:
        assert column in view_columns
    assert column_names(connection, "rules") == [
        "rule_id",
        "pattern",
        "category",
        "account_id",
        "place_id",
        "needs_review",
        "note",
        "direction",
    ]
    assert column_names(connection, "categories") == ["name", "group_name", "meaning"]
    assert "usual_amount_cents" in column_names(connection, "monthly_charges")
    assert "out_transaction_id" in column_names(connection, "transfer_pairs")
    assert "per_euro_millionths" in column_names(connection, "fx_rates")
    for table in HISTORY_TABLES:
        assert column_names(connection, table)
    assert "split_id" in column_names(connection, "item_links")


def test_create_schema_twice_changes_nothing(connection: sqlite3.Connection) -> None:
    """Check: running create_schema again keeps the layout and every row."""
    records.add_account(connection, "Acc", "Test Bank", "p1", "USD")
    db.create_schema(connection)
    assert migrations.current_version(connection) == migrations.LATEST_LAYOUT
    count = connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    assert count == 1


def test_failed_migration_changes_nothing(tmp_path: Path) -> None:
    """Check: a migration that fails halfway is rolled back completely."""
    bad_migration = tmp_path / "0032_bad.sql"
    bad_migration.write_text(
        "BEGIN;\nCREATE TABLE half_done (x INTEGER);\nTHIS IS NOT SQL;\nCOMMIT;\n",
        encoding="utf-8",
    )
    fresh = db.connect(tmp_path / "bad.db")
    db.create_schema(fresh)

    with pytest.raises(sqlite3.Error):
        migrations.apply_migrations(fresh, [bad_migration])

    assert migrations.current_version(fresh) == 31
    tables = fresh.execute("SELECT name FROM sqlite_master WHERE type='table'")
    assert "half_done" not in {row["name"] for row in tables}
    fresh.close()


def test_migration_without_version_line_is_refused(tmp_path: Path) -> None:
    """Check: a migration that forgets PRAGMA user_version raises RuntimeError."""
    forgetful = tmp_path / "0032_forgetful.sql"
    forgetful.write_text("BEGIN;\nCREATE TABLE x (y INTEGER);\nCOMMIT;\n")
    fresh = db.connect(tmp_path / "forgetful.db")
    db.create_schema(fresh)

    with pytest.raises(RuntimeError, match="user_version"):
        migrations.apply_migrations(fresh, [forgetful])
    fresh.close()


# --- Items and accounts ------------------------------------------------------------


def add_item_row(connection: sqlite3.Connection, **values: object) -> None:
    """Helper: insert an item by raw SQL, with overridable defaults."""
    row = {
        "name": "Couch",
        "status": "held",
        "cents": None,
        "currency": None,
    }
    row.update(values)
    connection.execute(
        "INSERT INTO items (name, status, estimated_resale_cents,"
        " estimated_resale_currency) VALUES (?, ?, ?, ?)",
        (row["name"], row["status"], row["cents"], row["currency"]),
    )


@pytest.mark.parametrize(
    "bad_values",
    [
        {"name": ""},
        {"status": "lost"},
        {"cents": 1000},
        {"currency": "USD"},
        {"cents": 1000, "currency": "usd"},
    ],
)
def test_items_table_refuses_bad_rows(
    connection: sqlite3.Connection, bad_values: dict[str, object]
) -> None:
    """Check: the items table refuses each kind of bad row."""
    with pytest.raises(sqlite3.IntegrityError):
        add_item_row(connection, **bad_values)


def test_account_type_and_money_in_kind_are_checked(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: unknown account types and money-in kinds are refused."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO accounts (name, bank, owner, currency, account_type)"
            " VALUES ('Loan', 'Test Bank', 'p1', 'USD', 'loan')"
        )
    transaction_id = add_txn(-100)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO overrides (transaction_id, money_in_kind) VALUES (?, 'gift')",
            (transaction_id,),
        )


def test_item_link_rules(connection: sqlite3.Connection, add_txn) -> None:
    """Check: bad roles, second links, and missing items are all refused."""
    add_item_row(connection)
    transaction_id = add_txn(-100)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO item_links (transaction_id, item_id, role)"
            " VALUES (?, 1, 'gift')",
            (transaction_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO item_links (transaction_id, item_id, role)"
            " VALUES (?, 99, 'purchase')",
            (transaction_id,),
        )
    connection.execute(
        "INSERT INTO item_links (transaction_id, item_id, role)"
        " VALUES (?, 1, 'purchase')",
        (transaction_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO item_links (transaction_id, item_id, role)"
            " VALUES (?, 1, 'cost')",
            (transaction_id,),
        )


# --- Rules, transfer pairs and exchange rates --------------------------------------


def add_rule_row(
    connection: sqlite3.Connection,
    pattern: str = "TEST CAFE",
    category: str = "eating out",
    account_id: int | None = None,
) -> None:
    """Helper: insert a rule by raw SQL."""
    connection.execute(
        "INSERT INTO rules (pattern, category, account_id) VALUES (?, ?, ?)",
        (pattern, category, account_id),
    )


@pytest.mark.parametrize(
    "bad_values",
    [
        {"pattern": ""},
        {"pattern": "   "},
        {"pattern": " outer spaces "},
        {"category": ""},
        {"category": "uncategorized"},
        {"account_id": 999},
    ],
)
def test_rules_table_refuses_bad_rows(
    connection: sqlite3.Connection, bad_values: dict[str, object]
) -> None:
    """Check: the rules table refuses each kind of bad row."""
    with pytest.raises(sqlite3.IntegrityError):
        add_rule_row(connection, **bad_values)


def test_rule_text_is_unique_per_scope(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: same text twice in one scope is refused, other scopes are fine."""
    other_account = records.add_account(connection, "Other", "Test Bank", "p2", "NZD")
    add_rule_row(connection, "TEST CAFE")
    with pytest.raises(sqlite3.IntegrityError):
        add_rule_row(connection, "test cafe")
    # The same text scoped to an account is a different rule.
    add_rule_row(connection, "TEST CAFE", account_id=account_id)
    add_rule_row(connection, "TEST CAFE", account_id=other_account)
    with pytest.raises(sqlite3.IntegrityError):
        add_rule_row(connection, "Test Cafe", account_id=account_id)


def add_pair_row(
    connection: sqlite3.Connection,
    out_id: int,
    in_id: int,
    status: str = "confirmed",
    made_by: str = "detected",
) -> None:
    """Helper: insert a transfer pair by raw SQL."""
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, ?, ?, '2026-10-31T09:00:00')",
        (out_id, in_id, status, made_by),
    )


def add_two_accounts_rows(
    connection: sqlite3.Connection, out_cents: int, in_cents: int, in_currency: str
) -> tuple[int, int]:
    """Helper: an out row in one account and an in row in another."""
    first = records.add_account(connection, "Pair A", "Test Bank", "p1", "USD")
    second = records.add_account(connection, "Pair B", "Test Bank", "p1", "USD")
    day = datetime.date(2026, 10, 1)
    out_id = records.add_transaction(connection, first, day, out_cents, "USD", "OUT")
    in_id = records.add_transaction(
        connection, second, day, in_cents, in_currency, "IN"
    )
    return out_id, in_id


@pytest.mark.parametrize(
    ("out_cents", "in_cents", "in_currency"),
    [
        (500, -500, "USD"),  # the "out" row is money in
        (-500, 499, "USD"),  # not exactly opposite
        (-500, -500, "NZD"),  # even across currencies, money in must be money in
    ],
)
def test_pair_rows_must_match(
    connection: sqlite3.Connection, out_cents: int, in_cents: int, in_currency: str
) -> None:
    """Check: the trigger refuses a pair that is not money out and money in.

    A pair in the same currency must be exactly opposite. A pair in different
    currencies is allowed; how close the amounts are is
    checked in Python.
    """
    out_id, in_id = add_two_accounts_rows(connection, out_cents, in_cents, in_currency)
    with pytest.raises(sqlite3.IntegrityError):
        add_pair_row(connection, out_id, in_id)


def test_pair_in_the_same_account_is_refused(
    connection: sqlite3.Connection, account_id: int, add_txn
) -> None:
    """Check: both rows in one account cannot be a transfer."""
    out_id = add_txn(-500, "NZD")
    in_id = add_txn(500, "NZD")
    with pytest.raises(sqlite3.IntegrityError):
        add_pair_row(connection, out_id, in_id)


def test_pair_uniqueness_and_updates(connection: sqlite3.Connection) -> None:
    """Check: one record per pair, one confirmed pair per row, reject-only edits."""
    out_id, in_id = add_two_accounts_rows(connection, -500, 500, "USD")
    third = records.add_account(connection, "Pair C", "Test Bank", "p2", "USD")
    extra_in = records.add_transaction(
        connection, third, datetime.date(2026, 10, 2), 500, "USD", "IN 2"
    )

    add_pair_row(connection, out_id, in_id)
    with pytest.raises(sqlite3.IntegrityError):
        add_pair_row(connection, out_id, in_id)
    # The out row is already in a confirmed pair.
    with pytest.raises(sqlite3.IntegrityError):
        add_pair_row(connection, out_id, extra_in)
    # ...but it may be in a rejected record for another candidate.
    add_pair_row(connection, out_id, extra_in, status="rejected", made_by="user")

    for bad_update in (
        "UPDATE transfer_pairs SET made_by = 'user' WHERE pair_id = 1",
        "UPDATE transfer_pairs SET in_transaction_id = 99 WHERE pair_id = 1",
        "UPDATE transfer_pairs SET status = 'confirmed' WHERE pair_id = 2",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(bad_update)
    connection.execute(
        "UPDATE transfer_pairs SET status = 'rejected' WHERE pair_id = 1"
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE transfer_pairs SET status = 'confirmed' WHERE pair_id = 1"
        )


@pytest.mark.parametrize(
    "bad_values",
    [{"status": "maybe"}, {"made_by": "robot"}],
)
def test_pair_status_and_maker_are_checked(
    connection: sqlite3.Connection, bad_values: dict[str, str]
) -> None:
    """Check: unknown status or made_by text is refused."""
    out_id, in_id = add_two_accounts_rows(connection, -500, 500, "USD")
    with pytest.raises(sqlite3.IntegrityError):
        add_pair_row(connection, out_id, in_id, **bad_values)


def add_rate_row(
    connection: sqlite3.Connection,
    rate_date: str = "2026-10-01",
    currency: str = "NZD",
    millionths: int = 1_800_000,
) -> None:
    """Helper: insert an exchange rate by raw SQL."""
    connection.execute(
        "INSERT INTO fx_rates (rate_date, currency, per_euro_millionths, source,"
        " fetched_at) VALUES (?, ?, ?, 'test', '2026-10-31T09:00:00')",
        (rate_date, currency, millionths),
    )


@pytest.mark.parametrize(
    "bad_values",
    [
        {"currency": "EUR"},
        {"currency": "nzd"},
        {"currency": "NZDX"},
        {"millionths": 0},
        {"millionths": -5},
        {"rate_date": "2025-02-30"},
    ],
)
def test_fx_rates_refuses_bad_rows(
    connection: sqlite3.Connection, bad_values: dict[str, object]
) -> None:
    """Check: the rates table refuses each kind of bad row."""
    with pytest.raises(sqlite3.IntegrityError):
        add_rate_row(connection, **bad_values)


def test_fx_rates_are_never_overwritten(connection: sqlite3.Connection) -> None:
    """Check: a second rate for the same day is ignored and updates are refused."""
    add_rate_row(connection, millionths=1_800_000)
    connection.execute(
        "INSERT INTO fx_rates VALUES ('2026-10-01', 'NZD', 1900000, 'x', 'y')"
        " ON CONFLICT DO NOTHING"
    )
    stored = connection.execute("SELECT per_euro_millionths FROM fx_rates").fetchone()
    assert stored[0] == 1_800_000
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE fx_rates SET per_euro_millionths = 5")


BANK_FINGERPRINT = "a" * 64


def add_bank_row(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    description: str,
    occurrence: int,
) -> int:
    """Helper: insert a bank row by raw SQL (bank rows need a fingerprint)."""
    cursor = connection.execute(
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source, fingerprint, occurrence)"
        " VALUES (?, '2026-10-01', ?, 'USD', ?, 'bank', ?, ?)",
        (account_id, cents, description, BANK_FINGERPRINT, occurrence),
    )
    return int(cursor.lastrowid)


def add_piece(
    connection: sqlite3.Connection, parent_id: int, number: int, cents: int
) -> None:
    """Helper: insert a split piece by raw SQL."""
    connection.execute(
        "INSERT INTO transaction_splits (parent_transaction_id, piece_number,"
        " amount_cents, category) VALUES (?, ?, ?, 'groceries')",
        (parent_id, number, cents),
    )


# --- Split receipts and items ------------------------------------------------------


def make_item(connection: sqlite3.Connection, name: str = "Van") -> int:
    """Helper: insert an item and return its id."""
    cursor = connection.execute("INSERT INTO items (name) VALUES (?)", (name,))
    return int(cursor.lastrowid)


def add_link(
    connection: sqlite3.Connection,
    transaction_id: int,
    item_id: int,
    role: str,
    split_id: int | None = None,
) -> None:
    """Helper: insert an item link by raw SQL."""
    connection.execute(
        "INSERT INTO item_links (transaction_id, split_id, item_id, role)"
        " VALUES (?, ?, ?, ?)",
        (transaction_id, split_id, item_id, role),
    )


def test_bank_rows_are_read_only_but_manual_rows_are_limited(
    connection: sqlite3.Connection, account_id: int, add_txn
) -> None:
    """Check: the bank-row and manual-row triggers allow and refuse the right edits."""
    bank_id = add_bank_row(connection, account_id, -500, "BANK ROW", 1)
    with pytest.raises(sqlite3.IntegrityError, match="read-only"):
        connection.execute(
            "UPDATE transactions SET description = 'x' WHERE transaction_id = ?",
            (bank_id,),
        )

    manual_id = add_txn(-1000)
    connection.execute(
        "UPDATE transactions SET txn_date = '2026-11-01', amount_cents = -2000,"
        " description = 'Fixed' WHERE transaction_id = ?",
        (manual_id,),
    )
    other_account = records.add_account(connection, "Other", "Test Bank", "p2", "NZD")
    for bad_update in (
        "UPDATE transactions SET account_id = {other} WHERE transaction_id = {row}",
        "UPDATE transactions SET currency = 'USD' WHERE transaction_id = {row}",
        "UPDATE transactions SET amount_cents = 0 WHERE transaction_id = {row}",
        "UPDATE transactions SET txn_date = '2026-02-30' WHERE transaction_id = {row}",
    ):
        # The statements come from this test file, never from outside.
        sql = bad_update.format(other=other_account, row=manual_id)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(sql)


def test_manual_amount_cannot_change_while_split(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a split manual row keeps its amount."""
    manual_id = add_txn(-1000)
    add_piece(connection, manual_id, 1, -600)
    add_piece(connection, manual_id, 2, -400)
    with pytest.raises(sqlite3.IntegrityError, match="break up"):
        connection.execute(
            "UPDATE transactions SET amount_cents = -2000 WHERE transaction_id = ?",
            (manual_id,),
        )
    # The date and description are free to change.
    connection.execute(
        "UPDATE transactions SET description = 'Fixed' WHERE transaction_id = ?",
        (manual_id,),
    )


def test_manual_row_in_a_confirmed_pair_keeps_date_and_amount(
    connection: sqlite3.Connection,
) -> None:
    """Check: a transfer half cannot change its amount or date."""
    first = records.add_account(connection, "Pair A", "Test Bank", "p1", "USD")
    second = records.add_account(connection, "Pair B", "Test Bank", "p1", "USD")
    day = datetime.date(2026, 10, 1)
    out_id = records.add_transaction(connection, first, day, -500, "USD", "OUT")
    in_id = records.add_transaction(connection, second, day, 500, "USD", "IN")
    add_pair_row(connection, out_id, in_id)
    for column, value in (("amount_cents", -600), ("txn_date", "2026-10-02")):
        # The column names come from this test file, never from outside.
        sql = f"UPDATE transactions SET {column} = ? WHERE transaction_id = ?"
        with pytest.raises(sqlite3.IntegrityError, match="transfer"):
            connection.execute(sql, (value, out_id))
    connection.execute(
        "UPDATE transactions SET description = 'Moved' WHERE transaction_id = ?",
        (out_id,),
    )


def test_linked_manual_row_cannot_flip_direction(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a linked row keeps its sign but may change size."""
    manual_id = add_txn(-1000)
    add_link(connection, manual_id, make_item(connection), "purchase")
    with pytest.raises(sqlite3.IntegrityError, match="money in and money out"):
        connection.execute(
            "UPDATE transactions SET amount_cents = 1000 WHERE transaction_id = ?",
            (manual_id,),
        )
    connection.execute(
        "UPDATE transactions SET amount_cents = -3000 WHERE transaction_id = ?",
        (manual_id,),
    )


def make_version(
    connection: sqlite3.Connection, transaction_id: int, number: int = 1
) -> int:
    """Helper: insert a split version with one piece and one link."""
    cursor = connection.execute(
        "INSERT INTO split_versions (transaction_id, version_number, saved_at)"
        " VALUES (?, ?, '2026-11-01T14:05:00')",
        (transaction_id, number),
    )
    version_id = int(cursor.lastrowid)
    connection.execute(
        "INSERT INTO split_version_pieces (version_id, piece_number, amount_cents)"
        " VALUES (?, 1, -100)",
        (version_id,),
    )
    connection.execute(
        "INSERT INTO split_version_links"
        " (version_id, piece_number, moment, item_id, item_name, role)"
        " VALUES (?, 1, 'saved', 1, 'Van', 'cost')",
        (version_id,),
    )
    return version_id


def test_history_tables_are_insert_only(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: history rows can never be deleted or changed."""
    version_id = make_version(connection, add_txn(-500))
    refused = [
        "DELETE FROM split_versions",
        "DELETE FROM split_version_pieces",
        "DELETE FROM split_version_links",
        "UPDATE split_version_pieces SET amount_cents = -1",
        "UPDATE split_version_links SET item_name = 'Other'",
        "UPDATE split_versions SET saved_at = '2027-01-01T00:00:00'",
        "UPDATE split_versions SET version_number = 2",
        "UPDATE split_versions SET end_kind = 'replaced'",
        "UPDATE split_versions SET end_kind = 'gone', ended_at = 'x'",
    ]
    for sql in refused:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(sql)

    # A version may be ended once, and never again.
    connection.execute(
        "UPDATE split_versions SET end_kind = 'undone',"
        " ended_at = '2026-11-01T15:00:00' WHERE version_id = ?",
        (version_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE split_versions SET end_kind = 'replaced',"
            " ended_at = '2026-11-02T15:00:00' WHERE version_id = ?",
            (version_id,),
        )


def test_only_one_current_version_per_receipt(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: split_versions_one_current refuses a second current version."""
    transaction_id = add_txn(-500)
    make_version(connection, transaction_id, 1)
    with pytest.raises(sqlite3.IntegrityError):
        make_version(connection, transaction_id, 2)


def test_item_link_fits_its_row(connection: sqlite3.Connection, add_txn) -> None:
    """Check: the link trigger refuses every link that does not fit its row."""
    item_id = make_item(connection)
    out_row = add_txn(-1000)
    in_row = add_txn(1000)
    other_row = add_txn(-800)

    # Direction: a sale needs money in; anything else needs money out.
    with pytest.raises(sqlite3.IntegrityError, match="sale"):
        add_link(connection, out_row, item_id, "sale")
    with pytest.raises(sqlite3.IntegrityError, match="money going out"):
        add_link(connection, in_row, item_id, "cost")

    # A split receipt is linked through its pieces, never as a whole, and a
    # piece of another transaction is refused.
    add_piece(connection, out_row, 1, -600)
    add_piece(connection, out_row, 2, -400)
    with pytest.raises(sqlite3.IntegrityError, match="pieces"):
        add_link(connection, out_row, item_id, "cost")
    piece_id = connection.execute(
        "SELECT MIN(split_id) FROM transaction_splits"
    ).fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="different transaction"):
        add_link(connection, other_row, item_id, "cost", split_id=piece_id)
    add_link(connection, out_row, item_id, "cost", split_id=piece_id)

    # Changing a role is checked too.
    with pytest.raises(sqlite3.IntegrityError, match="sale"):
        connection.execute("UPDATE item_links SET role = 'sale'")


def test_item_link_refused_in_a_confirmed_pair(
    connection: sqlite3.Connection,
) -> None:
    """Check: a row in a confirmed transfer cannot be linked."""
    out_id, in_id = add_two_accounts_rows(connection, -500, 500, "USD")
    add_pair_row(connection, out_id, in_id)
    with pytest.raises(sqlite3.IntegrityError, match="transfer"):
        add_link(connection, out_id, make_item(connection), "cost")


def test_piece_refused_while_parent_has_a_whole_row_link(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: split_piece_parent_not_linked refuses a piece under a linked row."""
    transaction_id = add_txn(-1000)
    add_link(connection, transaction_id, make_item(connection), "cost")
    with pytest.raises(sqlite3.IntegrityError, match="item link"):
        add_piece(connection, transaction_id, 1, -600)


def test_one_link_per_row_and_per_piece(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the two partial unique indexes allow one link each."""
    item_id = make_item(connection)
    whole = add_txn(-1000)
    add_link(connection, whole, item_id, "cost")
    with pytest.raises(sqlite3.IntegrityError):
        add_link(connection, whole, item_id, "fee")

    receipt = add_txn(-900)
    add_piece(connection, receipt, 1, -500)
    add_piece(connection, receipt, 2, -400)
    first_piece, second_piece = [
        row[0] for row in connection.execute("SELECT split_id FROM transaction_splits")
    ]
    add_link(connection, receipt, item_id, "cost", split_id=first_piece)
    add_link(connection, receipt, item_id, "fee", split_id=second_piece)
    with pytest.raises(sqlite3.IntegrityError):
        add_link(connection, receipt, item_id, "cost", split_id=first_piece)


# --- Who paid ----------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "p1", "p2", "p1+p2"])
def test_funded_by_accepts_people_and_nothing(
    connection: sqlite3.Connection, value: str | None
) -> None:
    """Check: funded_by may be NULL or any people-vocabulary value."""
    account = records.add_account(connection, "A", "Test Bank", "p1", "USD")
    transaction_id = add_bank_row(connection, account, -100, "TEST", 1)
    connection.execute(
        "INSERT INTO overrides (transaction_id, funded_by) VALUES (?, ?)",
        (transaction_id, value),
    )


@pytest.mark.parametrize("value", ["X", "q", "", "p1+p2+X"])
def test_funded_by_refuses_anything_else(
    connection: sqlite3.Connection, value: str
) -> None:
    """Check: the database refuses a funded_by outside NULL, p1, p2, p1+p2."""
    account = records.add_account(connection, "A", "Test Bank", "p1", "USD")
    transaction_id = add_bank_row(connection, account, -100, "TEST", 1)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO overrides (transaction_id, funded_by) VALUES (?, ?)",
            (transaction_id, value),
        )


# --- Places, stays, flights and their links ----------------------------------------


def add_place_row(
    connection: sqlite3.Connection,
    name: str = "Testland",
    latitude: float = 10.0,
    longitude: float = 20.0,
    parent_id: int | None = None,
) -> int:
    """Helper: insert a place by raw SQL and return its id."""
    cursor = connection.execute(
        "INSERT INTO places (name, latitude, longitude, parent_id) VALUES (?, ?, ?, ?)",
        (name, latitude, longitude, parent_id),
    )
    return int(cursor.lastrowid)


def add_stay_row(connection: sqlite3.Connection, **values: object) -> None:
    """Helper: insert a stay by raw SQL, with overridable defaults."""
    row: dict[str, object] = {
        "place_id": None,
        "person": "p1",
        "start_date": "2026-10-01",
        "end_date": "2026-10-10",
    }
    row.update(values)
    if row["place_id"] is None:
        row["place_id"] = add_place_row(connection, "Stayland")
    connection.execute(
        "INSERT INTO stays (place_id, person, start_date, end_date)"
        " VALUES (?, ?, ?, ?)",
        (row["place_id"], row["person"], row["start_date"], row["end_date"]),
    )


def add_airport_row(
    connection: sqlite3.Connection,
    code: str = "AAA",
    latitude: float = 1.0,
    longitude: float = 2.0,
    name: str = "Test Airport",
) -> None:
    """Helper: insert an airport by raw SQL."""
    connection.execute(
        "INSERT INTO airports (code, name, latitude, longitude) VALUES (?, ?, ?, ?)",
        (code, name, latitude, longitude),
    )


def add_flight_row(connection: sqlite3.Connection, **values: object) -> int:
    """Helper: insert a flight (airports AAA and BBB are made if missing)."""
    row: dict[str, object] = {
        "origin": "AAA",
        "destination": "BBB",
        "kind": "one_way",
        "depart": "2026-10-05",
        "return": None,
        "travelers": "p1+p2",
        "cost": None,
        "currency": None,
    }
    row.update(values)
    for code in ("AAA", "BBB"):
        connection.execute(
            "INSERT OR IGNORE INTO airports (code, name, latitude, longitude)"
            " VALUES (?, 'Test Airport', 1.0, 2.0)",
            (code,),
        )
    cursor = connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " return_date, travelers, manual_cost_cents, manual_cost_currency)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row["origin"],
            row["destination"],
            row["kind"],
            row["depart"],
            row["return"],
            row["travelers"],
            row["cost"],
            row["currency"],
        ),
    )
    return int(cursor.lastrowid)


def add_flight_link(
    connection: sqlite3.Connection,
    flight_id: int,
    transaction_id: int,
    split_id: int | None = None,
) -> None:
    """Helper: insert a flight link by raw SQL."""
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
        " VALUES (?, ?, ?)",
        (flight_id, transaction_id, split_id),
    )


def add_omit_link(
    connection: sqlite3.Connection,
    out_id: int,
    in_id: int,
    out_split_id: int | None = None,
    in_split_id: int | None = None,
) -> None:
    """Helper: insert an omit link by raw SQL."""
    connection.execute(
        "INSERT INTO omit_links (out_transaction_id, out_split_id,"
        " in_transaction_id, in_split_id) VALUES (?, ?, ?, ?)",
        (out_id, out_split_id, in_id, in_split_id),
    )


def piece_ids(connection: sqlite3.Connection, parent_id: int) -> list[int]:
    """Helper: the split ids of a receipt, in piece order."""
    rows = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE parent_transaction_id = ?"
        " ORDER BY piece_number",
        (parent_id,),
    ).fetchall()
    return [row[0] for row in rows]


@pytest.mark.parametrize(
    "bad_values",
    [
        {"name": ""},
        {"name": " Padded "},
        {"latitude": 90.5},
        {"latitude": -91.0},
        {"longitude": 180.5},
        {"longitude": -181.0},
        {"name": "TESTLAND"},  # differs only by capitals from the first place
    ],
)
def test_places_table_refuses_bad_rows(
    connection: sqlite3.Connection, bad_values: dict[str, object]
) -> None:
    """Check: the places table refuses bad names, coordinates, and repeats."""
    add_place_row(connection, "Testland")
    with pytest.raises(sqlite3.IntegrityError):
        add_place_row(connection, **{"name": "Other", **bad_values})


def test_place_cannot_be_its_own_parent(connection: sqlite3.Connection) -> None:
    """Check: a place may not point at itself."""
    place = add_place_row(connection, "Testland")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE places SET parent_id = place_id WHERE place_id = ?", (place,)
        )


def test_places_stay_two_levels_deep(connection: sqlite3.Connection) -> None:
    """Check: a parent cannot have a parent, and a parent cannot be re-parented."""
    country = add_place_row(connection, "Testland")
    city = add_place_row(connection, "Testville", parent_id=country)
    other_country = add_place_row(connection, "Otherland")

    # A city under a city (on insert and on update) is refused.
    with pytest.raises(sqlite3.IntegrityError, match="top-level"):
        add_place_row(connection, "Tinytown", parent_id=city)
    loose = add_place_row(connection, "Looseville")
    with pytest.raises(sqlite3.IntegrityError, match="top-level"):
        connection.execute(
            "UPDATE places SET parent_id = ? WHERE place_id = ?", (city, loose)
        )

    # A place that already has children cannot be given a parent.
    with pytest.raises(sqlite3.IntegrityError, match="under it"):
        connection.execute(
            "UPDATE places SET parent_id = ? WHERE place_id = ?",
            (other_country, country),
        )


@pytest.mark.parametrize(
    "bad_values",
    [
        {"person": "X"},
        {"start_date": "2026-02-30"},
        {"start_date": "10/01/2026"},
        {"end_date": "not a date"},
        {"start_date": "2026-10-05", "end_date": "2026-10-04"},
        {"place_id": 999},
    ],
)
def test_stays_table_refuses_bad_rows(
    connection: sqlite3.Connection, bad_values: dict[str, object]
) -> None:
    """Check: a stay needs a known person, real dates in order, and a real place."""
    with pytest.raises(sqlite3.IntegrityError):
        add_stay_row(connection, **bad_values)


def test_stays_accept_open_and_same_day_ranges(
    connection: sqlite3.Connection,
) -> None:
    """Check: an open stay and a one-day stay are both allowed."""
    place = add_place_row(connection, "Testland")
    add_stay_row(connection, place_id=place, end_date=None)
    add_stay_row(
        connection, place_id=place, start_date="2026-10-03", end_date="2026-10-03"
    )


@pytest.mark.parametrize("code", ["AA", "AAAA", "aaa", "A1A", "A A", ""])
def test_airport_code_is_refused_unless_three_capitals(
    connection: sqlite3.Connection, code: str
) -> None:
    """Check: only three capital letters make an airport code."""
    with pytest.raises(sqlite3.IntegrityError):
        add_airport_row(connection, code=code)


@pytest.mark.parametrize(
    ("latitude", "longitude", "name"),
    [(91.0, 0.0, "x"), (0.0, 181.0, "x"), (0.0, 0.0, "")],
)
def test_airport_coordinates_and_name_are_checked(
    connection: sqlite3.Connection, latitude: float, longitude: float, name: str
) -> None:
    """Check: airports refuse bad coordinates and an empty name."""
    with pytest.raises(sqlite3.IntegrityError):
        add_airport_row(connection, latitude=latitude, longitude=longitude, name=name)


@pytest.mark.parametrize(
    "bad_values",
    [
        {"destination": "AAA"},  # same as the origin
        {"destination": "ZZZ"},  # not an airport we know
        {"kind": "multi_city"},
        {"kind": "round_trip"},  # round trip with no return date
        {"kind": "round_trip", "return": "2026-10-04"},  # returns before leaving
        {"kind": "one_way", "return": "2026-10-09"},  # one way with a return
        {"depart": "2026-02-30"},
        {"kind": "round_trip", "return": "2026-13-01"},
        {"travelers": "X"},
        {"cost": 50000},  # cost without a currency
        {"currency": "NZD"},  # currency without a cost
        {"cost": -1, "currency": "NZD"},  # negative cost
        {"cost": 100, "currency": "nzd"},
        {"cost": 100, "currency": "NZ"},
    ],
)
def test_flights_table_refuses_bad_rows(
    connection: sqlite3.Connection, bad_values: dict[str, object]
) -> None:
    """Check: the flights table refuses each kind of bad row."""
    with pytest.raises(sqlite3.IntegrityError):
        add_flight_row(connection, **bad_values)


def test_flights_accept_good_rows(connection: sqlite3.Connection) -> None:
    """Check: a one-way, a round trip, and a zero-cost flight are all fine."""
    add_flight_row(connection)
    add_flight_row(connection, kind="round_trip", **{"return": "2026-10-05"})
    add_flight_row(connection, cost=0, currency="NZD")


@pytest.mark.parametrize("bad_mode", ["", "sometimes", "ALWAYS"])
def test_category_map_mode_is_checked(
    connection: sqlite3.Connection, bad_mode: str
) -> None:
    """Check: only always, net_only, and never are accepted."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO category_map_settings (category, map_mode) VALUES ('fun', ?)",
            (bad_mode,),
        )
    for good_mode in ["always", "net_only", "never"]:
        connection.execute(
            "INSERT INTO category_map_settings (category, map_mode) VALUES (?, ?)",
            (f"cat {good_mode}", good_mode),
        )


@pytest.mark.parametrize("column", ["overrides", "transaction_splits"])
def test_omit_from_map_must_be_a_flag(
    connection: sqlite3.Connection, add_txn, column: str
) -> None:
    """Check: omit_from_map accepts NULL, 0, 1 and refuses anything else."""
    transaction_id = add_txn(-1000)
    if column == "overrides":
        sql = "INSERT INTO overrides (transaction_id, omit_from_map) VALUES (?, ?)"
    else:
        sql = (
            "INSERT INTO transaction_splits (parent_transaction_id, piece_number,"
            " amount_cents, omit_from_map) VALUES (?, 1, -1000, ?)"
        )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, (transaction_id, 2))


def test_flight_links_allow_one_link_per_row_and_per_piece(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the partial unique indexes refuse a second flight link."""
    first_flight = add_flight_row(connection)
    second_flight = add_flight_row(connection, depart="2026-11-01")
    whole = add_txn(-1000)
    add_flight_link(connection, first_flight, whole)
    with pytest.raises(sqlite3.IntegrityError):
        add_flight_link(connection, second_flight, whole)

    receipt = add_txn(-900)
    add_piece(connection, receipt, 1, -500)
    add_piece(connection, receipt, 2, -400)
    first_piece, second_piece = piece_ids(connection, receipt)
    add_flight_link(connection, first_flight, receipt, first_piece)
    add_flight_link(connection, first_flight, receipt, second_piece)
    with pytest.raises(sqlite3.IntegrityError):
        add_flight_link(connection, second_flight, receipt, first_piece)


def test_flight_link_fits_its_row(connection: sqlite3.Connection, add_txn) -> None:
    """Check: the flight link trigger refuses links that do not fit their row."""
    flight = add_flight_row(connection)
    receipt = add_txn(-1000)
    other_row = add_txn(-800)
    add_piece(connection, receipt, 1, -600)
    add_piece(connection, receipt, 2, -400)
    piece = piece_ids(connection, receipt)[0]

    # A split receipt is linked through its pieces, not as a whole.
    with pytest.raises(sqlite3.IntegrityError, match="pieces"):
        add_flight_link(connection, flight, receipt)
    # A piece of a different transaction is refused.
    with pytest.raises(sqlite3.IntegrityError, match="different transaction"):
        add_flight_link(connection, flight, other_row, piece)
    add_flight_link(connection, flight, receipt, piece)


def test_flight_link_refused_in_a_confirmed_pair(
    connection: sqlite3.Connection,
) -> None:
    """Check: a row in a confirmed transfer cannot be linked to a flight."""
    out_id, in_id = add_two_accounts_rows(connection, -500, 500, "USD")
    add_pair_row(connection, out_id, in_id)
    flight = add_flight_row(connection)
    for row_id in (out_id, in_id):
        with pytest.raises(sqlite3.IntegrityError, match="transfer"):
            add_flight_link(connection, flight, row_id)


def test_flight_link_cannot_be_updated(connection: sqlite3.Connection, add_txn) -> None:
    """Check: any update to a flight link is refused."""
    flight = add_flight_row(connection)
    other_flight = add_flight_row(connection, depart="2026-11-01")
    add_flight_link(connection, flight, add_txn(-1000))
    with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
        connection.execute("UPDATE flight_links SET flight_id = ?", (other_flight,))


def test_omit_links_allow_one_link_per_row_and_per_piece(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: each side of an omit link can be used only once."""
    out_row = add_txn(-1000)
    in_row = add_txn(1000)
    add_omit_link(connection, out_row, in_row)
    # The out row, and the in row, are each already used.
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(connection, out_row, add_txn(1000))
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(connection, add_txn(-1000), in_row)

    # Pieces: one link per piece, on either side.
    out_receipt = add_txn(-900)
    add_piece(connection, out_receipt, 1, -500)
    add_piece(connection, out_receipt, 2, -400)
    in_receipt = add_txn(900)
    add_piece(connection, in_receipt, 1, 500)
    add_piece(connection, in_receipt, 2, 400)
    out_first, out_second = piece_ids(connection, out_receipt)
    in_first, in_second = piece_ids(connection, in_receipt)
    add_omit_link(connection, out_receipt, in_receipt, out_first, in_first)
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(connection, out_receipt, in_receipt, out_first, in_second)
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(connection, out_receipt, in_receipt, out_second, in_first)
    add_omit_link(connection, out_receipt, in_receipt, out_second, in_second)


def test_omit_link_sides_must_be_different_rows(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a row cannot be linked to itself."""
    row = add_txn(-1000)
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(connection, row, row)


def test_omit_link_directions_are_checked(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the first row must be money out and the second money in."""
    out_row = add_txn(-1000)
    other_out = add_txn(-500)
    in_row = add_txn(1000)
    other_in = add_txn(500)
    with pytest.raises(sqlite3.IntegrityError, match="going out"):
        add_omit_link(connection, in_row, out_row)
    with pytest.raises(sqlite3.IntegrityError, match="going out"):
        add_omit_link(connection, in_row, other_in)
    with pytest.raises(sqlite3.IntegrityError, match="coming in"):
        add_omit_link(connection, out_row, other_out)


def test_omit_link_piece_directions_are_checked(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the direction rules use a piece's own amount."""
    out_receipt = add_txn(-900)
    add_piece(connection, out_receipt, 1, -500)
    add_piece(connection, out_receipt, 2, -400)
    in_receipt = add_txn(900)
    add_piece(connection, in_receipt, 1, 500)
    add_piece(connection, in_receipt, 2, 400)
    out_piece = piece_ids(connection, out_receipt)[0]
    in_piece = piece_ids(connection, in_receipt)[0]
    # Pieces swapped: the "out" side is a money-in piece, and the reverse.
    with pytest.raises(sqlite3.IntegrityError, match="going out"):
        add_omit_link(connection, in_receipt, out_receipt, in_piece, out_piece)
    with pytest.raises(sqlite3.IntegrityError, match="coming in"):
        add_omit_link(connection, out_receipt, out_receipt, out_piece, out_piece)


def test_omit_link_refuses_a_zero_amount_row(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a zero-amount row is neither out nor in, so it cannot be linked.

    Ordinary tables already refuse a zero amount, so the trigger is the second
    line of defense. We skip the test if the first line stops the row early.
    """
    in_row = add_bank_row(connection, account_id, 1000, "TEST REFUND", 1)
    try:
        zero_row = add_bank_row(connection, account_id, 0, "TEST ZERO", 2)
    except sqlite3.IntegrityError:
        pytest.skip("transactions already refuse a zero amount")
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(connection, zero_row, in_row)
    with pytest.raises(sqlite3.IntegrityError):
        add_omit_link(
            connection, add_bank_row(connection, account_id, -5, "X", 3), zero_row
        )


def test_omit_link_fits_its_rows(connection: sqlite3.Connection, add_txn) -> None:
    """Check: the omit link trigger refuses whole-row links on split receipts."""
    out_receipt = add_txn(-1000)
    add_piece(connection, out_receipt, 1, -600)
    add_piece(connection, out_receipt, 2, -400)
    in_receipt = add_txn(1000)
    add_piece(connection, in_receipt, 1, 600)
    add_piece(connection, in_receipt, 2, 400)
    plain_out = add_txn(-300)
    plain_in = add_txn(300)
    out_piece = piece_ids(connection, out_receipt)[0]
    in_piece = piece_ids(connection, in_receipt)[0]

    # A split receipt must be linked through a piece, on either side.
    with pytest.raises(sqlite3.IntegrityError, match="pieces"):
        add_omit_link(connection, out_receipt, plain_in)
    with pytest.raises(sqlite3.IntegrityError, match="pieces"):
        add_omit_link(connection, plain_out, in_receipt)
    # A piece of a different transaction is refused, on either side.
    with pytest.raises(sqlite3.IntegrityError, match="different transaction"):
        add_omit_link(connection, plain_out, plain_in, out_split_id=out_piece)
    with pytest.raises(sqlite3.IntegrityError, match="different transaction"):
        add_omit_link(connection, plain_out, plain_in, in_split_id=in_piece)
    add_omit_link(connection, out_receipt, plain_in, out_split_id=out_piece)


def test_omit_link_refused_in_a_confirmed_pair(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a row in a confirmed transfer cannot be omit-linked."""
    out_id, in_id = add_two_accounts_rows(connection, -500, 500, "USD")
    add_pair_row(connection, out_id, in_id)
    with pytest.raises(sqlite3.IntegrityError, match="transfer"):
        add_omit_link(connection, out_id, add_txn(700))
    with pytest.raises(sqlite3.IntegrityError, match="transfer"):
        add_omit_link(connection, add_txn(-700), in_id)


def test_omit_link_cannot_be_updated(connection: sqlite3.Connection, add_txn) -> None:
    """Check: any update to an omit link is refused."""
    add_omit_link(connection, add_txn(-1000), add_txn(1000))
    with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
        connection.execute("UPDATE omit_links SET in_split_id = NULL")


def test_piece_refused_while_parent_has_a_whole_row_map_link(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a piece cannot be added under a flight-linked or omit-linked row."""
    flight = add_flight_row(connection)
    flight_row = add_txn(-1000)
    add_flight_link(connection, flight, flight_row)
    with pytest.raises(sqlite3.IntegrityError, match="flight link"):
        add_piece(connection, flight_row, 1, -600)

    out_row = add_txn(-1000)
    in_row = add_txn(1000)
    add_omit_link(connection, out_row, in_row)
    for row_id, cents in ((out_row, -600), (in_row, 600)):
        with pytest.raises(sqlite3.IntegrityError, match="omit link"):
            add_piece(connection, row_id, 1, cents)


def test_manual_row_cannot_flip_direction_in_an_omit_link(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a manual row in an omit link keeps its sign but may change size."""
    out_row = add_txn(-1000)
    in_row = add_txn(1000)
    add_omit_link(connection, out_row, in_row)
    for row_id, flipped in ((out_row, 1000), (in_row, -1000)):
        with pytest.raises(sqlite3.IntegrityError, match="money in and money out"):
            connection.execute(
                "UPDATE transactions SET amount_cents = ? WHERE transaction_id = ?",
                (flipped, row_id),
            )
    connection.execute(
        "UPDATE transactions SET amount_cents = -3000 WHERE transaction_id = ?",
        (out_row,),
    )


def test_rule_text_is_unique_per_account_and_place(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: one rule text per account and place; an exact repeat is refused."""
    country = add_place_row(connection, "Testland")
    city = add_place_row(connection, "Testville", parent_id=country)

    def add_scoped_rule(text: str, account: int | None, place: int | None) -> None:
        connection.execute(
            "INSERT INTO rules (pattern, category, account_id, place_id)"
            " VALUES (?, 'eating out', ?, ?)",
            (text, account, place),
        )

    add_scoped_rule("TEST CAFE", None, None)
    add_scoped_rule("TEST CAFE", None, country)
    add_scoped_rule("TEST CAFE", None, city)
    add_scoped_rule("TEST CAFE", account_id, None)
    add_scoped_rule("TEST CAFE", account_id, country)
    for account, place in [
        (None, None),
        (None, country),
        (account_id, None),
        (account_id, country),
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            add_scoped_rule("test cafe", account, place)
    with pytest.raises(sqlite3.IntegrityError):
        add_scoped_rule("TEST CAFE", None, 999)  # unknown place


# --- Prices of holdings ------------------------------------------------------------

PRICE_INSERT_SQL = (
    "INSERT INTO security_prices (symbol, price_date, price_ten_thousandths,"
    " currency, source, fetched_at) VALUES (?, ?, ?, ?, 'test', 'now')"
)


def test_a_new_database_has_the_prices_table(connection: sqlite3.Connection) -> None:
    """Check: a fresh database already has security_prices, empty."""
    assert column_names(connection, "security_prices")
    count = connection.execute("SELECT COUNT(*) FROM security_prices").fetchone()[0]
    assert count == 0


@pytest.mark.parametrize(
    ("price_date", "price", "currency"),
    [
        ("2026-11-06", 0, "USD"),
        ("2026-11-06", -5, "USD"),
        ("06/11/2026", 100, "USD"),
        ("2026-11-06", 100, "usd"),
        ("2026-11-06", 100, "US"),
    ],
)
def test_prices_table_refuses_bad_rows(
    connection: sqlite3.Connection, price_date: str, price: int, currency: str
) -> None:
    """Check: a price of 0 or less, a non-ISO date, a bad currency are refused."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(PRICE_INSERT_SQL, ("AAA1", price_date, price, currency))


def test_prices_key_is_symbol_and_date(connection: sqlite3.Connection) -> None:
    """Check: the same symbol and date cannot be stored twice; another date can."""
    connection.execute(PRICE_INSERT_SQL, ("AAA1", "2026-11-06", 100, "USD"))
    connection.execute(PRICE_INSERT_SQL, ("AAA1", "2026-11-05", 100, "USD"))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(PRICE_INSERT_SQL, ("AAA1", "2026-11-06", 200, "USD"))


# --- A transfer pair may have a brokerage half -------------------------------------

BROKERAGE_PAIR_SQL = (
    "INSERT INTO transfer_pairs (out_transaction_id, out_activity_id,"
    " in_transaction_id, in_activity_id, status, made_by, created_at)"
    " VALUES (?, ?, ?, ?, 'confirmed', 'detected', '2026-11-18T09:00:00')"
)


@pytest.fixture
def brokerage_setup(connection: sqlite3.Connection) -> dict[str, int]:
    """A checking account, a savings account, and a brokerage account."""
    return {
        "checking": records.add_account(connection, "Chk", "Test Bank", "p1", "USD"),
        "savings": records.add_account(connection, "Sav", "Test Bank", "p1", "USD"),
        "brokerage": records.add_account(connection, "Brk", "Test Bank", "p1", "USD"),
        "euro_brokerage": records.add_account(
            connection, "BrkEUR", "Test Bank", "p1", "EUR"
        ),
    }


def test_a_valid_bank_to_brokerage_pair_is_accepted(
    connection: sqlite3.Connection, brokerage_setup: dict[str, int]
) -> None:
    """Check: bank out + brokerage in, and brokerage out + bank in, both store."""
    day = datetime.date(2025, 1, 10)
    bank_out = records.add_transaction(
        connection, brokerage_setup["checking"], day, -600000, "USD", "OUT"
    )
    bank_in = records.add_transaction(
        connection, brokerage_setup["checking"], day, 200000, "USD", "IN"
    )
    brokerage_in = add_brokerage_row(
        connection, brokerage_setup["brokerage"], "2025-01-12", "Funds Received", 600000
    )
    brokerage_out = add_brokerage_row(
        connection, brokerage_setup["brokerage"], "2025-01-12", "Wire Sent", -200000
    )
    connection.execute(BROKERAGE_PAIR_SQL, (bank_out, None, None, brokerage_in))
    connection.execute(BROKERAGE_PAIR_SQL, (None, brokerage_out, bank_in, None))
    count = connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0]
    assert count == 2


def test_the_pairs_table_refuses_what_must_never_pair(
    connection: sqlite3.Connection, brokerage_setup: dict[str, int]
) -> None:
    """Check: every bad shape of pair is refused by the database itself."""
    day = datetime.date(2025, 1, 10)
    chk = brokerage_setup["checking"]
    brk = brokerage_setup["brokerage"]
    bank_out = records.add_transaction(connection, chk, day, -6000, "USD", "OUT")
    bank_in = records.add_transaction(connection, chk, day, 6000, "USD", "IN")
    brk_in = add_brokerage_row(connection, brk, "2025-01-12", "Funds Received", 6000)
    brk_out = add_brokerage_row(connection, brk, "2025-01-12", "Wire Sent", -6000)
    brk_wrong_amount = add_brokerage_row(
        connection, brk, "2025-01-12", "Funds Received", 5999
    )
    brk_no_amount = add_brokerage_row(
        connection, brk, "2025-01-12", "Funds Received", None
    )
    bad_pairs = [
        (None, brk_out, None, brk_in),  # two brokerage halves
        (bank_out, brk_out, None, brk_in),  # both ids on the out side
        (bank_out, None, bank_in, brk_in),  # both ids on the in side
        (None, None, None, brk_in),  # no id on the out side
        (bank_out, None, None, None),  # no id on the in side
        (bank_out, None, None, brk_wrong_amount),  # not the exact opposite
        (bank_out, None, None, brk_no_amount),  # no cash amount
        (bank_out, None, bank_out, None),  # the same bank row twice
    ]
    for ids in bad_pairs:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(BROKERAGE_PAIR_SQL, ids)
    count = connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0]
    assert count == 0


def test_a_brokerage_row_is_in_one_confirmed_pair_and_one_record(
    connection: sqlite3.Connection, brokerage_setup: dict[str, int]
) -> None:
    """Check: no second confirmed pair for a brokerage row, no repeat record."""
    day = datetime.date(2025, 1, 10)
    chk = brokerage_setup["checking"]
    first_out = records.add_transaction(connection, chk, day, -6000, "USD", "ONE")
    second_out = records.add_transaction(connection, chk, day, -6000, "USD", "TWO")
    brk_in = add_brokerage_row(
        connection, brokerage_setup["brokerage"], "2025-01-12", "Funds Received", 6000
    )
    connection.execute(BROKERAGE_PAIR_SQL, (first_out, None, None, brk_in))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(BROKERAGE_PAIR_SQL, (second_out, None, None, brk_in))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(BROKERAGE_PAIR_SQL, (first_out, None, None, brk_in))

    # A rejected record of the same four ids is a repeat too, but a rejected
    # record of a different pair does not stop a later confirmed one.
    connection.execute(
        "UPDATE transfer_pairs SET status = 'rejected' WHERE out_transaction_id = ?",
        (first_out,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(BROKERAGE_PAIR_SQL, (first_out, None, None, brk_in))
    connection.execute(BROKERAGE_PAIR_SQL, (second_out, None, None, brk_in))


def test_a_brokerage_pair_can_only_change_from_confirmed_to_rejected(
    connection: sqlite3.Connection, brokerage_setup: dict[str, int]
) -> None:
    """Check: undoing works; any other change to a brokerage pair is refused."""
    day = datetime.date(2025, 1, 10)
    bank_out = records.add_transaction(
        connection, brokerage_setup["checking"], day, -6000, "USD", "OUT"
    )
    brk_in = add_brokerage_row(
        connection, brokerage_setup["brokerage"], "2025-01-12", "Funds Received", 6000
    )
    connection.execute(BROKERAGE_PAIR_SQL, (bank_out, None, None, brk_in))
    for statement in [
        "UPDATE transfer_pairs SET made_by = 'user'",
        "UPDATE transfer_pairs SET created_at = '2030-01-01T00:00:00'",
        "UPDATE transfer_pairs SET in_activity_id = in_activity_id + 1",
        "UPDATE transfer_pairs SET status = 'confirmed'",
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(statement)
    connection.execute("UPDATE transfer_pairs SET status = 'rejected'")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE transfer_pairs SET status = 'confirmed'")


def test_a_bank_row_in_a_brokerage_pair_cannot_be_linked_to_an_item(
    connection: sqlite3.Connection, brokerage_setup: dict[str, int]
) -> None:
    """Check: the trigger on item links still sees a bank-to-brokerage pair."""
    day = datetime.date(2025, 1, 10)
    bank_out = records.add_transaction(
        connection, brokerage_setup["checking"], day, -6000, "USD", "OUT"
    )
    brk_in = add_brokerage_row(
        connection, brokerage_setup["brokerage"], "2025-01-12", "Funds Received", 6000
    )
    connection.execute(BROKERAGE_PAIR_SQL, (bank_out, None, None, brk_in))
    # The raw insert goes through the trigger, as the app's own code would.
    item_id = items.add_item(connection, "Invented item")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO item_links (item_id, transaction_id, role)"
            " VALUES (?, ?, 'purchase')",
            (item_id, bank_out),
        )


# --- Category groups, rules to review, monthly charges -----------------------------


@pytest.mark.parametrize(
    ("name", "group_name", "meaning"),
    [
        ("", "Food", None),
        (" Food", "Food", None),
        ("Food ", "Food", None),
        ("transfer", "Food", None),
        ("Transfer", "Food", None),
        ("Uncategorized", "Food", None),
        ("UNCATEGORIZED", "Food", None),
        ("Eating", "", None),
        ("Eating", " Food", None),
        ("Eating", "Food", ""),
        ("Eating", "Food", " padded "),
    ],
)
def test_categories_table_refuses_bad_rows(
    connection: sqlite3.Connection, name: str, group_name: str, meaning: str | None
) -> None:
    """Check: the database itself refuses unclean category names, groups, meanings."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO categories (name, group_name, meaning) VALUES (?, ?, ?)",
            (name, group_name, meaning),
        )


def test_categories_refuse_a_second_name_with_other_capitals(
    connection: sqlite3.Connection,
) -> None:
    """Check: `fun` beside `Fun` is refused; a different name is fine."""
    connection.execute("INSERT INTO categories (name, group_name) VALUES ('Fun', 'X')")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO categories (name, group_name) VALUES ('fun', 'X')"
        )
    connection.execute("INSERT INTO categories (name, group_name) VALUES ('Fun2', 'X')")


def test_rules_review_flag_must_be_yes_or_no(connection: sqlite3.Connection) -> None:
    """Check: needs_review accepts 0 and 1 only."""
    sql = "INSERT INTO rules (pattern, category, needs_review) VALUES (?, 'food', ?)"
    connection.execute(sql, ("A", 0))
    connection.execute(sql, ("B", 1))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, ("C", 2))


@pytest.mark.parametrize("usual_amount_cents", [0, -5])
def test_monthly_charges_refuse_a_non_positive_amount(
    connection: sqlite3.Connection, add_txn, usual_amount_cents: int
) -> None:
    """Check: usual_amount_cents must be above zero."""
    transaction_id = add_txn(-999)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO monthly_charges VALUES (?, 'NAME', ?, 'NZD', 3)",
            (transaction_id, usual_amount_cents),
        )


def test_monthly_charges_refuse_other_bad_values(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: an empty key, a bad currency, and fewer than 3 charges are refused."""
    transaction_id = add_txn(-999)
    sql = "INSERT INTO monthly_charges VALUES (?, ?, 999, ?, ?)"
    for values in [("", "NZD", 3), ("NAME", "nzd", 3), ("NAME", "NZD", 2)]:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(sql, (transaction_id, *values))
    connection.execute(sql, (transaction_id, "NAME", "NZD", 3))


def test_deleting_a_manual_transaction_removes_its_monthly_row(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the cascade removes a monthly_charges row with its transaction."""
    transaction_id = add_txn(-999)
    connection.execute(
        "INSERT INTO monthly_charges VALUES (?, 'NAME', 999, 'NZD', 3)",
        (transaction_id,),
    )
    connection.execute(
        "DELETE FROM transactions WHERE transaction_id = ?", (transaction_id,)
    )
    assert connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0] == 0


# --- Remembered categories ---------------------------------------------------------


def test_fresh_database_has_empty_category_tables(
    connection: sqlite3.Connection,
) -> None:
    """Check: a new database has the newest layout, with both tables empty."""
    assert migrations.current_version(connection) == migrations.LATEST_LAYOUT
    assert "bank_category" in column_names(connection, "transactions")
    count_sql = "SELECT COUNT(*) FROM {}"
    for table in ("category_suggestions", "category_job_runs", "category_jobs_due"):
        # Table names are fixed in this test file, never from outside.
        assert connection.execute(count_sql.format(table)).fetchone()[0] == 0


@pytest.mark.parametrize("bad_text", ["", " Dining", "Dining ", "  "])
def test_bank_category_refuses_empty_or_padded_text(
    connection: sqlite3.Connection, account_id: int, bad_text: str
) -> None:
    """Check: the database refuses an empty or space-padded bank category."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO transactions (account_id, txn_date, amount_cents,"
            " currency, description, source, bank_category)"
            " VALUES (?, '2026-01-01', -100, 'NZD', 'X', 'manual', ?)",
            (account_id, bad_text),
        )


def test_bank_category_accepts_clean_text_and_null(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a clean text and NULL are both fine."""
    sql = (
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source, bank_category)"
        " VALUES (?, '2026-01-01', -100, 'NZD', 'X', 'manual', ?)"
    )
    connection.execute(sql, (account_id, "Dining"))
    connection.execute(sql, (account_id, None))


def test_bank_category_cannot_be_edited_later(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the read-only trigger refuses an UPDATE of a bank row's category."""
    transaction_id = add_bank_row(connection, account_id, -100, "BANK ROW", 1)
    with pytest.raises(sqlite3.IntegrityError, match="read-only"):
        connection.execute(
            "UPDATE transactions SET bank_category = 'X' WHERE transaction_id = ?",
            (transaction_id,),
        )


def test_one_memory_per_row_and_one_per_piece(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a second memory for the same whole row or the same piece is refused."""
    whole = add_txn(-100)
    insert_remembered(connection, whole, "groceries")
    with pytest.raises(sqlite3.IntegrityError):
        insert_remembered(connection, whole, "dining")

    receipt = add_txn(-1000)
    first, second = piece_ids_of(connection, receipt)
    insert_remembered(connection, receipt, "groceries", split_id=first)
    # A different piece of the same receipt is fine; the same piece is not.
    insert_remembered(connection, receipt, "dining", split_id=second)
    with pytest.raises(sqlite3.IntegrityError):
        insert_remembered(connection, receipt, "misc", split_id=first)


def test_memory_takes_a_listed_category_only(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a name that is not in the category list is refused (foreign key)."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_remembered(connection, add_txn(-100), "not a category")


def piece_ids_of(connection: sqlite3.Connection, receipt_id: int) -> list[int]:
    """Helper: split a receipt in two pieces and return their `split_id`s."""
    parent_cents = connection.execute(
        "SELECT amount_cents FROM transactions WHERE transaction_id = ?",
        (receipt_id,),
    ).fetchone()[0]
    first = parent_cents // 2
    raw_split(connection, receipt_id, (first, None), (parent_cents - first, None))
    rows = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE parent_transaction_id = ?"
        " ORDER BY piece_number",
        (receipt_id,),
    ).fetchall()
    return [row[0] for row in rows]


def test_deleting_a_category_drops_its_memory_only(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: CASCADE removes the rows of a deleted category and no others."""
    kept = add_txn(-100)
    insert_remembered(connection, kept, "groceries")
    insert_remembered(connection, add_txn(-200), "dining")

    connection.execute("DELETE FROM categories WHERE name = 'dining'")

    rows = connection.execute(
        "SELECT transaction_id, category FROM category_suggestions"
    ).fetchall()
    assert [tuple(row) for row in rows] == [(kept, "groceries")]


def test_deleting_a_manual_transaction_removes_its_memory(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a deleted manual row takes its remembered category with it."""
    transaction_id = add_txn(-100)
    insert_remembered(connection, transaction_id, "groceries")
    connection.execute(
        "DELETE FROM transactions WHERE transaction_id = ?", (transaction_id,)
    )
    count = connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()
    assert count[0] == 0


def test_undoing_a_split_removes_its_pieces_memory(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: undo_split deletes the pieces, and what they remembered goes too."""
    from finance.splits import undo_split

    receipt = add_txn(-1000)
    for piece_id in piece_ids_of(connection, receipt):
        insert_remembered(connection, receipt, "groceries", split_id=piece_id)

    undo_split(connection, receipt)

    count = connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()
    assert count[0] == 0


# --- Claude's suggestions ----------------------------------------------------------

CLAUDE_SQL = (
    "INSERT INTO category_suggestions (transaction_id, split_id, category, source,"
    " note, knows_merchant, deciding_clue, saved_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
CLAUDE_COLUMNS = ("note", "knows_merchant", "deciding_clue", "saved_at")
SAVED_AT = "2026-11-19T10:00:00"


def claude_values(
    category: str = "groceries",
    note: str | None = "Invented shop",
    knows: int | None = 1,
    clue: str | None = "name",
    saved_at: str | None = SAVED_AT,
    source: str = "claude",
) -> tuple:
    """Helper: the values after `(transaction_id, split_id)` for a Claude row."""
    return (category, source, note, knows, clue, saved_at)


def insert_claude_row(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None = None
) -> None:
    """Helper: store a good Claude suggestion for a whole row or a piece."""
    connection.execute(CLAUDE_SQL, (transaction_id, split_id, *claude_values()))


def test_fresh_database_has_the_claude_columns(connection: sqlite3.Connection) -> None:
    """Check: a new database has the four Claude columns."""
    assert migrations.current_version(connection) == migrations.LATEST_LAYOUT
    columns = column_names(connection, "category_suggestions")
    for column in CLAUDE_COLUMNS:
        assert column in columns


def test_a_row_can_have_one_memory_and_one_claude_suggestion(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: memory + Claude fit together; a second of either is refused."""
    whole = add_txn(-100)
    insert_remembered(connection, whole, "dining")
    insert_claude_row(connection, whole)
    with pytest.raises(sqlite3.IntegrityError):
        insert_claude_row(connection, whole)
    with pytest.raises(sqlite3.IntegrityError):
        insert_remembered(connection, whole, "misc")


def test_a_piece_can_have_one_memory_and_one_claude_suggestion(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the same one-and-one rule holds for a split piece."""
    receipt = add_txn(-1000)
    first, second = piece_ids_of(connection, receipt)
    insert_remembered(connection, receipt, "dining", split_id=first)
    insert_claude_row(connection, receipt, first)
    insert_claude_row(connection, receipt, second)
    with pytest.raises(sqlite3.IntegrityError):
        insert_claude_row(connection, receipt, first)


@pytest.mark.parametrize(
    "values",
    [
        claude_values(source="other"),
        claude_values(note=None),
        claude_values(knows=None),
        claude_values(clue=None),
        claude_values(saved_at=None),
        claude_values(note=""),
        claude_values(note=" padded"),
        claude_values(note="padded "),
        claude_values(note="x" * 201),
        claude_values(clue="vibes"),
        claude_values(knows=2),
        claude_values(category="not a category"),
    ],
)
def test_claude_rows_refuse_bad_values(
    connection: sqlite3.Connection, add_txn, values: tuple
) -> None:
    """Check: the database itself refuses every impossible Claude suggestion."""
    transaction_id = add_txn(-100)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(CLAUDE_SQL, (transaction_id, None, *values))


def test_claude_rows_accept_a_note_of_exactly_200_characters(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: the note limit is 200, so 200 characters are fine."""
    transaction_id = add_txn(-100)
    connection.execute(
        CLAUDE_SQL, (transaction_id, None, *claude_values(note="x" * 200))
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"note": "Invented shop"},
        {"knows": 1},
        {"clue": "name"},
        {"saved_at": SAVED_AT},
    ],
)
def test_a_memory_row_refuses_claude_fields(
    connection: sqlite3.Connection, add_txn, fields: dict
) -> None:
    """Check: a memory row with any one of Claude's fields is refused."""
    values = {"note": None, "knows": None, "clue": None, "saved_at": None, **fields}
    bad = claude_values(source="memory", **values)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(CLAUDE_SQL, (add_txn(-100), None, *bad))


def test_a_model_row_is_refused(connection: sqlite3.Connection, add_txn) -> None:
    """The table no longer knows the source `model`."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO category_suggestions (transaction_id, category, source)"
            " VALUES (?, 'groceries', 'model')",
            (add_txn(-100),),
        )


def test_deleting_the_category_removes_the_claude_row(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: a Claude suggestion goes when its category is deleted."""
    transaction_id = add_txn(-100)
    insert_claude_row(connection, transaction_id)
    connection.execute("DELETE FROM categories WHERE name = 'groceries'")
    count = connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()
    assert count[0] == 0


def test_undoing_a_split_removes_the_pieces_claude_rows(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: undoing a split deletes the pieces' Claude suggestions."""
    from finance.splits import undo_split

    receipt = add_txn(-1000)
    for piece_id in piece_ids_of(connection, receipt):
        insert_claude_row(connection, receipt, piece_id)
    undo_split(connection, receipt)
    count = connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()
    assert count[0] == 0


def test_deleting_a_manual_transaction_removes_its_claude_row(
    connection: sqlite3.Connection, add_txn
) -> None:
    """Check: deleting a manual row deletes its Claude suggestion with it."""
    transaction_id = add_txn(-100)
    insert_claude_row(connection, transaction_id)
    connection.execute(
        "DELETE FROM transactions WHERE transaction_id = ?", (transaction_id,)
    )
    count = connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()
    assert count[0] == 0


# --- The direction of a rule -------------------------------------------------------


def test_same_rule_text_may_exist_once_per_direction(
    connection: sqlite3.Connection,
) -> None:
    """Check: a text can be stored for in and for out, but not twice for out."""
    sql = "INSERT INTO rules (pattern, category, direction) VALUES (?, 'misc', ?)"
    connection.execute(sql, ("TEST KASSE", "in"))
    connection.execute(sql, ("TEST KASSE", "out"))
    connection.execute(sql, ("TEST KASSE", None))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, ("test kasse", "out"))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, ("TEST KASSE", None))


def test_a_bad_rule_direction_is_refused(connection: sqlite3.Connection) -> None:
    """Check: the database refuses a direction other than in, out or NULL."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO rules (pattern, category, direction)"
            " VALUES ('X', 'misc', 'up')"
        )


# --- Each transaction counts once, from a file or a sync ---------------------------


def insert_upload_with_method(
    connection: sqlite3.Connection, account: int, method: str
) -> int:
    """Helper: insert one upload row with the given method; return its id."""
    cursor = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
        " duplicates_skipped, method) VALUES (?, '2026-10-30T09:00:00', 'f', 0, 0, ?)",
        (account, method),
    )
    return int(cursor.lastrowid)


def insert_bank_row_in_upload(
    connection: sqlite3.Connection,
    account: int,
    upload_id: int,
    amount_cents: int = -450,
    currency: str = "USD",
    marker: str = "a",
) -> int:
    """Helper: insert one bank row under an upload; return its id."""
    cursor = connection.execute(
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source, fingerprint, occurrence)"
        " VALUES (?, ?, '2026-10-01', ?, ?, 'TEST', 'bank', ?, 1)",
        (account, upload_id, amount_cents, currency, f"fp-{marker}-{upload_id}"),
    )
    return int(cursor.lastrowid)


def insert_mark(
    connection: sqlite3.Connection,
    marked_id: int,
    matched_id: int,
    status: str = "waiting",
) -> None:
    """Helper: insert one possible-duplicate mark with raw SQL."""
    connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at)"
        " VALUES (?, ?, '2026-10-30T09:00:00', ?, '2026-10-30T09:00:00')",
        (marked_id, matched_id, status),
    )


def test_an_upload_with_an_unknown_method_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the database keeps `uploads.method` to the four known words."""
    for method in ("csv", "simplefin", "enable_banking", "schwab_api"):
        insert_upload_with_method(connection, account_id, method)
    with pytest.raises(sqlite3.IntegrityError):
        insert_upload_with_method(connection, account_id, "carrier_pigeon")


def test_a_good_mark_is_accepted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: two matching rows from different methods can be marked."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    insert_mark(connection, synced_row, csv_row)
    row = connection.execute("SELECT status FROM possible_duplicates").fetchone()
    assert row["status"] == "waiting"


def test_trigger_refuses_rows_that_do_not_match(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: different account, amount, currency, manual row, same method."""
    other_account = records.add_account(connection, "Other", "Test Bank", "p1", "USD")
    csv_row, _ = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02", "USD"
    )
    csv_upload = connection.execute(
        "SELECT upload_id FROM transactions WHERE transaction_id = ?", (csv_row,)
    ).fetchone()[0]
    sync_upload = insert_upload_with_method(connection, account_id, "simplefin")
    other_upload = insert_upload_with_method(connection, other_account, "simplefin")
    manual_row = records.add_transaction(
        connection, account_id, datetime.date(2026, 10, 1), -450, "USD", "Manual"
    )
    bad_partners = [
        insert_bank_row_in_upload(connection, other_account, other_upload, -450),
        insert_bank_row_in_upload(
            connection, account_id, sync_upload, -451, marker="b"
        ),
        insert_bank_row_in_upload(
            connection, account_id, sync_upload, -450, "EUR", marker="c"
        ),
        manual_row,
        insert_bank_row_in_upload(connection, account_id, csv_upload, -450, marker="d"),
    ]
    for bad_row in bad_partners:
        with pytest.raises(sqlite3.IntegrityError, match="possible duplicate"):
            insert_mark(connection, bad_row, csv_row)


def test_a_mark_cannot_point_at_its_own_row(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: transaction_id and matched_transaction_id must differ."""
    csv_row, _ = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    with pytest.raises(sqlite3.IntegrityError):
        insert_mark(connection, csv_row, csv_row)


def test_an_unknown_mark_status_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: only waiting, confirmed and kept_both are allowed."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    with pytest.raises(sqlite3.IntegrityError):
        insert_mark(connection, synced_row, csv_row, status="maybe")


def test_a_partner_has_one_live_mark_until_it_is_kept_both(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a second live mark with the same partner fails; it works after keep."""
    csv_row, first_synced = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    sync_upload = connection.execute(
        "SELECT upload_id FROM transactions WHERE transaction_id = ?", (first_synced,)
    ).fetchone()[0]
    second_synced = insert_bank_row_in_upload(
        connection, account_id, sync_upload, -450, marker="x"
    )
    insert_mark(connection, first_synced, csv_row, status="confirmed")
    with pytest.raises(sqlite3.IntegrityError):
        insert_mark(connection, second_synced, csv_row)

    connection.execute(
        "UPDATE possible_duplicates SET status = 'kept_both' WHERE transaction_id = ?",
        (first_synced,),
    )
    insert_mark(connection, second_synced, csv_row)


def test_a_row_can_only_ever_have_one_mark(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a second mark on the same marked row fails, even after keep both."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    insert_mark(connection, synced_row, csv_row, status="kept_both")
    with pytest.raises(sqlite3.IntegrityError):
        insert_mark(connection, synced_row, csv_row)


# --- Bank syncs --------------------------------------------------------------------


def service_words_in_check(connection: sqlite3.Connection, table: str) -> set[str]:
    """Helper: the words inside a table's `service IN (...)` CHECK."""
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()[0]
    match = re.search(r"service IN \(([^)]*)\)", sql)
    assert match is not None
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


def insert_sync_run(connection: sqlite3.Connection, started_by: str = "button") -> int:
    """Helper: insert one sync run with raw SQL; return its id."""
    cursor = connection.execute(
        "INSERT INTO sync_runs (started_by, started_at, status)"
        " VALUES (?, '2026-12-16T05:30:00+00:00', 'running')",
        (started_by,),
    )
    return int(cursor.lastrowid)


def insert_link(
    connection: sqlite3.Connection,
    account: int,
    service: str = "simplefin",
    service_account_id: str = "fake-1",
    automatic_sync: int = 1,
) -> None:
    """Helper: insert one account link with raw SQL."""
    connection.execute(
        "INSERT INTO account_links (account_id, service, service_account_id,"
        " automatic_sync, linked_at) VALUES (?, ?, ?, ?, '2026-12-16T05:30:00+00:00')",
        (account, service, service_account_id, automatic_sync),
    )


def insert_result(
    connection: sqlite3.Connection,
    run_id: int,
    account: int,
    outcome: str,
    reason: str | None,
    upload_id: int | None,
    service: str = "simplefin",
) -> None:
    """Helper: insert one per-account result with raw SQL."""
    connection.execute(
        "INSERT INTO sync_run_accounts (run_id, account_id, service, outcome,"
        " reason, upload_id, recorded_at)"
        " VALUES (?, ?, ?, ?, ?, ?, '2026-12-16T05:30:00+00:00')",
        (run_id, account, service, outcome, reason, upload_id),
    )


def test_sync_service_lists_match_the_sync_methods(
    connection: sqlite3.Connection,
) -> None:
    """Check: every `service` CHECK lists exactly `sync_rows.SYNC_METHODS`."""
    for table in ("account_links", "sync_run_accounts", "sync_requests"):
        assert service_words_in_check(connection, table) == set(sync_rows.SYNC_METHODS)


def test_a_run_with_an_unknown_started_by_or_status_is_refused(
    connection: sqlite3.Connection,
) -> None:
    """Check: only button, startup and daily; only running, finished, abandoned."""
    for started_by in ("button", "startup", "daily"):
        insert_sync_run(connection, started_by)
    with pytest.raises(sqlite3.IntegrityError):
        insert_sync_run(connection, "carrier_pigeon")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO sync_runs (started_by, started_at, status)"
            " VALUES ('button', '2026-12-16T05:30:00+00:00', 'sleeping')"
        )


def test_a_link_with_bad_values_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: unknown service, automatic_sync = 2 and an empty service ID."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_link(connection, account_id, service="csv")
    with pytest.raises(sqlite3.IntegrityError):
        insert_link(connection, account_id, automatic_sync=2)
    with pytest.raises(sqlite3.IntegrityError):
        insert_link(connection, account_id, service_account_id="   ")
    insert_link(connection, account_id)


def test_an_account_and_a_service_account_can_each_be_linked_once(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a second link for one account, or for one service ID, is refused."""
    other_account = records.add_account(connection, "Other", "Test Bank", "p1", "USD")
    insert_link(connection, account_id, service_account_id="fake-1")
    with pytest.raises(sqlite3.IntegrityError):
        insert_link(connection, account_id, service_account_id="fake-2")
    with pytest.raises(sqlite3.IntegrityError):
        insert_link(connection, other_account, service_account_id="fake-1")
    insert_link(connection, other_account, service_account_id="fake-2")


def test_a_result_must_pair_its_outcome_with_reason_and_upload(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: done needs an upload and no reason; the others the reverse."""
    run_id = insert_sync_run(connection)
    upload_id = insert_upload_with_method(connection, account_id, "simplefin")
    with pytest.raises(sqlite3.IntegrityError):
        insert_result(connection, run_id, account_id, "done", None, None)
    with pytest.raises(sqlite3.IntegrityError):
        insert_result(connection, run_id, account_id, "stopped", None, None)
    with pytest.raises(sqlite3.IntegrityError):
        insert_result(connection, run_id, account_id, "stopped", "refused", upload_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_result(connection, run_id, account_id, "finished", "x", None)
    insert_result(connection, run_id, account_id, "done", None, upload_id)


def test_a_result_or_request_with_an_unknown_service_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: results and requests only accept the three sync services."""
    run_id = insert_sync_run(connection)
    with pytest.raises(sqlite3.IntegrityError):
        insert_result(
            connection, run_id, account_id, "stopped", "refused", None, service="csv"
        )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO sync_requests (run_id, service, sent_at)"
            " VALUES (?, 'csv', '2026-12-16T05:30:00+00:00')",
            (run_id,),
        )


def test_the_lock_table_holds_at_most_one_row(connection: sqlite3.Connection) -> None:
    """Check: a second lock row (lock_id = 2) is refused."""
    run_id = insert_sync_run(connection)
    connection.execute(
        "INSERT INTO sync_lock (lock_id, run_id, started_by, locked_at)"
        " VALUES (1, ?, 'button', '2026-12-16T05:30:00+00:00')",
        (run_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO sync_lock (lock_id, run_id, started_by, locked_at)"
            " VALUES (2, ?, 'button', '2026-12-16T05:30:00+00:00')",
            (run_id,),
        )


# --- What a sync saves about signs -------------------------------------------------


def words_in_named_check(
    connection: sqlite3.Connection, table: str, column: str
) -> set[str]:
    """Helper: the words inside a table's `<column> IN (...)` CHECK."""
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()[0]
    match = re.search(column + r" IN \(([^)]*)\)", sql)
    assert match is not None
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


def insert_request(
    connection: sqlite3.Connection, run_id: int | None, purpose: str
) -> None:
    """Helper: insert one request with raw SQL."""
    connection.execute(
        "INSERT INTO sync_requests (run_id, service, purpose, sent_at)"
        " VALUES (?, 'simplefin', ?, '2026-12-16T05:30:00+00:00')",
        (run_id, purpose),
    )


def test_the_request_index_exists_after_the_rebuild(
    connection: sqlite3.Connection,
) -> None:
    """Check: the 24-hour count keeps its index on (service, sent_at)."""
    index = connection.execute(
        "SELECT tbl_name FROM sqlite_master WHERE type = 'index' AND name = ?",
        ("sync_requests_by_service_time",),
    ).fetchone()
    assert index is not None
    assert index["tbl_name"] == "sync_requests"


def test_an_unknown_sign_status_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: only unchecked, confirmed and refused."""
    insert_link(connection, account_id)
    for status in ("confirmed", "refused", "unchecked"):
        connection.execute("UPDATE account_links SET sign_status = ?", (status,))
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE account_links SET sign_status = 'maybe'")


def test_a_request_must_pair_its_purpose_with_a_run(
    connection: sqlite3.Connection,
) -> None:
    """Check: a sync request needs a run; any other purpose must have none."""
    run_id = insert_sync_run(connection)
    insert_request(connection, run_id, "sync")
    for purpose in ("connect", "account_list", "month_check", "sample"):
        insert_request(connection, None, purpose)
    with pytest.raises(sqlite3.IntegrityError):
        insert_request(connection, None, "sync")
    with pytest.raises(sqlite3.IntegrityError):
        insert_request(connection, run_id, "connect")
    with pytest.raises(sqlite3.IntegrityError):
        insert_request(connection, None, "gossip")


def test_the_sign_words_match_the_layout(connection: sqlite3.Connection) -> None:
    """Check: the sign-status CHECK lists exactly the three known words."""
    assert words_in_named_check(connection, "account_links", "sign_status") == {
        "unchecked",
        "confirmed",
        "refused",
    }


# --- Daily balances and account settings -------------------------------------------


def insert_balance(
    connection: sqlite3.Connection, account: int, **changes: object
) -> None:
    """Helper: insert one balance snapshot with raw SQL."""
    values = {
        "as_of_date": "2026-12-16",
        "balance_cents": 12345,
        "currency": "USD",
        "signs_proven": 1,
        "service": "simplefin",
        **changes,
    }
    connection.execute(
        "INSERT INTO balance_snapshots (account_id, service, as_of_date,"
        " fetched_at, balance_cents, currency, signs_proven)"
        " VALUES (?, ?, ?, '2026-12-16T05:30:00+00:00', ?, ?, ?)",
        (
            account,
            values["service"],
            values["as_of_date"],
            values["balance_cents"],
            values["currency"],
            values["signs_proven"],
        ),
    )


def insert_holding(connection: sqlite3.Connection, account: int) -> None:
    """Helper: insert one holding snapshot with raw SQL."""
    connection.execute(
        "INSERT INTO holding_snapshots (account_id, service, as_of_date,"
        " fetched_at, position, symbol, description, shares_hundred_millionths,"
        " market_value_cents, currency, signs_proven)"
        " VALUES (?, 'simplefin', '2026-12-16',"
        " '2026-12-16T05:30:00+00:00', 1, 'AAA1', 'Invented', 100000000, 5000,"
        " 'USD', 1)",
        (account,),
    )


@pytest.mark.parametrize(
    ("change_sql", "delete_sql", "count_sql"),
    [
        (
            "UPDATE balance_snapshots SET as_of_date = '2026-01-01'",
            "DELETE FROM balance_snapshots",
            "SELECT COUNT(*) FROM balance_snapshots",
        ),
        (
            "UPDATE holding_snapshots SET as_of_date = '2026-01-01'",
            "DELETE FROM holding_snapshots",
            "SELECT COUNT(*) FROM holding_snapshots",
        ),
    ],
)
def test_a_saved_snapshot_can_never_be_changed_or_deleted(
    connection: sqlite3.Connection,
    account_id: int,
    change_sql: str,
    delete_sql: str,
    count_sql: str,
) -> None:
    """Check: the database refuses it whoever asks."""
    insert_balance(connection, account_id)
    insert_holding(connection, account_id)
    with pytest.raises(sqlite3.IntegrityError, match="never changed"):
        connection.execute(change_sql)
    with pytest.raises(sqlite3.IntegrityError, match="never deleted"):
        connection.execute(delete_sql)
    assert connection.execute(count_sql).fetchone()[0] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"as_of_date": "16.12.2026"},
        {"currency": "usd"},
        {"signs_proven": 2},
        {"service": "csv"},
        {"balance_cents": 12.5},
    ],
)
def test_a_balance_with_bad_values_is_refused(
    connection: sqlite3.Connection, account_id: int, changes: dict
) -> None:
    """Check: dates, currency codes, flags and whole cents are enforced."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_balance(connection, account_id, **changes)


def test_long_term_is_yes_or_no(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: only 0 and 1."""
    connection.execute("UPDATE accounts SET is_long_term = 1")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE accounts SET is_long_term = 2")


def test_the_problem_words_match_the_layout(
    connection: sqlite3.Connection,
) -> None:
    """Check: the CHECK lists exactly the codes the app has sentences for."""
    words = words_in_named_check(connection, "snapshot_problems", "problem")
    assert words == set(snapshots.PROBLEM_TEXT)


# --- Bank consents -----------------------------------------------------------------


def insert_consent(connection: sqlite3.Connection, **changes: object) -> int:
    """Helper: insert one invented consent with raw SQL and give its id."""
    values = {
        "service": "enable_banking",
        "bank_name": "Invented Sparkasse",
        "country": "DE",
        "given_at": "2026-12-01T09:00:00+00:00",
        "valid_until": "2027-05-30T09:00:00+00:00",
        "withdrawn_at": None,
    }
    values.update(changes)
    cursor = connection.execute(
        "INSERT INTO bank_consents (service, bank_name, country, given_at,"
        " valid_until, withdrawn_at) VALUES (?, ?, ?, ?, ?, ?)",
        tuple(values.values()),
    )
    return int(cursor.lastrowid)


def insert_consent_account(
    connection: sqlite3.Connection, consent_id: int, **changes: object
) -> None:
    """Helper: insert one invented covered account with raw SQL."""
    values = {
        "service_account_id": "invented-hash",
        "request_id": "invented-uid",
        "label": "Girokonto",
        "currency": "EUR",
        "kind": "CACC",
    }
    values.update(changes)
    connection.execute(
        "INSERT INTO consent_accounts (consent_id, service_account_id, request_id,"
        " label, currency, kind) VALUES (?, ?, ?, ?, ?, ?)",
        (consent_id, *values.values()),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"service": "simplefin"},
        {"bank_name": "  "},
        {"country": "de"},
        {"country": "DEU"},
        {"given_at": "2026-12-01"},
        {"valid_until": "2027-05-30T09:00:00+01:00"},
        {"withdrawn_at": "yesterday"},
    ],
)
def test_a_consent_with_bad_values_is_refused(
    connection: sqlite3.Connection, changes: dict
) -> None:
    """Check: the database itself keeps consents tidy."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_consent(connection, **changes)


def test_one_consent_per_bank_and_one_row_per_covered_account(
    connection: sqlite3.Connection,
) -> None:
    """Check: the same bank, or the same account in one consent, is refused."""
    consent_id = insert_consent(connection)
    insert_consent_account(connection, consent_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_consent(connection)
    with pytest.raises(sqlite3.IntegrityError):
        insert_consent_account(connection, consent_id, request_id="another-uid")
    # The same bank name in another country is another bank.
    insert_consent(connection, country="AT")


@pytest.mark.parametrize(
    "changes",
    [
        {"service_account_id": ""},
        {"request_id": " "},
        {"label": ""},
        {"currency": "eur"},
        {"kind": "CHECKING"},
    ],
)
def test_a_covered_account_with_bad_values_is_refused(
    connection: sqlite3.Connection, changes: dict
) -> None:
    """Check: IDs, label, currency and kind are enforced."""
    consent_id = insert_consent(connection)
    with pytest.raises(sqlite3.IntegrityError):
        insert_consent_account(connection, consent_id, **changes)


# --- Where a suggestion comes from -------------------------------------------------


@pytest.mark.parametrize(
    "values",
    [
        ("learning", "done", "2026-12-18T06:31:00", 1, 0),
        ("shop_memory", "held_back", "2026-12-18T06:31:00", 1, 0),
        ("shop_memory", "done", None, 1, 0),
        ("shop_memory", "done", "2026-12-18T06:31:00", -1, 0),
        ("shop_memory", "done", "2026-12-18T06:31:00", 1, -1),
    ],
)
def test_the_job_table_refuses_bad_rows(
    connection: sqlite3.Connection, values: tuple
) -> None:
    """Check: only the two known jobs, the two outcomes, and no negative counts."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO category_job_runs VALUES (?, ?, ?, ?, ?)", values
        )


# --- Typed past values -------------------------------------------------------------


def insert_past_value(
    connection: sqlite3.Connection, account: int, **changes: object
) -> None:
    """Helper: insert one typed past value with raw SQL."""
    values = {
        "value_date": "2025-06-30",
        "value_cents": 1234567,
        "currency": "USD",
        "entered_at": "2026-12-22T09:00:00+00:00",
        **changes,
    }
    connection.execute(
        "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
        " entered_at) VALUES (?, ?, ?, ?, ?)",
        (
            account,
            values["value_date"],
            values["value_cents"],
            values["currency"],
            values["entered_at"],
        ),
    )


def test_a_good_past_value_is_kept(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a well-formed row is stored as given, a negative amount too."""
    insert_past_value(connection, account_id)
    insert_past_value(connection, account_id, value_date="2025-07-31", value_cents=-5)
    rows = connection.execute(
        "SELECT value_date, value_cents FROM past_values ORDER BY value_date"
    ).fetchall()
    assert [tuple(row) for row in rows] == [("2025-06-30", 1234567), ("2025-07-31", -5)]


@pytest.mark.parametrize(
    "changes",
    [
        {"value_date": "30.06.2025"},
        {"value_date": "2025-02-30"},
        {"currency": "usd"},
        {"currency": "US"},
        {"value_cents": 12.5},
        {"value_cents": "12.50"},
        {"entered_at": ""},
    ],
)
def test_a_past_value_with_bad_values_is_refused(
    connection: sqlite3.Connection, account_id: int, changes: dict
) -> None:
    """Check: dates, currency codes and whole cents are enforced."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_past_value(connection, account_id, **changes)


def test_a_second_value_for_the_same_day_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: one value per account and day; another account may use the day."""
    insert_past_value(connection, account_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_past_value(connection, account_id, value_cents=1)
    other = records.add_account(connection, "Other", "Test Bank", "p1", "USD")
    insert_past_value(connection, other)


def test_a_past_value_needs_a_real_account(connection: sqlite3.Connection) -> None:
    """Check: the foreign key refuses an account that does not exist."""
    with pytest.raises(sqlite3.IntegrityError):
        insert_past_value(connection, 999)


# --- How many rows a service sent --------------------------------------------------


def insert_stopped_result(connection: sqlite3.Connection, account: int) -> None:
    """Helper: one sync run with one stopped result, using the older columns."""
    connection.execute(
        "INSERT INTO sync_runs (run_id, started_by, started_at, status)"
        " VALUES (1, 'button', '2026-12-22T08:00:00+00:00', 'finished')"
    )
    connection.execute(
        "INSERT INTO sync_run_accounts (run_id, account_id, service, outcome,"
        " reason, recorded_at) VALUES (1, ?, 'simplefin', 'stopped',"
        " 'sign_unchecked', '2026-12-22T08:00:00+00:00')",
        (account,),
    )


def test_rows_offered_refuses_a_negative_number(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the database itself refuses a count below zero."""
    insert_stopped_result(connection, account_id)
    connection.execute("UPDATE sync_run_accounts SET rows_offered = 0")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE sync_run_accounts SET rows_offered = -1")


# --- The two category settings -----------------------------------------------------


def stored_settings(connection: sqlite3.Connection) -> tuple[list[str], str]:
    """Helper: the refund categories in order, and the monthly default."""
    names = connection.execute("SELECT name FROM refund_categories ORDER BY name")
    default = connection.execute(
        "SELECT value FROM app_settings WHERE key = 'monthly_default_category'"
    ).fetchone()
    return [row["name"] for row in names], default["value"]


def test_opening_the_database_again_keeps_changed_settings(
    connection: sqlite3.Connection,
) -> None:
    """Check: a second start does not put the starting values back."""
    connection.execute("DELETE FROM refund_categories")
    connection.execute("UPDATE app_settings SET value = 'misc'")

    db.create_schema(connection)

    assert stored_settings(connection) == ([], "misc")


def test_the_settings_follow_a_renamed_category(
    connection: sqlite3.Connection,
) -> None:
    """Check: both settings take the new name; other renames do nothing."""
    connection.execute("INSERT INTO refund_categories (name) VALUES ('misc')")
    connection.execute("UPDATE app_settings SET value = 'misc'")

    connection.execute("UPDATE categories SET name = 'odds' WHERE name = 'misc'")
    connection.execute("UPDATE categories SET name = 'cabs' WHERE name = 'taxi'")

    assert stored_settings(connection) == (["Refunds & Rewards", "odds"], "odds")


def test_a_rename_to_a_name_already_chosen_keeps_one(
    connection: sqlite3.Connection,
) -> None:
    """Check: the stored, not yet listed name and the renamed one become one row."""
    connection.execute("INSERT INTO refund_categories (name) VALUES ('misc')")

    connection.execute(
        "UPDATE categories SET name = 'Refunds & Rewards' WHERE name = 'misc'"
    )

    assert stored_settings(connection)[0] == ["Refunds & Rewards"]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO refund_categories (name) VALUES ('')",
        "INSERT INTO app_settings (key, value) VALUES ('other', 'x')",
        "UPDATE app_settings SET value = ''",
        "UPDATE app_settings SET value = NULL",
    ],
)
def test_the_setting_tables_refuse_bad_values(
    connection: sqlite3.Connection, statement: str
) -> None:
    """Check: the database itself refuses empty names and unknown settings."""
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement)


# --- Extra categories --------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        # A category that is not in the list, for a row and for a rule.
        "INSERT INTO extra_categories (transaction_id, category, position)"
        " VALUES (1, 'not listed', 1)",
        "INSERT INTO rule_extra_categories VALUES (1, 'not listed', 1)",
        # The same category twice on one row.
        "INSERT INTO extra_categories (transaction_id, category, position)"
        " VALUES (1, 'groceries', 1), (1, 'groceries', 2)",
        "UPDATE overrides SET extras_by_hand = 2",
        # A category that is still somebody's extra cannot be deleted.
        "DELETE FROM categories WHERE name = 'dining'",
    ],
)
def test_the_extras_tables_refuse_bad_rows(
    connection: sqlite3.Connection, add_txn: Callable[..., int], statement: str
) -> None:
    """Check: the database itself refuses them, whatever the code does."""
    transaction_id = add_txn(-500)
    assert transaction_id == 1
    records.set_override(connection, transaction_id, category="misc")
    rule_id = rules.add_rule(connection, "SHOP", "misc")
    assert rule_id == 1
    connection.execute("INSERT INTO rule_extra_categories VALUES (1, 'dining', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement)


# --- Refund links ------------------------------------------------------------------


def test_the_two_views_have_the_same_columns_in_the_same_order(
    connection: sqlite3.Connection,
) -> None:
    """Check: a view adds columns at the end and changes no other."""
    first = column_names(connection, "v_transactions_before_links")
    second = column_names(connection, "v_effective_transactions")

    assert second[: len(first)] == first
    added = second[len(first) :]
    assert added[:7] == [
        "counts_on",
        "refund_link_id",
        "refund_link_on_hold",
        "purchase_txn_date",
        "refund_count",
        "latest_refund_date",
        "has_no_purchase",
    ]
    # What a linked refund would show without its link.
    assert all(name.startswith("own_") for name in added[7:])

    # The third view is read by the same queries, so it has the same columns.
    third = column_names(connection, "v_refunds_when_they_arrived")
    assert third == [name for name in second if not name.startswith("own_")]


# --- The Review page ---------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO shops_not_offered VALUES ('', '2026-12-23T10:00:00')",
        "INSERT INTO shops_not_offered VALUES (' CAT CAFE', '2026-12-23T10:00:00')",
        "INSERT INTO shops_not_offered VALUES ('CAT CAFE', NULL)",
        "UPDATE app_switches SET is_on = 2",
        "INSERT INTO app_switches VALUES ('', 1)",
        "INSERT INTO shortcut_keys VALUES ('', 'a')",
        "INSERT INTO shortcut_keys VALUES ('one', '')",
        "INSERT INTO shortcut_keys VALUES ('one', 'a key with a long name')",
        # One key for two actions.
        "INSERT INTO shortcut_keys VALUES ('one', 'a'), ('two', 'a')",
        "UPDATE category_suggestions SET how_decided = ''",
        "UPDATE category_suggestions SET how_decided = 'padded '",
        "UPDATE category_suggestions SET how_decided = replace(hex(zeroblob(151)),"
        " '0', 'x')",
        # Shop memory has only a category.
        "INSERT INTO category_suggestions (transaction_id, category, source,"
        " how_decided) VALUES (1, 'misc', 'memory', 'words')",
    ],
)
def test_the_review_tables_refuse_bad_values(
    connection: sqlite3.Connection, add_txn: Callable[..., int], statement: str
) -> None:
    """Check: the database itself keeps out what the Python code should refuse."""
    transaction_id = add_txn(-500)
    assert transaction_id == 1
    insert_claude_suggestion(connection, transaction_id, "misc")
    # The longest text that is allowed, so the refusals above are about their fault.
    connection.execute(
        "UPDATE category_suggestions SET how_decided = replace(hex(zeroblob(150)),"
        " '0', 'x')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement)


# --- Investments -------------------------------------------------------------------


@pytest.fixture
def brokerage(connection: sqlite3.Connection) -> sqlite3.Connection:
    """An empty database with one brokerage account (id 1)."""
    records.add_account(
        connection, "K Brokerage", "Bank", "p1", "USD", "schwab_brokerage"
    )
    return connection


def add_upload(
    connection: sqlite3.Connection,
    account_name: str,
    file_name: str,
    last_date: str | None,
    method: str = "csv",
) -> None:
    """Helper: a file or sync, loaded on Nov 17, 2026."""
    connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, first_date,"
        " last_date, rows_added, duplicates_skipped, method)"
        " SELECT account_id, '2026-11-17T08:30:00', ?, ?, ?, 0, 0, ?"
        " FROM accounts WHERE name = ?",
        (file_name, last_date, last_date, method, account_name),
    )


GOOD_SPLIT = "INSERT INTO account_splits VALUES (1, 'percentage', 60, 'now')"
GOOD_MARKS = [
    "INSERT INTO holding_marks VALUES (1, 'symbol', 'AAA1', 'savings', 0, 'now')",
    "INSERT INTO holding_marks VALUES (1, 'name', 'A FUND', 'current_use', 7, 'now')",
    "INSERT INTO holding_marks VALUES (1, 'cash', '', 'current_use', 0, 'now')",
]


def test_good_splits_and_marks_are_kept(brokerage: sqlite3.Connection) -> None:
    """Check: every allowed kind of row, and one row per account and per holding."""
    brokerage.execute(GOOD_SPLIT)
    for statement in GOOD_MARKS:
        brokerage.execute(statement)

    for statement in (GOOD_SPLIT, *GOOD_MARKS):
        with pytest.raises(sqlite3.IntegrityError):
            brokerage.execute(statement)


@pytest.mark.parametrize(
    "values",
    [
        "(1, 'percentage', NULL, 'now')",
        "(1, 'percentage', -1, 'now')",
        "(1, 'percentage', 101, 'now')",
        "(1, 'thirds', 33, 'now')",
        "(1, 'holdings', 101, 'now')",
        "(1, 'holdings', NULL, '')",
        "(99, 'holdings', NULL, 'now')",
    ],
)
def test_the_splits_table_refuses_bad_rows(
    brokerage: sqlite3.Connection, values: str
) -> None:
    """Check: the database itself keeps out what the Python code should refuse."""
    with pytest.raises(sqlite3.IntegrityError):
        brokerage.execute(f"INSERT INTO account_splits VALUES {values}")


@pytest.mark.parametrize(
    "values",
    [
        "(1, 'share', 'AAA1', 'savings', 0, 'now')",
        "(1, 'symbol', '', 'savings', 0, 'now')",
        "(1, 'cash', 'AAA1', 'savings', 0, 'now')",
        "(1, 'symbol', ' AAA1', 'savings', 0, 'now')",
        "(1, 'symbol', 'AAA1', 'later', 0, 'now')",
        "(1, 'symbol', 'AAA1', 'savings', -1, 'now')",
        "(1, 'symbol', 'AAA1', 'savings', 0, '')",
        "(99, 'symbol', 'AAA1', 'savings', 0, 'now')",
    ],
)
def test_the_marks_table_refuses_bad_rows(
    brokerage: sqlite3.Connection, values: str
) -> None:
    """Check: the same for the marks."""
    with pytest.raises(sqlite3.IntegrityError):
        brokerage.execute(f"INSERT INTO holding_marks VALUES {values}")


@pytest.mark.parametrize(
    ("day", "method"),
    [
        ("16.11.2026", "csv"),
        ("2026-11-31", "csv"),
        ("2026-11-17", "csv"),  # the day of loading
        ("2026-12-01", "csv"),
        ("2026-11-16", "simplefin"),
    ],
)
def test_a_file_cannot_run_through_a_bad_day(
    brokerage: sqlite3.Connection, day: str, method: str
) -> None:
    """Check: an ISO day before the day of loading, and only for a file."""
    add_upload(brokerage, "K Brokerage", "a file", "2026-09-28", method=method)
    if method == "csv":
        brokerage.execute("UPDATE uploads SET runs_through = '2026-11-16'")
    with pytest.raises(sqlite3.IntegrityError):
        brokerage.execute("UPDATE uploads SET runs_through = ?", (day,))
