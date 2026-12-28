"""What a bank-data service's reader looks like, and the client it sends with.

A *provider* is the reader for one service (SimpleFIN or Enable Banking).
It is a small bundle: the service's name (`method`), how many requests a day
the service allows, and a `fetch` function that asks the service for the
newest rows.

Why `fetch` gets ALL of a service's linked accounts in one call: SimpleFIN
returns every account in a single request and allows only 24 requests a day,
so asking once per account would waste the allowance. Enable Banking loops
over its accounts inside its own `fetch`. Either way, `fetch` answers per
account, so one account can fail without stopping the others:

* To stop ONE account, `fetch` puts a reason code (a key of
  `reasons.REASON_TEXT`, such as `consent_expired`) in its answer.
* To stop ALL its accounts, `fetch` raises: `web.ServiceError`,
  `credentials.MissingSecretError`, `credentials.UnsafeSecretError`,
  `RequestLimitReached`, or `StopAllAccounts` with one of the app's own
  reason codes (for example SimpleFIN's "access was turned off"). Any other
  error the runner records as `unexpected_error`; its text is not stored.

The list of known providers lives in `finance/sync/registry.py`, not here: a
provider module (such as `simplefin.py`) imports this module for
`ServiceClient`, so this module must not import the providers back.

A `ServiceClient` is also used OUTSIDE a sync (Connect, listing accounts, the
month check, saving a sample). Those requests belong to no run but count
against the same daily limit; the client's `purpose` says which kind it is.
"""

import datetime
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from finance import sync_rows, web
from finance.sync import links, records, snapshots

HOURS_PER_DAY = 24


@dataclass(frozen=True)
class Provider:
    """The reader for one bank-data service.

    Attributes:
        method: The service's word, one of `sync_rows.SYNC_METHODS`.
        daily_request_limit: How many requests the service allows in 24
            hours (SimpleFIN: 24).
        fetch: `fetch(links, start_dates, client)` asks the service for the
            rows of every given link. `start_dates` maps each link id to the
            first date to ask for; `client` sends the requests. It returns a
            dict keyed by link id: a list of `SyncedRow` for an account that
            worked, or a reason code for one that did not.
        days_back_limit: How many days back the service can be asked for, or
            None when it has no fixed limit.
        automatic_gap_hours: How many hours start-up and daily syncs leave an
            account alone after its bank was last asked, or None for no such
            rule. The Sync button always asks.
    """

    method: str
    daily_request_limit: int
    fetch: Callable[
        [list[links.AccountLink], dict[int, datetime.date], ServiceClient],
        dict[int, list[sync_rows.SyncedRow] | str],
    ]
    days_back_limit: int | None = None
    automatic_gap_hours: int | None = None

    def __post_init__(self) -> None:
        """Refuse a method or limit the rest of the app could not use.

        Raises:
            ValueError: If `method` is not a sync service, the daily limit is
                not a positive whole number, or `days_back_limit` or
                `automatic_gap_hours` is set but is not one.
        """
        if self.method not in sync_rows.SYNC_METHODS:
            raise ValueError(f"{self.method!r} is not a bank-data service")
        if not _is_positive_whole_number(self.daily_request_limit):
            raise ValueError("the daily request limit must be a positive whole number")
        days_back = self.days_back_limit
        if days_back is not None and not _is_positive_whole_number(days_back):
            raise ValueError("the days-back limit must be a positive whole number")
        gap = self.automatic_gap_hours
        if gap is not None and not _is_positive_whole_number(gap):
            raise ValueError("the automatic gap must be a positive whole number")


