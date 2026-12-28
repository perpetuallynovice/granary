"""What the sync records say, for the Data Management pages.

This module only READS. It holds the queries behind the yellow box that are not
simply "how did the newest attempt end": days a service could not reach, rows
refused for a missing reference, the daily job going quiet and the exchange
rates not updating (`finance/sync/problems.py` turns them into lines). It also
counts the last sync's requests and writes the few lines still shown right after
the Sync button.

Times in the records are UTC text; everything here is shown in local time.
"""

import datetime
import json
import sqlite3

from finance import sync_rows
from finance.sync import reasons, runner

# The daily job is expected to run about once a day; this much silence while
# the job is installed means something is stopping it (macOS, usually).
DAILY_WARNING_HOURS = 36

DAILY_JOB_HELP = "macOS may be blocking it; see 'Daily job' in docs/SETUP.md."

# The requests of the newest run that sent any.
_REQUESTS_SQL = (
    "SELECT service, COUNT(*) AS request_count FROM sync_requests"
    " WHERE run_id = (SELECT MAX(run_id) FROM sync_requests)"
    " GROUP BY service ORDER BY service"
)

# For each linked account, its newest result that left a gap, unless a CSV has
# been uploaded since (a newer upload has a higher id). Later syncs without a
# gap of their own do not clear it: the missing days are still missing.
_GAPS_SQL = (
    "SELECT a.account_id, a.name AS account_name, r.service, r.needs_csv_before"
    " FROM sync_run_accounts AS r"
    " JOIN accounts AS a ON a.account_id = r.account_id"
    " JOIN account_links AS l ON l.account_id = r.account_id"
    " WHERE r.result_id = (SELECT MAX(result_id) FROM sync_run_accounts"
    "     WHERE account_id = r.account_id AND needs_csv_before IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM uploads AS u"
    "     WHERE u.account_id = r.account_id AND u.method = 'csv'"
    "     AND u.upload_id > r.upload_id)"
    " ORDER BY a.owner, a.name"
)
SIGN_REASONS = (reasons.REASON_SIGN_MISMATCH, reasons.REASON_SIGN_UNCHECKED)

# Linked accounts whose rows were refused for a missing lasting reference. Only
# a sync that READ the rows ends this: one that worked, or one whose rows were
# readable but still wait for the sign check. A bank that just could not be
# reached says nothing about the references, so the warning stays.
_ROWS_REFUSED_SQL = (
    "SELECT a.account_id, a.name AS account_name FROM sync_run_accounts AS r"
    " JOIN accounts AS a ON a.account_id = r.account_id"
    " JOIN account_links AS l ON l.account_id = r.account_id"
    "     AND l.service = r.service AND r.recorded_at >= l.linked_at"
    " WHERE r.result_id = (SELECT MAX(result_id) FROM sync_run_accounts"
    "     WHERE account_id = r.account_id AND service = r.service"
    "     AND (outcome = 'done' OR reason IN (SELECT value FROM json_each(?))))"
    " AND r.reason = ?"
    " ORDER BY a.owner, a.name"
)
ROWS_REFUSED_TEXT = (
    "{account}: the bank sent booked rows without a lasting reference number, so"
    " this account's rows were refused. Without that number the same purchase"
    " could be counted twice. Keep uploading its CSV."
)
# The newest finished run that synced something, with its rate fetch. A run with
# no fetch record at all counts as failed: the fetch always leaves one unless
# something went badly wrong. Runs from before the first record are left out,
# because syncs did not fetch rates in the beginning.
_LATEST_RATE_FETCH_SQL = (
    "SELECT COALESCE(f.failed, 1) AS failed,"
    " COALESCE(f.failed_currencies, '') AS failed_currencies"
    " FROM sync_runs AS s LEFT JOIN rate_fetches AS f ON f.run_id = s.run_id"
    " WHERE s.status = 'finished'"
    " AND s.run_id >= (SELECT MIN(run_id) FROM rate_fetches)"
    " AND EXISTS (SELECT 1 FROM sync_run_accounts AS r"
    "     WHERE r.run_id = s.run_id AND r.outcome <> 'skipped')"
    " ORDER BY s.run_id DESC LIMIT 1"
)

