"""Run records, the one-sync-at-a-time lock, and the request counts.

Everything a sync leaves behind in the database goes through this module:

* `sync_runs`: one row per sync, whatever started it.
* `sync_run_accounts`: how each linked account ended (done, skipped, stopped).
* `sync_requests`: one row per request sent to a service, written BEFORE the
  request goes out, so the count of "requests in the last 24 hours" can only
  be too high, never too low. Each request has a *purpose*: a sync's own
  request belongs to its run; Connect, the account list, the month check and
  saving a sample belong to no run, but still count against the daily limit.
* `sync_lock`: at most one row, the sync running now. The app and the daily
  job are separate programs, so the lock lives in the database where both can
  see it.

Note: this is a different module from `finance/records.py` (accounts and
transactions). Import it as `from finance.sync import records`.

Times are stored in UTC with their offset, written by `sync_time`. All such
text has the same shape, so "newer than" comparisons work on the text itself
and stay right when the Mac's time zone changes. A beginner's note: UTC is
the world's shared reference time; `+00:00` at the end says "no offset".
"""

import datetime
import json
import sqlite3
from dataclasses import dataclass

from finance import db
from finance.sync import reasons

# A lock older than this is assumed to belong to a program that was killed.
ABANDONED_LOCK_MINUTES = 15

# The window for "requests in the last day".
REQUEST_WINDOW_HOURS = 24

# Why a request was sent. These words must equal the CHECK list of
# `sync_requests.purpose` in `schema.sql` (a test checks). Only a sync's
# request belongs to a run; every purpose counts against the daily limit.
PURPOSE_SYNC = "sync"
PURPOSE_CONNECT = "connect"
PURPOSE_ACCOUNT_LIST = "account_list"
PURPOSE_MONTH_CHECK = "month_check"
PURPOSE_SAMPLE = "sample"
PURPOSES = (
    PURPOSE_SYNC,
    PURPOSE_CONNECT,
    PURPOSE_ACCOUNT_LIST,
    PURPOSE_MONTH_CHECK,
    PURPOSE_SAMPLE,
)

_SELECT_LOCK_SQL = (
    "SELECT run_id, started_by, locked_at FROM sync_lock WHERE lock_id = 1"
)
_ABANDON_RUN_SQL = "UPDATE sync_runs SET status = 'abandoned' WHERE run_id = ?"
_DELETE_LOCK_SQL = "DELETE FROM sync_lock WHERE lock_id = 1"
_DELETE_LOCK_OF_RUN_SQL = "DELETE FROM sync_lock WHERE run_id = ?"
_INSERT_RUN_SQL = (
    "INSERT INTO sync_runs (started_by, started_at, status) VALUES (?, ?, 'running')"
)
_INSERT_LOCK_SQL = (
    "INSERT INTO sync_lock (lock_id, run_id, started_by, locked_at) VALUES (1, ?, ?, ?)"
)
_FINISH_RUN_SQL = (
    "UPDATE sync_runs SET finished_at = ?, status = 'finished' WHERE run_id = ?"
)
_INSERT_RESULT_SQL = (
    "INSERT INTO sync_run_accounts (run_id, account_id, service, outcome, reason,"
    " upload_id, try_again_after, needs_csv_before, rows_offered, recorded_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_REQUEST_SQL = (
    "INSERT INTO sync_requests (run_id, service, purpose, sent_at) VALUES (?, ?, ?, ?)"
)
_INSERT_RATE_FETCH_SQL = (
    "INSERT INTO rate_fetches (run_id, finished_at, rates_stored, failed,"
    " failed_currencies) VALUES (?, ?, ?, ?, ?)"
)
_REQUESTS_SINCE_SQL = (
    "SELECT sent_at FROM sync_requests WHERE service = ? AND sent_at > ?"
    " ORDER BY sent_at"
)
_LAST_DONE_SQL = (
    "SELECT recorded_at FROM sync_run_accounts"
    " WHERE account_id = ? AND outcome = 'done' ORDER BY recorded_at DESC LIMIT 1"
)

