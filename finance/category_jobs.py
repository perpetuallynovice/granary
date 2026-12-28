"""The two automatic category jobs, and the warnings when one goes wrong.

How it fits the app: after new rows arrive, two jobs fill in categories on their own:

1. the search for monthly charges (`finance/recurring.py`);
2. shop memory (`finance/shop_memory.py`).

`run_jobs` runs both. Everything that stores rows calls it: an upload, a bank sync, a
cash entry, and the button "Run shop memory again" on the Review page. The table
`category_job_runs` keeps how each job's last run ended, and `warnings` turns that
into the sentences the Dashboard, Review and Sync & upload pages show. So neither
job can stop without somebody noticing.

A job can go wrong in two ways:

- It *failed*: the last run ended in an error.
- It *stopped*: rows arrived or changed, and the job has not finished since. For an
  upload or a sync this compares upload numbers, not times, so a changed clock cannot
  hide it. A cash entry, an edit of one, or a row that comes back has no upload number,
  so `mark_jobs_due` leaves a note in the same write. Both also catch a failure that
  could not even be written down.

An error inside a job never undoes the rows that were just stored, and never stops the
other job. Its text is not kept, because it could hold something from a real row.
"""

import datetime
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from finance import db, recurring, shop_memory, sync_rows
from finance.sync import records as sync_records

# The job names stored in the database. They must match `schema.sql`.
MONTHLY_JOB = "monthly_charges"
SHOP_MEMORY_JOB = "shop_memory"

OUTCOME_DONE = "done"
OUTCOME_FAILED = "failed"

# How each job is named on the screen, and what to do about a problem.
JOB_LABELS = {
    SHOP_MEMORY_JOB: "Shop memory",
    MONTHLY_JOB: "The search for monthly charges",
}
WHAT_TO_DO = "Press 'Run shop memory again' on the Review page."


@dataclass(frozen=True)
class JobResults:
    """What one run of both jobs did.

    Attributes:
        remembered_count: How many rows shop memory filled in, or None if it failed.
        monthly_count: How many monthly charges were found, or None if that failed.
    """

    remembered_count: int | None
    monthly_count: int | None


@dataclass(frozen=True)
class JobRun:
    """The stored result of a job's last run.

    Attributes:
        failed: True when the last run ended in an error.
        finished_at: When the last run ended (ISO text from `db.timestamp`).
        row_count: How many rows the last good run remembered or found.
        last_good_upload_id: The newest upload the last good run had seen.
    """

    failed: bool
    finished_at: str
    row_count: int
    last_good_upload_id: int


def refresh_monthly_charges(connection: sqlite3.Connection) -> int:
    """Find the monthly charges again and replace the stored ones.

    Args:
        connection: An open connection, inside a write transaction.

    Returns:
        How many charges were found.
    """
    return recurring.store_series(connection, recurring.find_stored_series(connection))


def refresh_shop_memory(connection: sqlite3.Connection) -> int:
    """Work shop memory out again and replace what it stored before.

    Args:
        connection: An open connection, inside a write transaction.

    Returns:
        How many rows it filled in.
    """
    remembered = shop_memory.find_remembered(connection)
    shop_memory.store_remembered(connection, remembered)
    return len(remembered)


_RECORD_GOOD_RUN_SQL = (
    "INSERT OR REPLACE INTO category_job_runs"
    " (job, outcome, finished_at, row_count, last_good_upload_id)"
    " VALUES (?, ?, ?, ?, (SELECT COALESCE(MAX(upload_id), 0) FROM uploads))"
)
# After a failure the old count and the old "newest upload seen" stay as they were:
# the job has still not seen the rows that arrived since.
_RECORD_FAILED_RUN_SQL = (
    "INSERT INTO category_job_runs"
    " (job, outcome, finished_at, row_count, last_good_upload_id)"
    " VALUES (?, ?, ?, 0, 0)"
    " ON CONFLICT (job) DO UPDATE"
    " SET outcome = excluded.outcome, finished_at = excluded.finished_at"
)


