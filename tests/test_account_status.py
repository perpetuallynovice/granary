"""Tests for `queries.get_account_status`: how current each account's data is.

Every file here is invented. The Schwab checking files are built with the
helpers in `test_uploads.py`; the brokerage file is built here from the real
column names of the bank's export.

"Current through" is the date of the latest row the bank gave us, so somebody can
see at a glance whether an account needs a fresh download.
"""

import datetime
import sqlite3
from collections.abc import Callable

from conftest import FIXED_UPLOAD_TIME, schwab_brokerage_file, schwab_checking_file

from finance import queries, records, schwab_files, uploads

# The invented checking file covers these 30 days, all posted.
FIRST_POSTED_DATE = datetime.date(2026, 2, 17)
LAST_POSTED_DATE = datetime.date(2026, 3, 18)
POSTED_ROW_COUNT = 30

# Two more rows the bank still marks as pending, the day after.
PENDING_DATE_TEXT = "03/19/2026"
PENDING_ROW_COUNT = 2

# A later upload time, for uploads that come after the first one.
LATER_UPLOAD_TIME = FIXED_UPLOAD_TIME + datetime.timedelta(days=1)


# ---------------------------------------------------------------------------
# Helpers that build invented files
# ---------------------------------------------------------------------------


def posted_rows() -> list[tuple[str, str, str, str, str]]:
    """Build 30 posted Schwab checking rows, one per day, newest first.

    Returns:
        Rows for `schwab_checking_file`, dated 17 February to 18 March 2026.
    """
    rows = []
    for day_number in range(POSTED_ROW_COUNT):
        txn_date = LAST_POSTED_DATE - datetime.timedelta(days=day_number)
        description = f"Test Shop {day_number}"
        rows.append((txn_date.strftime("%m/%d/%Y"), "Posted", description, "$5.00", ""))
    return rows


def pending_day_rows(status: str) -> list[tuple[str, str, str, str, str]]:
    """Build the two 19 March rows, with the given status.

    The same two rows appear first as "Pending" and later as "Posted", just
    as they would in two downloads a few days apart.

    Args:
        status: `"Pending"` or `"Posted"`.

    Returns:
        Two rows for `schwab_checking_file`.
    """
    return [
        (PENDING_DATE_TEXT, status, "Test Cafe", "$3.50", ""),
        (PENDING_DATE_TEXT, status, "Test Bakery", "$7.25", ""),
    ]


