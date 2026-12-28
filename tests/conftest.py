"""Shared pytest fixtures and file builders. All data in the tests is invented.

A pytest fixture is a function that prepares something a test needs (here, a
fresh empty database); pytest passes it in when a test lists it as an argument.

The `*_file` helpers at the bottom build invented bank files in each real
layout. Test files import them with `from conftest import ...`.
"""

import csv
import datetime
import io
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from household import IDS, start_people

from finance import (
    app_name,
    categories,
    db,
    fx,
    queries,
    real_database,
    records,
    sample_data,
    uploads,
)
from finance.sync import enable_banking


def _refuse_the_real_database(event: str, arguments: tuple) -> None:
    """Stop any test that tries to open the real database.

    An *audit hook* is a function Python calls just before it does certain
    things, opening a SQLite database among them. Raising here stops it.
    """
    if event == "sqlite3.connect" and real_database.is_real_database(arguments[0]):
        raise RuntimeError("tests must never open the real database")


# Folders holding real bank data or secrets. Worked out now, before any test
# points these settings somewhere else.
PRIVATE_FOLDERS = tuple(
    str(folder).lower() + os.sep
    for folder in (
        real_database.PROJECT_FOLDER / "data" / "bank-files",
        real_database.PROJECT_FOLDER / "data" / "api_samples",
        real_database.PROJECT_FOLDER / "data" / "backups",
        Path.home() / app_name.SECRETS_FOLDER_NAME,
    )
)
# The household's own list of words that must never go public.
PRIVATE_WORDS_FILE = str(
    real_database.PROJECT_FOLDER / "data" / "private-words.txt"
).lower()


def _refuse_private_files(event: str, arguments: tuple) -> None:
    """Stop any test that opens real bank files, secrets or the private words."""
    if event != "open" or not isinstance(arguments[0], str):
        return
    path = os.path.abspath(arguments[0]).lower()
    if path.startswith(PRIVATE_FOLDERS):
        raise RuntimeError("tests must never open real bank files or secrets")
    if path == PRIVATE_WORDS_FILE:
        raise RuntimeError("tests must never open the list of private words")


# Installed once, for every test in the run (a hook cannot be removed).
sys.addaudithook(_refuse_the_real_database)
sys.addaudithook(_refuse_private_files)


def invented_rates_reply(address: str) -> str:
    """Answer a rate request with 1.08 per euro for every day in its range.

    Args:
        address: The full address, ending `<first>..<last>?symbols=<code>`.

    Returns:
        The reply text, in the service's own shape.
    """
    days, _, code = address.rpartition("/")[2].partition("?symbols=")
    first, last = (datetime.date.fromisoformat(text) for text in days.split(".."))
    rates = {}
    for number in range((last - first).days + 1):
        day = first + datetime.timedelta(days=number)
        rates[day.isoformat()] = {code: 1.08}
    return json.dumps({"base": "EUR", "rates": rates})


