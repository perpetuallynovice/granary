"""Tests for finance/sync/simplefin.py: the requests and the provider.

A fake transport answers with invented replies; no test touches the network.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
import simplefin_replies as replies

from finance import credentials, web
from finance.sync import links, simplefin
from finance.sync.providers import ServiceClient, StopAllAccounts
from finance.sync_rows import SyncedRow

NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)
POSTED = 1_765_368_000
SECRET = credentials.Secret(replies.INVENTED_ACCESS_ADDRESS)


@pytest.fixture
def connected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Save the invented access address in a temporary secrets folder."""
    replies.save_invented_access_address(monkeypatch, tmp_path)


def sent_purposes(connection: sqlite3.Connection) -> list[str]:
    """Helper: the purpose of every counted request."""
    rows = connection.execute("SELECT purpose FROM sync_requests").fetchall()
    return [row[0] for row in rows]


# --- the request ----------------------------------------------------------------


def test_the_start_is_midnight_utc_in_unix_seconds() -> None:
    """Check: 18 September 2026 at 00:00 UTC."""
    assert simplefin.start_seconds(datetime.date(2026, 9, 18)) == 1_789_689_600


def test_a_plain_request_asks_for_version_2_and_nothing_else() -> None:
    """Check: a plain request asks for version 2 and nothing else."""
    request = simplefin.accounts_request(SECRET)

    assert request.query == {"version": "2"}
    assert (request.method, request.path) == ("GET", "/accounts")


def test_dates_and_balances_only_are_added_when_given() -> None:
    """Check: never `pending` or `account`."""
    start = datetime.date(2026, 9, 18)
    end = datetime.date(2026, 10, 18)

    request = simplefin.accounts_request(SECRET, start, end, balances_only=True)

    assert request.query == {
        "version": "2",
        "start-date": str(simplefin.start_seconds(start)),
        "end-date": str(simplefin.start_seconds(end)),
        "balances-only": "1",
    }


# --- the account list -----------------------------------------------------------