def brokerage_file(rows: list[tuple[str, str, str, str]]) -> bytes:
    """Build a Schwab brokerage file.

    Args:
        rows: One `(date MM/DD/YYYY, action, symbol, amount)` tuple per row.
            Quantity, price, and fees are left empty (they are optional).

    Returns:
        The file as UTF-8 bytes.
    """
    full_rows = []
    for activity_date, action, symbol, amount in rows:
        description = f"Invented {action}"
        full_rows.append(
            [activity_date, action, symbol, description, "", "", "", amount]
        )
    return schwab_brokerage_file(full_rows)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_empty_account_reports_no_data_yet(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """An account with no uploads gives "no data yet", not an error."""
    account_id = make_account("schwab_checking")

    status = queries.get_account_status(connection, account_id)

    assert status.account_id == account_id
    assert status.current_through is None
    assert status.uploaded_at is None
    assert status.pending_skipped == 0
    assert status.describe() == "no data yet"


def test_pending_rows_add_a_note(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """30 posted rows plus 2 pending: the status says the pending were left out."""
    account_id = make_account("schwab_checking")
    file_rows = pending_day_rows("Pending") + posted_rows()

    result = uploads.load_upload(
        connection,
        account_id,
        "checking.csv",
        schwab_checking_file(file_rows),
        uploaded_at=FIXED_UPLOAD_TIME,
    )
    status = queries.get_account_status(connection, account_id)

    assert result.rows_added == POSTED_ROW_COUNT
    assert result.pending_skipped == PENDING_ROW_COUNT
    assert status.current_through == LAST_POSTED_DATE
    assert status.uploaded_at == FIXED_UPLOAD_TIME.isoformat(timespec="seconds")
    assert status.pending_skipped == PENDING_ROW_COUNT
    assert status.describe() == (
        "current through 2026-03-18 (last posted transaction; 2 pending not loaded)"
    )


def test_pending_note_disappears_once_rows_post(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A later file where the pending rows have posted adds them; no note."""
    account_id = make_account("schwab_checking")
    first_file = schwab_checking_file(pending_day_rows("Pending") + posted_rows())
    later_file = schwab_checking_file(pending_day_rows("Posted") + posted_rows())
    uploads.load_upload(
        connection, account_id, "first.csv", first_file, FIXED_UPLOAD_TIME
    )

    result = uploads.load_upload(
        connection, account_id, "later.csv", later_file, LATER_UPLOAD_TIME
    )
    status = queries.get_account_status(connection, account_id)

    assert result.rows_added == PENDING_ROW_COUNT
    assert status.current_through == datetime.date(2026, 3, 19)
    assert status.uploaded_at == LATER_UPLOAD_TIME.isoformat(timespec="seconds")
    assert status.pending_skipped == 0
    assert status.describe() == "current through 2026-03-19"


def test_uploaded_at_comes_from_the_upload_with_the_latest_row(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Re-loading the same file later adds nothing, so the time does not move."""
    account_id = make_account("schwab_checking")
    file_bytes = schwab_checking_file(posted_rows())
    uploads.load_upload(
        connection, account_id, "first.csv", file_bytes, FIXED_UPLOAD_TIME
    )

    result = uploads.load_upload(
        connection, account_id, "again.csv", file_bytes, LATER_UPLOAD_TIME
    )
    status = queries.get_account_status(connection, account_id)

    assert result.rows_added == 0
    assert status.uploaded_at == FIXED_UPLOAD_TIME.isoformat(timespec="seconds")


def test_manual_rows_do_not_change_current_through(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A typed-in transaction dated after the bank data is ignored."""
    account_id = make_account("schwab_checking")
    uploads.load_upload(
        connection,
        account_id,
        "checking.csv",
        schwab_checking_file(posted_rows()),
        FIXED_UPLOAD_TIME,
    )
    records.add_transaction(
        connection, account_id, datetime.date(2026, 4, 30), -999, "USD", "Cash gift"
    )

    status = queries.get_account_status(connection, account_id)

    assert status.current_through == LAST_POSTED_DATE


def test_brokerage_account_reports_latest_activity_date(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A brokerage account's status reads its investment activity."""
    account_id = make_account("schwab_brokerage")
    file_bytes = brokerage_file(
        [
            ("03/20/2026", "Buy", "TEST", "-$100.00"),
            ("03/02/2026", "Cash Dividend", "TEST", "$1.23"),
        ]
    )
    uploads.load_upload(
        connection, account_id, "brokerage.csv", file_bytes, FIXED_UPLOAD_TIME
    )

    status = queries.get_account_status(connection, account_id)

    assert status.current_through == datetime.date(2026, 3, 20)
    assert status.uploaded_at == FIXED_UPLOAD_TIME.isoformat(timespec="seconds")
    assert status.describe() == "current through 2026-03-20"


def test_brokerage_status_uses_the_day_its_files_run_through(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A quiet account is current through the day somebody set, not its last row."""
    account_id = make_account("schwab_brokerage")
    file_bytes = brokerage_file([("03/20/2026", "Cash Dividend", "TEST", "$1.23")])
    older = uploads.load_upload(
        connection, account_id, "older.csv", file_bytes, FIXED_UPLOAD_TIME
    )
    uploads.load_upload(
        connection, account_id, "newer.csv", file_bytes, LATER_UPLOAD_TIME
    )
    schwab_files.set_runs_through(
        connection, older.upload_id, datetime.date(2026, 10, 29)
    )

    status = queries.get_account_status(connection, account_id)

    assert status.current_through == datetime.date(2026, 10, 29)
    # The time is the one of the file that reaches that far.
    assert status.uploaded_at == FIXED_UPLOAD_TIME.isoformat(timespec="seconds")
    assert status.describe() == "current through 2026-10-29"


def test_brokerage_file_from_its_own_day_covers_no_full_day(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Only rows from the day of loading: there is data, but no known day."""
    account_id = make_account("schwab_brokerage")
    file_bytes = brokerage_file([("10/30/2026", "Cash Dividend", "TEST", "$1.23")])
    uploads.load_upload(
        connection, account_id, "today.csv", file_bytes, FIXED_UPLOAD_TIME
    )

    status = queries.get_account_status(connection, account_id)

    assert status.current_through is None
    assert status.describe() == "loaded, but no complete day known yet"


def test_no_pending_rows_gives_plain_text(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """With nothing pending, the text has no note."""
    account_id = make_account("schwab_checking")
    uploads.load_upload(
        connection,
        account_id,
        "checking.csv",
        schwab_checking_file(posted_rows()),
        FIXED_UPLOAD_TIME,
    )

    status = queries.get_account_status(connection, account_id)

    assert status.pending_skipped == 0
    assert status.describe() == "current through 2026-03-18"
