"""Running one sync: the loop over every linked account.

Start reading here. `run_sync` is what the Sync button, the start-up sync and
the daily job all call. One run goes like this:

1. Take the database lock (`records.start_run`). If another sync is running,
   stop and say so.
2. List the linked accounts and leave out the ones this kind of run skips
   (start-up and daily syncs skip accounts whose automatic sync is off, and
   Enable Banking accounts whose bank was asked in the last 6 hours; a start-up
   sync also skips accounts synced in the last hour).
3. Group the rest by service. For each service, ask its provider for the rows
   of all its accounts at once, one run's worth of requests.
4. Check each account's rows: their shape, and that their signs match the
   account's CSV (`sign_check.py`). Then store them with `uploads.load_sync`,
   the same step a CSV file goes through, and record how each account ended
   (`done`, `skipped` or `stopped`, with a reason).
5. Save each account's balance and holdings (`snapshots.py`), whether or not
   its rows could be stored.
6. Fetch the exchange rates that are still missing (`fx.py`), once.
7. Always give the lock back, even after an error.

One account's or one service's failure never stops the others. Nothing is
printed, and no error text is stored: only a reason code from
`reasons.REASON_TEXT`.

A brokerage account takes part for step 5 only: none of its rows is ever
stored, because its trades come from the Schwab CSV.
"""

import contextlib
import datetime
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from finance import credentials, fx, queries, sync_rows, uploads, web
from finance.parsers.common import UploadError
from finance.sync import links, reasons, records, registry, sign_check, snapshots
from finance.sync.providers import (
    Provider,
    RequestLimitReached,
    ServiceClient,
    StopAllAccounts,
)

# A start-up sync leaves out an account that finished a sync this recently.
RECENT_SYNC_MINUTES = 60

# How far back the very first sync of an account asks (SimpleFIN's widest
# window).
FIRST_SYNC_DAYS = 90

_ACCOUNT_CURRENCY_SQL = "SELECT currency FROM accounts WHERE account_id = ?"


@dataclass(frozen=True)
class AccountSyncResult:
    """How one linked account ended in a run.

    Attributes:
        account_id: The app account.
        account_name: Its name.
        service: The service word (`simplefin`, ...).
        outcome: `done`, `skipped` or `stopped`.
        reason: A reason code, or None for `done`.
        load_result: What was stored, for a `done` account.
        try_again_after: A stored UTC time, for a request-limit stop.
        needs_csv_before: For a `done` account, the date (as text) before
            which the service could not reach, or None when nothing is missing.
        is_brokerage: True for a brokerage account, which syncs its balance
            and holdings only.
    """

    account_id: int
    account_name: str
    service: str
    outcome: str
    reason: str | None
    load_result: uploads.LoadResult | None
    try_again_after: str | None
    needs_csv_before: str | None = None
    is_brokerage: bool = False


@dataclass(frozen=True)
class SyncReport:
    """What a whole run did.

    Attributes:
        run_id: The run's id, or None when another sync was already running.
        already_running: The lock holder when the run was refused, else None.
        results: One entry per linked account considered.
        requests_by_service: How many requests each service was sent.
    """

    run_id: int | None
    already_running: records.LockHolder | None
    results: list[AccountSyncResult]
    requests_by_service: dict[str, int]


@dataclass(frozen=True)
class _FetchOutcome:
    """What asking a service produced: one answer per link, or one stop.

    Attributes:
        per_link: Link id -> rows or a reason code (empty when stopped).
        stop_reason: A reason code that stops every account of the service.
        try_again_after: A stored UTC time that goes with the stop reason.
    """

    per_link: dict[int, list]
    stop_reason: str | None = None
    try_again_after: str | None = None


def fetch_start_date(
    connection: sqlite3.Connection, account_id: int, today: datetime.date
) -> datetime.date:
    """Work out the first date to ask a service for.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        today: Today's date.

    Returns:
        The account's latest stored bank date minus `SYNC_OVERLAP_DAYS` (manual
        rows are ignored), or `FIRST_SYNC_DAYS` before today for an account
        with no rows yet. `load_sync` still drops rows before the CSV sync
        start point, so asking a little early never stores a row twice.
    """
    latest_date = queries.get_account_status(connection, account_id).current_through
    if latest_date is None:
        return today - datetime.timedelta(days=FIRST_SYNC_DAYS)
    return latest_date - datetime.timedelta(days=uploads.SYNC_OVERLAP_DAYS)