# The newest result of an account for which its bank may have been asked. The
# reasons come as one JSON list, because a list of values cannot be a single
# `?`; `json_each` turns it back into rows. A `done` result has no reason, so it
# matches none of them and counts.
_LAST_ASKED_SQL = (
    "SELECT recorded_at FROM sync_run_accounts AS r"
    " WHERE r.account_id = ? AND r.service = ? AND r.outcome <> 'skipped'"
    " AND NOT EXISTS (SELECT 1 FROM json_each(?) AS quiet"
    "     WHERE quiet.value = r.reason)"
    " ORDER BY r.recorded_at DESC LIMIT 1"
)


@dataclass(frozen=True)
class LockHolder:
    """The sync that holds the lock now.

    Attributes:
        started_by: `button`, `startup` or `daily`.
        locked_at: When it started, as stored (UTC text).
    """

    started_by: str
    locked_at: str


def _as_datetime(now: datetime.datetime | None) -> datetime.datetime:
    """Give a time with a time zone, filling in "now" when none was passed.

    Args:
        now: A time, or None for the current time.

    Returns:
        An aware datetime (a naive one is read as this Mac's local time).
    """
    moment = now if now is not None else datetime.datetime.now()
    return moment.astimezone()


def sync_time(now: datetime.datetime | None = None) -> str:
    """Write a time the way the sync tables store it: UTC, to the second.

    Args:
        now: The time to write, or None for the current time.

    Returns:
        Text such as `2026-12-16T05:30:00+00:00`.
    """
    utc_moment = _as_datetime(now).astimezone(datetime.UTC)
    return utc_moment.isoformat(timespec="seconds")


def _lock_is_stale(locked_at: str, now: datetime.datetime) -> bool:
    """Say whether a lock is old enough to be left over from a killed program.

    Args:
        locked_at: The stored lock time.
        now: The current time.

    Returns:
        True when the lock is MORE than `ABANDONED_LOCK_MINUTES` old (exactly
        that old still counts as fresh).
    """
    age = _as_datetime(now) - datetime.datetime.fromisoformat(locked_at)
    return age > datetime.timedelta(minutes=ABANDONED_LOCK_MINUTES)


def running_sync_start(
    connection: sqlite3.Connection, now: datetime.datetime | None = None
) -> datetime.datetime | None:
    """Say when the sync that is running at this moment began.

    Args:
        connection: An open connection from `db.connect()`.
        now: The time to compare with, or None for the current time.

    Returns:
        Its start (in UTC), or None when no sync runs. A lock left over from a killed
        program is not counted.
    """
    lock_row = connection.execute(_SELECT_LOCK_SQL).fetchone()
    if lock_row is None or _lock_is_stale(lock_row["locked_at"], _as_datetime(now)):
        return None
    return datetime.datetime.fromisoformat(lock_row["locked_at"])


def start_run(
    connection: sqlite3.Connection, started_by: str, now: datetime.datetime
) -> int | LockHolder:
    """Take the lock and open a new run, unless a fresh sync already holds it.

    All of it happens in one write transaction. `BEGIN IMMEDIATE` (what
    `db.write_transaction` starts) lets only one program write at a time, so
    two programs asking together are lined up: the second one sees the first
    one's lock.

    Args:
        connection: An open connection from `db.connect()`.
        started_by: `button`, `startup` or `daily`.
        now: The current time.

    Returns:
        The new run's id, or the `LockHolder` when a fresh sync is running
        (nothing is written then). A stale lock is taken over: its run is
        marked `abandoned`.
    """
    stamp = sync_time(now)
    with db.write_transaction(connection):
        lock_row = connection.execute(_SELECT_LOCK_SQL).fetchone()
        if lock_row is not None and not _lock_is_stale(lock_row["locked_at"], now):
            return LockHolder(lock_row["started_by"], lock_row["locked_at"])

        # No lock, or a stale one: clear the old one, then take it.
        if lock_row is not None:
            connection.execute(_ABANDON_RUN_SQL, (lock_row["run_id"],))
            connection.execute(_DELETE_LOCK_SQL)
        run_id = connection.execute(_INSERT_RUN_SQL, (started_by, stamp)).lastrowid
        connection.execute(_INSERT_LOCK_SQL, (run_id, started_by, stamp))
    return int(run_id)


