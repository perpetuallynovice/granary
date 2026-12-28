"""Tests for `finance/schwab_files.py`: how far the Schwab investment files reach.

Every date and file here is invented. A quiet account is
the main example: a file loaded on Nov 17 whose last row is a dividend on Sep 28.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import capital_one_card_file, schwab_brokerage_file

from finance import schwab_files, uploads
from finance.schwab_files import FileDayError, FileDays

LOADED_ON = datetime.date(2026, 11, 17)
UPLOADED_AT = "2026-11-17T09:00:00"
LAST_ROW = datetime.date(2026, 9, 28)
YESTERDAY = datetime.date(2026, 11, 16)
REFUSED_WORDS = (
    "Choose a day from Sep 28 to Nov 16."
    " The day the file was loaded may not be complete."
)


def day(text: str) -> datetime.date:
    """Read a day of 2026 written as "11-16"."""
    return datetime.date.fromisoformat(f"2026-{text}")


def covering(first: str, runs_through: str | None, upload_id: int = 1) -> FileDays:
    """Build a file that covers the days from `first` to `runs_through`."""
    through = None if runs_through is None else day(runs_through)
    return FileDays(
        upload_id=upload_id,
        file_name="invented.csv",
        first_date=day(first),
        last_date=through or day(first),
        uploaded_at=UPLOADED_AT,
        runs_through=through,
    )


def load_days(
    connection: sqlite3.Connection,
    account_id: int,
    first: str,
    last: str,
    loaded: datetime.datetime = datetime.datetime(2026, 11, 17, 9, 0),
) -> int:
    """Load an invented Schwab file with a dividend on its first and last day."""
    rows = []
    for one_day in sorted({day(first), day(last)}, reverse=True):
        rows.append(
            [one_day.strftime("%m/%d/%Y"), "Cash Dividend", "AAA1", "INVENTED FUND"]
            + ["", "", "", "$36.00"]
        )
    result = uploads.load_upload(
        connection, account_id, "invented.csv", schwab_brokerage_file(rows), loaded
    )
    return result.upload_id


def stored_day(connection: sqlite3.Connection, upload_id: int) -> str | None:
    """Read the stored day of one file."""
    row = connection.execute(
        "SELECT runs_through FROM uploads WHERE upload_id = ?", (upload_id,)
    ).fetchone()
    return row["runs_through"]


# --- The usual day and the allowed days ------------------------------------------


@pytest.mark.parametrize(
    ("last_row", "usual"),
    [
        (LAST_ROW, LAST_ROW),
        (YESTERDAY, YESTERDAY),
        # A last row from the day of loading, or dated later, gives the day before.
        (LOADED_ON, YESTERDAY),
        (datetime.date(2026, 11, 20), YESTERDAY),
    ],
)
def test_usual_day_and_allowed_days(
    last_row: datetime.date, usual: datetime.date
) -> None:
    """The usual day is the first allowed one; the last is the day before loading."""
    assert schwab_files.usual_day(last_row, LOADED_ON) == usual
    assert schwab_files.allowed_days(last_row, LOADED_ON) == (usual, YESTERDAY)


# --- Known and missing days ------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([], []),
        # Overlapping.
        (
            [covering("01-01", "03-10"), covering("03-01", "04-30")],
            [("01-01", "04-30")],
        ),
        # Touching: the second starts on the day after the first ends.
        (
            [covering("01-01", "03-10"), covering("03-11", "04-30")],
            [("01-01", "04-30")],
        ),
        # One day apart, and given newest first.
        (
            [covering("03-12", "04-30"), covering("01-01", "03-10")],
            [("01-01", "03-10"), ("03-12", "04-30")],
        ),
        # A short file inside a long one does not shorten it.
        (
            [covering("01-01", "04-30"), covering("02-01", "02-10")],
            [("01-01", "04-30")],
        ),
        # The same file twice: the longer day of the two counts.
        (
            [covering("01-01", "03-10"), covering("01-01", "03-31")],
            [("01-01", "03-31")],
        ),
        # Files that cover nothing.
        ([covering("11-17", "11-16"), covering("03-01", None)], []),
    ],
)
def test_known_days(files: list[FileDays], expected: list[tuple[str, str]]) -> None:
    """Files that overlap or touch give one stretch of known days."""
    wanted = [(day(first), day(last)) for first, last in expected]

    assert schwab_files.known_days(files) == wanted


@pytest.mark.parametrize(
    ("first", "last", "expected"),
    [
        ("01-05", "02-01", []),
        ("03-01", "03-31", [("03-11", "03-19")]),
        ("03-12", "03-15", [("03-12", "03-15")]),
        ("04-25", "05-05", [("05-01", "05-05")]),
        ("03-01", "05-02", [("03-11", "03-19"), ("05-01", "05-02")]),
        # A range without any day has none missing.
        ("03-15", "03-14", []),
    ],
)
def test_missing_days(first: str, last: str, expected: list[tuple[str, str]]) -> None:
    """Missing days are the ones of the range in no known stretch, joined."""
    known = [(day("01-01"), day("03-10")), (day("03-20"), day("04-30"))]
    wanted = [(day(start), day(end)) for start, end in expected]

    assert schwab_files.missing_days(known, day(first), day(last)) == wanted


# --- Reading and setting the stored day -------------------------------------------


def test_files_are_listed_newest_first(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Each file has its name, its days, the day it was loaded and its stored day."""
    account_id = make_account("schwab_brokerage")
    older = load_days(connection, account_id, "03-02", "09-28")
    newer = load_days(connection, account_id, "09-01", "11-10")

    files = schwab_files.list_files(connection, account_id)

    assert [file.upload_id for file in files] == [newer, older]
    assert files[1] == FileDays(
        older, "invented.csv", day("03-02"), LAST_ROW, UPLOADED_AT, LAST_ROW
    )
    assert schwab_files.known_up_to(connection, account_id) == day("11-10")