def _start_dates(
    connection: sqlite3.Connection,
    service_links: list[links.AccountLink],
    provider: Provider,
    today: datetime.date,
) -> tuple[dict[int, datetime.date], dict[int, str]]:
    """Work out the first date to ask for, per link, and where gaps begin.

    Args:
        connection: An open connection from `db.connect()`.
        service_links: One service's links.
        provider: The service's reader (for how far back it can go).
        today: Today's date.

    Returns:
        Link id -> first date to ask for, and link id -> `needs_csv_before`
        for the links that have a gap.
    """
    start_dates: dict[int, datetime.date] = {}
    needs_csv: dict[int, str] = {}
    for link in service_links:
        # A brokerage account needs no rows at all. Starting today keeps it
        # from stretching the request for the other accounts.
        if link.is_brokerage:
            start_dates[link.link_id] = today
            continue
        normal_start = fetch_start_date(connection, link.account_id, today)
        start = normal_start
        # Until the signs are proven, ask for a long stretch: the sign check
        # needs rows that the CSV also has. `load_sync` still stores only the
        # rows from the CSV sync start point on.
        if link.sign_status != links.SIGN_CONFIRMED:
            start = min(start, today - datetime.timedelta(days=FIRST_SYNC_DAYS))

        earliest = _earliest_reachable(provider, today)
        if earliest is None:
            start_dates[link.link_id] = start
            continue
        start_dates[link.link_id] = max(start, earliest)
        if _leaves_a_gap(connection, link, normal_start, earliest):
            needs_csv[link.link_id] = earliest.isoformat()
    return start_dates, needs_csv


def _earliest_reachable(
    provider: Provider, today: datetime.date
) -> datetime.date | None:
    """Return the oldest date a service can be asked for, or None for no limit."""
    if provider.days_back_limit is None:
        return None
    return today - datetime.timedelta(days=provider.days_back_limit)


def _leaves_a_gap(
    connection: sqlite3.Connection,
    link: links.AccountLink,
    normal_start: datetime.date,
    earliest: datetime.date,
) -> bool:
    """Say whether a sync cannot reach back to where an account's rows end.

    Args:
        connection: An open connection from `db.connect()`.
        link: The account's link.
        normal_start: Where a sync would start with no limits.
        earliest: The oldest date the service can be asked for.

    Returns:
        True when the account has rows and its normal start is before
        `earliest`. An account with no rows has nothing to leave a gap after.
    """
    if normal_start >= earliest:
        return False
    status = queries.get_account_status(connection, link.account_id)
    return status.current_through is not None


def _was_synced_recently(
    connection: sqlite3.Connection, account_id: int, now: datetime.datetime
) -> bool:
    """Say whether an account finished a sync within `RECENT_SYNC_MINUTES`.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        now: The current time.

    Returns:
        True if its latest `done` result is that recent. A stopped result does
        not count, so a failed account is retried at start-up.
    """
    last_done = records.last_done_at(connection, account_id)
    if last_done is None:
        return False
    age = now.astimezone() - last_done
    return age < datetime.timedelta(minutes=RECENT_SYNC_MINUTES)


def _was_bank_asked_recently(
    connection: sqlite3.Connection,
    link: links.AccountLink,
    provider: Provider | None,
    now: datetime.datetime,
) -> bool:
    """Say whether an automatic sync must still leave an account's bank alone.

    Many European banks allow only about 4 visits a day without a person there,
    so Enable Banking's accounts are asked at most once in 6 hours.
    Failed visits count too.

    Args:
        connection: An open connection from `db.connect()`.
        link: The account's link.
        provider: The service's reader, or None when the app has none.
        now: The current time.

    Returns:
        True within the service's gap; False for a service without one.
    """
    if provider is None or provider.automatic_gap_hours is None:
        return False
    last_asked = records.last_asked_at(
        connection, link.account_id, link.service, reasons.NOTHING_ASKED_REASONS
    )
    if last_asked is None:
        return False
    gap = datetime.timedelta(hours=provider.automatic_gap_hours)
    return now.astimezone() - last_asked < gap


