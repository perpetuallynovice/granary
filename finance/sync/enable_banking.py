"""Asking Enable Banking for balances and transactions, one account at a time.

Enable Banking has an address per account. For each linked account this module
asks for the balance, then for the transactions, which can come in several
*pages*: each page carries a marker, and sending the marker back gets the next
page, until there is none. No row is handed over before every page is read.

One account's failure stays its own: it gets a reason code, and the next
account is asked as usual. A permission that has ended is noticed from its end
date, so nothing is sent for it. One the bank ended early is noticed from the
reply and noted, so nothing more is sent until it is renewed.

Reading the replies is `enable_banking_reply.py`'s job; the key and the login
belong to `enable_banking_setup.py`. At the bottom, `PROVIDER` bundles `fetch`
for the runner (see `providers.py`).
"""

import datetime
import sqlite3
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from finance import credentials, sync_rows, web
from finance.sync import consents, enable_banking_reply, links, reasons, records
from finance.sync.consents import BankConsent, ConsentAccount
from finance.sync.enable_banking_setup import (
    API_ADDRESS,
    DAILY_REQUEST_LIMIT,
    ENABLE_BANKING_LABEL,
    read_signing_key,
)
from finance.sync.providers import Provider, RequestLimitReached, ServiceClient

# Accounts can be linked only once this reader has been checked against a REAL
# reply (constitution: "Never invent a bank format"). That was done. Set
# this to False to stop new links if a reply ever turns out to be read wrongly.
READER_IS_CHECKED = True

# Many banks allow about 4 visits a day without a person there.
AUTOMATIC_GAP_HOURS = 6

# A reply longer than this is refused, never cut short.
MOST_PAGES = 30

# `default` gives exactly the dates asked for, or an error when the bank does not
# go back that far. `longest` gives what the bank has and never complains, which
# suits the first syncs, when any matching rows will do for the sign check.
STRATEGY_DEFAULT = "default"
STRATEGY_LONGEST = "longest"

# Enable Banking's own error words -> the app's reason. "ASPSP" is the bank
# world's word for a bank, "PSU" for the account holder. The first group all mean
# "a new login is needed".
REASON_BY_ERROR_WORD = {
    "EXPIRED_SESSION": reasons.REASON_CONSENT_EXPIRED,
    "CLOSED_SESSION": reasons.REASON_CONSENT_EXPIRED,
    "REVOKED_SESSION": reasons.REASON_CONSENT_EXPIRED,
    "SESSION_DOES_NOT_EXIST": reasons.REASON_CONSENT_EXPIRED,
    "ASPSP_PSU_ACTION_REQUIRED": reasons.REASON_CONSENT_EXPIRED,
    "ASPSP_ERROR": reasons.REASON_BANK_TRY_LATER,
    "ASPSP_TIMEOUT": reasons.REASON_BANK_TRY_LATER,
    "ASPSP_RATE_LIMIT_EXCEEDED": reasons.REASON_BANK_PAUSE,
    "WRONG_TRANSACTIONS_PERIOD": reasons.REASON_HISTORY_TOO_SHORT,
}
KNOWN_ERROR_WORDS = frozenset(REASON_BY_ERROR_WORD)

# After one of these on the balance request, asking for the rows as well would
# only fail the same way, or bother a bank that just asked for a pause.
REASONS_TO_STOP_ASKING = (
    reasons.REASON_CONSENT_EXPIRED,
    reasons.REASON_BANK_PAUSE,
    web.KIND_UNREACHABLE,
    web.KIND_NOT_SECURE,
)


@dataclass(frozen=True)
class Answer:
    """What one question to the bank brought: texts, or why there are none.

    Attributes:
        texts: The reply texts, one per page. Empty after a failure.
        entries: The transactions on those pages (empty for a balance).
        reason: A reason code when it failed, else None.
    """

    texts: tuple[str, ...] = ()
    entries: tuple[object, ...] = ()
    reason: str | None = None


@dataclass(frozen=True)
class CoveredAccount:
    """What is needed to ask about one account.

    Attributes:
        consent: The permission that covers it.
        account: The account's entry in it.
        signing_key: What requests are signed with.
    """

    consent: BankConsent
    account: ConsentAccount
    signing_key: web.SigningKey


def _send(
    client: ServiceClient, covered: CoveredAccount, what: str, query: dict[str, str]
) -> tuple[str | None, str | None]:
    """Send one request about an account, turning a failure into a reason.

    Args:
        client: The counting client.
        covered: The account.
        what: `balances` or `transactions`.
        query: The query values.

    Returns:
        `(reply text, None)`, or `(None, reason code)`.

    Raises:
        web.ServiceError: Only when the key cannot sign, which no account
            could get past.
        RequestLimitReached: If the app's daily limit is reached.
    """
    # `quote` keeps an odd ID from changing which address is asked.
    request_id = urllib.parse.quote(covered.account.request_id, safe="")
    request = web.ServiceRequest(
        service=ENABLE_BANKING_LABEL,
        base_url=API_ADDRESS,
        path=f"/accounts/{request_id}/{what}",
        query=query,
        signing_key=covered.signing_key,
        known_error_codes=KNOWN_ERROR_WORDS,
    )
    try:
        return client.send(request), None
    except web.ServiceError as error:
        if error.kind == web.KIND_BAD_KEY:
            raise
        reason = REASON_BY_ERROR_WORD.get(error.service_code)
        reason = reason or reasons.reason_for_service_error(error)
    if reason == reasons.REASON_CONSENT_EXPIRED:
        consents.mark_withdrawn(client.connection, covered.consent, client.now)
    return None, reason