def mark_jobs_due(connection: sqlite3.Connection) -> None:
    """Note that both jobs must look at a change that has no upload number.

    Args:
        connection: An open connection, inside the same write transaction as the
            change. So the row and the note are stored together or not at all, and
            closing the app right afterwards cannot lose the note.
    """
    for job in JOB_LABELS:
        connection.execute(
            "INSERT OR IGNORE INTO category_jobs_due (job) VALUES (?)", (job,)
        )


_NEWEST_UPLOAD_SQL = (
    "SELECT COALESCE(MAX(upload_id), 0) AS newest FROM uploads WHERE rows_added > 0"
)
_NEWEST_UPLOAD_BEFORE_SYNC_SQL = (
    "SELECT COALESCE(MAX(upload_id), 0) AS newest FROM uploads"
    " WHERE rows_added > 0 AND (method = ? OR uploaded_at < ?)"
)


def record_good_run(
    connection: sqlite3.Connection,
    job: str,
    row_count: int,
    now: datetime.datetime | None,
) -> None:
    """Note that a job finished well, and the newest upload it has now seen.

    Args:
        connection: An open connection, inside the same write transaction as the job's
            own work, so the note can never say more than was done.
        job: `MONTHLY_JOB` or `SHOP_MEMORY_JOB`.
        row_count: How many rows it remembered or found.
        now: The time to record, or None for the current time.
    """
    connection.execute(
        _RECORD_GOOD_RUN_SQL, (job, OUTCOME_DONE, db.timestamp(now), row_count)
    )
    # The job has now seen every stored row, so nothing is left for it to look at.
    connection.execute("DELETE FROM category_jobs_due WHERE job = ?", (job,))


def _record_failed_run(
    connection: sqlite3.Connection, job: str, now: datetime.datetime | None
) -> None:
    """Note that a job failed. Nothing about the error itself is kept.

    Args:
        connection: An open connection from `db.connect()`.
        job: `MONTHLY_JOB` or `SHOP_MEMORY_JOB`.
        now: The time to record, or None for the current time.
    """
    try:
        with db.write_transaction(connection):
            connection.execute(
                _RECORD_FAILED_RUN_SQL, (job, OUTCOME_FAILED, db.timestamp(now))
            )
    except sqlite3.Error:
        # The database may be what is in trouble (busy, or the disk is full). The
        # rows are stored and must stay reported as stored, so this is let go.
        # `warnings` still notices: the job has not seen the newest upload, or its
        # name is still in `category_jobs_due`.
        pass


def _run_job(
    connection: sqlite3.Connection,
    job: str,
    step: Callable[[sqlite3.Connection], int],
    now: datetime.datetime | None,
) -> int | None:
    """Run one job in one all-or-nothing write, and record how it ended.

    Args:
        connection: An open connection from `db.connect()`.
        job: `MONTHLY_JOB` or `SHOP_MEMORY_JOB`.
        step: The function that does the job's work and returns its count.
        now: The time to record, or None for the current time.

    Returns:
        The job's count, or None when it failed (its old results are still there).
    """
    try:
        with db.write_transaction(connection):
            row_count = step(connection)
            record_good_run(connection, job, row_count, now)
    except Exception:
        # Any error at all is caught on purpose, not only the expected kinds: a
        # fault in this job must not hide the rows just stored or stop the other job.
        _record_failed_run(connection, job, now)
        return None
    return row_count