def test_list_accounts_sends_one_counted_balances_only_request(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: one request with purpose `account_list`."""
    transport = replies.FakeTransport(
        replies.reply(
            [replies.account("acc-1", "Card", "con-1")],
            [replies.connection("con-1", "Invented Bank")],
        )
    )

    listed = simplefin.list_accounts(connection, NOW, transport)

    assert [account.name for account in listed] == ["Card"]
    (request,) = transport.requests
    assert request.query == {"version": "2", "balances-only": "1"}
    assert sent_purposes(connection) == ["account_list"]


@pytest.mark.parametrize(
    ("status_code", "kind", "reason"),
    [
        (403, "refused", "access_turned_off"),
        (402, "unexpected_answer", "subscription_needs_attention"),
    ],
)
def test_403_and_402_stop_all_accounts_with_their_own_reason(
    connection: sqlite3.Connection,
    connected: None,
    status_code: int,
    kind: str,
    reason: str,
) -> None:
    """Check: what two HTTP codes mean."""
    transport = replies.FakeTransport(
        error=web.ServiceError("SimpleFIN", kind, status_code)
    )

    with pytest.raises(StopAllAccounts) as stopped:
        simplefin.list_accounts(connection, NOW, transport)

    assert stopped.value.reason == reason
    assert stopped.value.__context__ is None


def test_another_service_error_passes_through(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: the runner already knows what to do with it."""
    transport = replies.FakeTransport(
        error=web.ServiceError("SimpleFIN", "unreachable", None)
    )

    with pytest.raises(web.ServiceError):
        simplefin.list_accounts(connection, NOW, transport)


def test_no_saved_access_address_sends_nothing(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: MissingSecretError, and no request is counted."""
    replies.use_secrets_folder(monkeypatch, tmp_path)
    transport = replies.FakeTransport()

    with pytest.raises(credentials.MissingSecretError):
        simplefin.list_accounts(connection, NOW, transport)

    assert transport.requests == []
    assert sent_purposes(connection) == []


# --- fetch ----------------------------------------------------------------------


def make_link(link_id: int, service_account_id: str) -> links.AccountLink:
    """Helper: an invented SimpleFIN link."""
    return links.AccountLink(
        link_id, link_id, f"Card {link_id}", "simplefin", service_account_id, True
    )


def fetch_with(
    connection: sqlite3.Connection, transport: replies.FakeTransport
) -> dict[int, list[SyncedRow] | str]:
    """Helper: fetch for two links through a real client and a fake transport."""
    service_links = [make_link(1, "acc-1"), make_link(2, "acc-2")]
    start_dates = {1: datetime.date(2026, 12, 5), 2: datetime.date(2026, 9, 18)}
    run_id = connection.execute(
        "INSERT INTO sync_runs (started_by, started_at, status)"
        " VALUES ('button', ?, 'running')",
        (NOW.isoformat(),),
    ).lastrowid
    connection.commit()
    client = ServiceClient(connection, run_id, simplefin.PROVIDER, NOW, transport)
    return simplefin.fetch(service_links, start_dates, client)


def account_with_row(account_id: str, amount: str = "-12.34") -> dict:
    """Helper: an invented account with one posted row."""
    row = replies.transaction("row-" + account_id, amount, POSTED)
    return replies.account(account_id, "Card", "con-1", "USD", [row])


def test_two_links_get_their_rows_from_one_request(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: one `sync` request from the earliest start date; extras ignored."""
    transport = replies.FakeTransport(
        replies.reply(
            [account_with_row(name) for name in ("acc-1", "acc-2", "unlinked")], []
        )
    )

    answers = fetch_with(connection, transport)

    assert set(answers) == {1, 2}
    assert [row.transaction_id for row in answers[1]] == ["row-acc-1"]
    assert [row.transaction_id for row in answers[2]] == ["row-acc-2"]
    (request,) = transport.requests
    assert request.query == {"version": "2", "start-date": "1789689600"}
    assert sent_purposes(connection) == ["sync"]


def test_a_linked_account_missing_from_the_reply_is_stopped_alone(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: `account_not_in_reply` for one, rows for the other."""
    transport = replies.FakeTransport(replies.reply([account_with_row("acc-2")], []))

    answers = fetch_with(connection, transport)

    assert answers[1] == "account_not_in_reply"
    assert len(answers[2]) == 1


def test_a_refused_account_part_is_reply_refused_for_that_link(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: one bad part does not touch the other."""
    transport = replies.FakeTransport(
        replies.reply(
            [account_with_row("acc-1", "1.234"), account_with_row("acc-2")], []
        )
    )

    answers = fetch_with(connection, transport)

    assert answers[1] == "reply_refused"
    assert len(answers[2]) == 1


def test_an_unreadable_reply_stops_every_account(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: a ReplyError becomes `StopAllAccounts("reply_refused")`."""
    with pytest.raises(StopAllAccounts) as stopped:
        fetch_with(connection, replies.FakeTransport("<html>maintenance</html>"))

    assert stopped.value.reason == "reply_refused"


def test_fetch_without_a_secret_raises_missing_secret(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: the runner records this as `not_set_up`."""
    replies.use_secrets_folder(monkeypatch, tmp_path)

    with pytest.raises(credentials.MissingSecretError):
        fetch_with(connection, replies.FakeTransport())


def test_simplefin_is_the_registered_provider() -> None:
    """Check: the runner finds this reader for `simplefin` links."""
    from finance.sync import registry

    assert registry.PROVIDERS["simplefin"] is simplefin.PROVIDER
    assert simplefin.PROVIDER.days_back_limit == 89
    assert simplefin.PROVIDER.daily_request_limit == 24


# --- SimpleFIN's errors ---------------------------------------------------------


def test_an_error_about_an_account_beats_its_rows(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: `act.missingdata` stops the account instead of storing a part."""
    transport = replies.FakeTransport(
        replies.reply(
            [account_with_row("acc-1"), account_with_row("acc-2")],
            [],
            [replies.error("act.missingdata", account_id="acc-1")],
        )
    )

    answers = fetch_with(connection, transport)

    assert answers[1] == "bank_try_later"
    assert len(answers[2]) == 1


def test_gen_auth_in_a_reply_raises_stop_all_accounts(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: `gen.auth` is the same as HTTP 403."""
    transport = replies.FakeTransport(
        replies.reply([], [], [replies.error("gen.auth")])
    )

    with pytest.raises(StopAllAccounts) as stopped:
        fetch_with(connection, transport)

    assert stopped.value.reason == "access_turned_off"


# --- balances and holdings --------------------------------------------------------


def test_fetch_hands_over_balances_with_the_same_single_request(
    connection: sqlite3.Connection, connected: None
) -> None:
    """Check: which accounts get a snapshot at all."""
    bad_row = replies.transaction("t-1", "1.234", POSTED)
    accounts = [
        replies.account("good", "One", "con-1", "USD", []),
        replies.account("bad-rows", "Two", "con-1", "USD", [bad_row]),
        replies.account("reported", "Three", "con-2", "USD", []),
        replies.account("bad-currency", "Four", "con-1", "points", []),
    ]
    reply = replies.reply(accounts, [], [replies.error("con.auth", "con-2")])
    transport = replies.FakeTransport(reply)
    names = ["good", "bad-rows", "reported", "bad-currency", "missing"]
    service_links = [
        links.AccountLink(number, number, name, "simplefin", name, True)
        for number, name in enumerate(names, start=1)
    ]
    run_id = connection.execute(
        "INSERT INTO sync_runs (started_by, started_at, status)"
        " VALUES ('button', '2026-12-16T05:30:00+00:00', 'running')"
    ).lastrowid
    client = ServiceClient(connection, run_id, simplefin.PROVIDER, NOW, transport)

    answers = simplefin.fetch(
        service_links, dict.fromkeys(range(1, 6), NOW.date()), client
    )

    assert len(transport.requests) == client.requests_sent == 1
    assert "balances-only" not in transport.requests[0].query
    assert sorted(client.snapshots) == [1, 2]
    assert client.snapshots[1].balance_cents == 10000
    assert answers[1] == []
    assert answers[2] == "reply_refused"