def _choose_links(
    connection: sqlite3.Connection,
    all_links: list[links.AccountLink],
    started_by: str,
    provider_map: dict[str, Provider],
    now: datetime.datetime,
) -> tuple[list[links.AccountLink], list[tuple[links.AccountLink, str]]]:
    """Decide which links this kind of run includes.

    Args:
        connection: An open connection from `db.connect()`.
        all_links: Every link.
        started_by: `button`, `startup` or `daily`.
        provider_map: Service word -> provider.
        now: The current time.

    Returns:
        The links to sync, and the left-out ones with their reason code.
    """
    included: list[links.AccountLink] = []
    skipped: list[tuple[links.AccountLink, str]] = []
    for link in all_links:
        # The button syncs everything, whatever the account's switch says.
        if started_by == reasons.STARTED_BY_BUTTON:
            included.append(link)
        elif not link.automatic_sync:
            skipped.append((link, reasons.REASON_AUTOMATIC_SYNC_OFF))
        elif started_by == reasons.STARTED_BY_STARTUP and _was_synced_recently(
            connection, link.account_id, now
        ):
            skipped.append((link, reasons.REASON_RECENTLY_SYNCED))
        elif _was_bank_asked_recently(
            connection, link, provider_map.get(link.service), now
        ):
            skipped.append((link, reasons.REASON_BANK_ASKED_RECENTLY))
        else:
            included.append(link)
    return included, skipped


def _group_by_service(
    chosen_links: list[links.AccountLink],
) -> dict[str, list[links.AccountLink]]:
    """Group links by service, keeping their order.

    Args:
        chosen_links: The links to sync.

    Returns:
        Service word -> that service's links.
    """
    grouped: dict[str, list[links.AccountLink]] = {}
    for link in chosen_links:
        grouped.setdefault(link.service, []).append(link)
    return grouped


def _fetch_for_service(
    provider: Provider,
    service_links: list[links.AccountLink],
    start_dates: dict[int, datetime.date],
    client: ServiceClient,
) -> _FetchOutcome:
    """Ask one service for its accounts' rows, turning errors into reasons.

    Args:
        provider: The service's reader.
        service_links: The service's links.
        start_dates: Link id -> first date to ask for.
        client: What the provider sends with.

    Returns:
        The answers, or one stop reason that applies to every account.
    """
    try:
        return _FetchOutcome(
            per_link=provider.fetch(service_links, start_dates, client)
        )
    except RequestLimitReached as error:
        return _FetchOutcome(
            {},
            reasons.REASON_REQUEST_LIMIT_REACHED,
            records.sync_time(error.try_again_after),
        )
    except web.ServiceError as error:
        return _FetchOutcome({}, reasons.reason_for_service_error(error))
    except credentials.MissingSecretError:
        return _FetchOutcome({}, reasons.REASON_NOT_SET_UP)
    except credentials.UnsafeSecretError:
        return _FetchOutcome({}, reasons.REASON_UNSAFE_SECRET)
    except StopAllAccounts as error:
        # The provider chose the reason; only one of the app's own is stored.
        known = error.reason in reasons.REASON_TEXT
        return _FetchOutcome(
            {}, error.reason if known else reasons.REASON_UNEXPECTED_ERROR
        )
    except Exception:
        # Any other error is a bug in a reader. Its text could hold anything,
        # so only the fixed code is kept.
        return _FetchOutcome({}, reasons.REASON_UNEXPECTED_ERROR)


