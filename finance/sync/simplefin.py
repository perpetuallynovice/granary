"""Asking SimpleFIN for accounts and transactions: the requests and the reader.

SimpleFIN has one address the app uses: `<access address>/accounts`. The
*access address* is the secret saved by Connect (`simplefin_setup.py`); it
holds the username and password, so it stays wrapped in a `Secret` here.

One GET of that address returns every account at once, which is why `fetch`
sends a single request for all linked accounts: SimpleFIN allows only 24
requests a day. The *protocol version* (`version=2`) picks the reply format
that says which account or bank login an error is about.

Reading the reply is `simplefin_reply.py`'s job; this module decides what to
ask and hands each link its part of the answer. At the bottom, `PROVIDER`
bundles `fetch` for the runner (see `providers.py`).
"""

import datetime
import sqlite3
from collections.abc import Callable

from finance import credentials, sync_rows, web
from finance.sync import links, reasons, records, simplefin_reply, snapshots
from finance.sync.providers import (
    Provider,
    RequestLimitReached,
    ServiceClient,
    StopAllAccounts,
)
from finance.sync.simplefin_setup import (
    ACCESS_SECRET_NAME,
    DAILY_REQUEST_LIMIT,
    LIMIT_REACHED_MESSAGE,
    SIMPLEFIN_LABEL,
)

# SimpleFIN allows 90 days per request. One less, because a request runs to
# "now", which is part-way through today.
DAYS_BACK_LIMIT = 89

PROTOCOL_VERSION = "2"
ACCOUNTS_PATH = "/accounts"

# The two HTTP answers that mean "a person has to do something".
HTTP_PAYMENT_REQUIRED = 402
HTTP_ACCESS_REFUSED = 403
STOP_REASONS_BY_HTTP_CODE = {
    HTTP_PAYMENT_REQUIRED: reasons.REASON_SUBSCRIPTION_NEEDS_ATTENTION,
    HTTP_ACCESS_REFUSED: reasons.REASON_ACCESS_TURNED_OFF,
}


def start_seconds(day: datetime.date) -> int:
    """Turn a date into the number SimpleFIN wants: 00:00 UTC in Unix seconds.

    Args:
        day: The calendar date.

    Returns:
        Whole seconds since 1 January 1970, UTC.
    """
    midnight = datetime.datetime.combine(day, datetime.time(), tzinfo=datetime.UTC)
    return int(midnight.timestamp())


def accounts_request(
    access: credentials.Secret,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    balances_only: bool = False,
) -> web.ServiceRequest:
    """Describe one request for the accounts.

    Nothing is sent beyond the protocol version and what is asked for here:
    no account filter, no names, no `pending`.

    Args:
        access: The saved access address.
        start: Ask for transactions on or after this date, or None.
        end: Ask for transactions before this date, or None.
        balances_only: True to ask for the accounts without transactions.

    Returns:
        The request, ready for a `ServiceClient`.
    """
    query = {"version": PROTOCOL_VERSION}
    if start is not None:
        query["start-date"] = str(start_seconds(start))
    if end is not None:
        query["end-date"] = str(start_seconds(end))
    if balances_only:
        query["balances-only"] = "1"
    return web.ServiceRequest(
        service=SIMPLEFIN_LABEL, base_url=access, path=ACCOUNTS_PATH, query=query
    )


def send_accounts_request(client: ServiceClient, request: web.ServiceRequest) -> str:
    """Send an accounts request, naming the two failures a person can fix.

    Args:
        client: The counting client.
        request: From `accounts_request`.

    Returns:
        The reply text.

    Raises:
        StopAllAccounts: For HTTP 403 (access turned off) or 402 (the
            subscription needs attention).
        web.ServiceError: For any other failure.
        RequestLimitReached: If the daily allowance is used up.
    """
    reason = None
    try:
        return client.send(request)
    except web.ServiceError as error:
        reason = STOP_REASONS_BY_HTTP_CODE.get(error.status_code)
        if reason is None:
            raise
    # Raised outside the `except` block, so the two errors are not linked.
    raise StopAllAccounts(reason)


