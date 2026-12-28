"""Tests for finance/sync/enable_banking.py: what is asked, and what comes back.

Every reply is invented and `FakeBank` stands in for the network.
"""

import datetime
import sqlite3
from pathlib import Path

import enable_banking_replies as replies
import pytest

from finance import credentials, web
from finance.sync import consents, enable_banking, links, records
from finance.sync.consents import ConsentAccount
from finance.sync.providers import RequestLimitReached, ServiceClient

NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
START = datetime.date(2026, 12, 1)
ROWS, BALANCE = "/transactions", "/balances"


@pytest.fixture(autouse=True)
def key_saved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An invented key in a temporary secrets folder."""
    replies.save_invented_key(monkeypatch, tmp_path)


def give_consent(
    connection: sqlite3.Connection,
    bank_name: str = replies.BANK_NAME,
    ids: tuple[str, ...] = ("1",),
    days: int = 100,
) -> consents.BankConsent:
    """Helper: a permission covering one invented account per ID."""
    accounts = [
        ConsentAccount(f"hash-{one}", f"uid-{one}", "Girokonto", "EUR", "CACC")
        for one in ids
    ]
    end = NOW + datetime.timedelta(days=days)
    return consents.save_consent(connection, bank_name, "DE", end, accounts, NOW)


def link(number: int = 1, sign: str = links.SIGN_CONFIRMED) -> links.AccountLink:
    """Helper: a link to the account with that number (link id = number)."""
    return links.AccountLink(
        number, number, f"M {number}", "enable_banking", f"hash-{number}", True, sign
    )


def make_client(
    connection: sqlite3.Connection, fake: replies.FakeBank
) -> ServiceClient:
    """Helper: a counting client that belongs to no run."""
    return enable_banking.make_client(connection, records.PURPOSE_SAMPLE, NOW, fake)


def fetch(
    connection: sqlite3.Connection,
    fake: replies.FakeBank,
    *asked: links.AccountLink,
) -> tuple[dict, ServiceClient]:
    """Helper: fetch the given links (just number 1 unless told otherwise)."""
    chosen = list(asked) or [link()]
    client = make_client(connection, fake)
    starts = {one.link_id: START for one in chosen}
    return enable_banking.fetch(chosen, starts, client), client


def ids(answer: object) -> list[str]:
    """Helper: the references of an account's rows."""
    assert isinstance(answer, list), answer
    return [row.transaction_id for row in answer]


def good_bank(**answers: object) -> replies.FakeBank:
    """Helper: a bank whose balance and rows both work, unless changed."""
    return replies.FakeBank(
        {
            BALANCE: answers.get("balance", replies.balances_reply(replies.balance())),
            ROWS: answers.get("rows", replies.page(replies.entry())),
        }
    )


def test_the_reader_is_switched_on() -> None:
    """Check: a real reply was checked on 2026-12-19."""
    assert enable_banking.READER_IS_CHECKED is True


def test_the_balance_is_asked_first_and_then_the_rows(
    connection: sqlite3.Connection,
) -> None:
    """Check: the two requests, and nothing more than the constitution allows."""
    give_consent(connection)
    fake = good_bank()
    answers, client = fetch(connection, fake)

    assert ids(answers[1]) == ["ref-1"]
    assert client.snapshots[1].balance_cents == 123456
    balance, rows = fake.requests
    assert (balance.path, balance.query) == ("/accounts/uid-1/balances", {})
    assert rows.path == "/accounts/uid-1/transactions"
    assert rows.query == {"date_from": "2026-12-01", "strategy": "default"}
    for request in fake.requests:
        assert (request.method, request.json_body) == ("GET", None)
        assert request.base_url == "https://api.enablebanking.com"