def test_only_schwab_investment_files_count(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A sync row, a card's file and an account without files give nothing."""
    brokerage_id = make_account("schwab_brokerage")
    card_id = make_account("capital_one_card")
    uploads.record_balance_only_sync(
        connection, brokerage_id, "simplefin", datetime.datetime(2026, 11, 17, 9, 0)
    )
    card_file = capital_one_card_file([("2026-03-11", "Invented Shop", "1.11", "")])
    card_upload = uploads.load_upload(connection, card_id, "card.csv", card_file)

    assert schwab_files.list_files(connection, brokerage_id) == []
    assert schwab_files.list_files(connection, card_id) == []
    assert schwab_files.known_up_to(connection, brokerage_id) is None
    assert schwab_files.known_up_to(connection, card_id) is None
    with pytest.raises(FileDayError):
        schwab_files.set_runs_through(connection, card_upload.upload_id, day("03-11"))
    assert stored_day(connection, card_upload.upload_id) is None


@pytest.mark.parametrize("wanted", [LAST_ROW, day("10-15"), YESTERDAY])
def test_an_allowed_day_is_stored(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    wanted: datetime.date,
) -> None:
    """The first, a middle and the last allowed day can be set."""
    account_id = make_account("schwab_brokerage")
    upload_id = load_days(connection, account_id, "03-02", "09-28")

    schwab_files.set_runs_through(connection, upload_id, wanted)

    assert stored_day(connection, upload_id) == wanted.isoformat()
    assert schwab_files.known_up_to(connection, account_id) == wanted


@pytest.mark.parametrize("wanted", ["09-27", "11-17", "12-25"])
def test_a_day_outside_the_limits_is_refused(
    connection: sqlite3.Connection, make_account: Callable[[str], int], wanted: str
) -> None:
    """Too early, the day of loading, and any later day store nothing."""
    account_id = make_account("schwab_brokerage")
    upload_id = load_days(connection, account_id, "03-02", "09-28")

    with pytest.raises(FileDayError) as refusal:
        schwab_files.set_runs_through(
            connection, upload_id, day(wanted), today=datetime.date(2026, 12, 25)
        )

    assert str(refusal.value) == REFUSED_WORDS
    assert stored_day(connection, upload_id) == LAST_ROW.isoformat()


def test_an_unknown_file_is_refused(connection: sqlite3.Connection) -> None:
    """A number that belongs to no file is refused, not ignored."""
    with pytest.raises(FileDayError):
        schwab_files.set_runs_through(connection, 999, YESTERDAY)


def test_a_file_without_a_stored_day_covers_nothing_until_it_is_set(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """A file loaded by an older copy of the app is still listed, so it can be set."""
    account_id = make_account("schwab_brokerage")
    upload_id = load_days(connection, account_id, "03-02", "09-28")
    connection.execute("UPDATE uploads SET runs_through = NULL")
    connection.commit()

    assert schwab_files.list_files(connection, account_id)[0].runs_through is None
    assert schwab_files.known_up_to(connection, account_id) is None

    schwab_files.set_runs_through(connection, upload_id, YESTERDAY)
    assert schwab_files.known_up_to(connection, account_id) == YESTERDAY


# --- The gap before a new file ----------------------------------------------------


def test_gap_before_a_file() -> None:
    """Only days between an earlier known day and the file's first day are a gap."""
    known = [(day("01-01"), day("03-10")), (day("06-01"), day("06-30"))]

    assert schwab_files.gap_before(known, day("03-13")) == (day("03-11"), day("03-12"))
    assert schwab_files.gap_before(known, day("03-11")) is None
    assert schwab_files.gap_before(known, day("02-01")) is None
    assert schwab_files.gap_before(known, day("08-01")) == (day("07-01"), day("07-31"))
    # Nothing is known before an older file or an account's first file.
    assert schwab_files.gap_before([(day("06-01"), day("06-30"))], day("01-01")) is None
    assert schwab_files.gap_before([], day("01-01")) is None


def test_gap_words_name_the_year_when_it_is_another() -> None:
    """The year is only written when it is not this one."""
    first, last = datetime.date(2025, 12, 30), datetime.date(2026, 1, 2)
    today = datetime.date(2026, 12, 25)

    assert schwab_files.gap_words((day("11-17"), day("11-27")), today) == (
        "Nov 17 to Nov 27 is in none of this account's files."
        " Load a file that starts earlier to close the gap."
    )
    assert schwab_files.gap_words((first, last), today).startswith(
        "Dec 30, 2025 to Jan 2 is in none"
    )
    assert schwab_files.gap_words((last, last), today).startswith("Jan 2 is in none")