@pytest.fixture(autouse=True)
def no_rate_download_after_a_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test sync off the internet.

    A sync ends by fetching missing exchange rates. `autouse=True` means every
    test gets this without asking: the rate source "answers" with one invented
    rate for every day it is asked about. A test about the rate fetch passes its
    own fake to `run_sync`.
    """
    monkeypatch.setattr(fx, "download_rates", invented_rates_reply)


TEST_DATE = datetime.date(2026, 10, 1)

# Upload tests pass this as `uploaded_at` so the stored time is predictable
# (otherwise it would be "now", which changes every run).
FIXED_UPLOAD_TIME = datetime.datetime(2026, 10, 30, 9, 0, 0)


# An invented category list, seeded into every test database. Saving a category
# or a rule now REFUSES a name that is not in the list, so tests
# that save a category use names from here. A new test may deliberately use a
# name outside this list to check the refusal. Each entry is
# (category, group); the groups are invented and mean nothing real.
TEST_CATEGORIES: list[tuple[str, str]] = [
    ("groceries", "Test food"),
    ("dining", "Test food"),
    ("eating out", "Test food"),
    ("snacks", "Test food"),
    ("food", "Test food"),
    ("transport", "Test travel"),
    ("shopping", "Test things"),
    ("household", "Test things"),
    ("gifts", "Test things"),
    ("utilities", "Test bills"),
    ("payments", "Test bills"),
    ("symbols", "Test other"),
    ("misc", "Test other"),
    ("ruled", "Test other"),
    ("convenience", "Test things"),
    ("treats", "Test food"),
    ("taxi", "Test travel"),
    ("taxis", "Test travel"),
    ("apples", "Test food"),
    ("general-pick", "Test other"),
    ("nz-pick", "Test other"),
    ("x", "Test other"),
    ("y", "Test other"),
    ("z", "Test other"),
    ("zoo", "Test other"),
    ("first", "Test other"),
    ("second", "Test other"),
    ("au-pick", "Test other"),
    ("place-pick", "Test other"),
]


# Invented bank descriptions, one per real shape. Each is stored
# text exactly as a parser would store it; none is a real transaction.

# Sparkasse card with two slashes after the payee, and with one slash.
CARD_BAKERY = "Corner Bakery//Musterstadt/DE / 2026-10-14T08:30 Debitk.9 2029-01"
CARD_PHARMACY = "Sample Apotheke//Musterstadt/DE / 2026-10-13T09:05 Debitk.9 2029-01"
CARD_ONE_SLASH = "Sample Apotheke/Musterstadt/DE / 2026-10-13T09:05 Debitk.9 2029-01"
# A one-word card payee (its old merchant key included the town).
CARD_ONE_WORD = "SAMPLEMARKT//Musterstadt/DE / 2026-10-12T17:45 Debitk.9 2029-01"
CARD_ONE_WORD_OTHER_TOWN = (
    "SAMPLEMARKT//Beispieldorf/DE / 2026-10-20T11:15 Debitk.9 2029-01"
)
# PayPal with a shop name, and without one.
PAYPAL_WITH_SHOP = (
    "Example Shoes / PayPal Europe S.a.r.l. et Cie S.C.A / "
    "1000000000001/PP.1234.PP/. Example Shoes, Ihr Einkauf bei Example Shoes"
)
PAYPAL_NO_SHOP = (
    "PayPal Europe S.a.r.l. et Cie S.C.A / 1000000000002/PP.1234.PP/. , Ihr Einkauf bei"
)
# Terminal (ELV / PAYONE) rows, long and short.
ELV_LONG = (
    "SAMPLE DROGERIE 1234 MUSTERSTADT / SAMPLE DROGERIE 1234 MUSTERSTADT "
    "010112000000000000000012340 ELV12345678 01.01 12.00 Der Einzug erfolgt "
    "im Namen und auf Rechnung der PAYONE GmbH"
)
ELV_SHORT = "SAMPLE SHOP / ELV87654321 02.02 10.15 ME1 SAMPLE SHOP GOOD VALUE"
# An easybank card row: merchant, town and country padded with spaces.
EASYBANK_PADDED = "TEST CAFE        WIEN         AT"
# An ordinary row that fits no shape (stays unchanged).
ORDINARY_ROW = "Example Mobile GmbH / Example Mobile invoice 0226"
# A health insurer paying back (money in) and charging (money out).
INSURER_OUT = "BEISPIEL KRANKENKASSE Beitrag 0226"
INSURER_IN = "BEISPIEL KRANKENKASSE Erstattung 0226"


def clear_categories(connection: sqlite3.Connection) -> None:
    """Empty the category list, for a test that fills it from scratch.

    Args:
        connection: The database to empty.
    """
    with db.write_transaction(connection):
        connection.execute("DELETE FROM categories")


def seed_test_categories(connection: sqlite3.Connection) -> None:
    """Fill the category list of a test database with `TEST_CATEGORIES`.

    Args:
        connection: The database to fill.
    """
    for name, group_name in TEST_CATEGORIES:
        categories.add_category(connection, name, group_name)


# Building the schema (tables, migrations, view) takes about 10 ms, and most
# tests need a fresh database. So each kind of database is built ONCE per test
# run (a "session" fixture) and every test gets its own copy of it, made with
# SQLite's backup API, which copies a whole database in about 1 ms. A test can
# change its copy freely; the template is never touched.


@pytest.fixture(scope="session")
def empty_template(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[sqlite3.Connection]:
    """Build one empty database with the full schema, shared as a template."""
    template = db.connect(tmp_path_factory.mktemp("templates") / "empty.db")
    db.create_schema(template)
    start_people(template)
    seed_test_categories(template)
    yield template
    template.close()


@pytest.fixture(scope="session")
def new_app_template(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[sqlite3.Connection]:
    """Build the database a brand-new app starts with: the schema and nothing else."""
    template = db.connect(tmp_path_factory.mktemp("templates") / "new_app.db")
    db.create_schema(template)
    yield template
    template.close()


@pytest.fixture(scope="session")
def sample_template(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[sqlite3.Connection]:
    """Build one database holding the sample household, shared as a template."""
    template = db.connect(tmp_path_factory.mktemp("templates") / "sample.db")
    db.create_schema(template)
    sample_data.create_sample_household(template, IDS)
    yield template
    template.close()


def copy_of(template: sqlite3.Connection, path: Path) -> sqlite3.Connection:
    """Copy a template database into a new file and open it for one test.

    Args:
        template: The session's template connection.
        path: Where the test's own copy goes.

    Returns:
        A connection to the copy, with the app's usual settings.
    """
    new_connection = db.connect(path)
    template.backup(new_connection)
    return new_connection


@pytest.fixture
def connection(
    tmp_path: Path, empty_template: sqlite3.Connection
) -> Iterator[sqlite3.Connection]:
    """Give each test a fresh database with the schema created.

    A temporary file is used, not `:memory:`, because in-memory databases
    ignore WAL mode.
    """
    new_connection = copy_of(empty_template, tmp_path / "test.db")
    yield new_connection
    new_connection.close()


@pytest.fixture(scope="session")
def every_kind_template(
    tmp_path_factory: pytest.TempPathFactory, empty_template: sqlite3.Connection
) -> Iterator[tuple]:
    """Build the household with one row of every kind once, and give its rows too."""
    # Imported here, because that file imports this one.
    import everything_before

    template = copy_of(
        empty_template, tmp_path_factory.mktemp("templates") / "every_kind.db"
    )
    yield template, everything_before.build_every_kind(template)
    template.close()


@pytest.fixture
def every_kind(every_kind_template: tuple, tmp_path: Path) -> Iterator[tuple]:
    """Give a test its own copy of that household, and the numbers of its rows."""
    template, rows = every_kind_template
    own_copy = copy_of(template, tmp_path / "every_kind.db")
    yield own_copy, rows
    own_copy.close()


@pytest.fixture
def account_id(connection: sqlite3.Connection) -> int:
    """An invented NZD account owned by p1."""
    return records.add_account(connection, "Everyday", "Test Bank", "p1", "NZD")


@pytest.fixture
def add_txn(connection: sqlite3.Connection, account_id: int) -> Callable[..., int]:
    """Return a helper that adds a transaction on a fixed date."""

    def add(
        amount_cents: int, currency: str = "NZD", description: str = "Test shop"
    ) -> int:
        return records.add_transaction(
            connection, account_id, TEST_DATE, amount_cents, currency, description
        )

    return add


@pytest.fixture
def make_account(connection: sqlite3.Connection) -> Callable[[str], int]:
    """Return a helper that adds an invented USD account owned by p1.

    The helper takes an export format key (such as `"schwab_checking"`) and
    returns the new `account_id`. Account names must be unique, so each call
    numbers its account: "Test account 1", "Test account 2", and so on.
    """
    accounts_made = 0

    def make(export_format: str) -> int:
        # `nonlocal` lets this inner function update the counter that lives
        # in the fixture around it, instead of creating a new local variable.
        nonlocal accounts_made
        accounts_made += 1
        return records.add_account(
            connection,
            f"Test account {accounts_made}",
            "Test Bank",
            "p1",
            "USD",
            export_format=export_format,
        )

    return make


@pytest.fixture
def linking_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the Enable Banking reader was NOT checked against a real reply.

    It was, so linking works everywhere but in the
    tests that ask for this fixture. They show that the switch still stops it.
    """
    monkeypatch.setattr(enable_banking, "READER_IS_CHECKED", False)