def ask_for_balance(client: ServiceClient, covered: CoveredAccount) -> Answer:
    """Ask for an account's balances.

    Args:
        client: The counting client.
        covered: The account.

    Returns:
        One reply text, or the reason there is none.
    """
    text, reason = _send(client, covered, "balances", {})
    return Answer(reason=reason) if text is None else Answer(texts=(text,))


def ask_for_rows(
    client: ServiceClient,
    covered: CoveredAccount,
    start: datetime.date,
    end: datetime.date | None = None,
    strategy: str = STRATEGY_DEFAULT,
) -> Answer:
    """Ask for an account's transactions, page after page.

    Args:
        client: The counting client.
        covered: The account.
        start: The first day to ask for.
        end: The last day to ask for, or None for "up to now".
        strategy: `STRATEGY_DEFAULT` or `STRATEGY_LONGEST`.

    Returns:
        Every page, or the reason the account has none: one page that fails
        or is the wrong shape, or a page too many, gives up all of them.
    """
    query = {"date_from": start.isoformat(), "strategy": strategy}
    if end is not None:
        query["date_to"] = end.isoformat()

    texts: list[str] = []
    entries: list[object] = []
    while len(texts) < MOST_PAGES:
        text, reason = _send(client, covered, "transactions", query)
        if text is None:
            return Answer(reason=reason)
        try:
            page = enable_banking_reply.read_transaction_page(text)
        except enable_banking_reply.ReplyError:
            return Answer(reason=reasons.REASON_REPLY_REFUSED)
        texts.append(text)
        entries.extend(page.entries)
        if page.continuation_key is None:
            return Answer(tuple(texts), tuple(entries))
        query = {**query, "continuation_key": page.continuation_key}
    return Answer(reason=reasons.REASON_REPLY_REFUSED)


def read_answer(
    answer: Answer, currency: str, first_date: datetime.date, today: datetime.date
) -> list[sync_rows.SyncedRow] | str:
    """Turn every page of an account into rows, or a reason code.

    Args:
        answer: From `ask_for_rows`.
        currency: The account's currency.
        first_date: The first day that was asked for.
        today: Today's date.

    Returns:
        The rows, or why there are none.
    """
    if answer.reason is not None:
        return answer.reason
    try:
        return enable_banking_reply.read_rows(
            list(answer.entries), currency, first_date, today
        )
    except enable_banking_reply.MissingReferenceError:
        return reasons.REASON_NO_LASTING_REFERENCE
    except enable_banking_reply.ReplyError:
        return reasons.REASON_REPLY_REFUSED


def find_covered_account(
    client: ServiceClient, service_account_id: str, signing_key: web.SigningKey
) -> CoveredAccount | str:
    """Find the running permission that covers an account.

    Args:
        client: The counting client (for its connection and time).
        service_account_id: The account's lasting ID, as its link holds it.
        signing_key: What requests are signed with.

    Returns:
        What is needed to ask about it, or a reason code. Nothing is sent.
    """
    found = consents.find_for_account(client.connection, service_account_id)
    if found is None:
        return reasons.REASON_ACCOUNT_NOT_IN_REPLY
    consent, account = found
    if consents.has_ended(consent, client.now):
        return reasons.REASON_CONSENT_EXPIRED
    return CoveredAccount(consent, account, signing_key)


