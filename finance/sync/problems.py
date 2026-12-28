"""The yellow box's list: everything about bank syncing that needs a person.

How it fits the app: Sync & upload shows these as one line and one button each,
the account list marks the accounts they are about, and the side bar shows its
yellow dot exactly when the list is not empty (`finance/attention.py`). All
three read `list_problems`, so they cannot disagree.

This module only READS. Nothing is stored: each problem is worked out from the
sync records every time, so it goes away by itself once its cause is gone.

The rule that matters most: a failed account or job must never be
missing from this list, because an empty list reads "Up to date". So:

* A *skipped* result (an account left out on purpose) says nothing, and must not
  hide what went wrong the time before. We always look at the newest result that
  was NOT a skip.
* Two problems are folded into one line only when they have the same cause.
* The one thing that is not a failure: an account still waiting for enough
  transactions to have its signs checked.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import category_jobs, db, sync_rows, web
from finance.sync import (
    consents,
    enable_banking,
    links,
    reasons,
    records,
    sign_check,
    snapshots,
    status,
)

# What the one button of a line does. None means the line has no button.
ACTION_UPLOAD_CSV = "upload_csv"
ACTION_RENEW = "renew"
ACTION_CONNECTIONS = "connections"
ACTION_SYNC = "sync"

# Stops that only a person can fix, on the Connections page. Every other stop may
# simply work the next time, so its button is "Sync now".
CONNECTIONS_REASONS = (
    reasons.REASON_NOT_SET_UP,
    reasons.REASON_UNSAFE_SECRET,
    reasons.REASON_ACCESS_TURNED_OFF,
    web.KIND_REFUSED,
    reasons.REASON_BAD_KEY,
    reasons.REASON_BANK_LOGIN_NEEDED,
    reasons.REASON_SUBSCRIPTION_NEEDS_ATTENTION,
    reasons.REASON_ACCOUNT_NOT_IN_REPLY,
    reasons.REASON_CONSENT_EXPIRED,
)

# Stops that happen after the balance was already saved. A missing balance then
# has a cause of its own and keeps its own line.
BALANCE_SAVED_ANYWAY = (
    reasons.REASON_SIGN_UNCHECKED,
    reasons.REASON_HISTORY_TOO_SHORT,
    reasons.REASON_NO_LASTING_REFERENCE,
    reasons.REASON_STOPPED_PART_WAY,
)

NEVER_FINISHED_TEXT = "The last sync never finished."
STALE_PERMISSION_TEXT = (
    "{account}: the last sync found no bank permission. It has one now; sync again."
)

# Each linked account with its newest result, on its current service, that was not
# a skip. `LEFT JOIN` keeps an account that has no result yet (its result columns
# are then empty).
_NEWEST_ATTEMPTS_SQL = (
    "SELECT a.account_id, a.name AS account_name, l.service, l.service_account_id,"
    " l.sign_status, r.outcome, r.reason, r.try_again_after, r.rows_offered,"
    " r.recorded_at"
    " FROM account_links AS l"
    " JOIN accounts AS a ON a.account_id = l.account_id"
    " LEFT JOIN sync_run_accounts AS r ON r.result_id = (SELECT MAX(result_id)"
    "     FROM sync_run_accounts WHERE account_id = l.account_id"
    "     AND service = l.service AND outcome <> 'skipped'"
    "     AND recorded_at >= l.linked_at)"
    " ORDER BY a.owner, a.name"
)
_CSV_SINCE_SQL = (
    "SELECT 1 FROM uploads WHERE account_id = ? AND method = ? AND uploaded_at > ?"
)
# The two newest runs that say something: a run that did not finish, or one that
# asked at least one account. A finished run that only skipped accounts is left
# out, so it cannot hide an earlier run that never finished.
_NEWEST_RUNS_SQL = (
    "SELECT s.run_id, s.status FROM sync_runs AS s"
    " WHERE s.status <> 'finished'"
    "     OR EXISTS (SELECT 1 FROM sync_run_accounts AS r"
    "         WHERE r.run_id = s.run_id AND r.outcome <> 'skipped')"
    " ORDER BY s.run_id DESC LIMIT 2"
)

# Linked accounts a run holds no result for, though they were linked before it.
_MISSED_BY_RUN_SQL = (
    "SELECT l.account_id FROM account_links AS l"
    " JOIN sync_runs AS s ON s.run_id = ? AND l.linked_at <= s.started_at"
    " WHERE l.account_id NOT IN"
    "     (SELECT account_id FROM sync_run_accounts WHERE run_id = s.run_id)"
    " ORDER BY l.account_id"
)


@dataclass(frozen=True)
class Problem:
    """One line of the yellow box.

    Attributes:
        text: The line.
        action: One of the `ACTION_*` words, or None for no button.
        short_text: A few words for the account's line in "See all accounts".
        account_id: The account, or None for a problem of no one account.
        service: The service word, or None.
        also_covers: Further accounts the same line is about (a bank permission
            covers several).
    """

    text: str
    action: str | None
    short_text: str
    account_id: int | None = None
    service: str | None = None
    also_covers: tuple[int, ...] = ()

    @property
    def account_ids(self) -> tuple[int, ...]:
        """Every account this line is about."""
        if self.account_id is None:
            return self.also_covers
        return (self.account_id, *self.also_covers)


def show_day(day: datetime.date) -> str:
    """Write a day for people, such as "9 Dec 2026" (no leading zero)."""
    return f"{day.day} {day:%b %Y}"


def csv_uploaded_since(
    connection: sqlite3.Connection, account_id: int, recorded_at: str
) -> bool:
    """Say whether a CSV was uploaded for an account after a sync result.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        recorded_at: The result's stored UTC time.

    Returns:
        True when a CSV upload is newer.
    """
    # Uploads store local time without an offset; sync results store UTC.
    moment = datetime.datetime.fromisoformat(recorded_at).astimezone()
    local_text = db.timestamp(moment.replace(tzinfo=None))
    row = connection.execute(
        _CSV_SINCE_SQL, (account_id, sync_rows.METHOD_CSV, local_text)
    ).fetchone()
    return row is not None


def _ended_permission_accounts(
    connection: sqlite3.Connection, now: datetime.datetime
) -> set[int]:
    """List the accounts whose bank permission has ended or was withdrawn.

    Only these explain why an account was not read. A permission that still
    works, even one that ends tomorrow, explains nothing.
    """
    ended_ids = {
        account.service_account_id
        for warning in consents.consent_warnings(connection, now)
        if consents.has_ended(warning.consent, now)
        for account in warning.consent.accounts
    }
    return {
        link.account_id
        for link in links.list_links(connection)
        if link.service == consents.SERVICE and link.service_account_id in ended_ids
    }


def _permission_problems(
    connection: sqlite3.Connection, now: datetime.datetime
) -> list[Problem]:
    """List the bank permissions that need renewing."""
    account_links = links.list_links(connection)
    problems = []
    for warning in consents.consent_warnings(connection, now):
        lasting_ids = {a.service_account_id for a in warning.consent.accounts}
        covered = tuple(
            link.account_id
            for link in account_links
            if link.service == consents.SERVICE
            and link.service_account_id in lasting_ids
        )
        problems.append(
            Problem(
                warning.text,
                ACTION_RENEW,
                warning.short_text,
                service=consents.SERVICE,
                also_covers=covered,
            )
        )
    return problems


def _waiting_line(connection: sqlite3.Connection, row: sqlite3.Row) -> Problem | None:
    """Ask for a CSV for an account whose signs could not be checked yet.

    Args:
        connection: An open connection from `db.connect()`.
        row: A row of `_NEWEST_ATTEMPTS_SQL` stopped as `sign_unchecked`.

    Returns:
        None while the service has sent too few transactions (or an unknown
        number), or once a CSV has been uploaded since.
    """
    offered = row["rows_offered"]
    if offered is None or offered < sign_check.MIN_AGREEING_PAIRS:
        return None
    if csv_uploaded_since(connection, row["account_id"], row["recorded_at"]):
        return None
    return Problem(
        f"{row['account_name']}: upload a recent CSV so its signs can be checked",
        ACTION_UPLOAD_CSV,
        "Needs a CSV",
        row["account_id"],
        row["service"],
    )


def _mismatch_line(row: sqlite3.Row) -> Problem:
    """Say that a bank's signs do not match the account's CSV."""
    return Problem(
        f"{row['account_name']}: the bank's signs do not match your CSV;"
        " nothing is stored",
        ACTION_UPLOAD_CSV,
        "Signs do not match",
        row["account_id"],
        row["service"],
    )


def _stopped_line(
    connection: sqlite3.Connection, row: sqlite3.Row, ended: set[int]
) -> Problem:
    """Write the line for an account whose newest attempt stopped.

    Args:
        connection: An open connection from `db.connect()`.
        row: A row of `_NEWEST_ATTEMPTS_SQL`.
        ended: Accounts whose bank permission has ended.

    Returns:
        The account and the reason's sentence, with its button.
    """
    label = sync_rows.METHOD_LABELS[row["service"]]
    reason = row["reason"]
    sentence = reasons.describe(reason, label, row["try_again_after"])
    text = f"{row['account_name']}: {sentence}"
    action = ACTION_CONNECTIONS if reason in CONNECTIONS_REASONS else ACTION_SYNC
    # The permission was renewed after this attempt: only a new sync is needed.
    renewed_since = (
        reason == reasons.REASON_CONSENT_EXPIRED
        and row["service"] == consents.SERVICE
        and row["account_id"] not in ended
        and consents.find_for_account(connection, row["service_account_id"]) is not None
    )
    if renewed_since:
        text = STALE_PERMISSION_TEXT.format(account=row["account_name"])
        action = ACTION_SYNC
    return Problem(text, action, "Not read", row["account_id"], row["service"])


def _attempt_lines(
    connection: sqlite3.Connection, row: sqlite3.Row, ended: set[int]
) -> list[Problem]:
    """List what one account's newest attempt (and its sign check) say.

    Args:
        connection: An open connection from `db.connect()`.
        row: A row of `_NEWEST_ATTEMPTS_SQL`.
        ended: Accounts whose bank permission has ended.

    Returns:
        Zero, one or two lines.
    """
    reason = row["reason"] if row["outcome"] == reasons.OUTCOME_STOPPED else None
    lines = []

    # Signs found wrong stay wrong until a sync confirms them: a later attempt
    # that could not be read does not change what is known.
    is_refused = row["sign_status"] == links.SIGN_REFUSED
    if is_refused or reason == reasons.REASON_SIGN_MISMATCH:
        lines.append(_mismatch_line(row))

    if reason is None or reason == reasons.REASON_SIGN_MISMATCH:
        return lines
    # These two have lines of their own, made elsewhere.
    if reason == reasons.REASON_NO_LASTING_REFERENCE:
        return lines
    if reason == reasons.REASON_SIGN_UNCHECKED:
        waiting = None if is_refused else _waiting_line(connection, row)
        return lines + ([waiting] if waiting else [])
    if reason == reasons.REASON_HISTORY_TOO_SHORT:
        text = f"{row['account_name']}: the bank does not go back far enough"
        short_text = "Not far enough back"
        line = Problem(
            text, ACTION_UPLOAD_CSV, short_text, row["account_id"], row["service"]
        )
        return [*lines, line]
    # A permission line already says why this account was not read.
    if reason == reasons.REASON_CONSENT_EXPIRED and row["account_id"] in ended:
        return lines
    return [*lines, _stopped_line(connection, row, ended)]


def _gap_problems(connection: sqlite3.Connection) -> list[Problem]:
    """List the days a service could not reach back to."""
    problems = []
    for row in status.gap_rows(connection):
        day = show_day(datetime.date.fromisoformat(row["needs_csv_before"]))
        problems.append(
            Problem(
                f"{row['account_name']} is missing transactions before {day}",
                ACTION_UPLOAD_CSV,
                f"Missing before {day.rsplit(' ', 1)[0]}",
                row["account_id"],
                row["service"],
            )
        )
    return problems


def _refused_row_problems(connection: sqlite3.Connection) -> list[Problem]:
    """List the accounts whose rows came without a lasting reference number."""
    return [
        Problem(
            status.ROWS_REFUSED_TEXT.format(account=row["account_name"]),
            ACTION_UPLOAD_CSV,
            "Rows refused",
            row["account_id"],
        )
        for row in status.rows_refused_accounts(connection)
    ]


def _explained_stops(attempts: list[sqlite3.Row], listed: set[int]) -> dict[int, str]:
    """Find the accounts whose newest attempt stopped and already has a line.

    Args:
        attempts: The rows of `_NEWEST_ATTEMPTS_SQL`.
        listed: Accounts a line or an ended permission speaks for.

    Returns:
        Account id -> the reason it stopped.
    """
    return {
        row["account_id"]: row["reason"]
        for row in attempts
        if row["outcome"] == reasons.OUTCOME_STOPPED and row["account_id"] in listed
    }


def _follows_from_stop(code: str, reason: str | None) -> bool:
    """Say whether a missing balance has the same cause as the account's stop.

    No balance at all follows from a stop that came before the balance was
    saved. An unreadable one does only when
    the service would answer nothing more, so the balance request failed for
    the very reason the account stopped.
    """
    if reason is None:
        return False
    if code == snapshots.NO_BALANCE_CODE:
        return reason not in BALANCE_SAVED_ANYWAY
    stops_everything = (
        *enable_banking.REASONS_TO_STOP_ASKING,
        reasons.REASON_CONSENT_EXPIRED,
    )
    return code == snapshots.BALANCE_UNREADABLE and reason in stops_everything


def _unfinished_run_problem(
    connection: sqlite3.Connection, now: datetime.datetime, missed: tuple[int, ...]
) -> list[Problem]:
    """Say so when the last sync was cut off before it finished.

    Args:
        connection: An open connection from `db.connect()`.
        now: The current time.
        missed: Accounts a cut-off sync left without a result.

    Returns:
        The line, about those accounts too, or none.
    """
    runs = connection.execute(_NEWEST_RUNS_SQL).fetchall()
    # A sync that is running right now is not finished either, and is fine.
    is_running = records.running_sync_start(connection, now) is not None
    if is_running and runs and runs[0]["status"] == "running":
        runs = runs[1:]
    if not runs or runs[0]["status"] == "finished":
        return []
    cut_off = connection.execute(_MISSED_BY_RUN_SQL, (runs[0]["run_id"],)).fetchall()
    every_missed = dict.fromkeys([*missed, *(row["account_id"] for row in cut_off)])
    line = Problem(
        NEVER_FINISHED_TEXT,
        ACTION_SYNC,
        "Not finished",
        also_covers=tuple(every_missed),
    )
    return [line]


def _saving_problems(
    connection: sqlite3.Connection,
    now: datetime.datetime,
    explained: dict[int, str],
) -> list[Problem]:
    """List what the newest sync did not save, and a sync that was cut off.

    Args:
        connection: An open connection from `db.connect()`.
        now: The current time.
        explained: From `_explained_stops`.

    Returns:
        One line per account and cause, then the cut-off sync's line.
    """
    items = snapshots.current_problems(connection)
    missed = tuple(
        item.account_id for item in items if item.code == snapshots.NO_RESULT_CODE
    )
    unfinished = _unfinished_run_problem(connection, now, missed)

    problems = []
    for item in items:
        # The cut-off sync's line already covers the accounts it never reached.
        if unfinished and item.code == snapshots.NO_RESULT_CODE:
            continue
        if _follows_from_stop(item.code, explained.get(item.account_id)):
            continue
        problems.append(
            Problem(item.text, ACTION_SYNC, "Balance not saved", item.account_id)
        )
    return problems + unfinished


def _job_line(text: str | None) -> list[Problem]:
    """Turn a warning sentence about a job into a line, or none."""
    if text is None:
        return []
    return [Problem(text, ACTION_SYNC, "Job failed")]


def _sync_problems(
    connection: sqlite3.Connection,
    daily_job_installed: bool,
    now: datetime.datetime,
) -> list[Problem]:
    """List the problems that only exist once an account is linked.

    Args:
        connection: An open connection from `db.connect()`.
        daily_job_installed: Whether the daily job file exists.
        now: The current time.

    Returns:
        Account lines first, then the run's and the daily job's.
    """
    ended = _ended_permission_accounts(connection, now)
    attempts = connection.execute(_NEWEST_ATTEMPTS_SQL).fetchall()
    problems = []
    for row in attempts:
        problems.extend(_attempt_lines(connection, row, ended))
    problems.extend(_gap_problems(connection))
    problems.extend(_refused_row_problems(connection))

    listed = ended | {i for problem in problems for i in problem.account_ids}
    explained = _explained_stops(attempts, listed)
    problems.extend(_saving_problems(connection, now, explained))
    problems.extend(_job_line(status.rate_warning(connection)))
    daily = status.daily_warning(connection, daily_job_installed, now)
    problems.extend(_job_line(daily))
    return problems


def list_problems(
    connection: sqlite3.Connection,
    daily_job_installed: bool,
    now: datetime.datetime | None = None,
) -> list[Problem]:
    """List everything that needs a person.

    Args:
        connection: An open connection from `db.connect()`.
        daily_job_installed: Whether the daily job file exists.
        now: The current time (tests pass a fixed one).

    Returns:
        The lines in the order they are shown; empty when nothing is wrong.
    """
    moment = now if now is not None else datetime.datetime.now().astimezone()
    permissions = _permission_problems(connection, moment)
    problems: list[Problem] = []

    # With nothing linked there is no sync to warn about, but a permission can
    # already be running out and a category job can fail on a CSV.
    if links.list_links(connection):
        problems.extend(_sync_problems(connection, daily_job_installed, moment))
    # Missing data comes first; a permission that still works comes after it.
    problems.extend(permissions)
    for sentence in category_jobs.warnings(connection, moment):
        problems.extend(_job_line(sentence))
    return problems