@pytest.fixture
def make_typed_account(connection: sqlite3.Connection) -> Callable[..., int]:
    """Return a helper that adds an invented account of a given type.

    The account has no export format, so its type is exactly the one asked
    for. Used by the totals and item tests.
    """

    def make(name: str, owner: str, account_type: str, currency: str = "USD") -> int:
        return records.add_account(
            connection,
            name,
            "Test Bank",
            owner,
            currency,
            account_type=account_type,
        )

    return make


def effective_row(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None = None
) -> dict:
    """Read the one effective row (from the view) for a transaction or piece.

    Args:
        connection: The test's connection.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole (unsplit) row.

    Returns:
        The row as a dict, `{column: value}`.
    """
    frame = queries.get_effective_row(connection, transaction_id, split_id)
    assert len(frame) == 1
    return frame.iloc[0].to_dict()


def insert_remembered(
    connection: sqlite3.Connection,
    transaction_id: int,
    category: str,
    split_id: int | None = None,
) -> None:
    """Write one remembered category straight into `category_suggestions`.

    View tests use this so they need no history: the row is simply there, as if
    `shop_memory.store_remembered` had stored it.

    Args:
        connection: The test's connection.
        transaction_id: The bank row (for a piece, the receipt's id).
        category: The remembered category (must be in the category list).
        split_id: The piece's id, or None for a whole row.
    """
    connection.execute(
        "INSERT INTO category_suggestions (transaction_id, split_id, category, source)"
        " VALUES (?, ?, ?, 'memory')",
        (transaction_id, split_id, category),
    )


