"""What Sync & upload says at the top: the headline and one line per account.

How it fits the app: the page asks `read_overview` for everything it shows and
only draws it. The yellow box's list comes from `finance/sync/problems.py`, the
same one the side bar's dot uses. This module adds the headline, the time of the
last sync with how many transactions it brought, and a few words for every
account, linked or not.

This module only READS; nothing here is stored.

An account is *waiting* when its newest attempt stopped only because there were
not yet enough transactions to check its signs against a CSV. That is not a
failure, so it is shown with a grey dot and never counts against "Up to date".
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import queries
from finance.sync import links, problems, reasons, records, sign_check

HEADLINE_UP_TO_DATE = "Up to date"
HEADLINE_SYNCING = "Syncing now"
HEADLINE_NO_LINKS = "No accounts linked"
HEADLINE_NO_SYNC = "No sync yet"

# The colour of an account's dot, as a meaning; the page picks the colour.
DOT_OK = "ok"
DOT_NEEDS_YOU = "needs_you"
DOT_WAITING = "waiting"

# The newest run that asked at least one account. A run that only skipped
# accounts is left out, so it does not replace the time and count shown.
_LAST_ASKING_RUN_SQL = (
    "SELECT s.run_id, s.started_at FROM sync_runs AS s"
    " WHERE EXISTS (SELECT 1 FROM sync_run_accounts AS r"
    "     WHERE r.run_id = s.run_id AND r.outcome <> 'skipped')"
    " ORDER BY s.run_id DESC LIMIT 1"
)
_NEW_ROWS_SQL = (
    "SELECT COALESCE(SUM(u.rows_added), 0) FROM sync_run_accounts AS r"
    " JOIN uploads AS u ON u.upload_id = r.upload_id"
    " WHERE r.run_id = ?"
)
# An account's newest result on its current service that was not a skip.
_NEWEST_ATTEMPT_SQL = (
    "SELECT r.outcome, r.reason, r.rows_offered, r.recorded_at, u.rows_added"
    " FROM sync_run_accounts AS r"
    " LEFT JOIN uploads AS u ON u.upload_id = r.upload_id"
    " WHERE r.account_id = ? AND r.service = ? AND r.outcome <> 'skipped'"
    # Only results of the present link: a relinked account starts afresh.
    " AND r.recorded_at >= (SELECT linked_at FROM account_links"
    "     WHERE account_id = r.account_id)"
    " ORDER BY r.result_id DESC LIMIT 1"
)


@dataclass(frozen=True)
class AccountLine:
    """One account in "See all accounts".

    Attributes:
        account_id: The account.
        name: Its name.
        dot: `DOT_OK`, `DOT_NEEDS_YOU` or `DOT_WAITING`.
        text: A few words, such as "5 new".
    """

    account_id: int
    name: str
    dot: str
    text: str


@dataclass(frozen=True)
class Overview:
    """Everything the top of Sync & upload shows.

    Attributes:
        headline: "Up to date", "2 things need you" and so on.
        last_sync_text: "Today, 08:47 · 5 new transactions", or None before the
            first sync.
        new_count: How many transactions that sync added.
        problems: The yellow box's lines.
        lines: One per account.
        has_links: True when at least one account is linked.
    """

    headline: str
    last_sync_text: str | None
    new_count: int
    problems: list[problems.Problem]
    lines: list[AccountLine]
    has_links: bool


def _count_words(count: int, word: str) -> str:
    """Write "1 thing" or "2 things"."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _headline(
    problem_count: int, is_syncing: bool, has_links: bool, has_synced: bool
) -> str:
    """Pick the headline: the first rule that fits.

    Args:
        problem_count: Lines in the yellow box.
        is_syncing: True while a sync runs.
        has_links: True when an account is linked.
        has_synced: True when a sync has asked every linked account.

    Returns:
        The headline.
    """
    if problem_count:
        verb = "needs" if problem_count == 1 else "need"
        return f"{_count_words(problem_count, 'thing')} {verb} you"
    if is_syncing:
        return HEADLINE_SYNCING
    if not has_links:
        return HEADLINE_NO_LINKS
    if not has_synced:
        return HEADLINE_NO_SYNC
    return HEADLINE_UP_TO_DATE


def _when_words(started_at: str, now: datetime.datetime) -> str:
    """Write a stored sync time as "Today, 08:47" or "9 Dec 2026, 08:47"."""
    moment = datetime.datetime.fromisoformat(started_at).astimezone()
    day = moment.date()
    if day == now.astimezone().date():
        day_words = "Today"
    else:
        day_words = problems.show_day(day)
    return f"{day_words}, {moment:%H:%M}"


def _last_sync(
    connection: sqlite3.Connection, now: datetime.datetime
) -> tuple[str | None, int]:
    """Describe the newest sync that asked an account.

    Args:
        connection: An open connection from `db.connect()`.
        now: The current time.

    Returns:
        The words beside the headline (None before the first sync) and how many
        transactions it added.
    """
    run = connection.execute(_LAST_ASKING_RUN_SQL).fetchone()
    if run is None:
        return None, 0
    new_count = connection.execute(_NEW_ROWS_SQL, (run["run_id"],)).fetchone()[0]
    added = _count_words(new_count, "new transaction")
    return f"{_when_words(run['started_at'], now)} · {added}", new_count