_LATEST_DAILY_SQL = (
    "SELECT started_at FROM sync_runs WHERE started_by = 'daily'"
    " ORDER BY run_id DESC LIMIT 1"
)


def gap_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """List the linked accounts with days a service could not reach.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Rows with `account_id`, `account_name`, `service` and
        `needs_csv_before`. A CSV uploaded since the gap was noted removes it.
    """
    return connection.execute(_GAPS_SQL).fetchall()


def rows_refused_accounts(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """List the linked accounts whose rows lack the bank's lasting reference.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Rows with `account_id` and `account_name`.
    """
    no_reference = reasons.REASON_NO_LASTING_REFERENCE
    reasons_after_reading = json.dumps([no_reference, *SIGN_REASONS])
    return connection.execute(
        _ROWS_REFUSED_SQL, (reasons_after_reading, no_reference)
    ).fetchall()


def daily_warning(
    connection: sqlite3.Connection, daily_job_installed: bool, now: datetime.datetime
) -> str | None:
    """Say so when the installed daily job has not recorded a run lately.

    Args:
        connection: An open connection from `db.connect()`.
        daily_job_installed: Whether the job file exists.
        now: The current time.

    Returns:
        A warning sentence, or None (also None when the job is not installed).
    """
    if not daily_job_installed:
        return None
    row = connection.execute(_LATEST_DAILY_SQL).fetchone()
    if row is None:
        return f"The daily sync has never run. {DAILY_JOB_HELP}"

    last_run = datetime.datetime.fromisoformat(row["started_at"])
    silence = now.astimezone() - last_run
    if silence <= datetime.timedelta(hours=DAILY_WARNING_HOURS):
        return None
    shown_date = last_run.astimezone().strftime("%d %b %Y")
    return f"The daily sync has not run since {shown_date}. {DAILY_JOB_HELP}"


def rate_warning(connection: sqlite3.Connection) -> str | None:
    """Say so when the exchange-rate fetch after the last sync failed.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A warning sentence, or None when the fetch after the last sync worked
        (or there has not been one).
    """
    row = connection.execute(_LATEST_RATE_FETCH_SQL).fetchone()
    if row is None or not row["failed"]:
        return None
    codes = row["failed_currencies"].replace(",", ", ")
    which = f" ({codes})" if codes else ""
    return (
        f"Exchange rates could not be updated after the last sync{which}."
        " Amounts with no rate show as missing. The next sync tries again."
    )


def requests_in_last_run(connection: sqlite3.Connection) -> dict[str, int]:
    """Count the newest sync's requests per service.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Service word -> number of requests; empty when no sync has sent any.
    """
    return {
        row["service"]: row["request_count"]
        for row in connection.execute(_REQUESTS_SQL).fetchall()
    }


def count_left_out(report: runner.SyncReport) -> int:
    """Count the rows a sync left out because they look like deleted ones.

    Args:
        report: What `run_sync` returned.

    Returns:
        The number for all accounts together.
    """
    loads = [result.load_result for result in report.results]
    return sum(load.left_out_as_deleted for load in loads if load is not None)


def describe_report(report: runner.SyncReport) -> list[str]:
    """Write the lines still shown right after a Sync button press.

    The page's headline, yellow box and account list say how the sync went.
    Only two things are not there: that another sync was already running, and a
    load's warning about days that may be missing.

    Args:
        report: What `run_sync` returned.

    Returns:
        The lines; usually none.
    """
    if report.already_running is not None:
        holder = report.already_running
        label = reasons.STARTED_BY_LABELS[holder.started_by]
        return [
            f"A sync is already running (started by {label},"
            f" {reasons.format_local(holder.locked_at)})."
        ]
    lines = []
    for result in report.results:
        loaded = result.load_result
        if loaded is not None and loaded.gap_warning:
            service = sync_rows.METHOD_LABELS[result.service]
            lines.append(f"{result.account_name} ({service}): {loaded.gap_warning}")
    return lines