def insert_claude_suggestion(
    connection: sqlite3.Connection,
    transaction_id: int,
    category: str,
    knows_merchant: bool = True,
    deciding_clue: str = "name",
    note: str = "Invented shop",
    split_id: int | None = None,
    saved_at: str = "2026-11-19T10:00:00",
) -> None:
    """Write a stored Claude suggestion straight into `category_suggestions`.

    View tests use this so they need no MCP server: the suggestion is simply
    there, as if Claude had saved it. The database's own CHECK rules still
    apply (a Claude row needs a note, a clue and a time, and no confidence).

    Args:
        connection: The test's connection.
        transaction_id: The bank row (for a piece, the receipt's id).
        category: Claude's category (must be in the category list).
        knows_merchant: True when Claude says it knows the merchant.
        deciding_clue: `name`, `note`, `place` or `surrounding_rows`.
        note: What the business is, in a few words.
        split_id: The piece's id, or None for a whole row.
        saved_at: The save time as text.
    """
    connection.execute(
        "INSERT INTO category_suggestions (transaction_id, split_id, category,"
        " source, note, knows_merchant, deciding_clue, saved_at)"
        " VALUES (?, ?, ?, 'claude', ?, ?, ?, ?)",
        (
            transaction_id,
            split_id,
            category,
            note,
            1 if knows_merchant else 0,
            deciding_clue,
            saved_at,
        ),
    )


def raw_insert_piece(
    connection: sqlite3.Connection, parent_id: int, number: int, cents: int
) -> None:
    """Insert a split piece by raw SQL, skipping `split_transaction`'s checks.

    Used to prove the database's own triggers refuse bad pieces.

    Args:
        connection: The test's connection.
        parent_id: The receipt's `transaction_id`.
        number: The piece number.
        cents: The piece's amount.
    """
    connection.execute(
        "INSERT INTO transaction_splits (parent_transaction_id, piece_number,"
        " amount_cents) VALUES (?, ?, ?)",
        (parent_id, number, cents),
    )


def raw_split(
    connection: sqlite3.Connection, receipt_id: int, *parts: tuple[int, str | None]
) -> list[int]:
    """Break a row up with plain SQL, past the checks of `splits.split_transaction`.

    Args:
        connection: The test's connection.
        receipt_id: The row to break up.
        parts: `(cents, category)` of each piece.

    Returns:
        The new pieces' ids, in order.
    """
    piece_ids = []
    for number, (cents, category) in enumerate(parts, start=1):
        raw_insert_piece(connection, receipt_id, number, cents)
        piece_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "UPDATE transaction_splits SET category = ? WHERE split_id = ?",
            (category, piece_id),
        )
        piece_ids.append(piece_id)
    return piece_ids