def run_jobs(
    connection: sqlite3.Connection, now: datetime.datetime | None = None
) -> JobResults:
    """Run both category jobs over every stored row.

    Args:
        connection: An open connection from `db.connect()`, NOT inside a write
            transaction (each job opens its own).
        now: The time to record, or None for the current time.

    Returns:
        What each job did. An error in a job is recorded, never raised.
    """
    # Monthly charges first: shop memory outranks them in the view, so the order does
    # not change any category, but it keeps the order the app has always had.
    monthly_count = _run_job(connection, MONTHLY_JOB, refresh_monthly_charges, now)
    remembered_count = _run_job(connection, SHOP_MEMORY_JOB, refresh_shop_memory, now)
    return JobResults(remembered_count=remembered_count, monthly_count=monthly_count)


def last_run(connection: sqlite3.Connection, job: str) -> JobRun | None:
    """Read how a job's last run ended.

    Args:
        connection: An open connection from `db.connect()`.
        job: `MONTHLY_JOB` or `SHOP_MEMORY_JOB`.

    Returns:
        The last run, or None when the job has never run.
    """
    row = connection.execute(
        "SELECT outcome, finished_at, row_count, last_good_upload_id"
        " FROM category_job_runs WHERE job = ?",
        (job,),
    ).fetchone()
    if row is None:
        return None
    return JobRun(
        failed=row["outcome"] == OUTCOME_FAILED,
        finished_at=row["finished_at"],
        row_count=row["row_count"],
        last_good_upload_id=row["last_good_upload_id"],
    )


def _newest_upload_with_rows(
    connection: sqlite3.Connection, now: datetime.datetime | None
) -> int:
    """Find the newest upload or sync whose rows the jobs should have seen by now.

    Args:
        connection: An open connection from `db.connect()`.
        now: The time to compare a running sync with, or None for the current time.

    Returns:
        Its number, or 0 when there is none. Uploads that added nothing do not
        count, because they leave the jobs nothing to do.
    """
    # A running sync stores its rows first and runs the jobs a moment later. A page
    # opened in between must not say that they stopped, so the rows of that sync (and
    # only those) are left out until it has finished.
    sync_start = sync_records.running_sync_start(connection, now)
    if sync_start is None:
        row = connection.execute(_NEWEST_UPLOAD_SQL).fetchone()
        return row["newest"]

    # An upload's time is stored as local time without an offset; the lock's is in UTC.
    local_start = db.timestamp(sync_start.astimezone().replace(tzinfo=None))
    row = connection.execute(
        _NEWEST_UPLOAD_BEFORE_SYNC_SQL, (sync_rows.METHOD_CSV, local_start)
    ).fetchone()
    return row["newest"]


def _has_stopped(
    connection: sqlite3.Connection, job: str, run: JobRun | None, newest_upload: int
) -> bool:
    """Say whether rows arrived or changed that a job has not looked at.

    Args:
        connection: An open connection from `db.connect()`.
        job: `MONTHLY_JOB` or `SHOP_MEMORY_JOB`.
        run: The job's last run, or None when it has never run.
        newest_upload: The newest upload that added rows (0 for none).

    Returns:
        True when the job still has something to look at.
    """
    seen_upload = 0 if run is None else run.last_good_upload_id
    if newest_upload > seen_upload:
        return True
    due = connection.execute(
        "SELECT 1 FROM category_jobs_due WHERE job = ?", (job,)
    ).fetchone()
    return due is not None


def warnings(
    connection: sqlite3.Connection, now: datetime.datetime | None = None
) -> list[str]:
    """Say which jobs have failed or stopped, and what to do about it.

    Args:
        connection: An open connection from `db.connect()`.
        now: The time to compare a running sync with, or None for the current time.

    Returns:
        One sentence pair per job in trouble; an empty list when all is well.
    """
    newest_upload = _newest_upload_with_rows(connection, now)
    sentences = []
    for job, label in JOB_LABELS.items():
        run = last_run(connection, job)
        if run is not None and run.failed:
            sentences.append(f"{label} failed the last time it ran. {WHAT_TO_DO}")
            continue
        if _has_stopped(connection, job, run, newest_upload):
            sentences.append(
                f"{label} has not run since the newest rows arrived. {WHAT_TO_DO}"
            )
    return sentences
