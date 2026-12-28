"""Tests for saving balances and holdings at every sync.

Most tests run a whole sync through the real SimpleFIN reader with an invented
reply, because the point is what ends up in the database. No test touches the
network, and every amount is invented.
"""

import datetime
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
import simplefin_replies as replies
from conftest import capital_one_card_file, load_sample_brokerage

from finance import queries, records, uploads, web
from finance.sync import links, runner, simplefin, snapshots, status
from finance.sync import records as sync_records

NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)
# Accounts are linked before they sync, as in real use.
LINKED_AT = NOW - datetime.timedelta(days=30)
DAY = datetime.date(2026, 12, 16)
AS_OF = simplefin.start_seconds(DAY)

Sync = Callable[..., runner.SyncReport]


@pytest.fixture
def sync(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Sync:
    """Return a helper that syncs against an invented SimpleFIN reply."""
    replies.save_invented_access_address(monkeypatch, tmp_path)

    def run(
        *accounts: dict,
        errlist: tuple = (),
        now: datetime.datetime = NOW,
        started_by: str = "button",
        error: BaseException | None = None,
    ) -> runner.SyncReport:
        text = replies.reply(list(accounts), [], errlist)
        replies.use_transport(monkeypatch, replies.FakeTransport(text, error))
        return runner.run_sync(connection, started_by, now=now)

    return run


def bank_account(
    connection: sqlite3.Connection, name: str = "Card", sign: str = "unchecked"
) -> int:
    """Helper: a card account linked under its own name, with a sign status."""
    account_id = records.add_account(
        connection, name, "Test Bank", "p1", "USD", "capital_one_card"
    )
    link_id = links.link_account(connection, account_id, "simplefin", name, LINKED_AT)
    if sign != "unchecked":
        links.set_sign_status(connection, link_id, sign, NOW)
    return account_id


def brokerage_account(connection: sqlite3.Connection, name: str = "Invest") -> int:
    """Helper: a linked brokerage account."""
    account_id = records.add_account(
        connection, name, "Test Brokerage", "p1", "USD", "schwab_brokerage"
    )
    links.link_account(connection, account_id, "simplefin", name, LINKED_AT)
    return account_id


def part(name: str = "Card", **changes: object) -> dict:
    """Helper: one account of a reply, with a balance of 1,234.56."""
    values = replies.account(name, name, "con-1", "USD", [])
    values.update({"balance": "1234.56", "balance-date": AS_OF, **changes})
    return values


def saved(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every saved balance as (account, day, cents, proven, holdings)."""
    rows = connection.execute(
        "SELECT account_id, as_of_date, balance_cents, signs_proven, holding_count"
        " FROM balance_snapshots ORDER BY snapshot_id"
    ).fetchall()
    return [tuple(row) for row in rows]


def warnings(connection: sqlite3.Connection) -> list[str]:
    """Helper: the sentences for what the last sync did not save."""
    return [item.text for item in snapshots.current_problems(connection)]


def problems(connection: sqlite3.Connection) -> list[str]:
    """Helper: every recorded problem code."""
    rows = connection.execute("SELECT problem FROM snapshot_problems").fetchall()
    return sorted(row[0] for row in rows)


def outcome(report: runner.SyncReport, account_id: int) -> tuple[str, str | None]:
    """Helper: how one account ended."""
    (found,) = [r for r in report.results if r.account_id == account_id]
    return found.outcome, found.reason


# --- which balances are saved, and how they are marked ---------------------------


def test_a_waiting_sign_check_saves_the_balance_as_not_proven(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the rows are still held back."""
    account_id = bank_account(connection)
    row = replies.transaction("t-1", "-5.00", AS_OF)

    report = sync(part(transactions=[row]))

    assert outcome(report, account_id) == ("stopped", "sign_unchecked")
    assert saved(connection) == [(account_id, "2026-12-16", 123456, 0, 0)]
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_a_confirmed_account_saves_a_proven_balance(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: a card that owes money stays negative."""
    account_id = bank_account(connection, sign="confirmed")
    sync(part(balance="-61.90"))
    assert saved(connection) == [(account_id, "2026-12-16", -6190, 1, 0)]


def test_a_refused_account_saves_nothing(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: a refused account is the exception, and no second warning about it."""
    bank_account(connection, sign="refused")
    sync(part())
    assert saved(connection) == []
    assert warnings(connection) == []


def card_with_csv(connection: sqlite3.Connection, sign: str) -> int:
    """Helper: a linked card whose CSV holds three purchases."""
    account_id = bank_account(connection, sign=sign)
    rows = [
        (f"2026-12-{day}", "SHOP", amount, "")
        for day, amount in ((10, "10.01"), (11, "20.02"), (12, "30.03"))
    ]
    uploads.load_upload(connection, account_id, "a.csv", capital_one_card_file(rows))
    return account_id


def same_three(sign: str) -> list[dict]:
    """Helper: those three purchases as SimpleFIN rows, with a chosen sign."""
    amounts = (("10", "10.01"), ("11", "20.02"), ("12", "30.03"))
    return [
        replies.transaction(
            f"s-{day}",
            sign + amount,
            simplefin.start_seconds(datetime.date(2026, 12, int(day))),
        )
        for day, amount in amounts
    ]


def test_the_sign_verdict_of_the_same_sync_decides(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: a check that passes during this sync already proves the balance."""
    account_id = card_with_csv(connection, "unchecked")
    sync(part(transactions=same_three("-")))
    assert saved(connection) == [(account_id, "2026-12-16", 123456, 1, 0)]


def test_signs_that_flip_during_a_sync_save_nothing(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: a confirmed account found wrong in this very sync saves nothing."""
    account_id = card_with_csv(connection, "confirmed")
    report = sync(part(transactions=same_three("")))
    assert outcome(report, account_id) == ("stopped", "sign_mismatch")
    assert saved(connection) == []
    assert warnings(connection) == []


def test_refused_rows_still_save_the_balance(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: one bad transaction does not cost the day's balance.

    Its rows were not compared this time, so nothing vouches for today's sign.
    """
    account_id = bank_account(connection, sign="confirmed")
    bad_row = replies.transaction("t-1", "1.234", AS_OF)
    report = sync(part(transactions=[bad_row]))
    assert outcome(report, account_id) == ("stopped", "reply_refused")
    assert saved(connection) == [(account_id, "2026-12-16", 123456, 0, 0)]


def test_one_accounts_problem_does_not_stop_the_others(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: a reported bank problem saves nothing for that account only."""
    good = bank_account(connection, "Good", "confirmed")
    bank_account(connection, "Reported", "confirmed")
    sync(
        part("Good"),
        part("Reported"),
        errlist=(replies.error("act.failed", account_id="Reported"),),
    )
    assert [row[0] for row in saved(connection)] == [good]
    assert warnings(connection) == ["Reported: the last sync saved no balance."]


def test_another_currency_saves_nothing_and_says_so(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the app cannot know which of the two is right."""
    bank_account(connection, sign="confirmed")
    sync(part(currency="EUR"))
    assert saved(connection) == []
    assert problems(connection) == ["currency_differs"]
    (sentence,) = warnings(connection)
    assert sentence.startswith("Card: SimpleFIN sent a balance in another currency")


def test_an_unreadable_balance_is_named_and_the_next_good_sync_clears_it(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: an unreadable balance is named and the next good sync clears it."""
    bank_account(connection, sign="confirmed")
    sync(part(balance="1.234"))
    (sentence,) = warnings(connection)
    assert sentence == (
        "Card: no booked balance could be read from SimpleFIN, so none was saved."
    )
    sync(part(), now=NOW + datetime.timedelta(hours=1))
    assert warnings(connection) == []


def test_a_failure_while_saving_never_changes_how_the_sync_ended(
    connection: sqlite3.Connection, sync: Sync, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the rows stay stored, and the problem is recorded."""
    account_id = bank_account(connection, sign="confirmed")

    def fail(*_args: object) -> None:
        raise RuntimeError("SECRET text")

    monkeypatch.setattr(snapshots, "insert_snapshot", fail)
    row = replies.transaction("t-1", "-5.00", AS_OF)
    report = sync(part(transactions=[row]))

    assert outcome(report, account_id) == ("done", None)
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    assert problems(connection) == ["save_failed"]


def test_one_account_that_cannot_even_record_its_failure_stops_no_other(
    connection: sqlite3.Connection, sync: Sync, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the database is busy for the first account only, notes included."""
    bank_account(connection, "One", "confirmed")
    second = bank_account(connection, "Two", "confirmed")
    real_save = snapshots.save_snapshot

    def busy_for_one(
        connection: sqlite3.Connection, run_id: int, link: object, *rest: object
    ) -> None:
        if link.account_name == "One":
            raise sqlite3.OperationalError("database is locked")
        real_save(connection, run_id, link, *rest)

    def always_busy(*_args: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(snapshots, "save_snapshot", busy_for_one)
    monkeypatch.setattr(snapshots, "record_save_failure", always_busy)
    report = sync(part("One"), part("Two"))

    assert {result.outcome for result in report.results} == {"done"}
    assert [row[0] for row in saved(connection)] == [second]
    # Never silent: the page notices the missing balance by itself.
    assert warnings(connection) == ["One: the last sync saved no balance."]


def test_a_crash_while_storing_rows_keeps_the_balances(
    connection: sqlite3.Connection, sync: Sync, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: even when storing the rows goes wrong unexpectedly."""
    bank_account(connection, "One", "confirmed")
    bank_account(connection, "Two", "confirmed")

    def fail(*_args: object) -> None:
        raise RuntimeError("SECRET text")

    monkeypatch.setattr(uploads, "load_sync", fail)
    report = sync(part("One"), part("Two"))
    assert {result.reason for result in report.results} == {"unexpected_error"}
    # Neither account's signs were compared in this sync, so neither is proven.
    assert [row[3] for row in saved(connection)] == [0, 0]


def test_skipped_accounts_and_a_failed_request_save_nothing(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: automatic sync off, then SimpleFIN out of reach."""
    bank_account(connection, sign="confirmed")
    (link,) = links.list_links(connection)
    links.set_automatic_sync(connection, link.link_id, False)
    sync(part(), started_by="daily")
    assert saved(connection) == []
    assert warnings(connection) == []

    sync(part(), error=web.ServiceError("SimpleFIN", "unreachable", None))
    assert saved(connection) == []
    assert warnings(connection) == ["Card: the last sync saved no balance."]


def test_a_used_up_request_limit_saves_nothing(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: no request is sent, so there is no balance to save."""
    account_id = bank_account(connection, sign="confirmed")
    an_hour_ago = NOW - datetime.timedelta(hours=1)
    for _ in range(simplefin.DAILY_REQUEST_LIMIT):
        sync_records.record_request(
            connection, None, "simplefin", an_hour_ago, purpose="sample"
        )

    report = sync(part(holdings=[replies.holding()]))

    assert outcome(report, account_id) == ("stopped", "request_limit_reached")
    assert web.send_service_request.requests == []
    assert saved(connection) == []
    holdings = connection.execute("SELECT COUNT(*) FROM holding_snapshots")
    assert holdings.fetchone()[0] == 0


# --- a day's value --------------------------------------------------------------


def test_two_syncs_on_one_day_are_both_kept_and_the_later_one_counts(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: two syncs on one day are both kept and the later one counts."""
    account_id = bank_account(connection, sign="confirmed")
    sync(part(balance="100.00"))
    sync(part(balance="90.00"), now=NOW + datetime.timedelta(hours=3))
    assert [row[2] for row in saved(connection)] == [10000, 9000]
    assert snapshots.latest_balances(connection)[account_id].balance_cents == 9000


def test_an_older_day_fetched_later_is_not_the_latest(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the bank's own day comes before the time of fetching."""
    account_id = bank_account(connection, sign="confirmed")
    sync(part(balance="100.00"))
    earlier = simplefin.start_seconds(datetime.date(2026, 12, 14))
    later = NOW + datetime.timedelta(hours=3)
    sync(part(balance="90.00", **{"balance-date": earlier}), now=later)
    latest = snapshots.latest_balances(connection)[account_id]
    assert (latest.balance_cents, latest.as_of_date) == (10000, DAY)


# --- the mark --------------------------------------------------------------------


def make_balance(signs_proven: bool) -> snapshots.LatestBalance:
    """Helper: an invented balance."""
    return snapshots.LatestBalance(-6190, "USD", DAY, signs_proven, None)


def test_an_unproven_balance_always_carries_its_mark() -> None:
    """Check: one wording, wherever a balance is written."""
    proven, unproven = make_balance(True), make_balance(False)
    assert snapshots.describe_balance(proven) == "-61.90 USD on 16 Dec 2026"
    assert snapshots.describe_balance(unproven) == (
        "-61.90 USD on 16 Dec 2026, sign not proven"
    )
    assert snapshots.balance_mark(True) == ""


def test_one_unproven_balance_marks_the_whole_total() -> None:
    """Check: what later charts and totals must ask."""
    assert snapshots.all_proven([make_balance(True), make_balance(True)])
    assert not snapshots.all_proven([make_balance(True), make_balance(False)])


def test_the_account_list_shows_the_mark(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the Data Management page's text comes with the mark already in it."""
    bank_account(connection)
    sync(part())
    (text,) = queries.list_account_statuses(connection)["latest_balance_text"]
    assert text == "1,234.56 USD on 16 Dec 2026, sign not proven"


# --- brokerage accounts -----------------------------------------------------------


def test_a_brokerage_sync_saves_holdings_and_touches_nothing_else(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: with transactions in the reply that must be ignored."""
    account_id = load_sample_brokerage(connection)["Invented Individual"]
    links.link_account(connection, account_id, "simplefin", "Invest", LINKED_AT)
    before = queries.get_account_status(connection, account_id)
    activity = "SELECT COUNT(*) FROM investment_activity"
    rows_before = connection.execute(activity).fetchone()[0]
    trade = replies.transaction("t-1", "-50.00", AS_OF, description="BUY")

    report = sync(
        part(
            "Invest",
            transactions=[trade],
            holdings=[replies.holding(), replies.holding(symbol="")],
        )
    )

    assert outcome(report, account_id) == ("done", None)
    assert saved(connection) == [(account_id, "2026-12-16", 123456, 1, 2)]
    held = connection.execute(
        "SELECT position, symbol, shares_hundred_millionths, market_value_cents,"
        " cost_basis_cents, as_of_date FROM holding_snapshots ORDER BY position"
    ).fetchall()
    assert [tuple(row) for row in held] == [
        (1, "AAA1", 55_000_000_000, 10_588_480, 5500, "2026-12-16"),
        (2, "", 55_000_000_000, 10_588_480, 5500, "2026-12-16"),
    ]
    assert queries.get_account_status(connection, account_id) == before
    assert connection.execute(activity).fetchone()[0] == rows_before
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_a_brokerage_account_ignores_a_bad_transaction(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: rows it would never store cannot stop it."""
    account_id = brokerage_account(connection)
    bad_row = replies.transaction("t-1", "1.23456", AS_OF)
    report = sync(part("Invest", transactions=[bad_row]))
    assert outcome(report, account_id) == ("done", None)
    assert len(saved(connection)) == 1


def test_a_negative_brokerage_balance_is_not_proven(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: a negative brokerage balance is not proven."""
    brokerage_account(connection)
    sync(part("Invest", balance="-0.01"))
    assert [row[3] for row in saved(connection)] == [0]


def test_holdings_beside_an_unreadable_balance_are_kept_but_not_proven(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the day's holdings are not lost, and nothing vouches for them."""
    brokerage_account(connection)
    sync(part("Invest", balance="1.234", holdings=[replies.holding()]))
    assert saved(connection) == []
    held = connection.execute("SELECT signs_proven FROM holding_snapshots").fetchall()
    assert [row[0] for row in held] == [0]
    assert problems(connection) == ["balance_unreadable"]


def test_a_brokerage_account_with_no_holdings_list_is_named(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the balance is saved, and the count is unknown, not 0."""
    account_id = brokerage_account(connection)
    reply_part = part("Invest")
    del reply_part["holdings"]
    sync(reply_part)
    assert saved(connection) == [(account_id, "2026-12-16", 123456, 1, None)]
    assert warnings(connection) == ["Invest: SimpleFIN sent no list of holdings."]


def test_a_brokerage_link_does_not_widen_the_request(
    connection: sqlite3.Connection, sync: Sync, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: alone, it asks from today only."""
    brokerage_account(connection)
    sync(part("Invest"))
    transport = web.send_service_request
    assert transport.requests[0].query["start-date"] == str(
        simplefin.start_seconds(NOW.astimezone().date())
    )


def test_a_brokerage_account_ends_done_with_nothing_to_report(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: it brings no trades, and that is not a problem."""
    brokerage_account(connection)
    report = sync(part("Invest"))
    assert report.results[0].outcome == "done"
    assert status.describe_report(report) == []


def test_unlinking_keeps_every_saved_balance(
    connection: sqlite3.Connection, sync: Sync
) -> None:
    """Check: the edge case; its warnings go, its history stays."""
    brokerage_account(connection)
    sync(part("Invest", holdings=[replies.holding()]))
    (link,) = links.list_links(connection)
    links.unlink_account(connection, link.link_id)
    assert len(saved(connection)) == 1
    assert connection.execute("SELECT COUNT(*) FROM holding_snapshots").fetchone()[0]
    assert warnings(connection) == []


# --- credit cards at Enable Banking -----------------------------------------------


@pytest.mark.parametrize(
    ("service", "account_type", "cents", "proven"),
    [
        ("enable_banking", "credit_card", 5000, 0),
        ("enable_banking", "credit_card", -5000, 1),
        ("enable_banking", "credit_card", 0, 1),
        ("enable_banking", "checking", 5000, 1),
        # SimpleFIN keeps today's rule.
        ("simplefin", "credit_card", 5000, 1),
    ],
)
def test_a_positive_card_balance_from_enable_banking_is_never_proven(
    connection: sqlite3.Connection,
    service: str,
    account_type: str,
    cents: int,
    proven: int,
) -> None:
    """Check: it is saved, but marked, even when the rows' signs match."""
    account_id = records.add_account(
        connection, "Card", "Test Bank", "p2", "EUR", "easybank_card", account_type
    )
    link_id = links.link_account(connection, account_id, service, "one", LINKED_AT)
    links.set_sign_status(connection, link_id, "confirmed", NOW)
    [link] = links.list_links(connection)
    run_id = sync_records.start_run(connection, "button", NOW)
    snapshot = snapshots.AccountSnapshot("EUR", DAY, cents, None, None)

    snapshots.save_snapshot(connection, run_id, link, snapshot, True, NOW)

    assert saved(connection) == [(account_id, "2026-12-16", cents, proven, None)]