def _record(
    connection: sqlite3.Connection,
    run_id: int,
    link: links.AccountLink,
    now: datetime.datetime,
    outcome: str,
    reason: str | None = None,
    load_result: uploads.LoadResult | None = None,
    try_again_after: str | None = None,
    needs_csv_before: str | None = None,
    rows_offered: int | None = None,
) -> AccountSyncResult:
    """Write one account's result to the database and return it.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        link: The account's link.
        now: The current time.
        outcome: `done`, `skipped` or `stopped`.
        reason: The reason code (not for `done`).
        load_result: What was stored (for `done`).
        try_again_after: A stored UTC time for a request-limit stop.
        needs_csv_before: Where a gap begins (for `done` only).
        rows_offered: How many posted, non-zero rows the service sent, or None
            when no rows were read.

    Returns:
        The result, for the report.
    """
    upload_id = load_result.upload_id if load_result is not None else None
    records.record_result(
        connection,
        run_id,
        link.account_id,
        link.service,
        outcome,
        reason,
        upload_id,
        try_again_after,
        now,
        needs_csv_before=needs_csv_before,
        rows_offered=rows_offered,
    )
    return AccountSyncResult(
        link.account_id,
        link.account_name,
        link.service,
        outcome,
        reason,
        load_result,
        try_again_after,
        needs_csv_before,
        link.is_brokerage,
    )


def _sign_problem(
    connection: sqlite3.Connection,
    link: links.AccountLink,
    rows: list,
    now: datetime.datetime,
) -> tuple[str | None, int | None]:
    """Check an account's rows before storing: their shape, then their signs.

    Args:
        connection: An open connection from `db.connect()`.
        link: The account's link.
        rows: The account's `SyncedRow` list from the provider.
        now: The current time.

    Returns:
        A reason code when nothing may be stored (or None), and how many posted
        rows with an amount other than zero the service sent (None when the
        rows could not be read). The count is what the sign check can compare,
        so the Sync & upload page can say how many more it needs.
    """
    account = connection.execute(_ACCOUNT_CURRENCY_SQL, (link.account_id,)).fetchone()
    try:
        parsed_rows = sync_rows.to_parsed_rows(link.service, rows, account["currency"])
    except UploadError:
        return reasons.REASON_REPLY_REFUSED, None

    posted_rows = [row for row in parsed_rows if row.is_posted]
    offered = sum(1 for row in posted_rows if row.amount_cents != 0)
    return sign_check.check_link(connection, link, posted_rows, now), offered


def _store_one_account(
    connection: sqlite3.Connection,
    run_id: int,
    link: links.AccountLink,
    rows: list,
    now: datetime.datetime,
    needs_csv_before: str | None,
) -> AccountSyncResult:
    """Check one account's rows, store them like a CSV and record the result.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        link: The account's link.
        rows: The account's `SyncedRow` list from the provider.
        now: The current time.
        needs_csv_before: Where the account's gap begins, or None.

    Returns:
        A `done` result, or a `stopped` one when the rows were refused.
    """
    reason, offered = _sign_problem(connection, link, rows, now)
    if reason is not None:
        stopped = reasons.OUTCOME_STOPPED
        return _record(
            connection, run_id, link, now, stopped, reason, rows_offered=offered
        )

    # `uploaded_at` is local time without an offset, like a CSV's.
    synced_at = now.astimezone().replace(tzinfo=None)
    try:
        load_result = uploads.load_sync(
            connection, link.account_id, link.service, rows, synced_at
        )
    except UploadError:
        # The checks of `sync_rows.py` refused the reply; nothing was stored.
        return _record(
            connection,
            run_id,
            link,
            now,
            reasons.OUTCOME_STOPPED,
            reasons.REASON_REPLY_REFUSED,
            rows_offered=offered,
        )
    return _record(
        connection,
        run_id,
        link,
        now,
        reasons.OUTCOME_DONE,
        load_result=load_result,
        needs_csv_before=needs_csv_before,
        rows_offered=offered,
    )


def _record_balance_only(
    connection: sqlite3.Connection,
    run_id: int,
    link: links.AccountLink,
    now: datetime.datetime,
) -> AccountSyncResult:
    """Record a brokerage account as done, with no rows looked at or stored.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        link: The account's link.
        now: The current time.

    Returns:
        A `done` result with every count at 0.
    """
    synced_at = now.astimezone().replace(tzinfo=None)
    load_result = uploads.record_balance_only_sync(
        connection, link.account_id, link.service, synced_at
    )
    done = reasons.OUTCOME_DONE
    return _record(connection, run_id, link, now, done, load_result=load_result)