@pytest.mark.parametrize("sign", [links.SIGN_UNCHECKED, links.SIGN_REFUSED])
def test_unproven_signs_ask_for_the_longest_stretch(
    connection: sqlite3.Connection, sign: str
) -> None:
    """Check: the sign check needs old rows, so the bank gives what it has."""
    give_consent(connection)
    fake = good_bank()
    fetch(connection, fake, link(sign=sign))
    assert fake.requests[-1].query["strategy"] == "longest"


def test_an_odd_request_id_cannot_change_the_address(
    connection: sqlite3.Connection,
) -> None:
    """Check: slashes and question marks are escaped."""
    account = ConsentAccount("hash-1", "a/../b?c", "Girokonto", "EUR", "CACC")
    end = NOW + datetime.timedelta(days=9)
    consents.save_consent(connection, "Bank", "DE", end, [account], NOW)
    fake = good_bank()
    fetch(connection, fake)
    assert fake.paths()[0] == "/accounts/a%2F..%2Fb%3Fc/balances"


# --- pages ----------------------------------------------------------------------


def test_every_page_is_read_even_after_an_empty_one(
    connection: sqlite3.Connection,
) -> None:
    """Check: the marker goes back with the same question."""
    give_consent(connection)
    pages = [
        replies.page(replies.entry("a"), marker="m-1"),
        replies.page(marker="m-2"),
        replies.page(replies.entry("b")),
    ]
    fake = good_bank(rows=pages)
    answers, _ = fetch(connection, fake)

    assert ids(answers[1]) == ["a", "b"]
    sent = [request.query.get("continuation_key") for request in fake.requests[1:]]
    assert sent == [None, "m-1", "m-2"]
    assert {request.query["date_from"] for request in fake.requests[1:]} == {
        "2026-12-01"
    }


def test_thirty_pages_are_read_and_a_longer_reply_is_refused(
    connection: sqlite3.Connection,
) -> None:
    """Check: never cut short, and never asked for ever."""
    give_consent(connection)
    more = [replies.page(replies.entry(f"r-{n}"), marker="m") for n in range(29)]
    fake = good_bank(rows=[*more, replies.page(replies.entry("last"))])
    answers, _ = fetch(connection, fake)
    assert len(answers[1]) == 30

    endless = good_bank(rows=replies.page(replies.entry(), marker="m"))
    answers, client = fetch(connection, endless)
    assert answers[1] == "reply_refused"
    assert len(endless.requests) == 1 + 30
    assert client.snapshots[1].balance_cents == 123456


@pytest.mark.parametrize(
    ("last_page", "reason"),
    [
        (replies.service_error("ASPSP_ERROR"), "bank_try_later"),
        (replies.service_error(None, None, "timed_out"), "timed_out"),
        (replies.service_error(None, None, "unreachable"), "stopped_part_way"),
        (replies.service_error(None, None, "not_secure"), "stopped_part_way"),
        ("not a page", "reply_refused"),
        (replies.page(replies.entry("b", amount="?")), "reply_refused"),
        (replies.page(replies.entry(None)), "no_lasting_reference"),
    ],
)
def test_a_later_page_that_fails_gives_up_the_earlier_ones(
    connection: sqlite3.Connection, last_page: object, reason: str
) -> None:
    """Check: no rows at all, while the balance is kept."""
    give_consent(connection)
    fake = good_bank(rows=[replies.page(replies.entry("a"), marker="m"), last_page])
    answers, client = fetch(connection, fake)
    assert answers[1] == reason
    assert client.snapshots[1].balance_cents == 123456


# --- permissions that ended -----------------------------------------------------


def test_an_ended_permission_sends_nothing(connection: sqlite3.Connection) -> None:
    """Check: it is noticed from its date alone."""
    give_consent(connection, days=0)
    fake = good_bank()
    answers, client = fetch(connection, fake)
    assert answers == {1: "consent_expired"}
    assert fake.requests == []
    assert client.snapshots == {}