def finish_run(
    connection: sqlite3.Connection, run_id: int, now: datetime.datetime
) -> None:
    """Mark a run finished and give the lock back.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run to finish.
        now: The current time.
    """
    with db.write_transaction(connection):
        connection.execute(_FINISH_RUN_SQL, (sync_time(now), run_id))
        # Only this run's own lock is removed: if it was taken over after being
        # abandoned, the new owner's lock must stay.
        connection.execute(_DELETE_LOCK_OF_RUN_SQL, (run_id,))


def _check_result_combination(
    outcome: str, reason: str | None, upload_id: int | None
) -> None:
    """Refuse a result the table's CHECK would refuse, with a plain message.

    Args:
        outcome: `done`, `skipped` or `stopped`.
        reason: A reason code or None.
        upload_id: The upload a `done` result points at, or None.

    Raises:
        ValueError: For an unknown outcome or reason, or a combination that
            does not fit (done needs an upload and no reason; the others need
            a reason and no upload).
    """
    if outcome not in (
        reasons.OUTCOME_DONE,
        reasons.OUTCOME_SKIPPED,
        reasons.OUTCOME_STOPPED,
    ):
        raise ValueError(f"unknown sync outcome: {outcome!r}")
    if reason is not None and reason not in reasons.REASON_TEXT:
        raise ValueError(f"unknown sync reason: {reason!r}")

    if outcome == reasons.OUTCOME_DONE:
        if upload_id is None or reason is not None:
            raise ValueError("a done result needs an upload and no reason")
        return
    if reason is None or upload_id is not None:
        raise ValueError("a skipped or stopped result needs a reason and no upload")


def record_result(
    connection: sqlite3.Connection,
    run_id: int,
    account_id: int,
    service: str,
    outcome: str,
    reason: str | None = None,
    upload_id: int | None = None,
    try_again_after: str | None = None,
    now: datetime.datetime | None = None,
    needs_csv_before: str | None = None,
    rows_offered: int | None = None,
) -> None:
    """Record how one account ended in a run.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        account_id: The account.
        service: The sync service (a key of `sync_rows.SYNC_METHODS`).
        outcome: `done`, `skipped` or `stopped`.
        reason: A key of `reasons.REASON_TEXT` (required unless done).
        upload_id: The upload a done account created.
        try_again_after: A stored UTC time, for `request_limit_reached`.
        now: When this was recorded; defaults to the current time.
        needs_csv_before: An ISO date, only on a `done` result: rows before
            it could not be synced (the service does not reach back that far)
            and need a CSV upload.
        rows_offered: How many posted, non-zero rows the service sent, or None
            when no rows were read.

    Raises:
        ValueError: If the outcome, reason and upload do not fit together, or
            `needs_csv_before` is given on a result that is not `done`
            (checked before the database is touched).
    """
    _check_result_combination(outcome, reason, upload_id)
    if needs_csv_before is not None and outcome != reasons.OUTCOME_DONE:
        raise ValueError("only a done result can say rows need a CSV")
    with db.write_transaction(connection):
        connection.execute(
            _INSERT_RESULT_SQL,
            (
                run_id,
                account_id,
                service,
                outcome,
                reason,
                upload_id,
                try_again_after,
                needs_csv_before,
                rows_offered,
                sync_time(now),
            ),
        )