def _is_usable_for_balance(answer: list | str | None, has_snapshot: bool) -> bool:
    """Say whether a brokerage account's answer is good enough to be `done`.

    Args:
        answer: The provider's answer for the link.
        has_snapshot: True when the same reply held its balance or holdings.

    Returns:
        True for an accepted account, and for one refused only because of a
        transaction, which a brokerage account does not use.
    """
    if isinstance(answer, list):
        return True
    return answer == reasons.REASON_REPLY_REFUSED and has_snapshot


def _apply_answer(
    connection: sqlite3.Connection,
    run_id: int,
    link: links.AccountLink,
    answer: list | str | None,
    now: datetime.datetime,
    needs_csv_before: str | None,
) -> AccountSyncResult:
    """Turn the provider's answer for one link into a recorded result.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        link: The account's link.
        answer: Rows, a reason code, or None when the provider left it out.
        now: The current time.
        needs_csv_before: Where the account's gap begins, or None.

    Returns:
        The recorded result.
    """
    if answer is None:
        reason = reasons.REASON_ACCOUNT_NOT_IN_REPLY
    elif isinstance(answer, str):
        reason = answer if answer in reasons.REASON_TEXT else None
        reason = reason or reasons.REASON_UNEXPECTED_ERROR
    else:
        return _store_one_account(
            connection, run_id, link, answer, now, needs_csv_before
        )
    return _record(connection, run_id, link, now, reasons.OUTCOME_STOPPED, reason)


def _stop_without_reader(
    connection: sqlite3.Connection,
    run_id: int,
    service_links: list[links.AccountLink],
    now: datetime.datetime,
) -> list[AccountSyncResult]:
    """Stop every account of a service the app has no reader for.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        service_links: The service's links.
        now: The current time.

    Returns:
        One `stopped` result (`no_reader`) per link.
    """
    return [
        _record(
            connection,
            run_id,
            link,
            now,
            reasons.OUTCOME_STOPPED,
            reasons.REASON_NO_READER,
        )
        for link in service_links
    ]


def _record_answers(
    connection: sqlite3.Connection,
    run_id: int,
    service_links: list[links.AccountLink],
    outcome: _FetchOutcome,
    needs_csv: dict[int, str],
    now: datetime.datetime,
    found: dict[int, snapshots.AccountSnapshot],
    results: list[AccountSyncResult],
) -> None:
    """Record every account's result after a service was asked.

    Each result joins the run's list as soon as it is recorded. If a later
    account then crashes, the ones already finished are still known to be done.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        service_links: The service's links.
        outcome: What asking the service produced.
        needs_csv: Link id -> where that account's gap begins.
        now: The current time.
        found: Link id -> the balance and holdings in the same reply.
        results: The run's result list; this adds one result per link.
    """
    for link in service_links:
        answer = outcome.per_link.get(link.link_id)
        if outcome.stop_reason is not None:
            result = _record(
                connection,
                run_id,
                link,
                now,
                reasons.OUTCOME_STOPPED,
                outcome.stop_reason,
                try_again_after=outcome.try_again_after,
            )
        elif link.is_brokerage and _is_usable_for_balance(
            answer, link.link_id in found
        ):
            result = _record_balance_only(connection, run_id, link, now)
        else:
            result = _apply_answer(
                connection, run_id, link, answer, now, needs_csv.get(link.link_id)
            )
        results.append(result)


def _sync_one_service(
    connection: sqlite3.Connection,
    run_id: int,
    service: str,
    service_links: list[links.AccountLink],
    provider_map: dict[str, Provider],
    now: datetime.datetime,
    results: list[AccountSyncResult],
    found: dict[int, snapshots.AccountSnapshot],
) -> int:
    """Sync every linked account of one service.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        service: The service word.
        service_links: That service's links.
        provider_map: Service word -> provider.
        now: The current time.
        results: The run's result list; this adds to it as accounts finish.
        found: Filled with the balance and holdings of each link in the reply.

    Returns:
        How many requests were sent to the service.
    """
    provider = provider_map.get(service)
    if provider is None:
        results.extend(_stop_without_reader(connection, run_id, service_links, now))
        return 0

    today = now.astimezone().date()
    start_dates, needs_csv = _start_dates(connection, service_links, provider, today)
    client = ServiceClient(connection, run_id, provider, now)
    outcome = _fetch_for_service(provider, service_links, start_dates, client)
    # A service that stopped every account has no balance to trust either.
    if outcome.stop_reason is None:
        found.update(client.snapshots)
    _record_answers(
        connection, run_id, service_links, outcome, needs_csv, now, found, results
    )
    return client.requests_sent


