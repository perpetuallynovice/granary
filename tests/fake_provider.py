"""A fake bank-data service for tests only. No network, no real data.

The parts of a sync that every service shares are tested without any real one, so
the tests need something to sync from. This module makes it: a fake *transport*
(the thing that normally sends a request over the internet) that answers with
invented JSON, and a fake *provider* (the reader for the service) that sends
one request through the real `ServiceClient` and turns the JSON back into
`SyncedRow`s.

The reply format here is INVENTED for the tests. It is NOT SimpleFIN's, so
nothing in this file pretends to be a real bank. Real readers are
built from saved real replies.

To use it, call `use_transport(monkeypatch, transport)` so the client sends to
the fake instead of `web.send_service_request`.
"""

import datetime
import json
import sqlite3
import threading
from collections.abc import Callable

import pytest
from sync_stand_in import synced_row

from finance import records, web
from finance.sync import links
from finance.sync.providers import Provider, ServiceClient
from finance.sync_rows import SyncedRow

FAKE_SERVICE_ADDRESS = "https://fake-bank.invalid/sim"
FAKE_SERVICE_LABEL = "SimpleFIN"
CONFIRMED_AT = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
# The longest a slow service waits for its test.
LONGEST_WAIT_SECONDS = 10


def fake_row(
    transaction_id: str,
    txn_date: datetime.date,
    amount_cents: int,
    description: str,
    currency: str = "USD",
    is_posted: bool = True,
) -> SyncedRow:
    """Build one invented synced row (see `tests/sync_stand_in.py`).

    Args:
        transaction_id: The invented service ID.
        txn_date: The row's date.
        amount_cents: The signed amount in whole cents.
        description: The row's text.
        currency: The currency code.
        is_posted: False for a pending row.

    Returns:
        The row.
    """
    return synced_row(
        transaction_id, txn_date, amount_cents, description, currency, is_posted
    )


class FakeTransport:
    """Stands in for `web.send_service_request`.

    Attributes:
        requests: Every `ServiceRequest` it was asked to send.
    """

    def __init__(
        self,
        rows_by_service_id: dict[str, list[SyncedRow]],
        error: BaseException | None = None,
        answer_after: threading.Event | None = None,
    ) -> None:
        """Set what the fake answers.

        Args:
            rows_by_service_id: Invented service account ID -> its rows.
            error: An error to raise instead of answering.
            answer_after: Answer only once this event is set (to test slow
                services). An *event* is a flag one thread waits for and another
                one sets.
        """
        self.rows_by_service_id = rows_by_service_id
        self.error = error
        self.answer_after = answer_after
        self.requests: list[web.ServiceRequest] = []

    def __call__(self, request: web.ServiceRequest) -> str:
        """Record the request, then raise the chosen error or answer in JSON."""
        self.requests.append(request)
        if self.answer_after is not None:
            # Not for ever: a sync that waits for its own answer must fail its test.
            self.answer_after.wait(LONGEST_WAIT_SECONDS)
        if self.error is not None:
            raise self.error
        return json.dumps(
            {
                service_id: [_row_to_json(row) for row in rows]
                for service_id, rows in self.rows_by_service_id.items()
            }
        )


def _row_to_json(row: SyncedRow) -> dict:
    """Turn a row into plain JSON values (no checking, so tests can break it)."""
    return {
        "id": row.transaction_id,
        "date": row.txn_date.isoformat(),
        "amount": row.amount_cents,
        "description": row.description,
        "currency": row.currency,
        "posted": row.is_posted,
    }


def _row_from_json(values: dict) -> SyncedRow:
    """Turn JSON values back into a `SyncedRow`."""
    return SyncedRow(
        transaction_id=values["id"],
        txn_date=datetime.date.fromisoformat(values["date"]),
        amount_cents=values["amount"],
        currency=values["currency"],
        description=values["description"],
        is_posted=values["posted"],
    )


def fake_provider(
    rows_by_service_id: dict[str, list[SyncedRow]],
    method: str = "simplefin",
    limit: int = 24,
    transport_error: BaseException | None = None,
    per_account: dict[str, str] | None = None,
    answer_after: threading.Event | None = None,
    fetch_error: BaseException | None = None,
) -> tuple[Provider, FakeTransport]:
    """Build a fake provider and its fake transport.

    Args:
        rows_by_service_id: Invented service account ID -> rows to answer with.
        method: The service word to register as (one of the real three, since
            the database only accepts those).
        limit: The provider's daily request limit.
        transport_error: An error the transport raises when asked.
        per_account: Invented service account ID -> a reason code that stops
            just that account (such as `consent_expired`).
        answer_after: An event the transport waits for before answering.
        fetch_error: An error `fetch` raises before sending anything (for
            example `credentials.MissingSecretError("SimpleFIN")`).

    Returns:
        The provider and the transport (install it with `use_transport`).
    """
    transport = FakeTransport(rows_by_service_id, transport_error, answer_after)
    stops = per_account or {}

    def fetch(
        service_links: list[links.AccountLink],
        start_dates: dict[int, datetime.date],
        client: ServiceClient,
    ) -> dict[int, list[SyncedRow] | str]:
        if fetch_error is not None:
            raise fetch_error
        earliest = min(start_dates.values())
        request = web.ServiceRequest(
            FAKE_SERVICE_LABEL,
            FAKE_SERVICE_ADDRESS,
            "/accounts",
            {"start-date": earliest.isoformat()},
        )
        reply = json.loads(client.send(request))

        answers: dict[int, list[SyncedRow] | str] = {}
        for link in service_links:
            if link.service_account_id in stops:
                answers[link.link_id] = stops[link.service_account_id]
            elif link.service_account_id in reply:
                values = reply[link.service_account_id]
                answers[link.link_id] = [_row_from_json(item) for item in values]
        return answers

    return Provider(method, limit, fetch), transport


def use_transport(
    monkeypatch: pytest.MonkeyPatch, transport: Callable[[web.ServiceRequest], str]
) -> None:
    """Make every `ServiceClient` send through the fake instead of the network.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
        transport: The fake transport.
    """
    monkeypatch.setattr(web, "send_service_request", transport)


def link_two_accounts(connection: sqlite3.Connection) -> tuple[int, int]:
    """Create two invented bank accounts and link both to `simplefin`.

    Both links start with their sign already confirmed: the tests that use
    this are about the sync plumbing, not the sign check (which has its own
    tests and would otherwise refuse these accounts, as they have no CSV).

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The two account ids, linked as `fake-1` and `fake-2`.
    """
    first = records.add_account(
        connection, "Fake card one", "Test Bank", "p1", "USD", "capital_one_card"
    )
    second = records.add_account(
        connection, "Fake card two", "Test Bank", "p1", "USD", "capital_one_card"
    )
    for account, service_id in ((first, "fake-1"), (second, "fake-2")):
        # Linked before any sync a test runs, as in real use.
        linked_at = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
        link_id = links.link_account(
            connection, account, "simplefin", service_id, linked_at
        )
        links.set_sign_status(connection, link_id, "confirmed", CONFIRMED_AT)
    return first, second