def record_rate_fetch(
    connection: sqlite3.Connection,
    run_id: int,
    now: datetime.datetime,
    rates_stored: int,
    failed_currencies: list[str],
    failed: bool,
) -> None:
    """Record how the exchange-rate fetch after a sync went.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The sync run it followed.
        now: The time to record.
        rates_stored: How many new rates were stored.
        failed_currencies: The codes whose request failed.
        failed: True when anything went wrong, also when no code can be named.
    """
    with db.write_transaction(connection):
        connection.execute(
            _INSERT_RATE_FETCH_SQL,
            (
                run_id,
                sync_time(now),
                rates_stored,
                1 if failed else 0,
                ",".join(failed_currencies),
            ),
        )


def _check_request_purpose(run_id: int | None, purpose: str) -> None:
    """Refuse a purpose and run the table's CHECK would refuse, with a plain message.

    Args:
        run_id: The run, or None for a request outside a sync.
        purpose: One of `PURPOSES`.

    Raises:
        ValueError: For an unknown purpose, a sync request with no run, or a
            request of another purpose that names a run.
    """
    if purpose not in PURPOSES:
        raise ValueError(f"unknown request purpose: {purpose!r}")
    if purpose == PURPOSE_SYNC and run_id is None:
        raise ValueError("a sync's request must belong to its run")
    if purpose != PURPOSE_SYNC and run_id is not None:
        raise ValueError("only a sync's request belongs to a run")


def record_request(
    connection: sqlite3.Connection,
    run_id: int | None,
    service: str,
    now: datetime.datetime,
    purpose: str = PURPOSE_SYNC,
) -> None:
    """Record one request to a service, in its own short transaction.

    It is committed before the request goes out, so even a program killed
    mid-request has counted it.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run, or None for a request outside a sync.
        service: The sync service.
        now: The current time.
        purpose: Why the request is sent, one of `PURPOSES`. Only
            `PURPOSE_SYNC` has a run.

    Raises:
        ValueError: If the purpose and run do not fit together (checked
            before the database is touched).
    """
    _check_request_purpose(run_id, purpose)
    with db.write_transaction(connection):
        connection.execute(
            _INSERT_REQUEST_SQL, (run_id, service, purpose, sync_time(now))
        )


def requests_in_last_day(
    connection: sqlite3.Connection, service: str, now: datetime.datetime
) -> list[str]:
    """List a service's requests from the last 24 hours, whatever their purpose.

    Args:
        connection: An open connection from `db.connect()`.
        service: The sync service.
        now: The current time.

    Returns:
        The stored send times, oldest first. A request exactly 24 hours old no
        longer counts.
    """
    window_start = _as_datetime(now) - datetime.timedelta(hours=REQUEST_WINDOW_HOURS)
    rows = connection.execute(
        _REQUESTS_SINCE_SQL, (service, sync_time(window_start))
    ).fetchall()
    return [row["sent_at"] for row in rows]


def last_done_at(
    connection: sqlite3.Connection, account_id: int
) -> datetime.datetime | None:
    """Find when an account last finished a sync.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        The time of its newest `done` result, or None. Skipped and stopped
        results do not count.
    """
    row = connection.execute(_LAST_DONE_SQL, (account_id,)).fetchone()
    if row is None:
        return None
    return datetime.datetime.fromisoformat(row["recorded_at"])


def last_asked_at(
    connection: sqlite3.Connection,
    account_id: int,
    service: str,
    quiet_reasons: tuple[str, ...],
) -> datetime.datetime | None:
    """Find when an account's bank was last asked by a sync.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        service: The service word.
        quiet_reasons: Reason codes of results where nothing reached the bank.

    Returns:
        The time of its newest result that was neither skipped nor stopped for
        one of those reasons, or None.
    """
    row = connection.execute(
        _LAST_ASKED_SQL, (account_id, service, json.dumps(quiet_reasons))
    ).fetchone()
    if row is None:
        return None
    return datetime.datetime.fromisoformat(row["recorded_at"])