def _save_snapshots(
    connection: sqlite3.Connection,
    run_id: int,
    service_links: list[links.AccountLink],
    found: dict[int, snapshots.AccountSnapshot],
    results: list[AccountSyncResult],
    now: datetime.datetime,
) -> None:
    """Save the balance and holdings of each account that has any.

    This runs after the rows were dealt with, so it sees the sign check's
    newest verdict. A failure here is recorded as a problem for that account
    and never changes how its sync ended or stops the next account.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        service_links: The service's links.
        found: Link id -> what the reply held.
        results: The run's results so far. Only an account that ended as `done`
            had its signs compared in this very sync, so only its balance can
            count as proven.
        now: The current time.
    """
    done = {r.account_id for r in results if r.outcome == reasons.OUTCOME_DONE}
    for link in service_links:
        snapshot = found.get(link.link_id)
        if snapshot is None:
            continue
        signs_checked = link.account_id in done
        try:
            snapshots.save_snapshot(
                connection, run_id, link, snapshot, signs_checked, now
            )
        except Exception:
            # The error's text is not kept: it could hold anything. When even
            # this note cannot be written (say the database is busy), the next
            # account must still get its turn. The Sync & upload page notices anyway: it
            # warns about every synced account with no balance from the run.
            with contextlib.suppress(Exception):
                snapshots.record_save_failure(connection, run_id, link.account_id)


def _record_crash(
    connection: sqlite3.Connection,
    run_id: int,
    link: links.AccountLink,
    now: datetime.datetime,
) -> AccountSyncResult:
    """Record an account as stopped by an unexpected error, if at all possible.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        link: The account's link.
        now: The current time.

    Returns:
        The `stopped` result. It is returned even when it could not be written
        to the database (say the database is busy), so that the report still
        names the account and the balances and the next service still get their
        turn. The Sync & upload page then warns that the account has no result.
    """
    stopped = reasons.OUTCOME_STOPPED
    unexpected = reasons.REASON_UNEXPECTED_ERROR
    try:
        return _record(connection, run_id, link, now, stopped, unexpected)
    except Exception:
        return AccountSyncResult(
            link.account_id,
            link.account_name,
            link.service,
            stopped,
            unexpected,
            load_result=None,
            try_again_after=None,
            is_brokerage=link.is_brokerage,
        )


def _sync_one_service_safely(
    connection: sqlite3.Connection,
    run_id: int,
    service: str,
    service_links: list[links.AccountLink],
    provider_map: dict[str, Provider],
    now: datetime.datetime,
    results: list[AccountSyncResult],
) -> int:
    """Sync one service so that nothing inside it can stop the next service.

    Whatever goes wrong (for example a database error while storing rows), the
    accounts of this service that have no result yet are recorded as
    `unexpected_error`, and the run carries on with the next service.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        service: The service word.
        service_links: That service's links.
        provider_map: Service word -> provider.
        now: The current time.
        results: The run's result list; this adds to it.

    Returns:
        How many requests were sent to the service (0 after an unexpected error).
    """
    found: dict[int, snapshots.AccountSnapshot] = {}
    requests_sent = 0
    try:
        requests_sent = _sync_one_service(
            connection,
            run_id,
            service,
            service_links,
            provider_map,
            now,
            results,
            found,
        )
    except Exception:
        # The error's text is not kept: it could hold anything.
        finished = {result.account_id for result in results}
        for link in service_links:
            if link.account_id not in finished:
                results.append(_record_crash(connection, run_id, link, now))
    _save_snapshots(connection, run_id, service_links, found, results, now)
    return requests_sent