def raw_refund_link(
    connection: sqlite3.Connection,
    refund: tuple[int, int | None],
    purchase: tuple[int, int | None],
) -> int:
    """Link a refund to its purchase with plain SQL, past the Python checks.

    Args:
        connection: The test's connection.
        refund: `(transaction_id, split_id)` of the money in.
        purchase: `(transaction_id, split_id)` of the money out.

    Returns:
        The new `refund_link_id`.
    """
    return connection.execute(
        "INSERT INTO refund_links (refund_transaction_id, refund_split_id,"
        " purchase_transaction_id, purchase_split_id, created_at)"
        " VALUES (?, ?, ?, ?, '2026-12-23T10:00:00')",
        (*refund, *purchase),
    ).lastrowid


def insert_cross_source_pair(
    connection: sqlite3.Connection,
    account_id: int,
    amount_cents: int,
    csv_date: str,
    sync_date: str,
    currency: str = "USD",
    sync_text: str = "Test Shop",
) -> tuple[int, int]:
    """Insert one CSV bank row and one synced bank row that look alike.

    Each row gets its own upload (one `csv`, one `simplefin`), so a test can
    create a possible-duplicate mark with raw SQL without going through
    `uploads.load_sync`. Raw parameterized SQL, invented values.

    Args:
        connection: The test's connection.
        account_id: The account both rows belong to.
        amount_cents: The signed amount of both rows.
        csv_date: The CSV row's date, as ISO text.
        sync_date: The synced row's date, as ISO text.
        currency: The currency of both rows.
        sync_text: The synced row's text (the CSV row's is fixed).

    Returns:
        `(csv_transaction_id, synced_transaction_id)`.
    """
    row_ids = []
    for method, row_date, text in (
        ("csv", csv_date, "TEST SHOP #1 CITY"),
        ("simplefin", sync_date, sync_text),
    ):
        upload_cursor = connection.execute(
            "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
            " duplicates_skipped, method)"
            " VALUES (?, '2026-10-30T09:00:00', ?, 1, 0, ?)",
            (account_id, f"{method} test batch", method),
        )
        row_cursor = connection.execute(
            "INSERT INTO transactions (account_id, upload_id, txn_date,"
            " amount_cents, currency, description, source, fingerprint, occurrence)"
            " VALUES (?, ?, ?, ?, ?, ?, 'bank', ?, 1)",
            (
                account_id,
                upload_cursor.lastrowid,
                row_date,
                amount_cents,
                currency,
                text,
                f"{method}-fingerprint-{amount_cents}-{row_date}",
            ),
        )
        row_ids.append(int(row_cursor.lastrowid))
    return row_ids[0], row_ids[1]


def store_rates(
    connection: sqlite3.Connection, rates: dict[tuple[str, str], int]
) -> None:
    """Put invented exchange rates (millionths per euro) in `fx_rates`.

    Args:
        connection: The test's connection.
        rates: `{(ISO date, currency): millionths per euro}`.
    """
    for (rate_date, currency), millionths in rates.items():
        connection.execute(
            "INSERT INTO fx_rates VALUES (?, ?, ?, 'test', 'now')",
            (rate_date, currency, millionths),
        )


@pytest.fixture
def sample_connection(
    tmp_path: Path, sample_template: sqlite3.Connection
) -> Iterator[sqlite3.Connection]:
    """Give a test a fresh database that already holds the sample household."""
    new_connection = copy_of(sample_template, tmp_path / "sample.db")
    yield new_connection
    new_connection.close()


# Header lines, as each bank's export writes them.
CAPITAL_ONE_360_HEADER = [
    "Account Number",
    "Transaction Date",
    "Transaction Amount",
    "Transaction Type",
    "Transaction Description",
    "Balance",
]
CAPITAL_ONE_CARD_HEADER = [
    "Transaction Date",
    "Posted Date",
    "Card No.",
    "Description",
    "Category",
    "Debit",
    "Credit",
]
SCHWAB_CHECKING_HEADER = [
    "Date",
    "Status",
    "Type",
    "CheckNumber",
    "Description",
    "Withdrawal",
    "Deposit",
    "RunningBalance",
]
SCHWAB_BROKERAGE_HEADER = [
    "Date",
    "Action",
    "Symbol",
    "Description",
    "Quantity",
    "Price",
    "Fees & Comm",
    "Amount",
]


# ---------------------------------------------------------------------------
# Helpers that build invented files
# ---------------------------------------------------------------------------


