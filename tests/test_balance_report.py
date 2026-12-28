"""Tests for the balance report (`finance/balance_report.py`).

The report is only ever run here on invented databases in the test's own
folder, never on `data/finance.db`.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
from conftest import add_brokerage_row
from household import start_people

from finance import balance_report, db, queries, records

AMOUNT_OR_DATE = ("USD", "EUR", "2025-", ".00")


def day(month: int, day_of_month: int) -> datetime.date:
    """Helper: a date in 2025."""
    return datetime.date(2025, month, day_of_month)


def save_balance(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    proven: bool = True,
) -> None:
    """Helper: a balance as a sync saves it, with raw SQL."""
    connection.execute(
        "INSERT INTO balance_snapshots (account_id, service, as_of_date, fetched_at,"
        " balance_cents, currency, signs_proven)"
        " SELECT ?, 'simplefin', ?, '2025-12-01T06:00:00+00:00', ?, currency, ?"
        " FROM accounts WHERE account_id = ?",
        (account_id, when.isoformat(), cents, int(proven), account_id),
    )


@pytest.fixture
def invented_file(tmp_path: Path) -> Path:
    """An invented database file with a missing row, closed again.

    "Test Checking": saved 1,000.00 on 28 Feb and 1,500.00 on 31 March, but the
    only stored row between them is +400.00: one +100.00 row is "missing", so
    28 Feb disagrees by 100.00. One row is in euros and is left out.
    "Test Broker": two typed values and a deposit. "Test Card" has no history.
    """
    path = tmp_path / "invented.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    checking = records.add_account(
        connection, "Test Checking", "Bank", "p1", "USD", account_type="checking"
    )
    broker = records.add_account(
        connection, "Test Broker", "Bank", "p1", "USD", "schwab_brokerage"
    )
    records.add_account(
        connection, "Test Card", "Bank", "p2", "USD", account_type="credit_card"
    )
    records.add_transaction(connection, checking, day(1, 10), -2_000, "USD", "TEST")
    records.add_transaction(connection, checking, day(3, 10), 40_000, "USD", "TEST")
    records.add_transaction(connection, checking, day(3, 11), -500, "EUR", "TEST")
    save_balance(connection, checking, day(2, 28), 100_000)
    save_balance(connection, checking, day(3, 31), 150_000, proven=False)
    add_brokerage_row(connection, broker, "2025-03-11", "Funds Received", 200_000)
    connection.execute(
        "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
        " entered_at) VALUES (?, '2025-03-01', 1000000, 'USD', 'x'),"
        " (?, '2025-03-31', 1300000, 'USD', 'x')",
        (broker, broker),
    )
    connection.close()
    return path


def run(capsys: pytest.CaptureFixture, *arguments: str) -> tuple[int, str, str]:
    """Helper: run the report and give its exit code, output and errors."""
    code = balance_report.main(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_month_ends_with_their_kind(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: each account's month-end balances, newest first, with the kind."""
    code, out, _err = run(capsys, "--database", str(invented_file))
    assert code == 0
    lines = out.splitlines()
    start = lines.index("Test Checking (Checking, USD)")
    assert lines[start + 1 : start + 5] == [
        "  Month-end balances, newest first: 3",
        "    2025-03-31  1,500.00 USD  Saved by a sync  (sign not proven)",
        "    2025-02-28  1,000.00 USD  Saved by a sync",
        "    2025-01-31  1,000.00 USD  Worked out from a saved balance",
    ]
    # The brokerage runs from 1 to 31 March: one month end, the typed value.
    start = lines.index("Test Broker (Brokerage, USD)")
    assert lines[start + 1 : start + 3] == [
        "  Month-end balances, newest first: 1",
        "    2025-03-31  13,000.00 USD  Typed by you (estimate)",
    ]


