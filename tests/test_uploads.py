"""Tests for loading bank CSV files with `uploads.load_upload`.

Every file here is invented. Each is built in the test from a few rows, using
the real column names of each bank's export, so no real bank data
is ever stored in the repository.

The file is organised in sections:

- Loading (every bank layout loads into an empty account).
- Duplicates (overlapping or repeated files never double-count).
- Brokerage (investment history is stored apart from spending).
- Refusals (a wrong or broken file is refused whole).
- Gap warning (a file that seems to skip some days is flagged).
- Speed: a year of rows loads quickly.

The small `*_file` helpers that build file bytes for one format live in
`conftest.py`, because other test files build the same files.
"""

import datetime
import itertools
import sqlite3
import time
from collections.abc import Callable

import pytest
from conftest import (
    CAPITAL_ONE_CARD_HEADER,
    FIXED_UPLOAD_TIME,
    capital_one_360_file,
    capital_one_card_file,
    csv_text,
    easybank_card_file,
    schwab_brokerage_file,
    schwab_checking_file,
    sparkasse_checking_file,
    sparkasse_row,
)
from sync_stand_in import synced_row

from finance import (
    category_jobs,
    parsers,
    queries,
    records,
    rules,
    schwab_files,
    splits,
    uploads,
)
from finance.money import format_cents
from finance.parsers.common import UploadError

# A SHA-256 fingerprint written as hexadecimal text is always 64 characters.
FINGERPRINT_LENGTH = 64

# One invented 3-row file per bank format, and what each row should become.
# Each expected row is `(ISO date, amount in cents, description)`, oldest first.
THREE_ROW_FILES = {
    "capital_one_360_checking": (
        capital_one_360_file(
            [
                ("10/01/26", "12.37", "Debit", "Corner Grocer"),
                ("10/02/26", "2500.00", "Credit", "Payroll, Invented Co"),
                ("10/03/26", "0.05", "Debit", "Tiny Fee"),
            ]
        ),
        [
            ("2026-10-01", -1237, "Corner Grocer"),
            ("2026-10-02", 250000, "Payroll, Invented Co"),
            ("2026-10-03", -5, "Tiny Fee"),
        ],
    ),
    "capital_one_card": (
        capital_one_card_file(
            [
                ("2026-10-04", "Book Nook", "19.99", ""),
                ("2026-10-05", "Card Payment", "", "500.00"),
                ("2026-10-06", "Book Nook Refund", "", "4.01"),
            ]
        ),
        [
            ("2026-10-04", -1999, "Book Nook"),
            ("2026-10-05", 50000, "Card Payment"),
            ("2026-10-06", 401, "Book Nook Refund"),
        ],
    ),
    # Newest first, as Schwab writes it.
    "schwab_checking": (
        schwab_checking_file(
            [
                ("10/09/2026", "Posted", "Interest Paid", "", "$0.42"),
                ("10/08/2026", "Posted", "Transfer In", "", "$1,234.56"),
                ("10/07/2026", "Posted", "Utility Co", "$88.10", ""),
            ]
        ),
        [
            ("2026-10-07", -8810, "Utility Co"),
            ("2026-10-08", 123456, "Transfer In"),
            ("2026-10-09", 42, "Interest Paid"),
        ],
    ),
}


def stored_bank_rows(
    connection: sqlite3.Connection, account_id: int
) -> list[sqlite3.Row]:
    """Read an account's transactions straight from the raw table, oldest first.

    Args:
        connection: The test database.
        account_id: The account to read.

    Returns:
        The raw `transactions` rows.
    """
    return connection.execute(
        "SELECT * FROM transactions WHERE account_id = ?"
        " ORDER BY txn_date, transaction_id",
        (account_id,),
    ).fetchall()


def stored_upload(connection: sqlite3.Connection, upload_id: int) -> sqlite3.Row:
    """Read one row of the `uploads` table.

    Args:
        connection: The test database.
        upload_id: The upload to read.

    Returns:
        The upload row.
    """
    return connection.execute(
        "SELECT * FROM uploads WHERE upload_id = ?", (upload_id,)
    ).fetchone()


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("format_key", sorted(THREE_ROW_FILES))
def test_three_rows_stored_exactly(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    format_key: str,
) -> None:
    """Check: every row of a 3-row file is stored exactly as the bank gave it."""
    file_bytes, expected_rows = THREE_ROW_FILES[format_key]
    account_id = make_account(format_key)

    result = uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    stored = stored_bank_rows(connection, account_id)
    assert result.rows_added == 3
    assert len(stored) == 3
    for row, (iso_date, amount_cents, description) in zip(
        stored, expected_rows, strict=True
    ):
        assert row["source"] == "bank"
        assert row["txn_date"] == iso_date
        assert row["amount_cents"] == amount_cents
        assert row["currency"] == "USD"
        assert row["description"] == description
        assert len(row["fingerprint"]) == FINGERPRINT_LENGTH
        assert row["occurrence"] == 1
        # Every stored row points back at the upload it came from.
        assert row["upload_id"] == result.upload_id


@pytest.mark.parametrize("format_key", sorted(THREE_ROW_FILES))
def test_upload_record_describes_the_file(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    format_key: str,
) -> None:
    """Check: the upload row and the result describe the file.

    The first and last dates are the earliest and latest row dates, even for
    Schwab, whose file lists the newest row first.
    """
    file_bytes, expected_rows = THREE_ROW_FILES[format_key]
    account_id = make_account(format_key)
    earliest_date = expected_rows[0][0]
    latest_date = expected_rows[-1][0]

    result = uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    upload = stored_upload(connection, result.upload_id)
    assert upload["account_id"] == account_id
    assert upload["uploaded_at"] == FIXED_UPLOAD_TIME.isoformat()
    assert upload["file_name"] == "bank.csv"
    assert upload["first_date"] == earliest_date
    assert upload["last_date"] == latest_date
    assert upload["rows_added"] == 3
    assert upload["duplicates_skipped"] == 0
    assert upload["pending_skipped"] == 0

    # The returned result agrees with the stored record.
    assert result.first_date == datetime.date.fromisoformat(earliest_date)
    assert result.last_date == datetime.date.fromisoformat(latest_date)
    assert result.duplicates_skipped == 0
    assert result.pending_skipped == 0


@pytest.mark.parametrize("format_key", sorted(THREE_ROW_FILES))
def test_loaded_rows_appear_in_effective_view(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    format_key: str,
) -> None:
    """Check: loaded rows show up in `get_effective_transactions` unchanged."""
    file_bytes, expected_rows = THREE_ROW_FILES[format_key]
    account_id = make_account(format_key)

    uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    effective = queries.get_effective_transactions(connection)
    amounts = [row["amount_cents"] for row in effective]
    assert amounts == [amount_cents for _, amount_cents, _ in expected_rows]


def test_windows_1252_card_file_keeps_accents(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a Windows-1252 card file loads with "Café" stored correctly.

    In Windows-1252 "é" is the single byte 0xE9, which is not valid UTF-8, so
    the loader must fall back to Windows-1252 rather than fail or garble it.
    """
    file_bytes = capital_one_card_file(
        [("2026-10-04", "Café", "4.50", "")], encoding="cp1252"
    )
    account_id = make_account("capital_one_card")

    uploads.load_upload(
        connection, account_id, "card.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    stored = stored_bank_rows(connection, account_id)
    assert [row["description"] for row in stored] == ["Café"]
    assert stored[0]["amount_cents"] == -450


def test_blank_last_line_adds_no_row(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a file ending in a blank line loads without an extra row."""
    file_bytes = capital_one_360_file(
        [
            ("10/01/26", "12.37", "Debit", "Corner Grocer"),
            ("10/02/26", "3.00", "Credit", "Cashback"),
        ]
    )
    # The helper already ends each line with a newline; one more makes an
    # empty last line, as some bank exports have.
    file_bytes = file_bytes + b"\n"
    account_id = make_account("capital_one_360_checking")

    result = uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    assert result.rows_added == 2
    assert len(stored_bank_rows(connection, account_id)) == 2


# ---------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------

# The made-up purchase used for "identical rows on the same day" tests.
CAFE_ROW = ("2026-03-05", "Test Cafe", "4.50", "")


def daily_card_file(first_day: datetime.date, last_day: datetime.date) -> bytes:
    """Build a card file with one invented purchase per day, both ends included.

    Each day's amount is different (1.01, 1.02, ...), counted from 1 March
    2026, so the same day always gets the same row whichever file it is in.

    Args:
        first_day: The first date in the file.
        last_day: The last date in the file.

    Returns:
        The file as UTF-8 bytes.
    """
    rows = []
    day = first_day
    while day <= last_day:
        days_since_march_first = (day - datetime.date(2026, 3, 1)).days
        amount = f"1.{days_since_march_first + 1:02d}"
        rows.append((day.isoformat(), "Test Shop", amount, ""))
        day += datetime.timedelta(days=1)
    return capital_one_card_file(rows)


def load(
    connection: sqlite3.Connection, account_id: int, file_bytes: bytes
) -> uploads.LoadResult:
    """Load a file with the fixed test time (shortens the tests below).

    Args:
        connection: The test database.
        account_id: The account to load into.
        file_bytes: The invented file.

    Returns:
        The load result.
    """
    return uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )


def assert_counts_add_up(result: uploads.LoadResult, posted_row_count: int) -> None:
    """Check: every posted row is either added or skipped as a duplicate.

    Args:
        result: The load result to check.
        posted_row_count: How many posted rows the file had.
    """
    assert result.rows_added + result.duplicates_skipped == posted_row_count


def stored_identities(
    connection: sqlite3.Connection, account_id: int
) -> list[tuple[object, ...]]:
    """List an account's stored rows as comparable tuples, in a fixed order.

    Args:
        connection: The test database.
        account_id: The account to read.

    Returns:
        `(date, amount, description, fingerprint, occurrence)` per row,
        sorted, so two accounts can be compared regardless of insert order.
    """
    identities = []
    for row in stored_bank_rows(connection, account_id):
        identities.append(
            (
                row["txn_date"],
                row["amount_cents"],
                row["description"],
                row["fingerprint"],
                row["occurrence"],
            )
        )
    return sorted(identities)


def test_same_file_twice_adds_nothing(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: loading the same file again adds no rows.

    The second load is still recorded as an upload, with 0 rows added, so
    "most recent upload" stays accurate.
    """
    file_bytes, _ = THREE_ROW_FILES["capital_one_card"]
    account_id = make_account("capital_one_card")

    load(connection, account_id, file_bytes)
    second = load(connection, account_id, file_bytes)

    assert second.rows_added == 0
    assert second.duplicates_skipped == 3
    assert_counts_add_up(second, 3)
    assert len(stored_bank_rows(connection, account_id)) == 3
    upload = stored_upload(connection, second.upload_id)
    assert upload["rows_added"] == 0
    assert upload["duplicates_skipped"] == 3


def test_overlapping_files_add_only_new_rows(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: 1-31 March then 15 March-15 April adds only April.

    The second file has 32 rows: 17 from 15-31 March (already stored) and
    15 from 1-15 April (new).
    """
    account_id = make_account("capital_one_card")
    march = daily_card_file(datetime.date(2026, 3, 1), datetime.date(2026, 3, 31))
    overlap = daily_card_file(datetime.date(2026, 3, 15), datetime.date(2026, 4, 15))

    first = load(connection, account_id, march)
    second = load(connection, account_id, overlap)

    assert first.rows_added == 31
    assert second.rows_added == 15
    assert second.duplicates_skipped == 17
    assert_counts_add_up(second, 32)
    assert len(stored_bank_rows(connection, account_id)) == 46


def test_identical_same_day_rows_are_both_stored(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: two real 4.50 coffees on one day are both kept."""
    account_id = make_account("capital_one_card")

    result = load(connection, account_id, capital_one_card_file([CAFE_ROW, CAFE_ROW]))

    stored = stored_bank_rows(connection, account_id)
    assert result.rows_added == 2
    assert [row["occurrence"] for row in stored] == [1, 2]
    assert stored[0]["fingerprint"] == stored[1]["fingerprint"]


def test_repeated_rows_reload_and_third_one(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: reloading two coffees adds nothing; three adds one."""
    account_id = make_account("capital_one_card")
    load(connection, account_id, capital_one_card_file([CAFE_ROW, CAFE_ROW]))

    reload = load(connection, account_id, capital_one_card_file([CAFE_ROW, CAFE_ROW]))
    three = load(
        connection, account_id, capital_one_card_file([CAFE_ROW, CAFE_ROW, CAFE_ROW])
    )

    assert reload.rows_added == 0
    assert reload.duplicates_skipped == 2
    assert three.rows_added == 1
    assert three.duplicates_skipped == 2
    assert_counts_add_up(three, 3)
    occurrences = [
        row["occurrence"] for row in stored_bank_rows(connection, account_id)
    ]
    assert occurrences == [1, 2, 3]


def test_description_case_and_spacing_is_a_duplicate(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: "  TEST   cafe " matches "Test Cafe"; the original text stays."""
    account_id = make_account("capital_one_card")
    load(connection, account_id, capital_one_card_file([CAFE_ROW]))

    reworded_row = ("2026-03-05", "  TEST   cafe ", "4.50", "")
    second = load(connection, account_id, capital_one_card_file([reworded_row]))

    assert second.rows_added == 0
    assert second.duplicates_skipped == 1
    stored = stored_bank_rows(connection, account_id)
    assert [row["description"] for row in stored] == ["Test Cafe"]


def test_override_and_split_survive_reupload(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a re-upload leaves overrides and splits alone."""
    file_bytes, _ = THREE_ROW_FILES["capital_one_card"]
    account_id = make_account("capital_one_card")
    load(connection, account_id, file_bytes)
    # Rows are oldest first: "Book Nook" (-19.99), then "Card Payment".
    book_nook, card_payment, _ = stored_bank_rows(connection, account_id)
    records.set_override(connection, card_payment["transaction_id"], category="Test")
    pieces = [splits.SplitPiece(-1000), splits.SplitPiece(-999)]
    splits.split_transaction(connection, book_nook["transaction_id"], pieces)

    second = load(connection, account_id, file_bytes)

    assert second.rows_added == 0
    effective = queries.get_effective_transactions(connection)
    categories = {}
    for row in effective:
        categories[row["transaction_id"]] = row["category"]
    assert categories[card_payment["transaction_id"]] == "Test"
    split_amounts = connection.execute(
        "SELECT amount_cents FROM transaction_splits"
        " WHERE parent_transaction_id = ? ORDER BY piece_number",
        (book_nook["transaction_id"],),
    ).fetchall()
    assert [row["amount_cents"] for row in split_amounts] == [-1000, -999]


def test_load_order_does_not_change_final_rows(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: newer-then-older gives the same rows as older-then-newer."""
    older = daily_card_file(datetime.date(2026, 3, 1), datetime.date(2026, 3, 20))
    newer = daily_card_file(datetime.date(2026, 3, 10), datetime.date(2026, 3, 31))
    in_order = make_account("capital_one_card")
    reversed_order = make_account("capital_one_card")

    load(connection, in_order, older)
    load(connection, in_order, newer)
    load(connection, reversed_order, newer)
    late_older = load(connection, reversed_order, older)

    assert late_older.rows_added == 9
    assert late_older.duplicates_skipped == 11
    assert_counts_add_up(late_older, 20)
    assert stored_identities(connection, in_order) == stored_identities(
        connection, reversed_order
    )
    assert len(stored_bank_rows(connection, in_order)) == 31


def test_same_file_into_two_accounts_stores_both(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: identity is per account, so each account keeps its copy."""
    file_bytes, _ = THREE_ROW_FILES["capital_one_card"]
    first_account = make_account("capital_one_card")
    second_account = make_account("capital_one_card")

    load(connection, first_account, file_bytes)
    second = load(connection, second_account, file_bytes)

    assert second.rows_added == 3
    assert second.duplicates_skipped == 0
    assert len(stored_bank_rows(connection, first_account)) == 3
    assert len(stored_bank_rows(connection, second_account)) == 3


# ---------------------------------------------------------------------------
# Brokerage
# ---------------------------------------------------------------------------

# An invented brokerage file, newest first, covering the awkward cases: an
# "as of" date, 4-decimal shares and price, a fee, an action the app has
# never heard of, and a row with no cash amount at all (stored as NULL).
BROKERAGE_ROWS = [
    ["03/06/2026", "Stock Split", "TEST", "TEST FUND SPLIT", "2.5", "", "", ""],
    [
        "03/04/2026 as of 03/02/2026",
        "Buy",
        "TEST",
        "TEST INDEX FUND",
        "1.2345",
        "$101.0001",
        "$0.50",
        "-$125.18",
    ],
    [
        "03/03/2026",
        "Qualified Dividend",
        "TEST",
        "TEST INDEX FUND",
        "",
        "",
        "",
        "$3.21",
    ],
]

# What each row above should be stored as, oldest first: `(activity_date,
# as_of_date, action, symbol, description, quantity, price, fees, amount)`.
EXPECTED_ACTIVITY = [
    (
        "2026-03-03",
        None,
        "Qualified Dividend",
        "TEST",
        "TEST INDEX FUND",
        None,
        None,
        None,
        321,
    ),
    (
        "2026-03-04",
        "2026-03-02",
        "Buy",
        "TEST",
        "TEST INDEX FUND",
        12345,
        1010001,
        50,
        -12518,
    ),
    (
        "2026-03-06",
        None,
        "Stock Split",
        "TEST",
        "TEST FUND SPLIT",
        25000,
        None,
        None,
        None,
    ),
]

# The columns compared against `EXPECTED_ACTIVITY`, in the same order.
ACTIVITY_COLUMNS = (
    "activity_date",
    "as_of_date",
    "action",
    "symbol",
    "description",
    "quantity_ten_thousandths",
    "price_ten_thousandths",
    "fees_cents",
    "amount_cents",
)


def stored_activity(
    connection: sqlite3.Connection, account_id: int
) -> list[sqlite3.Row]:
    """Read an account's brokerage activity from the raw table, oldest first.

    Args:
        connection: The test database.
        account_id: The account to read.

    Returns:
        The raw `investment_activity` rows.
    """
    return connection.execute(
        "SELECT * FROM investment_activity WHERE account_id = ?"
        " ORDER BY activity_date, activity_id",
        (account_id,),
    ).fetchall()


def as_tuple(row: sqlite3.Row) -> tuple[object, ...]:
    """Pick the compared columns out of one stored activity row.

    Args:
        row: One `investment_activity` row.

    Returns:
        The values of `ACTIVITY_COLUMNS`, in order.
    """
    values = []
    for column in ACTIVITY_COLUMNS:
        values.append(row[column])
    return tuple(values)


def test_brokerage_rows_stored_exactly(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: activity rows land in `investment_activity`, every field exact."""
    account_id = make_account("schwab_brokerage")

    result = load(connection, account_id, schwab_brokerage_file(BROKERAGE_ROWS))

    stored = stored_activity(connection, account_id)
    assert result.rows_added == 3
    assert [as_tuple(row) for row in stored] == EXPECTED_ACTIVITY
    for row in stored:
        assert row["currency"] == "USD"
        assert row["upload_id"] == result.upload_id
        assert len(row["fingerprint"]) == FINGERPRINT_LENGTH
        assert row["occurrence"] == 1
    # Investment history is never spending or income.
    assert stored_bank_rows(connection, account_id) == []


def test_brokerage_load_leaves_spending_unchanged(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a brokerage load changes no spending figure."""
    bank_bytes, _ = THREE_ROW_FILES["capital_one_card"]
    load(connection, make_account("capital_one_card"), bank_bytes)
    before = [dict(row) for row in queries.get_effective_transactions(connection)]

    load(
        connection,
        make_account("schwab_brokerage"),
        schwab_brokerage_file(BROKERAGE_ROWS),
    )

    after = [dict(row) for row in queries.get_effective_transactions(connection)]
    assert after == before
    total_before = sum(row["amount_cents"] for row in before)
    total_after = sum(row["amount_cents"] for row in after)
    assert total_after == total_before


def test_same_brokerage_file_twice_adds_nothing(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: re-loading a brokerage file adds 0 rows."""
    account_id = make_account("schwab_brokerage")
    file_bytes = schwab_brokerage_file(BROKERAGE_ROWS)

    load(connection, account_id, file_bytes)
    second = load(connection, account_id, file_bytes)

    assert second.rows_added == 0
    assert second.duplicates_skipped == 3
    assert len(stored_activity(connection, account_id)) == 3


def test_identical_activity_rows_are_both_stored(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: two identical dividend rows on one day are both kept."""
    account_id = make_account("schwab_brokerage")
    dividend = BROKERAGE_ROWS[2]

    result = load(connection, account_id, schwab_brokerage_file([dividend, dividend]))

    stored = stored_activity(connection, account_id)
    assert result.rows_added == 2
    assert [row["occurrence"] for row in stored] == [1, 2]
    assert stored[0]["fingerprint"] == stored[1]["fingerprint"]


def test_brokerage_upload_record_describes_the_file(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the upload record uses the activity dates, oldest to newest."""
    account_id = make_account("schwab_brokerage")

    result = load(connection, account_id, schwab_brokerage_file(BROKERAGE_ROWS))

    upload = stored_upload(connection, result.upload_id)
    assert upload["account_id"] == account_id
    assert upload["first_date"] == "2026-03-03"
    assert upload["last_date"] == "2026-03-06"
    assert upload["rows_added"] == 3
    assert upload["duplicates_skipped"] == 0
    assert upload["pending_skipped"] == 0
    assert result.first_date == datetime.date(2026, 3, 3)
    assert result.last_date == datetime.date(2026, 3, 6)


# ---------------------------------------------------------------------------
# easybank card: loading, overlap, and refusals
# ---------------------------------------------------------------------------

SETTLED = "abgerechnet"
PENDING = "vorgemerkt"
MONEY_OUT = "Belastung"
MONEY_IN = "Gutschrift"

# File A: five settled rows (two identical coffees with different reference
# numbers, a big purchase, a refund, and a card payment) and one pending hold.
EASYBANK_COFFEE_ONE = (
    "111000000000000000001",
    "03.02.2026",
    "-4,50 €",
    MONEY_OUT,
    SETTLED,
    "TEST CAFE",
)
EASYBANK_COFFEE_TWO = (
    "111000000000000000002",
    "03.02.2026",
    "-4,50 €",
    MONEY_OUT,
    SETTLED,
    "TEST CAFE",
)
EASYBANK_SETTLED_ROWS = [
    EASYBANK_COFFEE_ONE,
    EASYBANK_COFFEE_TWO,
    (
        "111000000000000000003",
        "04.02.2026",
        "-1.234,56 €",
        MONEY_OUT,
        SETTLED,
        "TEST SHOP",
    ),
    (
        "111000000000000000004",
        "05.02.2026",
        "+8,50 €",
        MONEY_IN,
        SETTLED,
        "TEST REFUND",
    ),
    (
        "111000000000000000005",
        "06.02.2026",
        "+250,00 €",
        MONEY_IN,
        SETTLED,
        "TEST CARD PAYMENT",
    ),
]
EASYBANK_PENDING_ROW = (
    "999888777",
    "07.02.2026",
    "-9,99 €",
    MONEY_OUT,
    PENDING,
    "TEST PENDING SHOP",
)
EASYBANK_FILE_A = easybank_card_file(EASYBANK_SETTLED_ROWS + [EASYBANK_PENDING_ROW])


def make_easybank_account(connection: sqlite3.Connection) -> int:
    """Create an invented easybank card account (p2, EUR, credit card)."""
    return records.add_account(
        connection,
        "Test easybank card",
        "easybank",
        "p2",
        "EUR",
        export_format="easybank_card",
        account_type="credit_card",
    )


def test_easybank_file_loads_and_counts_pending(
    connection: sqlite3.Connection,
) -> None:
    """Check: five settled rows are stored in euros; the pending one is counted."""
    account_id = make_easybank_account(connection)

    result = load(connection, account_id, EASYBANK_FILE_A)

    assert result.rows_added == 5
    assert result.duplicates_skipped == 0
    assert result.pending_skipped == 1
    stored = stored_bank_rows(connection, account_id)
    assert [row["currency"] for row in stored] == ["EUR"] * 5
    assert sorted(row["amount_cents"] for row in stored) == [
        -123456,
        -450,
        -450,
        850,
        25000,
    ]
    # Both identical coffees are kept: their reference numbers differ.
    coffees = [row for row in stored if row["description"] == "TEST CAFE"]
    assert len(coffees) == 2
    assert {row["txn_date"] for row in stored} == {
        "2026-02-03",
        "2026-02-04",
        "2026-02-05",
        "2026-02-06",
    }


def test_easybank_money_in_is_stored_positive(
    connection: sqlite3.Connection,
) -> None:
    """Check: a refund and a card payment are stored as positive amounts."""
    account_id = make_easybank_account(connection)
    load(connection, account_id, EASYBANK_FILE_A)

    stored = stored_bank_rows(connection, account_id)

    money_in = [row["amount_cents"] for row in stored if row["amount_cents"] > 0]
    assert sorted(money_in) == [850, 25000]


def test_easybank_same_file_twice_adds_nothing(
    connection: sqlite3.Connection,
) -> None:
    """Check: loading file A again adds nothing and keeps the row count."""
    account_id = make_easybank_account(connection)
    load(connection, account_id, EASYBANK_FILE_A)

    second = load(connection, account_id, EASYBANK_FILE_A)

    assert second.rows_added == 0
    assert second.duplicates_skipped == 5
    assert second.pending_skipped == 1
    assert len(stored_bank_rows(connection, account_id)) == 5


def test_easybank_overlapping_file_adds_only_new_rows_and_keeps_edits(
    connection: sqlite3.Connection,
) -> None:
    """Check: a newer overlapping file adds 4 rows; an override survives."""
    account_id = make_easybank_account(connection)
    load(connection, account_id, EASYBANK_FILE_A)
    shop_row = [
        row
        for row in stored_bank_rows(connection, account_id)
        if row["description"] == "TEST SHOP"
    ][0]
    records.set_override(connection, shop_row["transaction_id"], category="Test")

    # File B: all of A's settled rows, three new ones, and A's pending row
    # now settled under a NEW (longer) reference number.
    settled_later = (
        "222000000000000000099",
        "07.02.2026",
        "-9,99 €",
        MONEY_OUT,
        SETTLED,
        "TEST PENDING SHOP",
    )
    new_rows = [
        (
            "333000000000000000001",
            "08.02.2026",
            "-1,00 €",
            MONEY_OUT,
            SETTLED,
            "NEW ONE",
        ),
        (
            "333000000000000000002",
            "09.02.2026",
            "-2,00 €",
            MONEY_OUT,
            SETTLED,
            "NEW TWO",
        ),
        (
            "333000000000000000003",
            "10.02.2026",
            "-3,00 €",
            MONEY_OUT,
            SETTLED,
            "NEW THREE",
        ),
    ]
    file_b = easybank_card_file(EASYBANK_SETTLED_ROWS + [settled_later] + new_rows)

    result = load(connection, account_id, file_b)

    assert result.rows_added == 4
    assert result.duplicates_skipped == 5
    categories = {}
    for row in queries.get_effective_transactions(connection):
        categories[row["transaction_id"]] = row["category"]
    assert categories[shop_row["transaction_id"]] == "Test"
    fingerprints = [
        row["fingerprint"] for row in stored_bank_rows(connection, account_id)
    ]
    assert len(fingerprints) == len(set(fingerprints)) == 9


def test_easybank_row_order_does_not_matter(connection: sqlite3.Connection) -> None:
    """Check: the same references in another file order add nothing on reload."""
    account_id = make_easybank_account(connection)
    load(connection, account_id, EASYBANK_FILE_A)
    reordered = easybank_card_file(list(reversed(EASYBANK_SETTLED_ROWS)))

    result = load(connection, account_id, reordered)

    assert result.rows_added == 0
    assert result.duplicates_skipped == 5


def test_easybank_bad_last_row_refuses_whole_file(
    connection: sqlite3.Connection,
) -> None:
    """Check: an impossible date on the last row stores nothing at all."""
    account_id = make_easybank_account(connection)
    bad_row = (
        "444000000000000000001",
        "31.02.2026",
        "-1,00 €",
        MONEY_OUT,
        SETTLED,
        "BAD DATE",
    )
    file_bytes = easybank_card_file(EASYBANK_SETTLED_ROWS + [bad_row])

    error = refused(connection, account_id, file_bytes)

    assert error.row_number == len(EASYBANK_SETTLED_ROWS) + 2
    assert error.column == "Buchungsdatum"
    assert "31.02.2026" not in str(error)


# ---------------------------------------------------------------------------
# Sparkasse checking: loading, overlap, and refusals
# ---------------------------------------------------------------------------

SPARKASSE_PAYEE = "Beguenstigter/Zahlungspflichtiger"

# Three booked rows (a direct debit, a card purchase, a PayPal payment), one
# zero-amount row that is left out, and one pending row that is only counted.
SPARKASSE_BOOKED_ROWS = [
    sparkasse_row(),
    sparkasse_row(
        Buchungstag="03.02.26",
        Buchungstext="KARTENZAHLUNG",
        Verwendungszweck="2026-02-01T14:32 Debitk.12 2028-12",
        Betrag="-4,50",
        **{SPARKASSE_PAYEE: "Corner Bakery"},
    ),
    sparkasse_row(
        Buchungstag="05.02.26",
        Verwendungszweck="1234/PP.5678.PP/. Example Shop, Ihr Einkauf bei Example Shop",
        Betrag="-1.234,56",
        **{SPARKASSE_PAYEE: "PayPal Europe"},
    ),
]
SPARKASSE_ZERO_ROW = sparkasse_row(Buchungstext="ABSCHLUSS", Betrag="0,00")
SPARKASSE_PENDING_ROW = sparkasse_row(Info="Umsatz vorgemerkt", Betrag="-9,99")
SPARKASSE_FILE_A = sparkasse_checking_file(
    SPARKASSE_BOOKED_ROWS + [SPARKASSE_ZERO_ROW, SPARKASSE_PENDING_ROW]
)


def make_sparkasse_account(connection: sqlite3.Connection) -> int:
    """Create an invented Sparkasse checking account (p2, EUR, checking)."""
    return records.add_account(
        connection,
        "Test Sparkasse",
        "Sparkasse",
        "p2",
        "EUR",
        export_format="sparkasse_checking",
        account_type="checking",
    )


@pytest.fixture
def sparkasse_account(connection: sqlite3.Connection) -> int:
    """An empty Sparkasse checking account."""
    return make_sparkasse_account(connection)


def test_sparkasse_file_loads_and_counts_pending(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: three rows are stored in euros; zero is left out, pending counted."""
    result = load(connection, sparkasse_account, SPARKASSE_FILE_A)

    assert result.rows_added == 3
    assert result.duplicates_skipped == 0
    assert result.pending_skipped == 1
    upload = stored_upload(connection, result.upload_id)
    assert upload["rows_added"] == 3
    assert upload["pending_skipped"] == 1

    stored = stored_bank_rows(connection, sparkasse_account)
    assert [row["currency"] for row in stored] == ["EUR"] * 3
    by_date = {row["txn_date"]: row for row in stored}
    assert by_date["2026-02-01"]["amount_cents"] == -450
    assert by_date["2026-02-01"]["description"].startswith("Corner Bakery / ")
    assert by_date["2026-02-04"]["amount_cents"] == -1234
    assert by_date["2026-02-05"]["amount_cents"] == -123456
    assert by_date["2026-02-05"]["description"].startswith("Example Shop / PayPal")


def test_sparkasse_only_pending_and_zero_rows_is_refused(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: nothing posted means a refusal that counts the pending row."""
    file_bytes = sparkasse_checking_file([SPARKASSE_ZERO_ROW, SPARKASSE_PENDING_ROW])

    error = refused(connection, sparkasse_account, file_bytes)

    assert str(error) == "no posted transactions found (1 pending left out)"


def test_sparkasse_only_zero_rows_is_refused(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: a file of only zero rows says no transactions were found."""
    error = refused(
        connection, sparkasse_account, sparkasse_checking_file([SPARKASSE_ZERO_ROW])
    )

    assert str(error) == "no transactions found"


def test_sparkasse_windows_1252_umlauts_survive(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: `Bäckerei Müller` is stored with its umlauts."""
    row = sparkasse_row(**{SPARKASSE_PAYEE: "Bäckerei Müller"})

    load(connection, sparkasse_account, sparkasse_checking_file([row]))

    stored = stored_bank_rows(connection, sparkasse_account)
    assert stored[0]["description"].startswith("Bäckerei Müller / ")


def test_sparkasse_rows_reach_the_effective_view(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: loaded rows are in `v_effective_transactions` as p2 / EUR."""
    load(connection, sparkasse_account, SPARKASSE_FILE_A)

    rows = connection.execute(
        "SELECT currency, owner FROM v_effective_transactions WHERE account_id = ?",
        (sparkasse_account,),
    ).fetchall()

    assert len(rows) == 3
    assert {(row["currency"], row["owner"]) for row in rows} == {("EUR", "p2")}


def test_sparkasse_same_file_twice_adds_nothing(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: loading file A again adds nothing; zero and pending count nowhere."""
    load(connection, sparkasse_account, SPARKASSE_FILE_A)
    rows_before = len(stored_bank_rows(connection, sparkasse_account))

    second = load(connection, sparkasse_account, SPARKASSE_FILE_A)

    assert second.rows_added == 0
    assert second.duplicates_skipped == 3
    assert second.pending_skipped == 1
    assert len(stored_bank_rows(connection, sparkasse_account)) == rows_before


def test_sparkasse_overlapping_file_adds_only_new_rows_and_keeps_edits(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: a newer overlapping file adds 3 rows; an override survives."""
    load(connection, sparkasse_account, SPARKASSE_FILE_A)
    edited_row = stored_bank_rows(connection, sparkasse_account)[0]
    records.set_override(connection, edited_row["transaction_id"], category="Test")

    new_rows = [
        sparkasse_row(Buchungstag="10.02.26", Betrag="-1,00"),
        sparkasse_row(Buchungstag="11.02.26", Betrag="-2,00"),
        sparkasse_row(Buchungstag="12.02.26", Betrag="-3,00"),
    ]
    file_b = sparkasse_checking_file(SPARKASSE_BOOKED_ROWS + new_rows)

    result = load(connection, sparkasse_account, file_b)

    assert result.rows_added == 3
    assert result.duplicates_skipped == 3
    categories = {}
    for row in queries.get_effective_transactions(connection):
        categories[row["transaction_id"]] = row["category"]
    assert categories[edited_row["transaction_id"]] == "Test"


def test_sparkasse_identical_rows_in_one_file_are_both_kept(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: two identical rows are both kept (occurrences 1 and 2)."""
    twin_file = sparkasse_checking_file([sparkasse_row(), sparkasse_row()])

    first = load(connection, sparkasse_account, twin_file)
    second = load(connection, sparkasse_account, twin_file)

    assert first.rows_added == 2
    assert second.rows_added == 0
    assert second.duplicates_skipped == 2
    occurrences = sorted(
        row["occurrence"] for row in stored_bank_rows(connection, sparkasse_account)
    )
    assert occurrences == [1, 2]


def test_sparkasse_file_into_easybank_account_gets_the_separator_hint(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: a semicolon file in a comma account says so, and stores nothing."""
    load(connection, sparkasse_account, SPARKASSE_FILE_A)
    easybank_account = make_easybank_account(connection)

    error = refused(connection, easybank_account, SPARKASSE_FILE_A)

    assert "easybank credit card" in str(error)
    assert "probably separates cells with ';'" in str(error)


@pytest.mark.parametrize("other_format", ["easybank_card", "capital_one_card"])
def test_other_files_into_the_sparkasse_account_name_its_format(
    connection: sqlite3.Connection, sparkasse_account: int, other_format: str
) -> None:
    """Check: another bank's file is refused with the Sparkasse format named."""
    error = refused(connection, sparkasse_account, VALID_FILES[other_format])

    assert "Sparkasse checking" in str(error)


def test_sparkasse_bad_last_row_refuses_whole_file(
    connection: sqlite3.Connection, sparkasse_account: int
) -> None:
    """Check: a bad date in the LAST row refuses the file; nothing is stored."""
    bad_row = sparkasse_row(Buchungstag="31.02.26")
    file_bytes = sparkasse_checking_file(SPARKASSE_BOOKED_ROWS + [bad_row])

    error = refused(connection, sparkasse_account, file_bytes)

    assert error.row_number == len(SPARKASSE_BOOKED_ROWS) + 2
    assert error.column == "Buchungstag"
    assert "31.02.26" not in str(error)


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

# One small valid invented file per format, so every format can be loaded
# into every other format's account.
VALID_FILES = {
    "capital_one_360_checking": THREE_ROW_FILES["capital_one_360_checking"][0],
    "capital_one_card": THREE_ROW_FILES["capital_one_card"][0],
    "schwab_checking": THREE_ROW_FILES["schwab_checking"][0],
    "schwab_brokerage": schwab_brokerage_file(BROKERAGE_ROWS),
    "easybank_card": EASYBANK_FILE_A,
    "sparkasse_checking": SPARKASSE_FILE_A,
}

# The account number used for "no such account". Test databases start
# empty and number accounts from 1, so this one never exists.
MISSING_ACCOUNT_ID = 9999

# Counting each table needs its own fixed SQL string (a table name can never
# be a `?` value).
COUNT_TRANSACTIONS_SQL = "SELECT COUNT(*) FROM transactions"
COUNT_ACTIVITY_SQL = "SELECT COUNT(*) FROM investment_activity"
COUNT_UPLOADS_SQL = "SELECT COUNT(*) FROM uploads"


def table_counts(connection: sqlite3.Connection) -> tuple[int, int, int]:
    """Count the rows in every table an upload can write to.

    Args:
        connection: The test database.

    Returns:
        `(transactions, investment_activity, uploads)` row counts.
    """
    transactions = connection.execute(COUNT_TRANSACTIONS_SQL).fetchone()[0]
    activity = connection.execute(COUNT_ACTIVITY_SQL).fetchone()[0]
    upload_count = connection.execute(COUNT_UPLOADS_SQL).fetchone()[0]
    return transactions, activity, upload_count


def refused(
    connection: sqlite3.Connection, account_id: int, file_bytes: bytes
) -> UploadError:
    """Load a file that must be refused, and check nothing was stored.

    Args:
        connection: The test database.
        account_id: The account to load into.
        file_bytes: The invented file.

    Returns:
        The `UploadError` raised, so the test can check its message.
    """
    counts_before = table_counts(connection)
    with pytest.raises(UploadError) as caught:
        load(connection, account_id, file_bytes)
    assert table_counts(connection) == counts_before
    return caught.value


@pytest.mark.parametrize(
    ("file_format", "account_format"),
    list(itertools.permutations(sorted(parsers.FORMATS), 2)),
)
def test_wrong_format_is_refused(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    file_format: str,
    account_format: str,
) -> None:
    """Check: a file loaded into another format's account is refused whole.

    The message names the format the account expects and lists the columns
    the file is missing.
    """
    # Some rows already stored, so "unchanged" is not just "still empty".
    load(connection, make_account(file_format), VALID_FILES[file_format])
    wrong_account = make_account(account_format)

    error = refused(connection, wrong_account, VALID_FILES[file_format])

    expected = parsers.FORMATS[account_format]
    missing = expected.columns - parsers.FORMATS[file_format].columns
    assert expected.label in str(error)
    for column in missing:
        assert column in str(error)
    assert error.row_number == 1


# A file per bad cell. The bad cell is always in the 3rd data row (file row
# 4), after two valid rows, so the test shows those are not stored either.
BAD_ROW_FILES = {
    "bad amount": (
        "capital_one_card",
        capital_one_card_file(
            [
                ("2026-10-04", "Book Nook", "19.99", ""),
                ("2026-10-05", "Card Payment", "", "500.00"),
                ("2026-10-06", "Test Shop", "12.3x", ""),
            ]
        ),
        "Debit",
    ),
    "bad date": (
        "schwab_checking",
        schwab_checking_file(
            [
                ("10/09/2026", "Posted", "Interest Paid", "", "$0.42"),
                ("10/08/2026", "Posted", "Transfer In", "", "$1.00"),
                ("02/30/2026", "Posted", "Utility Co", "$88.10", ""),
            ]
        ),
        "Date",
    ),
    "too many share decimals": (
        "schwab_brokerage",
        schwab_brokerage_file(
            [
                BROKERAGE_ROWS[0],
                BROKERAGE_ROWS[1],
                ["03/03/2026", "Buy", "TEST", "TEST FUND", "1.23456", "", "", ""],
            ]
        ),
        "Quantity",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_ROW_FILES))
def test_bad_row_refuses_whole_file(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    case: str,
) -> None:
    """Check: one bad cell refuses the file, naming row and column."""
    format_key, file_bytes, column = BAD_ROW_FILES[case]
    account_id = make_account(format_key)

    error = refused(connection, account_id, file_bytes)

    assert error.row_number == 4
    assert error.column == column


def test_bad_amount_text_stays_out_of_message(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the bad cell is on the error but never in its text.

    Anything that logs errors uses `str(error)`, and the cell might hold
    private bank data.
    """
    format_key, file_bytes, _ = BAD_ROW_FILES["bad amount"]

    error = refused(connection, make_account(format_key), file_bytes)

    assert error.bad_value == "12.3x"
    assert "12.3x" not in str(error)


@pytest.mark.parametrize(
    "file_bytes",
    [b"", csv_text(CAPITAL_ONE_CARD_HEADER, []).encode()],
    ids=["empty", "header only"],
)
def test_empty_file_is_refused(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    file_bytes: bytes,
) -> None:
    """Check: an empty or header-only file says "no transactions found"."""
    error = refused(connection, make_account("capital_one_card"), file_bytes)

    assert "no transactions found" in str(error)


def test_only_pending_rows_is_refused(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a file of only pending rows says how many were left out."""
    file_bytes = schwab_checking_file(
        [
            ("10/09/2026", "Pending", "Test Shop", "$5.00", ""),
            ("10/08/2026", "Pending", "Test Cafe", "$4.50", ""),
        ]
    )

    error = refused(connection, make_account("schwab_checking"), file_bytes)

    assert str(error) == "no posted transactions found (2 pending left out)"


def test_unknown_account_is_refused(connection: sqlite3.Connection) -> None:
    """Check: loading into an account that does not exist is refused."""
    file_bytes = VALID_FILES["capital_one_card"]

    refused(connection, MISSING_ACCOUNT_ID, file_bytes)


def test_account_without_format_is_refused(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a manual-only account (no export format) cannot take uploads."""
    refused(connection, account_id, VALID_FILES["capital_one_card"])


def test_undecodable_bytes_are_refused(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: bytes that are neither UTF-8 nor Windows-1252 are refused.

    Byte 0x81 is not valid UTF-8 here, and Python's Windows-1252 codec
    leaves it undefined, so neither encoding can read it.
    """
    error = refused(connection, make_account("capital_one_card"), b"Date\x81")

    assert str(error) == "could not read the file as text"


# ---------------------------------------------------------------------------
# Gap warning
# ---------------------------------------------------------------------------

# Every gap test starts from an account whose latest row is 10 March 2026.
LATEST_STORED_DAY = datetime.date(2026, 3, 10)

# The exact warning for "data ended 10 March, file starts 20 March".
GAP_WARNING_10_TO_20 = (
    "Gap: this account's data ended on 2026-03-10 and this file starts on"
    " 2026-03-20. Some days may be missing."
)


def march(day: int) -> datetime.date:
    """Return a day in March 2026, to keep the gap tests short.

    Args:
        day: The day of the month.

    Returns:
        That date.
    """
    return datetime.date(2026, 3, day)


def card_account_up_to_march_10(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> int:
    """Make a card account whose stored rows run from 6 to 10 March.

    Args:
        connection: The test database.
        make_account: The fixture that makes accounts.

    Returns:
        The new account's id.
    """
    account_id = make_account("capital_one_card")
    load(connection, account_id, daily_card_file(march(6), LATEST_STORED_DAY))
    return account_id


@pytest.mark.parametrize("start_day", [11, 12, 13])
def test_no_gap_warning_up_to_three_days(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    start_day: int,
) -> None:
    """Check: 10 March then a file from 11, 12, or 13 March gives no warning."""
    account_id = card_account_up_to_march_10(connection, make_account)

    result = load(connection, account_id, daily_card_file(march(start_day), march(25)))

    assert result.gap_warning is None


def test_gap_warning_after_more_than_three_days(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: 10 March then a file from 14 March gives a warning."""
    account_id = card_account_up_to_march_10(connection, make_account)

    result = load(connection, account_id, daily_card_file(march(14), march(25)))

    assert result.gap_warning is not None


def test_gap_warning_text_and_rows_still_stored(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the exact warning text, and the warning does not block the load."""
    account_id = card_account_up_to_march_10(connection, make_account)

    result = load(connection, account_id, daily_card_file(march(20), march(25)))

    assert result.gap_warning == GAP_WARNING_10_TO_20
    assert result.rows_added == 6
    # 5 rows from 6-10 March, plus the 6 just loaded.
    assert len(stored_bank_rows(connection, account_id)) == 11


def test_no_gap_warning_for_empty_account(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the first file into an account never warns."""
    account_id = make_account("capital_one_card")

    result = load(connection, account_id, daily_card_file(march(20), march(25)))

    assert result.gap_warning is None


def test_no_gap_warning_for_older_file(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: filling in older history (1-3 March) never warns."""
    account_id = card_account_up_to_march_10(connection, make_account)

    result = load(connection, account_id, daily_card_file(march(1), march(3)))

    assert result.gap_warning is None
    assert result.rows_added == 3


def test_gap_inside_one_file_is_not_a_warning(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the gap compares against rows stored BEFORE this load.

    A file with rows on 11 and 25 March has a 14-day hole inside it, but it
    starts the day after the account's data ends, so nothing is missing
    between the two loads.
    """
    account_id = card_account_up_to_march_10(connection, make_account)
    file_bytes = capital_one_card_file(
        [
            ("2026-03-11", "Test Shop", "1.11", ""),
            ("2026-03-25", "Test Shop", "1.25", ""),
        ]
    )

    result = load(connection, account_id, file_bytes)

    assert result.gap_warning is None


def test_manual_rows_do_not_count_for_gap(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a manual row dated 19 March does not hide a bank gap.

    The gap is about how current the BANK data is; a hand-entered row says
    nothing about which bank rows have been loaded.
    """
    account_id = card_account_up_to_march_10(connection, make_account)
    records.add_transaction(connection, account_id, march(19), -500, "USD", "Cash")

    result = load(connection, account_id, daily_card_file(march(20), march(25)))

    assert result.gap_warning == GAP_WARNING_10_TO_20


def dividend_file(days: list[int]) -> bytes:
    """Build a brokerage file with one invented dividend per March day.

    Args:
        days: The days of March 2026 to include.

    Returns:
        The file as UTF-8 bytes.
    """
    rows = []
    for day in days:
        rows.append(
            [march(day).strftime("%m/%d/%Y"), "Dividend", "TEST", "TEST FUND"]
            + ["", "", "", f"${day}.00"]
        )
    return schwab_brokerage_file(rows)


def through_of(connection: sqlite3.Connection, upload_id: int) -> str | None:
    """Read the day a stored file runs through."""
    row = connection.execute(
        "SELECT runs_through FROM uploads WHERE upload_id = ?", (upload_id,)
    ).fetchone()
    return row["runs_through"]


@pytest.mark.parametrize(
    ("start_day", "days_in_no_file"),
    [
        (11, None),
        # One missing day is enough: it could hold a deposit.
        (12, "Mar 11"),
        (20, "Mar 11 to Mar 19"),
        # An older file never warns.
        (2, None),
    ],
)
def test_gap_of_a_schwab_investment_file(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    start_day: int,
    days_in_no_file: str | None,
) -> None:
    """Check: a brokerage file warns about every day that is in none of its files."""
    account_id = make_account("schwab_brokerage")
    first = load(connection, account_id, dividend_file([6, 10]))

    result = load(connection, account_id, dividend_file([start_day]))

    assert first.gap_warning is None
    if days_in_no_file is None:
        assert result.gap_warning is None
    else:
        # The year is written when it is not the present one, so it is not checked.
        assert result.gap_warning is not None
        words = result.gap_warning.replace(", 2026", "")
        assert words == (
            f"{days_in_no_file} is in none of this account's files."
            " Load a file that starts earlier to close the gap."
        )


def test_gap_compares_with_the_day_a_file_runs_through(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: once the first file runs through March 19, March 20 follows it."""
    account_id = make_account("schwab_brokerage")
    first = load(connection, account_id, dividend_file([6, 10]))
    schwab_files.set_runs_through(connection, first.upload_id, march(19))

    result = load(connection, account_id, dividend_file([20, 25]))

    assert result.gap_warning is None


def test_only_a_schwab_investment_file_stores_the_day_it_runs_through(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: its last row's date is stored; a card's file and a sync store none."""
    brokerage_id = make_account("schwab_brokerage")
    card_id = make_account("capital_one_card")

    brokerage = load(connection, brokerage_id, dividend_file([6, 10]))
    card = load(connection, card_id, daily_card_file(march(1), march(3)))
    synced = uploads.record_balance_only_sync(
        connection, brokerage_id, "simplefin", FIXED_UPLOAD_TIME
    )

    assert through_of(connection, brokerage.upload_id) == "2026-03-10"
    assert through_of(connection, card.upload_id) is None
    assert through_of(connection, synced.upload_id) is None


def test_a_file_loaded_on_its_last_day_runs_through_the_day_before(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the day of loading may not be complete, so it is not covered."""
    account_id = make_account("schwab_brokerage")
    loaded_at = datetime.datetime(2026, 3, 10, 9, 0)

    result = uploads.load_upload(
        connection, account_id, "invented.csv", dividend_file([6, 10]), loaded_at
    )

    assert through_of(connection, result.upload_id) == "2026-03-09"


# ---------------------------------------------------------------------------
# Speed
# ---------------------------------------------------------------------------

# A year of household data must load in well under the time a person waits
# for a page.
SPEED_TEST_ROWS = 1000
MAX_LOAD_SECONDS = 5
DAYS_IN_YEAR = 365


def large_schwab_checking_file(row_count: int) -> bytes:
    """Build an invented Schwab checking file with `row_count` posted rows.

    Dates cycle through 2026, and every row has its own made-up shop name
    and amount, so no two rows are duplicates.

    Args:
        row_count: How many rows to write.

    Returns:
        The file as UTF-8 bytes.
    """
    rows = []
    for row_index in range(row_count):
        day = datetime.date(2026, 1, 1) + datetime.timedelta(
            days=row_index % DAYS_IN_YEAR
        )
        # Amounts count up in cents from $0.01, written like "$12.34".
        cents = row_index + 1
        withdrawal = "$" + format_cents(cents)
        description = f"Test Shop {row_index}"
        rows.append((day.strftime("%m/%d/%Y"), "Posted", description, withdrawal, ""))
    return schwab_checking_file(rows)


@pytest.mark.stopwatch
def test_thousand_rows_load_quickly(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: 1,000 rows load in under 5 seconds, and a reload adds nothing.

    `time.perf_counter()` is a clock meant for measuring short durations;
    only the difference between two readings is meaningful.
    """
    account_id = make_account("schwab_checking")
    file_bytes = large_schwab_checking_file(SPEED_TEST_ROWS)

    started = time.perf_counter()
    first = load(connection, account_id, file_bytes)
    elapsed_seconds = time.perf_counter() - started

    assert first.rows_added == SPEED_TEST_ROWS
    assert elapsed_seconds < MAX_LOAD_SECONDS
    second = load(connection, account_id, file_bytes)
    assert second.rows_added == 0
    assert second.duplicates_skipped == SPEED_TEST_ROWS


# --- Transfer detection after an upload -----------------------------------------


def test_upload_finds_a_transfer_between_two_accounts(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a Schwab -500.00 and a card +500.00 two days later are paired."""
    checking_id = make_account("schwab_checking")
    card_id = make_account("capital_one_card")
    load(
        connection,
        card_id,
        capital_one_card_file([("2026-03-07", "PAYMENT THANK YOU", "", "500.00")]),
    )
    result = load(
        connection,
        checking_id,
        schwab_checking_file([("03/05/2026", "Posted", "CARD PAYMENT", "$500.00", "")]),
    )
    assert result.transfers_found == 1
    assert result.transfer_choices == 0
    count = connection.execute(
        "SELECT COUNT(*) FROM transfer_pairs WHERE status = 'confirmed'"
    ).fetchone()[0]
    assert count == 1


def test_a_refused_file_runs_no_detection(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a file that is refused leaves transfer_pairs alone."""
    card_id = make_account("capital_one_card")
    with pytest.raises(UploadError):
        load(connection, card_id, b"not,a,real,file\n")
    assert connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0] == 0


def test_rejected_pair_survives_reupload(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a rejection, a rule, and a hand category survive a re-upload."""
    checking_id = make_account("schwab_checking")
    card_id = make_account("capital_one_card")
    card_file = capital_one_card_file(
        [
            ("2026-03-07", "PAYMENT THANK YOU", "", "500.00"),
            ("2026-03-08", "TEST SHOP", "12.00", ""),
        ]
    )
    checking_file = schwab_checking_file(
        [("03/05/2026", "Posted", "CARD PAYMENT", "$500.00", "")]
    )
    load(connection, card_id, card_file)
    load(connection, checking_id, checking_file)

    from finance import rules, transfers

    transfers.reject_pair(connection, 1)
    rules.add_rule(connection, "TEST SHOP", "shopping")
    shop_id = connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = 'TEST SHOP'"
    ).fetchone()[0]
    records.save_correction(connection, shop_id, None, "category", "gifts")

    again_card = load(connection, card_id, card_file)
    again_checking = load(connection, checking_id, checking_file)

    assert again_card.rows_added == again_checking.rows_added == 0
    assert again_card.transfers_found == again_checking.transfers_found == 0
    statuses = connection.execute("SELECT status FROM transfer_pairs").fetchall()
    assert [row["status"] for row in statuses] == ["rejected"]
    assert connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 1
    shop_row = queries.get_effective_row(connection, shop_id, None).iloc[0]
    assert (shop_row["category"], shop_row["category_source"]) == ("gifts", "hand")


# ---------------------------------------------------------------------------
# Choices made on the Review page survive a re-upload
# ---------------------------------------------------------------------------


def test_review_choices_survive_uploading_the_same_file_again(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: chosen categories stay, rows stay off the list, raw rows stay."""
    rules.add_rule(connection, "Corner", "groceries", needs_review=True)
    file_bytes = capital_one_360_file(
        [
            ("10/01/26", "12.37", "Debit", "Corner Grocer"),
            ("10/02/26", "8.00", "Debit", "Corner Cafe"),
            ("10/03/26", "0.05", "Debit", "Tiny Fee"),
        ]
    )
    account_id = make_account("capital_one_360_checking")
    uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    waiting = queries.get_review_rows(connection)
    assert len(waiting) == 3
    for transaction_id in waiting["transaction_id"]:
        records.save_correction(
            connection, int(transaction_id), None, "category", "gifts"
        )
    assert queries.count_review_rows(connection) == 0
    raw_before = [tuple(r) for r in connection.execute("SELECT * FROM transactions")]

    uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    assert queries.count_review_rows(connection) == 0
    chosen = connection.execute("SELECT category FROM overrides").fetchall()
    assert [row["category"] for row in chosen] == ["gifts"] * 3
    raw_after = [tuple(r) for r in connection.execute("SELECT * FROM transactions")]
    assert raw_after == raw_before


def test_uploading_a_monthly_series_stores_the_findings(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: after an upload, three monthly charges are stored as a series."""
    file_bytes = capital_one_360_file(
        [
            ("01/05/26", "9.99", "Debit", "Streamco Plus"),
            ("02/04/26", "9.99", "Debit", "Streamco Plus"),
            ("03/06/26", "9.99", "Debit", "Streamco Plus"),
            ("03/09/26", "4.50", "Debit", "Corner Cafe"),
        ]
    )
    account_id = make_account("capital_one_360_checking")
    uploads.load_upload(
        connection, account_id, "bank.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    stored = connection.execute(
        "SELECT merchant_key, usual_amount_cents, charge_count FROM monthly_charges"
    ).fetchall()
    assert [tuple(row) for row in stored] == [("STREAMCO PLUS", 999, 3)] * 3


# ---------------------------------------------------------------------------
# The category jobs run after an upload
# ---------------------------------------------------------------------------


def card_row_ids(connection: sqlite3.Connection, account_id: int) -> list[int]:
    """Helper: an account's transaction ids, oldest first."""
    return [row["transaction_id"] for row in stored_bank_rows(connection, account_id)]


def test_an_uploaded_row_from_a_remembered_merchant_is_remembered(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A new file's row takes the category chosen earlier for its merchant."""
    account_id = make_account("capital_one_card")
    load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-04", "Book Nook 0423", "19.99", "")]),
    )
    first_id = card_row_ids(connection, account_id)[0]
    records.save_correction(connection, first_id, None, "category", "shopping")

    result = load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-10", "Book Nook 0815", "5.00", "")]),
    )

    new_id = card_row_ids(connection, account_id)[-1]
    row = queries.get_effective_row(connection, new_id, None).iloc[0]
    assert (row["category"], row["category_source"]) == ("shopping", "remembered")
    assert queries.count_review_rows(connection) == 0
    assert result.job_results == category_jobs.JobResults(
        remembered_count=1, monthly_count=0
    )


def test_reuploading_a_file_keeps_choices_and_rebuilds_memory(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A re-upload adds no rows, keeps every hand choice, reruns the jobs."""
    account_id = make_account("capital_one_card")
    file_bytes = capital_one_card_file(
        [
            ("2026-10-04", "Book Nook 0423", "19.99", ""),
            ("2026-10-10", "Book Nook 0815", "5.00", ""),
        ]
    )
    load(connection, account_id, file_bytes)
    first_id = card_row_ids(connection, account_id)[0]
    records.save_correction(connection, first_id, None, "category", "shopping")
    raw_before = [tuple(r) for r in connection.execute("SELECT * FROM transactions")]

    again = load(connection, account_id, file_bytes)

    assert again.rows_added == 0
    assert again.job_results is not None
    first = queries.get_effective_row(connection, first_id, None).iloc[0]
    assert (first["category"], first["category_source"]) == ("shopping", "hand")
    assert [tuple(r) for r in connection.execute("SELECT * FROM transactions")] == (
        raw_before
    )
    # Memory's answer for the second row was rebuilt (one stored row, not two).
    assert (
        connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()[0]
        == 1
    )


def test_uploads_keep_every_claude_suggestion(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A later upload and a re-upload keep Claude's saved rows."""
    from finance import claude_suggestions

    account_id = make_account("capital_one_card")
    first_file = capital_one_card_file(
        [
            ("2026-10-04", "Wombat Supplies 11", "30.00", ""),
            ("2026-10-05", "Quiet Stream TV", "12.99", ""),
        ]
    )
    load(connection, account_id, first_file)
    for row_id in card_row_ids(connection, account_id):
        claude_suggestions.save_claude_suggestion(
            connection,
            str(row_id),
            "shopping",
            "Invented shop",
            True,
            "name",
            "Invented reason",
        )
    claude_rows = "SELECT * FROM category_suggestions WHERE source = 'claude'"
    before = [tuple(row) for row in connection.execute(claude_rows)]
    assert len(before) == 2

    # Another file (runs the category jobs), then the same first file again.
    second = load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-20", "Another Place 5", "8.00", "")]),
    )
    again = load(connection, account_id, first_file)

    assert second.rows_added == 1
    assert again.rows_added == 0
    after = [tuple(row) for row in connection.execute(claude_rows)]
    assert after == before
    first_id = card_row_ids(connection, account_id)[0]
    row = queries.get_effective_row(connection, first_id, None).iloc[0]
    assert (row["category"], row["category_source"]) == ("shopping", "claude")


def test_a_choice_made_on_review_teaches_the_next_upload(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A category chosen for an unknown merchant is used next time."""
    account_id = make_account("capital_one_card")
    load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-04", "Wombat Supplies 11", "30.00", "")]),
    )
    waiting = queries.get_review_rows(connection)
    assert len(waiting) == 1
    records.save_correction(
        connection, int(waiting.iloc[0]["transaction_id"]), None, "category", "gifts"
    )

    load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-20", "Wombat Supplies 12", "12.00", "")]),
    )

    new_id = card_row_ids(connection, account_id)[-1]
    row = queries.get_effective_row(connection, new_id, None).iloc[0]
    assert (row["category"], row["category_source"]) == ("gifts", "remembered")


# ---------------------------------------------------------------------------
# The bank's own category
# ---------------------------------------------------------------------------


def stored_bank_categories(
    connection: sqlite3.Connection, account_id: int
) -> list[str | None]:
    """Helper: an account's raw `bank_category` values, oldest row first."""
    return [row["bank_category"] for row in stored_bank_rows(connection, account_id)]


def test_a_card_file_stores_each_rows_category_text(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Each card row keeps its Category text; an empty cell is NULL."""
    account_id = make_account("capital_one_card")
    file_bytes = capital_one_card_file(
        [
            ("2026-10-04", "Book Nook", "19.99", ""),
            ("2026-10-05", "Corner Cafe", "4.50", ""),
            ("2026-10-06", "Mystery Shop", "3.00", ""),
        ],
        categories=["Entertainment", " Dining ", ""],
    )
    load(connection, account_id, file_bytes)
    assert stored_bank_categories(connection, account_id) == [
        "Entertainment",
        "Dining",
        None,
    ]
    view_rows = queries.get_effective_transactions(connection)
    assert sorted(
        row["bank_category"] for row in view_rows if row["bank_category"]
    ) == [
        "Dining",
        "Entertainment",
    ]


def test_checking_and_easybank_files_store_no_category(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Banks with no category column store NULL."""
    checking = make_account("capital_one_360_checking")
    load(
        connection,
        checking,
        capital_one_360_file([("10/01/26", "12.37", "Debit", "Corner Grocer")]),
    )
    easybank = make_easybank_account(connection)
    load(connection, easybank, EASYBANK_FILE_A)
    assert stored_bank_categories(connection, checking) == [None]
    easybank_values = stored_bank_categories(connection, easybank)
    assert easybank_values
    assert set(easybank_values) == {None}


def test_the_same_row_with_another_category_text_is_a_duplicate(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """The duplicate check ignores the bank's category."""
    account_id = make_account("capital_one_card")
    row = [("2026-10-04", "Book Nook", "19.99", "")]
    first = load(
        connection, account_id, capital_one_card_file(row, categories=["Dining"])
    )
    second = load(
        connection, account_id, capital_one_card_file(row, categories=["Shopping"])
    )
    assert (first.rows_added, second.rows_added, second.duplicates_skipped) == (1, 0, 1)
    assert stored_bank_categories(connection, account_id) == ["Dining"]


# --- Storing a bank sync like a file --------------------------------------------

SYNC_TIME = datetime.datetime(2026, 11, 2, 8, 0, 0)


def sync(
    connection: sqlite3.Connection,
    account_id: int,
    rows: list,
    method: str = "simplefin",
) -> uploads.LoadResult:
    """Helper: store invented synced rows at a fixed time."""
    return uploads.load_sync(connection, account_id, method, rows, SYNC_TIME)


def upload_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """Helper: every upload record, oldest first."""
    return connection.execute("SELECT * FROM uploads ORDER BY upload_id").fetchall()


def test_a_sync_is_one_upload_with_its_method_and_a_label(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: one `uploads` row per sync; the method and label are recorded."""
    account_id = make_account("capital_one_card")
    rows = [
        synced_row("a-1", datetime.date(2026, 10, 4), -1999, "Book Nook"),
        synced_row("a-2", datetime.date(2026, 10, 6), -401, "Cafe"),
    ]

    result = sync(connection, account_id, rows)

    stored = upload_rows(connection)
    assert len(stored) == 1
    assert stored[0]["method"] == "simplefin"
    assert stored[0]["file_name"] == "SimpleFIN sync"
    assert stored[0]["rows_added"] == 2
    assert result.method == "simplefin"
    assert (result.rows_added, result.duplicates_skipped) == (2, 0)
    assert result.first_date == datetime.date(2026, 10, 4)
    assert result.last_date == datetime.date(2026, 10, 6)


def test_a_csv_upload_records_the_csv_method(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a file upload says `csv`."""
    account_id = make_account("capital_one_card")
    result = load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-04", "Book Nook", "19.99", "")]),
    )
    assert result.method == "csv"
    assert upload_rows(connection)[0]["method"] == "csv"


def test_a_sync_with_one_bad_row_stores_nothing(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: all or nothing, as for a file."""
    account_id = make_account("capital_one_card")
    rows = [
        synced_row("a-1", datetime.date(2026, 10, 4), -1999, "Book Nook"),
        synced_row("a-2", datetime.date(2026, 10, 6), -401, ""),
    ]

    with pytest.raises(UploadError):
        sync(connection, account_id, rows)

    assert upload_rows(connection) == []
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_pending_sync_rows_are_left_out_and_counted(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a pending row is not stored; the count is reported."""
    account_id = make_account("capital_one_card")
    rows = [
        synced_row("a-1", datetime.date(2026, 10, 4), -1999, "Book Nook"),
        synced_row("a-2", datetime.date(2026, 10, 5), -500, "Pending", is_posted=False),
    ]

    result = sync(connection, account_id, rows)

    assert (result.rows_added, result.pending_skipped) == (1, 1)
    assert upload_rows(connection)[0]["pending_skipped"] == 1


def test_storing_the_same_reply_twice_adds_nothing(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the second store adds 0 rows."""
    account_id = make_account("capital_one_card")
    rows = [
        synced_row("a-1", datetime.date(2026, 10, 4), -1999, "Book Nook"),
        synced_row("a-2", datetime.date(2026, 10, 6), -401, "Cafe"),
    ]
    sync(connection, account_id, rows)

    second = sync(connection, account_id, rows)

    assert (second.rows_added, second.duplicates_skipped) == (0, 2)
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2


@pytest.mark.parametrize("pending_only", [False, True])
def test_an_empty_sync_records_an_upload_without_dates(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    pending_only: bool,
) -> None:
    """Check: no rows (or only pending ones) is a normal quiet day."""
    account_id = make_account("capital_one_card")
    rows = []
    if pending_only:
        rows = [
            synced_row("a-1", datetime.date(2026, 10, 4), -1, "Wait", is_posted=False)
        ]

    result = sync(connection, account_id, rows)

    stored = upload_rows(connection)
    assert len(stored) == 1
    assert stored[0]["rows_added"] == 0
    assert stored[0]["first_date"] is None
    assert stored[0]["last_date"] is None
    assert (result.first_date, result.last_date) == (None, None)
    assert result.gap_warning is None


def test_a_sync_starting_well_after_the_data_gets_the_gap_warning(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the same gap warning as for a file."""
    account_id = make_account("capital_one_card")
    load(
        connection,
        account_id,
        capital_one_card_file([("2026-10-04", "Book Nook", "19.99", "")]),
    )
    rows = [synced_row("a-1", datetime.date(2026, 10, 20), -401, "Cafe")]

    result = sync(connection, account_id, rows)

    assert result.gap_warning is not None
    assert "2026-10-04" in result.gap_warning


def test_the_status_line_moves_forward_after_a_sync(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: `get_account_status` sees the synced rows."""
    account_id = make_account("capital_one_card")
    rows = [synced_row("a-1", datetime.date(2026, 10, 6), -401, "Cafe")]

    sync(connection, account_id, rows)

    status = queries.get_account_status(connection, account_id)
    assert status.current_through == datetime.date(2026, 10, 6)


def test_a_synced_row_goes_through_the_follow_up_steps(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a synced row that matches a rule is categorized."""
    account_id = make_account("capital_one_card")
    rules.add_rule(connection, "TEST SHOP", "shopping")
    rows = [synced_row("a-1", datetime.date(2026, 10, 6), -401, "Test Shop")]

    sync(connection, account_id, rows)

    row_id = card_row_ids(connection, account_id)[0]
    effective = queries.get_effective_row(connection, row_id, None).iloc[0]
    assert effective["category"] == "shopping"


def test_a_brokerage_account_cannot_take_a_sync(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: brokerage history is loaded from CSV only."""
    account_id = make_account("schwab_brokerage")
    rows = [synced_row("a-1", datetime.date(2026, 10, 6), -401, "Cafe")]

    with pytest.raises(UploadError, match="CSV only"):
        sync(connection, account_id, rows)

    assert upload_rows(connection) == []


def test_a_cash_account_cannot_take_a_sync(
    connection: sqlite3.Connection, make_typed_account: Callable[..., int]
) -> None:
    """Check: an account with no export format (such as cash) is refused."""
    account_id = make_typed_account("Cash", "p1", "checking")
    rows = [synced_row("a-1", datetime.date(2026, 10, 6), -401, "Cafe")]

    with pytest.raises(UploadError, match="no file format"):
        sync(connection, account_id, rows)


# --- A failing category job does not make the upload fail ------------------------


def test_a_failing_job_leaves_the_rows_stored_and_is_named(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows are stored, the other job runs, and a warning is waiting."""

    def fail(_connection: sqlite3.Connection) -> int:
        raise RuntimeError("invented failure text")

    monkeypatch.setattr(category_jobs, "refresh_shop_memory", fail)
    account_id = make_account("capital_one_card")
    charges = [
        (day, "STREAMCO PLUS", "9.99", "")
        for day in ("2026-08-01", "2026-08-31", "2026-09-30")
    ]

    result = load(connection, account_id, capital_one_card_file(charges))

    assert result.rows_added == 3
    assert len(card_row_ids(connection, account_id)) == 3
    assert result.job_results == category_jobs.JobResults(None, 3)
    [warning] = category_jobs.warnings(connection)
    assert warning.startswith("Shop memory failed")