def _fetch_one(
    link: links.AccountLink,
    start: datetime.date,
    client: ServiceClient,
    signing_key: web.SigningKey,
) -> list[sync_rows.SyncedRow] | str:
    """Fetch one linked account: its balance, then its rows.

    The balance goes into `client.snapshots`, where it is safe from whatever
    happens to the rows afterwards.

    Args:
        link: The account's link.
        start: The first day to ask for.
        client: The counting client for this run.
        signing_key: What requests are signed with.

    Returns:
        The rows, or a reason code.
    """
    covered = find_covered_account(client, link.service_account_id, signing_key)
    if isinstance(covered, str):
        return covered

    currency = covered.account.currency
    balance = ask_for_balance(client, covered)
    if balance.reason is None:
        client.snapshots[link.link_id] = enable_banking_reply.read_balances(
            balance.texts[0], currency, client.today
        )
    else:
        # Said out loud: an account whose rows arrive must not look complete.
        client.snapshots[link.link_id] = enable_banking_reply.unreadable_balance(
            currency, "the request for it failed"
        )
    if balance.reason in REASONS_TO_STOP_ASKING:
        return balance.reason

    is_confirmed = link.sign_status == links.SIGN_CONFIRMED
    strategy = STRATEGY_DEFAULT if is_confirmed else STRATEGY_LONGEST
    try:
        answer = ask_for_rows(client, covered, start, strategy=strategy)
    except RequestLimitReached:
        return reasons.REASON_STOPPED_PART_WAY
    # By now the bank was visited, so "could not be reached" would be wrong: the
    # 6-hour rule would take it for a visit that never happened.
    if answer.reason in (web.KIND_UNREACHABLE, web.KIND_NOT_SECURE):
        return reasons.REASON_STOPPED_PART_WAY
    # Both requests failed the same way: one cause, which the account's stop
    # reports. Without a reading it is simply an account with no balance.
    if balance.reason is not None and answer.reason == balance.reason:
        del client.snapshots[link.link_id]
    return read_answer(answer, currency, start, client.today)


def fetch(
    service_links: list[links.AccountLink],
    start_dates: dict[int, datetime.date],
    client: ServiceClient,
) -> dict[int, list[sync_rows.SyncedRow] | str]:
    """Fetch every linked Enable Banking account, one after the other.

    Args:
        service_links: The Enable Banking links to sync.
        start_dates: Link id -> first date to ask for.
        client: The counting client for this run.

    Returns:
        Link id -> that account's rows, or a reason code.

    Raises:
        credentials.MissingSecretError, credentials.UnsafeSecretError: If the
            key is not saved, or is open to other users.
        web.ServiceError: If the key cannot sign.
        RequestLimitReached: If the daily limit was already reached at the
            first account.
    """
    signing_key = read_signing_key()
    answers: dict[int, list[sync_rows.SyncedRow] | str] = {}
    for link in service_links:
        try:
            answers[link.link_id] = _fetch_one(
                link, start_dates[link.link_id], client, signing_key
            )
        except RequestLimitReached:
            # Not one request was sent for this account. Accounts already dealt
            # with keep their rows, balances and reasons. When it is the first
            # one, the error goes on, because it knows when to try again.
            if not answers:
                raise
            answers[link.link_id] = reasons.REASON_REQUEST_LIMIT_REACHED
    return answers


def make_client(
    connection: sqlite3.Connection,
    purpose: str,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> ServiceClient:
    """Make the counting client for requests outside a sync.

    Args:
        connection: An open connection from `db.connect()`.
        purpose: What the requests are counted as, one of `records.PURPOSES`.
        now: The current time; tests pass a fixed one.
        transport: What sends the requests; tests pass a fake.

    Returns:
        The client.
    """
    moment = now if now is not None else datetime.datetime.now().astimezone()
    return ServiceClient(connection, None, PROVIDER, moment, transport, purpose)


def fetch_account_range(
    client: ServiceClient,
    service_account_id: str,
    start: datetime.date,
    end: datetime.date,
) -> list[sync_rows.SyncedRow] | str:
    """Fetch one account's rows for a range of dates, outside a sync.

    Used by the month check. Nothing is stored.

    Args:
        client: From `make_client`.
        service_account_id: The account's lasting ID.
        start: The first day to ask for.
        end: The last day to ask for.

    Returns:
        The rows, or a reason code.

    Raises:
        credentials.MissingSecretError, credentials.UnsafeSecretError,
        web.ServiceError, RequestLimitReached: As `fetch`.
    """
    covered = find_covered_account(client, service_account_id, read_signing_key())
    if isinstance(covered, str):
        return covered
    answer = ask_for_rows(client, covered, start, end)
    return read_answer(answer, covered.account.currency, start, client.today)


# Everything a command or page that talks to Enable Banking can raise on purpose.
EXPECTED_ERRORS = (
    credentials.MissingSecretError,
    credentials.UnsafeSecretError,
    RequestLimitReached,
    web.ServiceError,
)


def describe_failure(error: Exception) -> str:
    """Write the sentence for one of `EXPECTED_ERRORS`.

    Args:
        error: The error.

    Returns:
        A fixed sentence, without a key, an ID or the service's own words.
    """
    if isinstance(error, RequestLimitReached):
        return reasons.describe(
            reasons.REASON_REQUEST_LIMIT_REACHED,
            ENABLE_BANKING_LABEL,
            records.sync_time(error.try_again_after),
        )
    if isinstance(error, credentials.MissingSecretError):
        return reasons.describe(reasons.REASON_NOT_SET_UP, ENABLE_BANKING_LABEL, None)
    return str(error)


# The Enable Banking reader, as the runner knows it (registered in `registry.py`).
PROVIDER = Provider(
    method=sync_rows.METHOD_ENABLE_BANKING,
    daily_request_limit=DAILY_REQUEST_LIMIT,
    fetch=fetch,
    automatic_gap_hours=AUTOMATIC_GAP_HOURS,
)
