"""How far the Schwab investment files reach, and which days they leave out.

How it fits the app: account balances arrive every day by bank sync, but deposits into a
brokerage account are only known from the CSV files the user downloads. So a figure such
as "money added" is right only for days that are inside a file. This module is the one
place that answers "which days do we know?". The Investments page, the status lines and
the upload message ask here.

Why a file's last row is not enough: a quiet account may have no row for weeks. The user
asked Schwab for the days up to November 16, but the last row is from September 28. So
each file has a stored day it *runs through* (`uploads.runs_through`), which starts as
the last row's date and can be set to a later day.

Two words used here:

- A file's *allowed days*: from its last row's date to the day before it was loaded. The
  day of loading itself may not have been complete when the file was made.
- *Known days*: all days inside the account's files, as stretches. Files that overlap or
  touch give one stretch.

Only CSV files of accounts with an investment format count. A bank sync also writes a
row into `uploads`, but it is not a file and says nothing about deposits.
"""

import datetime
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from finance import date_choices, db
from finance.parsers import get_format
from finance.parsers.common import INVESTMENT_KIND

ONE_DAY = datetime.timedelta(days=1)

# A stretch of days: its first and its last day, both included.
Days = tuple[datetime.date, datetime.date]

_FILE_COLUMNS = (
    "SELECT u.upload_id, u.account_id, u.file_name, u.first_date, u.last_date,"
    " u.uploaded_at, u.runs_through, a.export_format"
    " FROM uploads AS u JOIN accounts AS a ON a.account_id = u.account_id"
    " WHERE u.method = 'csv' AND u.first_date IS NOT NULL"
    " AND u.last_date IS NOT NULL"
)
_FILES_OF_ACCOUNT_SQL = (
    _FILE_COLUMNS
    + " AND u.account_id = ? ORDER BY u.uploaded_at DESC, u.upload_id DESC"
)
_ONE_FILE_SQL = _FILE_COLUMNS + " AND u.upload_id = ?"
_SET_RUNS_THROUGH_SQL = "UPDATE uploads SET runs_through = ? WHERE upload_id = ?"


class FileDayError(Exception):
    """A day that cannot be stored for a file. Its text can be shown to the user."""


@dataclass(frozen=True)
class FileDays:
    """One loaded Schwab investment file and the days it covers.

    Attributes:
        upload_id: The file's row in `uploads`.
        file_name: Its name, as it was uploaded.
        first_date: Its first row's date. The file counts from here.
        last_date: Its last row's date.
        uploaded_at: When it was loaded, as stored (ISO text).
        runs_through: The last day it covers. None for a file that an older copy of the
            app loaded; it covers nothing until the day is set.
    """

    upload_id: int
    file_name: str
    first_date: datetime.date
    last_date: datetime.date
    uploaded_at: str
    runs_through: datetime.date | None

    @property
    def loaded_on(self) -> datetime.date:
        """The day it was loaded."""
        return datetime.datetime.fromisoformat(self.uploaded_at).date()


# --- The days one file may run through ---------------------------------------------


def usual_day(last_date: datetime.date, loaded_on: datetime.date) -> datetime.date:
    """Give the day a new file runs through until somebody says otherwise.

    Args:
        last_date: The date of the file's last row.
        loaded_on: The day it was loaded.

    Returns:
        The last row's date, or the day before loading if that is earlier.
    """
    return min(last_date, loaded_on - ONE_DAY)


def allowed_days(last_date: datetime.date, loaded_on: datetime.date) -> Days:
    """Give the first and the last day that may be chosen for a file.

    The last one does not move with time: a file loaded on November 17 cannot know
    about December, however late the day is set.
    """
    return usual_day(last_date, loaded_on), loaded_on - ONE_DAY


# --- Known and missing days ----------------------------------------------------------


def known_days(files: Sequence[FileDays]) -> list[Days]:
    """Join the days of an account's files into stretches.

    Args:
        files: The files, in any order.

    Returns:
        The stretches, oldest first. Two of them always have a day between them that is
        in no file.
    """
    # A file whose rows are all from the day of loading ends before it starts: it covers
    # no complete day.
    covered = sorted(
        (file.first_date, file.runs_through)
        for file in files
        if file.runs_through is not None and file.runs_through >= file.first_date
    )
    stretches: list[Days] = []
    for first, last in covered:
        # "+ ONE_DAY": a file that starts the day after the other ends leaves no gap.
        if stretches and first <= stretches[-1][1] + ONE_DAY:
            start, end = stretches[-1]
            stretches[-1] = (start, max(end, last))
        else:
            stretches.append((first, last))
    return stretches