def _every_link_asked(connection: sqlite3.Connection) -> bool:
    """Say whether a sync has asked every linked account on its present link.

    A new link, or one made again after an unlink, has not been read yet, so
    the app cannot call everything up to date.
    """
    return all(
        connection.execute(
            _NEWEST_ATTEMPT_SQL, (link.account_id, link.service)
        ).fetchone()
        is not None
        for link in links.list_links(connection)
    )


def _waiting_words(
    connection: sqlite3.Connection, account_id: int, attempt: sqlite3.Row
) -> str:
    """Say where an account that is not checked yet stands.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        attempt: Its newest attempt, stopped as `sign_unchecked`.

    Returns:
        What it is waiting for.
    """
    if problems.csv_uploaded_since(connection, account_id, attempt["recorded_at"]):
        return "CSV added: checked at the next sync"
    offered = attempt["rows_offered"]
    if offered is None or offered >= sign_check.MIN_AGREEING_PAIRS:
        return "Not checked yet"
    missing = sign_check.MIN_AGREEING_PAIRS - offered
    return f"Not checked yet: needs {_count_words(missing, 'more transaction')}"


def _csv_words(connection: sqlite3.Connection, account_id: int) -> str:
    """Say how current an account without a bank link is."""
    status = queries.get_account_status(connection, account_id)
    if status.current_through is not None:
        return f"CSV: current through {problems.show_day(status.current_through)}"
    if status.has_files:
        return f"CSV: {queries.NO_COMPLETE_DAY_TEXT}"
    return "Nothing loaded yet"


def _linked_words(
    connection: sqlite3.Connection, link: links.AccountLink
) -> tuple[str, str]:
    """Give the dot and words of a linked account that has no problem.

    Args:
        connection: An open connection from `db.connect()`.
        link: The account's link.

    Returns:
        `(dot, words)`.
    """
    attempt = connection.execute(
        _NEWEST_ATTEMPT_SQL, (link.account_id, link.service)
    ).fetchone()
    if attempt is None:
        return DOT_WAITING, "Not synced yet"
    if attempt["reason"] == reasons.REASON_SIGN_UNCHECKED:
        return DOT_WAITING, _waiting_words(connection, link.account_id, attempt)
    # Every other stop has a line in the yellow box. If one ever did not, green
    # would be a lie, so say plainly that nothing was read.
    if attempt["outcome"] != reasons.OUTCOME_DONE:
        return DOT_WAITING, "Not read"
    if link.is_brokerage:
        return DOT_OK, "Balance saved"
    added = attempt["rows_added"]
    return DOT_OK, f"{added} new" if added else "Nothing new"


def _account_lines(
    connection: sqlite3.Connection, found: list[problems.Problem]
) -> list[AccountLine]:
    """Write one line per account, linked or not.

    Args:
        connection: An open connection from `db.connect()`.
        found: The yellow box's lines.

    Returns:
        The lines, ordered by owner and name.
    """
    # The FIRST problem of each account gives its words.
    first_problem: dict[int, str] = {}
    for problem in found:
        for account_id in problem.account_ids:
            first_problem.setdefault(account_id, problem.short_text)
    linked = {link.account_id: link for link in links.list_links(connection)}

    lines = []
    for account in queries.list_accounts(connection).to_dict("records"):
        account_id = int(account["account_id"])
        if account_id in first_problem:
            dot, text = DOT_NEEDS_YOU, first_problem[account_id]
        elif account_id in linked:
            dot, text = _linked_words(connection, linked[account_id])
        else:
            dot, text = DOT_WAITING, _csv_words(connection, account_id)
        lines.append(AccountLine(account_id, account["name"], dot, text))
    return lines


def read_overview(
    connection: sqlite3.Connection,
    daily_job_installed: bool,
    now: datetime.datetime | None = None,
) -> Overview:
    """Read everything the top of Sync & upload shows.

    Args:
        connection: An open connection from `db.connect()`.
        daily_job_installed: Whether the daily job file exists.
        now: The current time (tests pass a fixed one).

    Returns:
        The overview.
    """
    moment = now if now is not None else datetime.datetime.now().astimezone()
    found = problems.list_problems(connection, daily_job_installed, moment)
    last_sync_text, new_count = _last_sync(connection, moment)
    has_links = bool(links.list_links(connection))
    is_syncing = records.running_sync_start(connection, moment) is not None
    has_synced = last_sync_text is not None and _every_link_asked(connection)
    headline = _headline(len(found), is_syncing, has_links, has_synced)
    return Overview(
        headline=headline,
        last_sync_text=last_sync_text,
        new_count=new_count,
        problems=found,
        lines=_account_lines(connection, found),
        has_links=has_links,
    )
