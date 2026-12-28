"""What is waiting for a person, for the menu's counts, dot and "Synced" text.

The menu shows a number beside Review and Duplicates, a yellow dot beside
Sync & upload when a warning is showing there, and the day of the last sync
that worked. All of it is worked out each time it is asked for and nothing is
stored, so it can never go stale.

This module only READS. It counts nothing itself where another module already
does: the numbers here are the same ones the pages show.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import duplicates, queries
from finance.sync import problems

# The newest moment at which any account's sync worked. `outcome = 'done'`
# leaves out accounts that were skipped or stopped. The times are UTC text in
# one format, so the largest text is the latest time.
_LAST_SYNC_SQL = (
    "SELECT MAX(s.started_at) FROM sync_runs AS s"
    " JOIN sync_run_accounts AS r ON r.run_id = s.run_id"
    " WHERE r.outcome = 'done'"
)


@dataclass(frozen=True)
class Attention:
    """What the menu has to point out.

    Attributes:
        review_count: Rows waiting for a category decision.
        duplicate_count: Possible duplicates waiting for a look.
        data_needs_you: True when the Sync & upload page's yellow box has at
            least one line.
        last_sync_day: The local date of the last sync that worked for at
            least one account, or None if there is none.
    """

    review_count: int
    duplicate_count: int
    data_needs_you: bool
    last_sync_day: datetime.date | None


def _last_sync_day(connection: sqlite3.Connection) -> datetime.date | None:
    """Find the local date of the last sync that worked.

    Args:
        connection: An open connection.

    Returns:
        The date on this computer's clock, or None.
    """
    started_at = connection.execute(_LAST_SYNC_SQL).fetchone()[0]
    if started_at is None:
        return None
    # `astimezone()` turns the stored UTC time into this computer's time, so a
    # late-evening sync is not dated tomorrow.
    return datetime.datetime.fromisoformat(started_at).astimezone().date()


def read(
    connection: sqlite3.Connection,
    daily_job_installed: bool,
    now: datetime.datetime | None = None,
) -> Attention:
    """Read everything the menu points out.

    Args:
        connection: An open connection from `db.connect()`.
        daily_job_installed: Whether the daily job file exists.
        now: The current time (tests pass a fixed one).

    Returns:
        The counts, the warning flag and the last sync day.
    """
    moment = now if now is not None else datetime.datetime.now().astimezone()
    # The same list as the yellow box, so the dot and the box cannot differ.
    needs_you = bool(problems.list_problems(connection, daily_job_installed, moment))
    return Attention(
        review_count=queries.count_review_rows(connection),
        duplicate_count=duplicates.count_waiting(connection),
        data_needs_you=needs_you,
        last_sync_day=_last_sync_day(connection),
    )