def csv_text(header: list[str], rows: list[list[str]]) -> str:
    """Write a header and rows as CSV text, the way a bank export looks.

    The `csv` module adds quotes where a cell needs them (for example a
    description containing a comma), so the helpers never have to.

    Args:
        header: The column names, in order.
        rows: One list of cell texts per data row.

    Returns:
        The CSV text, with each line ending in a newline.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def capital_one_360_file(rows: list[tuple[str, str, str, str]]) -> bytes:
    """Build a Capital One 360 Checking file.

    Args:
        rows: One `(date MM/DD/YY, amount, "Debit" or "Credit", description)`
            tuple per row. The account number and balance are invented
            fillers because the app ignores them.

    Returns:
        The file as UTF-8 bytes.
    """
    full_rows = []
    for txn_date, amount, txn_type, description in rows:
        full_rows.append(["1234", txn_date, amount, txn_type, description, "100.00"])
    return csv_text(CAPITAL_ONE_360_HEADER, full_rows).encode()


def capital_one_card_file(
    rows: list[tuple[str, str, str, str]],
    encoding: str = "utf-8",
    categories: list[str] | None = None,
) -> bytes:
    """Build a Capital One credit card file.

    Args:
        rows: One `(date YYYY-MM-DD, description, debit, credit)` tuple per
            row; exactly one of debit and credit should be filled.
        encoding: The text encoding of the bytes. The real card export can be
            Windows-1252 (`"cp1252"`), so tests can ask for that.
        categories: One bank category text per row (the file's `Category`
            column). Left out, every row says `Other`, a filler.

    Returns:
        The file as bytes.
    """
    if categories is None:
        categories = ["Other"] * len(rows)
    full_rows = []
    for (txn_date, description, debit, credit), category in zip(
        rows, categories, strict=True
    ):
        # Posted Date and Card No. are ignored, so fillers do.
        full_rows.append(
            [txn_date, txn_date, "9999", description, category, debit, credit]
        )
    return csv_text(CAPITAL_ONE_CARD_HEADER, full_rows).encode(encoding)


def schwab_checking_file(rows: list[tuple[str, str, str, str, str]]) -> bytes:
    """Build a Schwab checking file. Pass rows newest first, like Schwab does.

    Args:
        rows: One `(date MM/DD/YYYY, status, description, withdrawal,
            deposit)` tuple per row, money in `$1,234.56` style.

    Returns:
        The file as UTF-8 bytes.
    """
    full_rows = []
    for txn_date, status, description, withdrawal, deposit in rows:
        # Type, CheckNumber, and RunningBalance are ignored, so fillers do.
        full_rows.append(
            [txn_date, status, "ACH", "", description, withdrawal, deposit, "$1.00"]
        )
    return csv_text(SCHWAB_CHECKING_HEADER, full_rows).encode()


EASYBANK_CARD_HEADER = [
    "Referenznummer",
    "Buchungsdatum",
    "Buchungsdatum",
    "Betrag",
    "Beschreibung",
    "Typ",
    "Status",
    "Kartennummer",
    "Originalbetrag",
    "Mögliche Zahlpläne",
    "Land",
    "Karteninhaber",
    "Kartennetzwerk",
    "Kontaktlose Bezahlung",
    "Details",
]


def easybank_card_file(rows: list[tuple[str, str, str, str, str, str]]) -> bytes:
    """Build an easybank card file (15 German columns, two `Buchungsdatum`).

    Args:
        rows: One `(reference, purchase date DD.MM.YYYY, amount like
            "-12,34 €", "Belastung" or "Gutschrift", status, description)`
            tuple per row. Every other column holds an invented filler,
            because the app ignores them.

    Returns:
        The file as UTF-8 bytes.
    """
    full_rows = []
    for reference, purchase_date, amount, money_type, status, description in rows:
        full_rows.append(
            [
                reference,
                purchase_date,
                purchase_date,
                amount,
                description,
                money_type,
                status,
                "1111 **** **** 2222",
                "",
                "Nein",
                "AT",
                "TEST PERSON",
                "Visa",
                "Nein",
                description,
            ]
        )
    return csv_text(EASYBANK_CARD_HEADER, full_rows).encode()


SPARKASSE_CHECKING_HEADER = [
    "Auftragskonto",
    "Buchungstag",
    "Valutadatum",
    "Buchungstext",
    "Verwendungszweck",
    "Glaeubiger ID",
    "Mandatsreferenz",
    "Kundenreferenz (End-to-End)",
    "Sammlerreferenz",
    "Lastschrift Ursprungsbetrag",
    "Auslagenersatz Ruecklastschrift",
    "Beguenstigter/Zahlungspflichtiger",
    "Kontonummer/IBAN",
    "BIC (SWIFT-Code)",
    "Betrag",
    "Waehrung",
    "Info",
]


def sparkasse_row(**changes: str) -> dict[str, str]:
    """Build one invented Sparkasse data row: an ordinary purchase.

    Python names cannot hold `/` or spaces, so pass the column names that are
    plain words as keywords (`Betrag="-5,00"`). For the three awkward names
    use `**{"Beguenstigter/Zahlungspflichtiger": "Shop"}`.

    Args:
        **changes: Cells to replace, by column name.

    Returns:
        A `{column: text}` dictionary; columns not listed stay empty.
    """
    row = {
        "Auftragskonto": "DE00 0000 0000 0000 0000 00",
        "Buchungstag": "04.02.26",
        "Valutadatum": "04.02.26",
        "Buchungstext": "FOLGELASTSCHRIFT",
        "Verwendungszweck": "Example Mobile invoice 0226",
        "Beguenstigter/Zahlungspflichtiger": "Example Mobile GmbH",
        "Betrag": "-12,34",
        "Waehrung": "EUR",
        "Info": "Umsatz gebucht",
    }
    row.update(changes)
    return row


def sparkasse_checking_file(rows: list[dict[str, str]]) -> bytes:
    """Build a Sparkasse "CSV-CAMT" checking file.

    Like the real export: every cell in double quotes, cells separated by
    `;`, and Windows-1252 text (so `ä` is one byte, not two).

    Args:
        rows: One `{column: text}` dictionary per data row. A column left
            out becomes an empty cell.

    Returns:
        The file as `cp1252` bytes.
    """
    buffer = io.StringIO()
    writer = csv.writer(
        buffer, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\n"
    )
    writer.writerow(SPARKASSE_CHECKING_HEADER)
    for row in rows:
        writer.writerow([row.get(name, "") for name in SPARKASSE_CHECKING_HEADER])
    return buffer.getvalue().encode("cp1252")


def schwab_brokerage_file(rows: list[list[str]]) -> bytes:
    """Build a Schwab brokerage file. Pass rows newest first, like Schwab does.

    Args:
        rows: One list of 8 cell texts per row, in `SCHWAB_BROKERAGE_HEADER`
            order: date, action, symbol, description, quantity, price, fees,
            amount. Empty text means an empty cell.

    Returns:
        The file as UTF-8 bytes.
    """
    return csv_text(SCHWAB_BROKERAGE_HEADER, rows).encode()


def load_sample_brokerage(
    connection: sqlite3.Connection, owner: str = "p1"
) -> dict[str, int]:
    """Create two brokerage accounts and load the invented Schwab files.

    The rows come from `finance/sample_brokerage.py`, the same data somebody
    can load by hand to try the page.

    Args:
        connection: The test's connection.
        owner: Who owns both accounts (`p1`, `p2`, or `p1+p2`).

    Returns:
        `{account name: account_id}` for "Invented Individual" and
        "Invented Roth IRA".
    """
    from finance import sample_brokerage

    account_ids = {}
    files = [
        ("Invented Individual", sample_brokerage.INDIVIDUAL_ROWS),
        ("Invented Roth IRA", sample_brokerage.ROTH_ROWS),
    ]
    for name, rows in files:
        account_id = records.add_account(
            connection,
            name,
            "Test Brokerage",
            owner,
            "USD",
            export_format="schwab_brokerage",
        )
        file_bytes = sample_brokerage.file_text(rows).encode()
        uploads.load_upload(connection, account_id, f"{name}.csv", file_bytes)
        account_ids[name] = account_id
    return account_ids


def add_brokerage_row(
    connection: sqlite3.Connection,
    account_id: int,
    activity_date: str,
    action: str,
    amount_cents: int | None,
    symbol: str = "",
    quantity_ten_thousandths: int | None = None,
    currency: str = "USD",
) -> int:
    """Insert one invented brokerage row (`investment_activity`) by raw SQL.

    A real upload row is made first, because every brokerage row must come
    from a file. The fingerprint is numbered so no two rows share one.

    Args:
        connection: The test's connection.
        account_id: The brokerage account.
        activity_date: ISO date text, such as `"2025-01-12"`.
        action: The action name, such as `"Funds Received"`.
        amount_cents: The cash amount, or None for "no cash amount".
        symbol: The symbol, or `""`.
        quantity_ten_thousandths: Shares in ten-thousandths, or None.
        currency: Three capital letters.

    Returns:
        The new row's `activity_id`.
    """
    upload_id = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, first_date,"
        " last_date, rows_added, duplicates_skipped)"
        " VALUES (?, '2026-10-30T09:15:00', 'invented.csv', ?, ?, 1, 0)",
        (account_id, activity_date, activity_date),
    ).lastrowid
    # The day of loading itself is never covered (see `finance/schwab_files.py`).
    connection.execute(
        "UPDATE uploads SET runs_through = ? WHERE upload_id = ?",
        (min(activity_date, "2026-10-29"), upload_id),
    )
    row_number = connection.execute(
        "SELECT COUNT(*) + 1 FROM investment_activity"
    ).fetchone()[0]
    cursor = connection.execute(
        "INSERT INTO investment_activity (account_id, upload_id, activity_date,"
        " action, symbol, description, quantity_ten_thousandths, amount_cents,"
        " currency, fingerprint, occurrence)"
        " VALUES (?, ?, ?, ?, ?, 'invented row', ?, ?, ?, ?, 1)",
        (
            account_id,
            upload_id,
            activity_date,
            action,
            symbol,
            quantity_ten_thousandths,
            amount_cents,
            currency,
            f"invented-{row_number}",
        ),
    )
    return cursor.lastrowid


# --- the Dash app, shared by the app test files ------------------------------


@pytest.fixture(scope="session")
def dash_app(tmp_path_factory: pytest.TempPathFactory) -> object:
    """Create the app ONCE per test run, on a temporary database.

    `dash.page_registry` is shared by the whole Python process, so creating
    the app twice would register every page twice. Every test that needs the
    app (or a page module, which only loads once the app exists) uses this.
    """
    from app import main

    database_path = tmp_path_factory.mktemp("app") / "app.db"
    connection = db.connect(database_path)
    db.create_schema(connection)
    start_people(connection)
    connection.close()
    return main.create_app(database_path)


@pytest.fixture(autouse=True)
def _same_database_for_the_next_test() -> Iterator[None]:
    """Give the app its database back after a test that pointed it at another one.

    Without this, the people the next test finds would depend on the order of the tests.
    """
    # Tests of `finance/` alone never load the app, so it is not imported for them.
    module = sys.modules.get("app.database")
    before = module._database_path if module else None
    yield
    if module:
        module._database_path = before


@pytest.fixture
def data_page(
    dash_app: object,
    new_app_template: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> object:
    """Give a test the Sync & upload page module, on its own empty database.

    The secrets folder points into the test's own folder too, so a page test
    never reads the real one (it starts empty: SimpleFIN not connected).
    """
    import sys

    import dash

    from app import database, run_mode
    from finance import credentials

    monkeypatch.setattr(database, "_database_path", database._database_path)
    monkeypatch.setattr(run_mode, "_debug_on", False)
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "home" / "secrets")
    # A copy of the template is what `prepare_database` would make, only much sooner.
    new_connection = copy_of(new_app_template, tmp_path / "data_page.db")
    start_people(new_connection)
    new_connection.close()
    database.prepare_database(tmp_path / "data_page.db")
    return sys.modules[dash.page_registry["pages.upload"]["module"]]


def _page_module(name: str) -> object:
    """Find a page's module in Dash's registry (the app must exist first)."""
    import sys

    import dash

    return sys.modules[dash.page_registry[name]["module"]]


@pytest.fixture
def accounts_page(data_page: object) -> object:
    """The Data Management > Accounts page, on `data_page`'s empty database."""
    return _page_module("pages.data_accounts")


@pytest.fixture
def connections_page(data_page: object) -> object:
    """The Data Management > Connections page, on `data_page`'s empty database."""
    return _page_module("pages.connections")