def list_accounts(
    connection: sqlite3.Connection,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> list[simplefin_reply.SimpleFinAccount]:
    """Ask SimpleFIN which accounts it has, for the linking screen.

    One counted request, without transactions. Nothing is stored except the
    request count.

    Args:
        connection: An open connection from `db.connect()`.
        now: The current time; tests pass a fixed one.
        transport: What sends the request; tests pass a fake.

    Returns:
        The accounts.

    Raises:
        credentials.MissingSecretError: If Connect has not been done.
        credentials.UnsafeSecretError: If the secret is open to other users.
        StopAllAccounts, web.ServiceError, RequestLimitReached: If the
            request fails (see `send_accounts_request`).
        simplefin_reply.ReplyError: If the reply is the wrong shape.
    """
    access = credentials.read_secret(ACCESS_SECRET_NAME, SIMPLEFIN_LABEL)
    moment = now if now is not None else datetime.datetime.now().astimezone()
    client = ServiceClient(
        connection, None, PROVIDER, moment, transport, records.PURPOSE_ACCOUNT_LIST
    )
    text = send_accounts_request(client, accounts_request(access, balances_only=True))
    return simplefin_reply.read_account_list(text)


# Everything `list_accounts` can raise on purpose, for the Connections page to catch.
LIST_ERRORS = (
    credentials.MissingSecretError,
    credentials.UnsafeSecretError,
    StopAllAccounts,
    RequestLimitReached,
    simplefin_reply.ReplyError,
    web.ServiceError,
)


def describe_failure(error: Exception) -> str:
    """Write the sentence the Connections page shows when `list_accounts` fails.

    Args:
        error: One of the errors `list_accounts` documents.

    Returns:
        A fixed sentence. It never holds the access address or SimpleFIN's
        own text (each error here has a fixed message of its own).
    """
    if isinstance(error, StopAllAccounts):
        return reasons.describe(error.reason, SIMPLEFIN_LABEL, None)
    if isinstance(error, RequestLimitReached):
        stored_time = records.sync_time(error.try_again_after)
        return LIMIT_REACHED_MESSAGE.format(time=reasons.format_local(stored_time))
    if isinstance(error, credentials.MissingSecretError):
        return reasons.describe(reasons.REASON_NOT_SET_UP, SIMPLEFIN_LABEL, None)
    return str(error)


def read_usable_reply(text: str, today: datetime.date) -> simplefin_reply.ReadReply:
    """Read a reply that has transactions, stopping if none of it can be used.

    Args:
        text: The reply text.
        today: Today's date.

    Returns:
        The read reply.

    Raises:
        StopAllAccounts: With `reply_refused` for a reply of the wrong shape
            (raised outside the `except`), or with the reply's own reason when
            SimpleFIN says access was turned off.
    """
    reply = None
    try:
        reply = simplefin_reply.read_reply(text, today)
    except simplefin_reply.ReplyError:
        pass
    if reply is None:
        raise StopAllAccounts(reasons.REASON_REPLY_REFUSED)
    if reply.stop_all is not None:
        raise StopAllAccounts(reply.stop_all)
    return reply


def answer_for_link(
    link: links.AccountLink, reply: simplefin_reply.ReadReply
) -> list[sync_rows.SyncedRow] | str:
    """Pick one link's rows out of the reply, or the reason it has none.

    Args:
        link: The account's link.
        reply: The read reply.

    Returns:
        The account's rows, or a reason code.
    """
    # What SimpleFIN said went wrong comes first: rows sent beside an error
    # may be only part of the account's history.
    reported = reply.account_reasons.get(link.service_account_id)
    if reported is not None:
        return reported

    part = reply.accounts.get(link.service_account_id)
    if part is None:
        return reasons.REASON_ACCOUNT_NOT_IN_REPLY
    if part.refused:
        return reasons.REASON_REPLY_REFUSED
    return part.rows


def snapshot_for_link(
    link: links.AccountLink, reply: simplefin_reply.ReadReply
) -> snapshots.AccountSnapshot | None:
    """Pick one link's balance and holdings out of the reply.

    Args:
        link: The account's link.
        reply: The read reply.

    Returns:
        The snapshot, or None when SimpleFIN reported a problem with the
        account (its balance may then be an old one), left it out, or sent an
        account the app could not trust.
    """
    if link.service_account_id in reply.account_reasons:
        return None
    part = reply.accounts.get(link.service_account_id)
    return None if part is None else part.snapshot


def fetch(
    service_links: list[links.AccountLink],
    start_dates: dict[int, datetime.date],
    client: ServiceClient,
) -> dict[int, list[sync_rows.SyncedRow] | str]:
    """Fetch the rows of every linked SimpleFIN account with one request.

    The same reply holds each account's balance and holdings. Those go into
    `client.snapshots`, so saving them costs no extra request.

    Args:
        service_links: The SimpleFIN links to sync.
        start_dates: Link id -> first date to ask for. The request starts at
            the earliest of them.
        client: The counting client for this run.

    Returns:
        Link id -> that account's rows, or a reason code.

    Raises:
        StopAllAccounts: When nothing can be read for any account.
    """
    access = credentials.read_secret(ACCESS_SECRET_NAME, SIMPLEFIN_LABEL)
    request = accounts_request(access, start=min(start_dates.values()))
    text = send_accounts_request(client, request)
    reply = read_usable_reply(text, client.today)
    for link in service_links:
        snapshot = snapshot_for_link(link, reply)
        if snapshot is not None:
            client.snapshots[link.link_id] = snapshot
    return {link.link_id: answer_for_link(link, reply) for link in service_links}


def fetch_range(
    connection: sqlite3.Connection,
    start: datetime.date,
    end: datetime.date | None,
    purpose: str,
    secret_name: str = ACCESS_SECRET_NAME,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> str:
    """Ask SimpleFIN for one range of dates, outside of a sync.

    Used by the month check and by saving a sample; a sync uses `fetch`.

    Args:
        connection: An open connection from `db.connect()`.
        start: Ask for transactions on or after this date.
        end: Ask for transactions before this date, or None for "up to now".
        purpose: What the request is counted as, one of `records.PURPOSES`.
        secret_name: Which saved access address to use (the demo has its own).
        now: The current time; tests pass a fixed one.
        transport: What sends the request; tests pass a fake.

    Returns:
        The reply text, not read yet.

    Raises:
        credentials.MissingSecretError: If that access address is not saved.
        credentials.UnsafeSecretError: If the secret is open to other users.
        StopAllAccounts, web.ServiceError, RequestLimitReached: If the
            request fails (see `send_accounts_request`).
    """
    access = credentials.read_secret(secret_name, SIMPLEFIN_LABEL)
    moment = now if now is not None else datetime.datetime.now().astimezone()
    client = ServiceClient(connection, None, PROVIDER, moment, transport, purpose)
    return send_accounts_request(client, accounts_request(access, start, end))


# The SimpleFIN reader, as the runner knows it (registered in `registry.py`).
PROVIDER = Provider(
    method=sync_rows.METHOD_SIMPLEFIN,
    daily_request_limit=DAILY_REQUEST_LIMIT,
    fetch=fetch,
    days_back_limit=DAYS_BACK_LIMIT,
)
