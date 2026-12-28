"""Tests for card purchases that were stored under their booking day.

Until 2026-12-19 the app did not know the bank's newer name for Apple Pay, so
those rows were stored under the day they were booked. These tests store
invented rows the old way, then check that nothing counts a purchase twice.
Every row is invented.
"""

import datetime
import sqlite3
from collections.abc import Callable
from pathlib import Path

import enable_banking_replies as replies
import pytest
from conftest import copy_of, sparkasse_checking_file, sparkasse_row

from finance import db, records, uploads
from finance.parsers import sparkasse
from finance.sync import enable_banking_reply

OLD_NAME, NEW_NAME = "DIGITALE KARTE (APPLE PAY)", "DIG. KARTE (APPLE PAY)"
PAYEE = "Beguenstigter/Zahlungspflichtiger"

Load = Callable[..., uploads.LoadResult]


def purchase(
    bought: str, booked: str, amount: str = "-7,77", kind: str = NEW_NAME
) -> dict[str, str]:
    """Helper: one invented Apple Pay row of the CSV."""
    return sparkasse_row(
        Buchungstag=booked,
        Buchungstext=kind,
        Betrag=amount,
        Verwendungszweck=f"{bought} Debitk.1 2027-12",
        **{PAYEE: "Quokka Cafe"},
    )


# Bought on 28 November, booked 8 days later, so in another month and further
# apart than the duplicate check looks.
LATE = purchase("2026-11-28T14:32", "06.12.26")
QUICK = purchase("2026-12-07T09:05", "09.12.26", "-5,01")


@pytest.fixture
def database(tmp_path: Path, empty_template: sqlite3.Connection) -> Path:
    """A database file with one invented Sparkasse account."""
    path = tmp_path / "invented.db"
    connection = copy_of(empty_template, path)
    records.add_account(
        connection, "L Town Giro", "Test Bank", "p2", "EUR", "sparkasse_checking"
    )
    connection.close()
    return path


@pytest.fixture
def connection(database: Path) -> sqlite3.Connection:
    """An open connection to that file."""
    opened = db.connect(database)
    yield opened
    opened.close()


@pytest.fixture
def load(connection: sqlite3.Connection) -> Load:
    """Return a helper that uploads rows with today's reader."""

    def run(*rows: dict[str, str]) -> uploads.LoadResult:
        return uploads.load_upload(
            connection, 1, "invented.csv", sparkasse_checking_file(list(rows))
        )

    return run


@pytest.fixture
def load_old(load: Load, monkeypatch: pytest.MonkeyPatch) -> Load:
    """Return a helper that uploads rows the way the app did before the fix."""

    def run(*rows: dict[str, str]) -> uploads.LoadResult:
        with monkeypatch.context() as patched:
            patched.setattr(sparkasse, "row_day", lambda kind, note, booked: booked)
            return load(*rows)

    return run


def total(connection: sqlite3.Connection) -> int:
    """Helper: the sum of everything the app counts."""
    return connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM v_effective_transactions"
    ).fetchone()[0]


def stored_days(connection: sqlite3.Connection) -> list[str]:
    """Helper: the date of every stored row."""
    rows = connection.execute("SELECT txn_date FROM transactions ORDER BY txn_date")
    return [row[0] for row in rows]


# --- uploading again ------------------------------------------------------------


def test_a_row_stored_under_its_booking_day_is_not_added_again(
    connection: sqlite3.Connection, load: Load, load_old: Load
) -> None:
    """Check: the next file holds both old rows and one new one."""
    load_old(LATE, QUICK)
    assert stored_days(connection) == ["2026-12-06", "2026-12-09"]

    result = load(LATE, QUICK, purchase("2026-12-10T08:00", "11.12.26", "-1,00"))

    assert (result.rows_added, result.duplicates_skipped) == (1, 2)
    assert stored_days(connection) == ["2026-12-06", "2026-12-09", "2026-12-10"]
    assert total(connection) == -(777 + 501 + 100)
    assert load(LATE, QUICK).rows_added == 0


def test_two_equal_purchases_in_one_minute_stay_two(
    connection: sqlite3.Connection, load: Load, load_old: Load
) -> None:
    """Check: the counter for equal rows works under the old day as well."""
    load_old(LATE)
    assert load(LATE, LATE).rows_added == 1
    assert load(LATE, LATE).rows_added == 0
    assert total(connection) == -2 * 777


def test_a_row_dated_rightly_by_an_older_file_is_not_added_again(
    connection: sqlite3.Connection, load: Load
) -> None:
    """Check: the bank's new name alone never makes a purchase new."""
    load(purchase("2026-11-28T14:32", "06.12.26", kind=OLD_NAME))
    assert stored_days(connection) == ["2026-11-28"]
    assert load(LATE).rows_added == 0


def test_a_purchase_already_stored_under_both_days_is_not_added_a_third_time(
    connection: sqlite3.Connection, load: Load, load_old: Load
) -> None:
    """Check: what an older and a newer file left behind before the fix."""
    load(purchase("2026-11-28T14:32", "06.12.26", kind=OLD_NAME))
    load_old(LATE)
    assert load(LATE).rows_added == 0


@pytest.mark.parametrize("newest_first", [True, False])
def test_equal_purchases_booked_on_two_days_stay_two(
    connection: sqlite3.Connection, load: Load, load_old: Load, newest_first: bool
) -> None:
    """Check: same shop, amount and minute; one booked at once, one a day later."""
    rows = [
        purchase("2026-12-07T09:05", "07.12.26"),
        purchase("2026-12-07T09:05", "08.12.26"),
    ]
    load_old(*rows)
    if newest_first:
        rows.reverse()
    assert load(*rows).rows_added == 0
    assert total(connection) == -2 * 777


def test_the_gap_warning_goes_by_the_booking_day(load: Load) -> None:
    """Check: a purchase made long before its booking does not hide a gap."""
    load(sparkasse_row(Buchungstag="30.11.26"))
    result = load(purchase("2026-12-02T14:32", "10.12.26"))
    assert "starts on 2026-12-10" in result.gap_warning


# --- a bank sync on top ---------------------------------------------------------


@pytest.mark.parametrize("kind", [NEW_NAME, "SOME OTHER CARD WORD"])
def test_a_sync_finds_the_row_stored_under_its_booking_day(
    connection: sqlite3.Connection, load_old: Load, load: Load, kind: str
) -> None:
    """Check: 8 days apart, yet counted once; and a later CSV changes nothing."""
    load_old(LATE)
    entry = replies.entry(
        "ref-late",
        "7.77",
        booking_date="2026-12-06",
        payee="Quokka Cafe",
        note=("2026-11-28T14:32 Debitk.1 2027-12",),
        bank_transaction_code={"description": kind},
    )
    today = datetime.date(2026, 12, 19)
    rows = enable_banking_reply.read_rows([entry], "EUR", datetime.date.min, today)
    result = uploads.load_sync(connection, 1, "enable_banking", rows)

    assert (result.rows_added, result.possible_duplicates) == (1, 1)
    assert total(connection) == -777
    assert load(LATE).rows_added == 0
    assert total(connection) == -777