def test_a_disagreeing_saved_balance_is_listed(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: both amounts and the difference (the missing 100.00 row)."""
    _code, out, _err = run(capsys, "--database", str(invented_file))
    assert f"  {balance_report.MISMATCH_TITLE}: 1" in out
    assert (
        "    2025-02-28  saved 1,000.00 USD, worked back 1,100.00 USD,"
        " difference -100.00 USD  (sign not proven)"
    ) in out


def test_rows_left_out_and_accounts_without_history_are_counted(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: the euro row is counted; the card has no history."""
    _code, out, _err = run(capsys, "--database", str(invented_file))
    assert f"  {balance_report.LEFT_OUT_TITLE}: 1" in out
    # The fixture's rows are all typed by hand, so they count and none is left out.
    assert f"  {balance_report.CASH_LEFT_OUT_TITLE}: 0" in out
    assert out.count(balance_report.CASH_LEFT_OUT_TITLE) == 1  # not for brokerage
    assert f"{balance_report.NO_HISTORY_TITLE}: 1" in out
    assert "Test Card" not in out


def test_months_keeps_only_the_newest(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: --months 1 prints one month end per account."""
    _code, out, _err = run(capsys, "--database", str(invented_file), "--months", "1")
    assert out.count("Month-end balances, newest first: 1") == 2
    with pytest.raises(SystemExit):
        balance_report.main(["--database", str(invented_file), "--months", "0"])


def test_counts_only_prints_no_name_amount_or_date(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: counts only, accounts as "account 1" and so on."""
    code, out, _err = run(capsys, "--database", str(invented_file), "--counts-only")
    assert code == 0
    assert "Test" not in out
    for piece in AMOUNT_OR_DATE:
        assert piece not in out
    assert out.splitlines() == [
        "account 1 (Checking): 3 month-end balances (saved by a sync 2, worked out"
        " from a saved balance 1, typed by you (estimate) 0, estimate 0); sign not"
        " proven 1; saved balances that disagree 1; rows left out 1;"
        " cash entries left out 0",
        "account 2 (Brokerage): 1 month-end balances (saved by a sync 0, worked out"
        " from a saved balance 0, typed by you (estimate) 1, estimate 0); sign not"
        " proven 0; saved balances that disagree 0; rows left out 0;"
        " cash entries left out 0",
        f"{balance_report.NO_HISTORY_TITLE}: 1",
    ]


def test_sc_005_the_report_shows_the_same_balances_as_the_data_page(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: every month-end line equals `get_month_end_balances`, in order."""
    _code, out, _err = run(capsys, "--database", str(invented_file))
    connection = db.connect_read_only(invented_file)
    try:
        accounts = queries.list_accounts(connection)
        for account in accounts.itertuples():
            expected = [
                balance_report._balance_line(balance)
                for balance in queries.get_month_end_balances(
                    connection, account.account_id
                )
            ]
            lines = out.splitlines()
            if not expected:
                continue
            start = lines.index(f"{account.name} ({account.account_type_label}, USD)")
            assert lines[start + 2 : start + 2 + len(expected)] == expected
    finally:
        connection.close()


def test_the_database_is_not_changed(
    invented_file: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: the file's bytes and modification time stay the same."""
    before = (invented_file.read_bytes(), invented_file.stat().st_mtime_ns)
    run(capsys, "--database", str(invented_file))
    run(capsys, "--database", str(invented_file), "--counts-only")
    assert (invented_file.read_bytes(), invented_file.stat().st_mtime_ns) == before


def test_a_missing_file_is_an_error_not_a_new_file(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: read-only opening refuses to create the file."""
    missing = tmp_path / "no-such.db"
    code, out, err = run(capsys, "--database", str(missing))
    assert code == 1
    assert out == ""
    assert "Could not read the database" in err
    assert not missing.exists()


def test_cash_entries_left_out_of_an_account_with_bank_rows_are_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: the report counts the cash entries it left out.

    They are not in the balances either.
    """
    path = tmp_path / "cash.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    checking = records.add_account(
        connection, "Test Checking", "Bank", "p1", "USD", account_type="checking"
    )
    upload_id = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
        " duplicates_skipped, method)"
        " VALUES (?, '2025-12-01T09:00:00', 'invented.csv', 1, 0, 'csv')",
        (checking,),
    ).lastrowid
    connection.execute(
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source, fingerprint, occurrence)"
        " VALUES (?, ?, '2025-02-10', -10000, 'USD', 'INVENTED', 'bank', 'f-1', 1)",
        (checking, upload_id),
    )
    records.add_transaction(connection, checking, day(3, 5), 30_000, "USD", "CASH")
    save_balance(connection, checking, day(3, 31), 100_000)
    connection.close()

    _code, out, _err = run(capsys, "--database", str(path))
    assert f"  {balance_report.CASH_LEFT_OUT_TITLE}: 1" in out
    # 28 Feb works back from 31 March without the +300.00 cash sale.
    assert "    2025-02-28  1,000.00 USD  Worked out from a saved balance" in out
    _code, out, _err = run(capsys, "--database", str(path), "--counts-only")
    assert out.splitlines()[0].endswith("cash entries left out 1")