def _record_skipped(
    connection: sqlite3.Connection,
    run_id: int,
    skipped: list[tuple[links.AccountLink, str]],
    now: datetime.datetime,
) -> list[AccountSyncResult]:
    """Record every left-out link with the reason it was left out.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        skipped: `(link, reason code)` pairs from `_choose_links`.
        now: The current time.

    Returns:
        The `skipped` results.
    """
    return [
        _record(connection, run_id, link, now, reasons.OUTCOME_SKIPPED, reason)
        for link, reason in skipped
    ]


def _sync_all_services(
    connection: sqlite3.Connection,
    run_id: int,
    started_by: str,
    provider_map: dict[str, Provider],
    now: datetime.datetime,
) -> SyncReport:
    """Do the body of a run, once the lock is held.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        started_by: `button`, `startup` or `daily`.
        provider_map: Service word -> provider.
        now: The current time.

    Returns:
        The report for the run.
    """
    chosen, skipped = _choose_links(
        connection, links.list_links(connection), started_by, provider_map, now
    )
    results = _record_skipped(connection, run_id, skipped, now)

    # Each service is handled on its own: whatever goes wrong inside one is
    # turned into reasons for its accounts and never reaches the next.
    requests_by_service: dict[str, int] = {}
    for service, service_links in _group_by_service(chosen).items():
        requests_by_service[service] = _sync_one_service_safely(
            connection, run_id, service, service_links, provider_map, now, results
        )
    return SyncReport(run_id, None, results, requests_by_service)


def _fetch_rates(
    connection: sqlite3.Connection,
    run_id: int,
    results: list[AccountSyncResult],
    rate_download: Callable[[str], str] | None,
    now: datetime.datetime,
) -> None:
    """Fetch missing exchange rates once, and record how it went.

    Nothing that goes wrong here reaches the sync: its results are already
    recorded, and a missing rate is shown as missing on the pages that need it.

    Args:
        connection: An open connection from `db.connect()`.
        run_id: The run.
        results: The run's results. With no account synced (none linked, or
            all skipped) nothing is fetched.
        rate_download: Fetches a web address as text, or None for the real one.
        now: The current time.
    """
    if all(result.outcome == reasons.OUTCOME_SKIPPED for result in results):
        return
    download = rate_download or fx.download_rates
    stored, failed_currencies, failed = 0, [], True
    with contextlib.suppress(Exception):
        fetched = fx.fetch_rates_after_sync(connection, download, now)
        stored, failed_currencies = fetched.rates_stored, fetched.failed_currencies
        failed = bool(failed_currencies)
    # If this note cannot be written, the Sync & upload page sees a run without one and
    # treats it as a failed fetch (once any earlier run has left a note, which
    # is how it tells such a run from one made before rates were fetched).
    with contextlib.suppress(Exception):
        records.record_rate_fetch(
            connection, run_id, now, stored, failed_currencies, failed
        )


def run_sync(
    connection: sqlite3.Connection,
    started_by: str,
    providers: dict[str, Provider] | None = None,
    now: datetime.datetime | None = None,
    rate_download: Callable[[str], str] | None = None,
) -> SyncReport:
    """Run one sync of every linked account the kind of run includes.

    Args:
        connection: An open connection from `db.connect()`.
        started_by: `button`, `startup` or `daily`.
        providers: Service word -> provider. Left out, the app's
            `registry.PROVIDERS`; tests pass fakes.
        now: The current time (tests pass a fixed one).
        rate_download: Fetches the exchange rates' web address as text. Left
            out, the real one; tests pass a fake.

    Returns:
        The report. When another sync is already running, `already_running`
        is set and nothing was done.
    """
    moment = now if now is not None else datetime.datetime.now().astimezone()
    provider_map = providers if providers is not None else registry.PROVIDERS

    started = records.start_run(connection, started_by, moment)
    if isinstance(started, records.LockHolder):
        return SyncReport(None, started, [], {})

    # The lock is always given back, even if something unexpected happens.
    try:
        report = _sync_all_services(
            connection, started, started_by, provider_map, moment
        )
        _fetch_rates(connection, started, report.results, rate_download, moment)
        return report
    finally:
        records.finish_run(connection, started, moment)