def test_an_account_no_permission_covers_sends_nothing(
    connection: sqlite3.Connection,
) -> None:
    """Check: an account missing after a renewal."""
    give_consent(connection, ids=("2",))
    fake = good_bank()
    answers, _ = fetch(connection, fake)
    assert answers == {1: "account_not_in_reply"}
    assert fake.requests == []


@pytest.mark.parametrize(
    "word",
    [
        "EXPIRED_SESSION",
        "CLOSED_SESSION",
        "REVOKED_SESSION",
        "SESSION_DOES_NOT_EXIST",
        "ASPSP_PSU_ACTION_REQUIRED",
    ],
)
def test_a_withdrawn_permission_is_noted_and_then_left_alone(
    connection: sqlite3.Connection, word: str
) -> None:
    """Check: one request, not one more for the rows or for the next account."""
    give_consent(connection, ids=("1", "2"))
    fake = good_bank(balance=replies.service_error(word, 401, "refused"))
    answers, _ = fetch(connection, fake, link(1), link(2))

    assert answers == {1: "consent_expired", 2: "consent_expired"}
    assert fake.paths() == ["/accounts/uid-1/balances"]
    [consent] = consents.list_consents(connection)
    assert consent.withdrawn_at == "2026-12-18T12:00:00+00:00"


# --- failures stay where they belong --------------------------------------------


def test_one_bank_failing_does_not_stop_the_other(
    connection: sqlite3.Connection,
) -> None:
    """Check: whichever of the two comes first."""
    give_consent(connection, "Bank one", ("1",))
    give_consent(connection, "Bank two", ("2",))
    broken = replies.service_error("ASPSP_ERROR")
    fake = replies.FakeBank(
        {
            "uid-1/balances": broken,
            "uid-1/transactions": broken,
            BALANCE: replies.balances_reply(replies.balance()),
            ROWS: replies.page(replies.entry()),
        }
    )
    answers, client = fetch(connection, fake, link(1), link(2))
    assert answers[1] == "bank_try_later"
    assert ids(answers[2]) == ["ref-1"]
    assert client.snapshots[2].balance_cents == 123456


def test_rows_are_kept_when_only_the_balance_fails(
    connection: sqlite3.Connection,
) -> None:
    """Check: what worked is kept, and the missing balance is a named problem."""
    give_consent(connection)
    fake = good_bank(balance=replies.service_error("ASPSP_TIMEOUT"))
    answers, client = fetch(connection, fake)
    assert ids(answers[1]) == ["ref-1"]
    [problem] = client.snapshots[1].problems
    assert problem.code == "balance_unreadable"


def test_a_bank_that_wants_a_pause_is_not_asked_for_the_rows(
    connection: sqlite3.Connection,
) -> None:
    """Check: "too many visits" on the balance stops there."""
    give_consent(connection)
    fake = good_bank(balance=replies.service_error("ASPSP_RATE_LIMIT_EXCEEDED", 429))
    answers, _ = fetch(connection, fake)
    assert answers == {1: "bank_pause"}
    assert len(fake.requests) == 1


def test_a_bank_that_cannot_go_back_far_enough_says_so(
    connection: sqlite3.Connection,
) -> None:
    """Check: the reason that asks for a CSV."""
    give_consent(connection)
    fake = good_bank(rows=replies.service_error("WRONG_TRANSACTIONS_PERIOD"))
    answers, _ = fetch(connection, fake)
    assert answers == {1: "history_too_short"}


def test_a_key_that_cannot_sign_stops_every_account(
    connection: sqlite3.Connection,
) -> None:
    """Check: the real sender refuses before connecting; the error goes on."""
    give_consent(connection)
    credentials.save_secret("enable_banking_private_key", "not a key")
    client = enable_banking.make_client(connection, records.PURPOSE_SAMPLE, NOW)
    with pytest.raises(web.ServiceError) as caught:
        enable_banking.fetch([link()], {1: START}, client)
    assert caught.value.kind == "bad_key"