def missing_days(
    known: Sequence[Days], first: datetime.date, last: datetime.date
) -> list[Days]:
    """Find the days of a range that are in none of the known stretches.

    Args:
        known: From `known_days`, oldest first.
        first: The first day of the range.
        last: The last day of the range.

    Returns:
        The missing days as stretches, oldest first; empty when all days are known.
    """
    missing = []
    # `next_day` is the first day of the range that is not looked at yet.
    next_day = first
    for start, end in known:
        if end < next_day:
            continue
        if start > last:
            break
        if start > next_day:
            missing.append((next_day, start - ONE_DAY))
        next_day = end + ONE_DAY
    if next_day <= last:
        missing.append((next_day, last))
    return missing


def gap_before(known: Sequence[Days], first_date: datetime.date) -> Days | None:
    """Find the days between the files loaded so far and a new file.

    Args:
        known: The days known before the new file, from `known_days`.
        first_date: The new file's first day.

    Returns:
        The days that directly precede the new file and are in no file. None when there
        are none, or when nothing earlier is known (a first file or an older one).
    """
    earlier_ends = [end for start, end in known if start < first_date]
    if not earlier_ends:
        return None
    last_known = max(earlier_ends)
    if last_known >= first_date - ONE_DAY:
        return None
    return last_known + ONE_DAY, first_date - ONE_DAY


def gap_words(gap: Days, today: datetime.date) -> str:
    """Write the warning about days that are in no file.

    Args:
        gap: The first and last missing day.
        today: Today's date; a day of another year is written with its year.

    Returns:
        A sentence saying which days are missing and what to do about it.
    """
    return (
        f"{date_choices.short_range(*gap, today)} is in none of this account's files."
        " Load a file that starts earlier to close the gap."
    )


# --- Reading and storing -------------------------------------------------------


def _as_file(row: sqlite3.Row) -> FileDays:
    """Turn a stored row into a `FileDays`."""
    through = row["runs_through"]
    return FileDays(
        upload_id=row["upload_id"],
        file_name=row["file_name"],
        first_date=datetime.date.fromisoformat(row["first_date"]),
        last_date=datetime.date.fromisoformat(row["last_date"]),
        uploaded_at=row["uploaded_at"],
        runs_through=None if through is None else datetime.date.fromisoformat(through),
    )


def _is_investment_file(row: sqlite3.Row) -> bool:
    """Say whether a row of `uploads` is a file of a brokerage account."""
    export_format = row["export_format"]
    return export_format is not None and get_format(export_format).kind == (
        INVESTMENT_KIND
    )


def list_files(connection: sqlite3.Connection, account_id: int) -> list[FileDays]:
    """List the Schwab investment files loaded into an account.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        The files, the newest upload first. Empty for every other kind of account.
    """
    rows = connection.execute(_FILES_OF_ACCOUNT_SQL, (account_id,)).fetchall()
    return [_as_file(row) for row in rows if _is_investment_file(row)]


def read_file(connection: sqlite3.Connection, upload_id: int) -> FileDays | None:
    """Read one Schwab investment file, or None when there is no such file."""
    row = connection.execute(_ONE_FILE_SQL, (upload_id,)).fetchone()
    if row is None or not _is_investment_file(row):
        return None
    return _as_file(row)


def known_up_to(
    connection: sqlite3.Connection, account_id: int
) -> datetime.date | None:
    """Say how far an account's Schwab files reach.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        The last known day, or None when no file covers a complete day.
    """
    known = known_days(list_files(connection, account_id))
    return known[-1][1] if known else None


def known_up_to_of_file(
    connection: sqlite3.Connection, upload_id: int
) -> datetime.date | None:
    """Say how far the files of the account reach that one file belongs to."""
    row = connection.execute(_ONE_FILE_SQL, (upload_id,)).fetchone()
    return None if row is None else known_up_to(connection, row["account_id"])


def set_runs_through(
    connection: sqlite3.Connection,
    upload_id: int,
    day: datetime.date,
    today: datetime.date | None = None,
) -> None:
    """Store the day a file runs through.

    Args:
        connection: An open connection from `db.connect()`.
        upload_id: The file's row in `uploads`.
        day: The last day the file covers.
        today: Today's date, for the words of a refusal only.

    Raises:
        FileDayError: If there is no such Schwab investment file, or the day is not one
            of its allowed days. Nothing is stored then.
    """
    with db.write_transaction(connection):
        file = read_file(connection, upload_id)
        if file is None:
            raise FileDayError("This Schwab file is no longer there. Reload the page.")
        first, last = allowed_days(file.last_date, file.loaded_on)
        if not first <= day <= last:
            days = date_choices.short_range(first, last, today or datetime.date.today())
            # With one allowed day there is no range to choose from.
            words = days if first == last else f"a day from {days}"
            raise FileDayError(
                f"Choose {words}. The day the file was loaded may not be complete."
            )
        connection.execute(_SET_RUNS_THROUGH_SQL, (day.isoformat(), upload_id))