def _is_positive_whole_number(value: object) -> bool:
    """Say whether a value is a whole number of at least 1.

    `True` and `False` are refused even though Python counts them as the
    numbers 1 and 0: a setting written as `True` is a mistake.

    Args:
        value: The value to check.

    Returns:
        True for 1, 2, 3 and so on.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return value >= 1


class StopAllAccounts(Exception):  # noqa: N818 (named for what it does)
    """A provider's way of stopping every one of its accounts with one reason.

    A provider raises it when the whole service is unusable for now, in a way
    the app has its own words for: SimpleFIN's access was turned off (HTTP
    403), its subscription needs payment (HTTP 402), or its reply had the
    wrong shape. The runner records `reason` for every account of the
    service. The service's own text is never part of it.

    Attributes:
        reason: A key of `reasons.REASON_TEXT`.
    """

    def __init__(self, reason: str) -> None:
        """Keep the reason code.

        Args:
            reason: A key of `reasons.REASON_TEXT`.
        """
        super().__init__(reason)
        self.reason = reason


class RequestLimitReached(Exception):  # noqa: N818 (reads better without Error)
    """A service's daily request allowance is used up.

    Attributes:
        try_again_after: When the oldest counted request leaves the 24-hour
            window, so one more may be sent.
    """

    def __init__(self, try_again_after: datetime.datetime) -> None:
        """Keep the time to try again.

        Args:
            try_again_after: When sending may resume.
        """
        super().__init__("request limit reached")
        self.try_again_after = try_again_after


class ServiceClient:
    """What a provider sends its requests with, for one service in one run.

    It counts every request in the database BEFORE sending it, and refuses to
    send once the service's daily allowance is reached.

    Attributes:
        requests_sent: How many requests this client has sent.
        snapshots: Link id -> the balance and holdings the service reported.
            `fetch` fills it beside the rows it returns; the runner saves them.
            It stands apart from the rows so that an account whose rows are
            refused can still have its balance saved.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        run_id: int | None,
        provider: Provider,
        now: datetime.datetime,
        transport: Callable[[web.ServiceRequest], str] | None = None,
        purpose: str = records.PURPOSE_SYNC,
    ) -> None:
        """Prepare a client.

        Args:
            connection: An open connection from `db.connect()`.
            run_id: The sync run the requests belong to, or None for requests
                outside a sync (Connect, the account list, ...).
            provider: The service's reader (for its method and limit).
            now: The current time.
            transport: What actually sends a request. Left out, it is
                `web.send_service_request`, looked up at the moment of each
                send (so a test can swap it for a fake that never touches the
                network).
            purpose: Why the requests are sent, one of `records.PURPOSES`.
                Only `records.PURPOSE_SYNC` has a run.
        """
        self._connection = connection
        self._run_id = run_id
        self._provider = provider
        self._now = now
        self._transport = transport
        self._purpose = purpose
        self.requests_sent = 0
        self.snapshots: dict[int, snapshots.AccountSnapshot] = {}

    @property
    def connection(self) -> sqlite3.Connection:
        """The database connection, for a reader that looks up its consents."""
        return self._connection

    @property
    def now(self) -> datetime.datetime:
        """The current time of this client."""
        return self._now

    @property
    def today(self) -> datetime.date:
        """The local calendar date of this client's `now`."""
        return self._now.astimezone().date()

    def _refuse_if_limit_reached(self) -> None:
        """Raise `RequestLimitReached` when the 24-hour allowance is used up."""
        sent_times = records.requests_in_last_day(
            self._connection, self._provider.method, self._now
        )
        limit = self._provider.daily_request_limit
        if len(sent_times) < limit:
            return

        # The request that must leave the window before one more fits.
        blocking_request = datetime.datetime.fromisoformat(
            sent_times[len(sent_times) - limit]
        )
        raise RequestLimitReached(
            blocking_request + datetime.timedelta(hours=HOURS_PER_DAY)
        )

    def send(self, request: web.ServiceRequest) -> str:
        """Send one request, counting it first.

        The request is written to the database and committed BEFORE it goes
        out, so the daily count can only be too high, never too low, even if
        the program is killed mid-request. A request that fails still counts.

        Args:
            request: What to send.

        Returns:
            The reply text.

        Raises:
            RequestLimitReached: If the allowance is used up (nothing is
                recorded or sent).
            web.ServiceError: If the request fails.
        """
        self._refuse_if_limit_reached()
        records.record_request(
            self._connection,
            self._run_id,
            self._provider.method,
            self._now,
            purpose=self._purpose,
        )
        self.requests_sent += 1
        transport = self._transport or web.send_service_request
        return transport(request)