def test_without_a_key_nothing_is_fetched(connection: sqlite3.Connection) -> None:
    """Check: the runner turns this into "not set up"."""
    give_consent(connection)
    credentials.delete_secret("enable_banking_private_key")
    with pytest.raises(credentials.MissingSecretError):
        fetch(connection, good_bank())


def test_the_apps_own_limit_keeps_what_was_already_fetched(
    connection: sqlite3.Connection,
) -> None:
    """Check: the second account's balance stays; when nothing fits, all wait."""
    give_consent(connection, ids=("1", "2"))
    # 97 requests so far, so the first account's two fit and one more.
    for _ in range(97):
        records.record_request(
            connection, None, "enable_banking", NOW, purpose=records.PURPOSE_SAMPLE
        )
    answers, client = fetch(connection, good_bank(), link(1), link(2))
    assert ids(answers[1]) == ["ref-1"]
    assert answers[2] == "stopped_part_way"
    assert client.snapshots[2].balance_cents == 123456

    with pytest.raises(RequestLimitReached):
        fetch(connection, good_bank(), link(1), link(2))


# --- a range, for the month check -----------------------------------------------


def test_a_range_asks_for_both_ends(connection: sqlite3.Connection) -> None:
    """Check: the last day is sent too, and no balance is asked for."""
    give_consent(connection)
    fake = good_bank()
    rows = enable_banking.fetch_account_range(
        make_client(connection, fake), "hash-1", START, datetime.date(2026, 12, 15)
    )
    assert ids(rows) == ["ref-1"]
    [request] = fake.requests
    assert request.query == {
        "date_from": "2026-12-01",
        "date_to": "2026-12-15",
        "strategy": "default",
    }


def test_failures_have_fixed_sentences() -> None:
    """Check: what a page or command prints."""
    missing = credentials.MissingSecretError("Enable Banking")
    assert enable_banking.describe_failure(missing) == (
        "Enable Banking is not set up yet."
    )
    limit = enable_banking.describe_failure(RequestLimitReached(NOW))
    assert "limit reached for Enable Banking" in limit
    refused = web.ServiceError("Enable Banking", "refused", 401)
    assert enable_banking.describe_failure(refused) == str(refused)


def test_the_apps_own_limit_keeps_an_earlier_accounts_reason_and_balance(
    connection: sqlite3.Connection,
) -> None:
    """Check: "rows refused" must not turn into "limit reached"."""
    give_consent(connection, ids=("1", "2"))
    for _ in range(98):
        records.record_request(
            connection, None, "enable_banking", NOW, purpose=records.PURPOSE_SAMPLE
        )
    fake = good_bank(rows=replies.page(replies.entry(None)))
    answers, client = fetch(connection, fake, link(1), link(2))
    assert answers == {1: "no_lasting_reference", 2: "request_limit_reached"}
    assert client.snapshots[1].balance_cents == 123456


def test_one_outage_that_fails_both_requests_leaves_one_problem(
    connection: sqlite3.Connection,
) -> None:
    """Check: no unreadable balance beside the stop it shares a cause with."""
    give_consent(connection)
    broken = replies.service_error("ASPSP_TIMEOUT")
    answers, client = fetch(connection, good_bank(balance=broken, rows=broken))
    assert answers == {1: "bank_try_later"}
    assert client.snapshots == {}


def test_an_unreadable_balance_is_kept_when_the_rows_fail_differently(
    connection: sqlite3.Connection,
) -> None:
    """Check: two causes stay two problems."""
    give_consent(connection)
    fake = good_bank(
        balance=replies.service_error("ASPSP_TIMEOUT"),
        rows=replies.service_error("WRONG_TRANSACTIONS_PERIOD"),
    )
    answers, client = fetch(connection, fake)
    assert answers == {1: "history_too_short"}
    [problem] = client.snapshots[1].problems
    assert problem.code == "balance_unreadable"
