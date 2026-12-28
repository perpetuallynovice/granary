"""Tests for finance/sync/runner.py: running a sync through a fake service.

Everything is invented. The fake service lives in tests/fake_provider.py; no
request ever reaches the network, and the clock is a fixed time.
"""

import dataclasses
import datetime
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import simplefin_replies as replies
from conftest import capital_one_card_file, copy_of
from fake_provider import (
    fake_provider,
    fake_row,
    link_two_accounts,
    use_transport,
)

from finance import category_jobs, credentials, records, uploads, web
from finance.sync import links, reasons, runner, simplefin, snapshots
from finance.sync import records as sync_records
from finance.sync.providers import Provider, ServiceClient, StopAllAccounts

UTC = datetime.UTC
NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)
DAY = datetime.date(2026, 12, 10)


def invented_rows(prefix: str, count: int = 2) -> list:
    """Helper: a few invented posted rows with odd cents."""
    return [
        fake_row(f"{prefix}-{number}", DAY, -(450 + number * 7), f"Shop {number}")
        for number in range(1, count + 1)
    ]


def two_account_service(
    **options: object,
) -> tuple[dict[str, Provider], object]:
    """Helper: a fake service holding rows for fake-1 and fake-2."""
    rows = {"fake-1": invented_rows("a"), "fake-2": invented_rows("b", 1)}
    provider, transport = fake_provider(rows, **options)
    return {"simplefin": provider}, transport


def link_confirmed(
    connection: sqlite3.Connection, account: int, service: str, service_id: str
) -> None:
    """Helper: link an account whose sign check has already passed."""
    link_id = links.link_account(connection, account, service, service_id)
    links.set_sign_status(connection, link_id, "confirmed", NOW)


def upload_count(connection: sqlite3.Connection, account_id: int) -> int:
    """Helper: how many uploads an account has."""
    return connection.execute(
        "SELECT COUNT(*) FROM uploads WHERE account_id = ?", (account_id,)
    ).fetchone()[0]


def by_account(report: runner.SyncReport) -> dict[int, runner.AccountSyncResult]:
    """Helper: a report's results keyed by account id."""
    return {result.account_id: result for result in report.results}


def assert_run_closed(connection: sqlite3.Connection, run_id: int) -> None:
    """Helper: the run is finished and the lock is gone."""
    run = connection.execute(
        "SELECT status, finished_at FROM sync_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    assert run["status"] == "finished"
    assert run["finished_at"] is not None
    assert connection.execute("SELECT COUNT(*) FROM sync_lock").fetchone()[0] == 0


# --- the button path ------------------------------------------------------------


def test_the_button_syncs_every_linked_account_like_a_csv(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: one upload per account with its rows."""
    first, second = link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", providers, NOW)

    results = by_account(report)
    assert [results[first].outcome, results[second].outcome] == ["done", "done"]
    assert results[first].load_result.rows_added == 2
    assert results[second].load_result.rows_added == 1
    assert report.requests_by_service == {"simplefin": 1}
    assert len(transport.requests) == 1
    for account in (first, second):
        assert upload_count(connection, account) == 1
    methods = {row[0] for row in connection.execute("SELECT method FROM uploads")}
    assert methods == {"simplefin"}
    done_uploads = connection.execute(
        "SELECT upload_id FROM sync_run_accounts WHERE outcome = 'done'"
    ).fetchall()
    assert len(done_uploads) == 2
    assert_run_closed(connection, report.run_id)


def test_syncing_the_same_reply_again_adds_nothing(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a second run adds 0 rows and both are still done."""
    first, second = link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)
    runner.run_sync(connection, "button", providers, NOW)

    later = NOW + datetime.timedelta(hours=1)
    report = runner.run_sync(connection, "button", providers, later)

    for result in report.results:
        assert result.outcome == "done"
        assert result.load_result.rows_added == 0
    assert upload_count(connection, first) == 2
    assert upload_count(connection, second) == 2
    stored = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert stored == 3


def test_one_account_the_service_stops_does_not_stop_the_other(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: consent_expired on one, and no login is opened."""
    first, second = link_two_accounts(connection)
    providers, transport = two_account_service(
        per_account={"fake-1": "consent_expired"}
    )
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", providers, NOW)

    results = by_account(report)
    assert (results[first].outcome, results[first].reason) == (
        "stopped",
        "consent_expired",
    )
    assert results[second].outcome == "done"
    assert len(transport.requests) == 1
    assert upload_count(connection, first) == 0


def test_a_refused_reply_stores_nothing_for_that_account_only(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a broken row refuses the whole reply."""
    first, second = link_two_accounts(connection)
    broken = [fake_row("a-1", DAY, 12.5, "Float amount"), fake_row("", DAY, -100, "x")]
    provider, transport = fake_provider(
        {"fake-1": broken, "fake-2": invented_rows("b")}
    )
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    results = by_account(report)
    assert (results[first].outcome, results[first].reason) == (
        "stopped",
        "reply_refused",
    )
    assert results[second].outcome == "done"
    assert upload_count(connection, first) == 0


def test_a_link_the_provider_leaves_out_is_stopped(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a missing account becomes account_not_in_reply."""
    first, second = link_two_accounts(connection)
    provider, transport = fake_provider({"fake-1": invented_rows("a")})
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    results = by_account(report)
    assert results[first].outcome == "done"
    assert results[second].reason == "account_not_in_reply"


@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (credentials.MissingSecretError("SimpleFIN is not set up yet"), "not_set_up"),
        (credentials.UnsafeSecretError("chmod 600 /x"), "unsafe_secret"),
        (RuntimeError("invented secret text"), "unexpected_error"),
    ],
)
def test_a_provider_that_raises_stops_all_its_accounts(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    raised: BaseException,
    reason: str,
) -> None:
    """Check: secret problems and bugs become one fixed reason for every account."""
    link_two_accounts(connection)
    provider, transport = fake_provider({}, fetch_error=raised)
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    assert [result.reason for result in report.results] == [reason, reason]
    assert transport.requests == []
    stored = connection.execute("SELECT reason FROM sync_run_accounts").fetchall()
    assert {row[0] for row in stored} == {reason}
    assert_run_closed(connection, report.run_id)


def test_a_service_error_from_the_transport_stops_its_accounts(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: an unreachable service stops both accounts with `unreachable`."""
    link_two_accounts(connection)
    error = web.ServiceError("SimpleFIN", "unreachable", None)
    provider, transport = fake_provider({}, transport_error=error)
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    assert [result.reason for result in report.results] == ["unreachable"] * 2


def test_an_account_whose_service_has_no_reader_is_stopped(
    connection: sqlite3.Connection,
) -> None:
    """Check: a link to a service without a provider gets `no_reader`."""
    link_two_accounts(connection)

    report = runner.run_sync(connection, "button", {}, NOW)

    assert [result.reason for result in report.results] == ["no_reader"] * 2
    assert report.requests_by_service == {"simplefin": 0}


def test_one_services_failure_does_not_stop_another_service(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: enable_banking fails while simplefin accounts finish."""
    first, second = link_two_accounts(connection)
    third = records.add_account(
        connection, "Fake card three", "Test Bank", "p2", "USD", "capital_one_card"
    )
    link_confirmed(connection, third, "enable_banking", "eb-1")
    providers, transport = two_account_service()
    failing, _ = fake_provider(
        {}, method="enable_banking", fetch_error=RuntimeError("x")
    )
    providers["enable_banking"] = failing
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", providers, NOW)

    results = by_account(report)
    assert results[first].outcome == results[second].outcome == "done"
    assert results[third].reason == "unexpected_error"
    assert_run_closed(connection, report.run_id)


def test_a_crash_on_the_second_account_keeps_the_first_and_the_next_service(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the review's case; One is already recorded when Two crashes."""
    first, second = link_two_accounts(connection)
    third = records.add_account(
        connection, "Fake card three", "Test Bank", "p2", "USD", "capital_one_card"
    )
    link_confirmed(connection, third, "enable_banking", "eb-1")
    rows = {"fake-1": invented_rows("a"), "fake-2": invented_rows("b")}
    simplefin, transport = fake_provider(rows | {"eb-1": invented_rows("c")})
    banking, _ = fake_provider({}, method="enable_banking")

    def fetch_with_balances(service_links: list, start_dates: dict, client) -> dict:
        for link in service_links:
            client.snapshots[link.link_id] = snapshots.AccountSnapshot(
                "USD", DAY, 5000, None, []
            )
        return simplefin.fetch(service_links, start_dates, client)

    providers = {
        "simplefin": dataclasses.replace(simplefin, fetch=fetch_with_balances),
        "enable_banking": banking,
    }
    use_transport(monkeypatch, transport)
    real_load = uploads.load_sync

    def crash_on_second(
        connection: sqlite3.Connection, account_id: int, *rest: object
    ) -> uploads.LoadResult:
        if account_id == second:
            raise sqlite3.OperationalError("database is locked")
        return real_load(connection, account_id, *rest)

    monkeypatch.setattr(uploads, "load_sync", crash_on_second)
    report = runner.run_sync(connection, "button", providers, NOW)

    results = by_account(report)
    assert results[first].outcome == results[third].outcome == "done"
    assert results[second].reason == "unexpected_error"
    proven = connection.execute(
        "SELECT account_id, signs_proven FROM balance_snapshots"
    ).fetchall()
    assert {tuple(row) for row in proven} == {(first, 1), (second, 0)}
    assert connection.execute("SELECT COUNT(*) FROM rate_fetches").fetchone()[0] == 1
    assert_run_closed(connection, report.run_id)


def test_an_account_whose_failure_cannot_be_recorded_is_still_named(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the database stays busy for every account; nothing goes silent."""
    for name in ("One", "Two"):
        account = records.add_account(
            connection, name, "Test Bank", "p1", "USD", "capital_one_card"
        )
        link_id = links.link_account(connection, account, "simplefin", name, NOW)
        links.set_sign_status(connection, link_id, "confirmed", NOW)
    provider, transport = fake_provider(
        {"One": invented_rows("a"), "Two": invented_rows("b")}
    )
    use_transport(monkeypatch, transport)
    later = NOW + datetime.timedelta(hours=1)

    def busy(*_args: object, **_options: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(uploads, "load_sync", busy)
        patched.setattr(sync_records, "record_result", busy)
        report = runner.run_sync(connection, "button", {"simplefin": provider}, later)

    # The button's report names both, and the rates were still looked after.
    assert [result.account_name for result in report.results] == ["One", "Two"]
    assert {result.reason for result in report.results} == {"unexpected_error"}
    assert connection.execute("SELECT COUNT(*) FROM rate_fetches").fetchone()[0] == 1
    assert_run_closed(connection, report.run_id)
    # The Data Management page names both too, until a sync works again.
    ended = "the last sync could not record how it ended for this account."
    assert [item.text for item in snapshots.current_problems(connection)] == [
        f"One: {ended}",
        f"Two: {ended}",
    ]

    runner.run_sync(
        connection,
        "button",
        {"simplefin": provider},
        later + datetime.timedelta(hours=1),
    )
    assert not any(
        ended in item.text for item in snapshots.current_problems(connection)
    )


def test_an_account_linked_after_the_last_sync_is_not_a_problem(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: it could not have been in that run."""
    runner.run_sync(connection, "button", {}, NOW)
    account = records.add_account(
        connection, "New", "Test Bank", "p1", "USD", "capital_one_card"
    )
    later = NOW + datetime.timedelta(minutes=5)
    links.link_account(connection, account, "simplefin", "new", later)
    assert snapshots.current_problems(connection) == []


def test_a_run_with_no_links_records_one_empty_finished_run(
    connection: sqlite3.Connection,
) -> None:
    """Check: an empty run is still recorded."""
    report = runner.run_sync(connection, "daily", {}, NOW)

    assert report.results == []
    assert report.already_running is None
    assert_run_closed(connection, report.run_id)


def test_a_refused_run_reports_who_holds_the_lock(
    connection: sqlite3.Connection,
) -> None:
    """Check: a fresh lock makes the second run return `already_running`."""
    sync_records.start_run(connection, "daily", NOW)

    report = runner.run_sync(
        connection, "button", {}, NOW + datetime.timedelta(minutes=1)
    )

    assert report.run_id is None
    assert report.already_running.started_by == "daily"
    assert report.results == []


# --- A sync stores exactly what a CSV-style load would --------------------------


def invented_thirty_rows() -> list:
    """Helper: 30 invented rows with odd cents, a refund, pending, same-day twins."""
    rows = []
    for number in range(1, 26):
        rows.append(
            fake_row(
                f"sc3-{number}",
                datetime.date(2026, 12, 1) + datetime.timedelta(days=number % 12),
                -(1000 + number * 13 + number % 7),
                f"Merchant {number}",
            )
        )
    rows.append(fake_row("sc3-refund", DAY, 2599, "Refund shop"))
    rows.append(fake_row("sc3-pending", DAY, -777, "Pending shop", is_posted=False))
    rows.append(fake_row("sc3-twin-a", DAY, -333, "Twin shop"))
    rows.append(fake_row("sc3-twin-b", DAY, -333, "Twin shop"))
    rows.append(fake_row("sc3-pending-2", DAY, -888, "Pending two", is_posted=False))
    return rows


def seed_csv(connection: sqlite3.Connection, account: int) -> None:
    """Helper: a CSV upload holding two purchases the sync also reports."""
    file_bytes = capital_one_card_file(
        [
            ("2026-12-02", "MERCHANT 1 SEATTLE", "10.26", ""),
            ("2026-12-05", "TWIN SHOP", "3.33", ""),
        ]
    )
    uploads.load_upload(
        connection,
        account,
        "seed.csv",
        file_bytes,
        datetime.datetime(2026, 12, 8, 9, 0),
    )


def snapshot(connection: sqlite3.Connection) -> dict:
    """Helper: what a load stored, without ids or upload times."""
    stored = connection.execute(
        "SELECT account_id, txn_date, amount_cents, currency, description, source,"
        " fingerprint, occurrence FROM transactions"
        " ORDER BY txn_date, amount_cents, description, fingerprint, occurrence"
    ).fetchall()
    total = connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0), COUNT(*) FROM v_effective_transactions"
    ).fetchone()
    marks = connection.execute(
        "SELECT COUNT(*), COALESCE(SUM(status = 'waiting'), 0) FROM possible_duplicates"
    ).fetchone()
    return {
        "rows": [tuple(row) for row in stored],
        "total": tuple(total),
        "marks": tuple(marks),
    }


def test_a_sync_stores_exactly_what_load_sync_stores(
    tmp_path: Path, empty_template: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the runner's path and a direct `load_sync` agree to the cent."""
    rows = invented_thirty_rows()
    via_runner = copy_of(empty_template, tmp_path / "runner.db")
    direct = copy_of(empty_template, tmp_path / "direct.db")
    accounts = []
    for database in (via_runner, direct):
        account = records.add_account(
            database, "Card", "Test Bank", "p1", "USD", "capital_one_card"
        )
        seed_csv(database, account)
        accounts.append(account)

    link_id = links.link_account(via_runner, accounts[0], "simplefin", "fake-1")
    # This compares the storing step, so the sign is already proven.
    links.set_sign_status(via_runner, link_id, "confirmed", NOW)
    provider, transport = fake_provider({"fake-1": rows})
    use_transport(monkeypatch, transport)
    runner.run_sync(via_runner, "button", {"simplefin": provider}, NOW)
    synced_at = NOW.astimezone().replace(tzinfo=None)
    uploads.load_sync(direct, accounts[1], "simplefin", rows, synced_at)

    assert snapshot(via_runner) == snapshot(direct)
    stored = snapshot(via_runner)
    assert stored["marks"][0] >= 1
    descriptions = [row[4] for row in stored["rows"]]
    assert "Pending shop" not in descriptions
    for database in (via_runner, direct):
        database.close()


# --- where a fetch starts -------------------------------------------------------


def test_fetch_start_date_follows_the_latest_stored_bank_row(
    connection: sqlite3.Connection,
) -> None:
    """Check: latest bank date minus the overlap; manual rows ignored; 90 days."""
    account = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    today = datetime.date(2026, 12, 16)
    first_time = runner.fetch_start_date(connection, account, today)
    assert first_time == today - datetime.timedelta(days=runner.FIRST_SYNC_DAYS)

    uploads.load_upload(
        connection,
        account,
        "a.csv",
        capital_one_card_file([("2026-12-03", "SHOP", "1.00", "")]),
        datetime.datetime(2026, 12, 8, 9, 0),
    )
    records.add_transaction(
        connection, account, datetime.date(2026, 12, 12), -100, "USD", "Manual"
    )

    start = runner.fetch_start_date(connection, account, today)

    assert start == datetime.date(2026, 12, 3) - datetime.timedelta(
        days=uploads.SYNC_OVERLAP_DAYS
    )


def test_the_provider_receives_each_links_start_date(
    connection: sqlite3.Connection,
) -> None:
    """Check: `fetch` gets exactly the dates `fetch_start_date` works out."""
    first, second = link_two_accounts(connection)
    uploads.load_upload(
        connection,
        first,
        "a.csv",
        capital_one_card_file([("2026-12-03", "SHOP", "1.00", "")]),
        datetime.datetime(2026, 12, 8, 9, 0),
    )
    received = {}

    def fetch(service_links, start_dates, client):
        received.update(start_dates)
        return {}

    provider = Provider("simplefin", 24, fetch)

    runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    by_link = {link.account_id: link.link_id for link in links.list_links(connection)}
    today = NOW.date()
    assert received == {
        by_link[first]: runner.fetch_start_date(connection, first, today),
        by_link[second]: runner.fetch_start_date(connection, second, today),
    }
    assert received[by_link[second]] == today - datetime.timedelta(days=90)


# --- which links a run includes -------------------------------------------------


def run_kind(
    connection: sqlite3.Connection,
    started_by: str,
    now: datetime.datetime,
    providers: dict[str, Provider],
) -> dict[int, runner.AccountSyncResult]:
    """Helper: run one sync and key its results by account."""
    return by_account(runner.run_sync(connection, started_by, providers, now))


def test_startup_skips_recently_synced_accounts_but_retries_failed_ones(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a done account 20 minutes old is left out."""
    first, second = link_two_accounts(connection)
    failing, transport = two_account_service(per_account={"fake-1": "refused"})
    use_transport(monkeypatch, transport)
    run_kind(connection, "button", NOW, failing)
    working, transport = two_account_service()
    use_transport(monkeypatch, transport)

    twenty_minutes = NOW + datetime.timedelta(minutes=20)
    results = run_kind(connection, "startup", twenty_minutes, working)

    assert results[first].outcome == "done"
    assert (results[second].outcome, results[second].reason) == (
        "skipped",
        "recently_synced",
    )

    sixty_one = NOW + datetime.timedelta(minutes=81)
    results = run_kind(connection, "startup", sixty_one, working)
    assert {result.outcome for result in results.values()} == {"done"}


def test_automatic_sync_off_leaves_an_account_out_of_startup_and_daily(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: automatic sync off leaves an account out of startup and daily."""
    first, second = link_two_accounts(connection)
    first_link = links.list_links(connection)[0]
    links.set_automatic_sync(connection, first_link.link_id, False)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)

    startup = run_kind(connection, "startup", NOW, providers)
    daily = run_kind(
        connection, "daily", NOW + datetime.timedelta(minutes=20), providers
    )
    button = run_kind(
        connection, "button", NOW + datetime.timedelta(minutes=40), providers
    )

    skipped_account = first_link.account_id
    assert startup[skipped_account].reason == "automatic_sync_off"
    assert daily[skipped_account].reason == "automatic_sync_off"
    assert button[skipped_account].outcome == "done"
    # The daily run does not apply the one-hour rule.
    other = second if skipped_account == first else first
    assert daily[other].outcome == "done"


def test_the_one_hour_rule_ignores_time_zones(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a result stored from a US clock and read on a Berlin clock."""
    link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)
    pacific = datetime.datetime(
        2026, 12, 16, 1, 0, tzinfo=ZoneInfo("America/Los_Angeles")
    )
    run_kind(connection, "button", pacific, providers)

    berlin_twenty_minutes_later = (pacific + datetime.timedelta(minutes=20)).astimezone(
        ZoneInfo("Europe/Berlin")
    )
    results = run_kind(connection, "startup", berlin_twenty_minutes_later, providers)

    assert {result.reason for result in results.values()} == {"recently_synced"}


# --- the daily request limit ----------------------------------------------------


def record_old_requests(
    connection: sqlite3.Connection, service: str, times: list[datetime.datetime]
) -> None:
    """Helper: put earlier requests in the database under an earlier run."""
    run_id = sync_records.start_run(
        connection, "daily", NOW - datetime.timedelta(days=3)
    )
    for moment in times:
        sync_records.record_request(connection, run_id, service, moment)
    sync_records.finish_run(connection, run_id, NOW - datetime.timedelta(days=3))


def test_the_daily_limit_lets_the_24th_request_through_and_stops_the_25th(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: 22 recorded, then the 23rd and 24th send, the 25th not."""
    link_two_accounts(connection)
    providers, transport = two_account_service(limit=24)
    use_transport(monkeypatch, transport)
    earlier = [
        NOW - datetime.timedelta(hours=2, minutes=minute) for minute in range(22)
    ]
    record_old_requests(connection, "simplefin", earlier)

    for _ in range(2):
        report = runner.run_sync(connection, "button", providers, NOW)
        assert {result.outcome for result in report.results} == {"done"}
    assert len(transport.requests) == 2

    blocked = runner.run_sync(connection, "button", providers, NOW)

    assert len(transport.requests) == 2
    assert {result.reason for result in blocked.results} == {"request_limit_reached"}
    oldest = min(earlier)
    expected = sync_records.sync_time(oldest + datetime.timedelta(hours=24))
    assert {result.try_again_after for result in blocked.results} == {expected}
    sentence = reasons.describe("request_limit_reached", "SimpleFIN", expected)
    assert reasons.format_local(expected) in sentence


def test_a_request_just_over_24_hours_old_does_not_count(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: 24 requests at 24h + 1s ago leave the allowance free."""
    link_two_accounts(connection)
    providers, transport = two_account_service(limit=24)
    use_transport(monkeypatch, transport)
    old = NOW - datetime.timedelta(hours=24, seconds=1)
    record_old_requests(connection, "simplefin", [old] * 24)

    report = runner.run_sync(connection, "button", providers, NOW)

    assert {result.outcome for result in report.results} == {"done"}
    assert len(transport.requests) == 1


def test_a_429_stops_the_service_and_still_counts(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: too_many_requests stops its accounts; the failed request is counted."""
    link_two_accounts(connection)
    error = web.ServiceError("SimpleFIN", "too_many_requests", 429)
    provider, transport = fake_provider({}, transport_error=error)
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    assert {result.reason for result in report.results} == {"too_many_requests"}
    counted = sync_records.requests_in_last_day(connection, "simplefin", NOW)
    assert len(counted) == 1
    assert report.requests_by_service == {"simplefin": 1}


def test_each_services_count_is_separate(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a full allowance at one service does not block another."""
    first, second = link_two_accounts(connection)
    third = records.add_account(
        connection, "Fake card three", "Test Bank", "p2", "USD", "capital_one_card"
    )
    link_confirmed(connection, third, "enable_banking", "eb-1")
    record_old_requests(
        connection, "simplefin", [NOW - datetime.timedelta(hours=1)] * 24
    )
    simple, transport = fake_provider(
        {
            "fake-1": invented_rows("a"),
            "fake-2": invented_rows("b"),
            "eb-1": invented_rows("e"),
        }
    )
    other, _ = fake_provider({}, method="enable_banking")
    use_transport(monkeypatch, transport)

    report = runner.run_sync(
        connection, "button", {"simplefin": simple, "enable_banking": other}, NOW
    )

    results = by_account(report)
    assert results[first].reason == "request_limit_reached"
    assert results[third].outcome == "done"


# --- records hold no text -------------------------------------------------------


def test_no_run_record_holds_any_row_text_or_secret(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no invented text, amount, ID or password in any record."""
    first, second = link_two_accounts(connection)
    rows = {
        "fake-1": [fake_row("zq-id-4711", DAY, -98765, "Zebra Boutique Invented")],
        "fake-2": [fake_row("zq-id-4712", DAY, 5432198, "Quokka Cafe Invented")],
    }
    provider, transport = fake_provider(rows)
    use_transport(monkeypatch, transport)
    providers = {"simplefin": provider}
    runner.run_sync(connection, "button", providers, NOW)
    stopped, transport = fake_provider(
        rows, per_account={"fake-1": "consent_expired"}, transport_error=None
    )
    use_transport(monkeypatch, transport)
    runner.run_sync(
        connection, "button", {"simplefin": stopped}, NOW + datetime.timedelta(hours=1)
    )
    broken, transport = fake_provider({"fake-1": [fake_row("", DAY, 1.5, "Bad")]})
    use_transport(monkeypatch, transport)
    runner.run_sync(
        connection, "button", {"simplefin": broken}, NOW + datetime.timedelta(hours=2)
    )
    erroring, _ = fake_provider(
        {}, fetch_error=RuntimeError("invented-password in https://x:y@bank.invalid")
    )
    runner.run_sync(
        connection, "button", {"simplefin": erroring}, NOW + datetime.timedelta(hours=3)
    )

    forbidden = ["Zebra", "Quokka", "98765", "5432198", "zq-id", "invented-password"]
    for table in (
        "sync_runs",
        "sync_run_accounts",
        "sync_requests",
        "sync_lock",
        "account_links",
    ):
        for row in connection.execute(f"SELECT * FROM {table}"):
            text = " ".join(str(value) for value in row)
            for word in forbidden:
                assert word not in text, (table, word)
    reasons_stored = {
        row[0]
        for row in connection.execute(
            "SELECT reason FROM sync_run_accounts WHERE reason IS NOT NULL"
        )
    }
    assert reasons_stored <= set(reasons.REASON_TEXT)


def test_a_database_error_while_storing_stops_only_that_service(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: an error outside `fetch` still leaves other services untouched."""
    first, second = link_two_accounts(connection)
    third = records.add_account(
        connection, "Fake card three", "Test Bank", "p2", "USD", "capital_one_card"
    )
    link_confirmed(connection, third, "enable_banking", "eb-1")
    providers, transport = two_account_service()
    other, _ = fake_provider({}, method="enable_banking")
    providers["enable_banking"] = other
    # One fake transport answers for both services.
    transport.rows_by_service_id["eb-1"] = invented_rows("e")
    use_transport(monkeypatch, transport)
    real_load_sync = uploads.load_sync

    def break_for_simplefin(connection, account_id, method, *arguments):
        if method == "simplefin":
            raise sqlite3.OperationalError("invented secret text")
        return real_load_sync(connection, account_id, method, *arguments)

    monkeypatch.setattr(uploads, "load_sync", break_for_simplefin)

    report = runner.run_sync(connection, "button", providers, NOW)

    results = by_account(report)
    assert results[first].reason == results[second].reason == "unexpected_error"
    assert results[third].outcome == "done"
    assert_run_closed(connection, report.run_id)


# --- provider pieces added for SimpleFIN ----------------------------------------


def no_fetch(*_args: object) -> dict:
    """Helper: a fetch that is never called by these tests."""
    return {}


def test_days_back_limit_must_be_a_positive_whole_number_or_none() -> None:
    """Check: 0, a negative number and a float are refused; None and 89 are fine."""
    assert Provider("simplefin", 24, no_fetch).days_back_limit is None
    assert Provider("simplefin", 24, no_fetch, days_back_limit=89).days_back_limit == 89
    for bad_limit in (0, -5, 89.0, "89", True):
        with pytest.raises(ValueError):
            Provider("simplefin", 24, no_fetch, days_back_limit=bad_limit)


def test_a_client_outside_a_run_records_its_purpose_and_no_run(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a `connect` client records one request with that purpose, no run."""
    provider, transport = fake_provider({})
    use_transport(monkeypatch, transport)
    client = ServiceClient(connection, None, provider, NOW, purpose="connect")

    client.send(web.ServiceRequest("SimpleFIN", "https://fake-bank.invalid/sim"))

    stored = connection.execute("SELECT run_id, purpose FROM sync_requests").fetchall()
    assert [(row["run_id"], row["purpose"]) for row in stored] == [(None, "connect")]
    assert client.requests_sent == 1


def test_stop_all_accounts_carries_its_reason() -> None:
    """Check: the exception keeps the reason code it was given."""
    error = StopAllAccounts("access_turned_off")
    assert error.reason == "access_turned_off"


# --- SimpleFIN through the runner -----------------------------------------------


def unix(day: datetime.date) -> int:
    """Helper: noon UTC on a day, in Unix seconds."""
    noon = datetime.datetime.combine(day, datetime.time(12), tzinfo=UTC)
    return int(noon.timestamp())


def simplefin_link(
    connection: sqlite3.Connection,
    name: str,
    service_id: str,
    csv_rows: list[tuple[str, str, str, str]],
    sign_status: str = "confirmed",
) -> int:
    """Helper: a card account holding invented CSV rows, linked to SimpleFIN."""
    account = records.add_account(
        connection, name, "Test Bank", "p1", "USD", "capital_one_card"
    )
    if csv_rows:
        uploads.load_upload(
            connection, account, "invented.csv", capital_one_card_file(csv_rows)
        )
    link_id = links.link_account(connection, account, "simplefin", service_id)
    if sign_status != "unchecked":
        links.set_sign_status(connection, link_id, sign_status, NOW)
    return account


def use_simplefin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rows_by_service_id: dict[str, list[dict]],
) -> replies.FakeTransport:
    """Helper: connect SimpleFIN (invented) and set what it answers."""
    replies.save_invented_access_address(monkeypatch, tmp_path)
    accounts = [
        replies.account(service_id, "Card", "con-1", "USD", rows)
        for service_id, rows in rows_by_service_id.items()
    ]
    transport = replies.FakeTransport(replies.reply(accounts, []))
    replies.use_transport(monkeypatch, transport)
    return transport


def sync_simplefin(
    connection: sqlite3.Connection, now: datetime.datetime = NOW
) -> runner.SyncReport:
    """Helper: one button sync with the real SimpleFIN reader."""
    return runner.run_sync(connection, "button", {"simplefin": simplefin.PROVIDER}, now)


def counted_amounts(connection: sqlite3.Connection, account: int) -> list[int]:
    """Helper: an account's amounts as every chart counts them."""
    rows = connection.execute(
        "SELECT amount_cents FROM v_effective_transactions WHERE account_id = ?"
        " ORDER BY amount_cents",
        (account,),
    ).fetchall()
    return [row[0] for row in rows]


def test_simplefin_rows_are_stored_like_a_csv_and_counted_once(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: scenarios 1-3, a row in both sources is counted once."""
    account = simplefin_link(
        connection,
        "Card",
        "acc-1",
        [("2026-12-10", "INVENTED CAFE BERLIN", "12.34", "")],
    )
    use_simplefin(
        monkeypatch,
        tmp_path,
        {
            "acc-1": [
                replies.transaction(
                    "t-1",
                    "-12.34",
                    unix(datetime.date(2026, 12, 12)),
                    description="Cafe (card purchase)",
                ),
                replies.transaction(
                    "t-2",
                    "-0.07",
                    unix(datetime.date(2026, 12, 14)),
                    description="Invented kiosk",
                ),
            ]
        },
    )

    report = sync_simplefin(connection)

    (result,) = report.results
    assert result.outcome == "done"
    assert result.load_result.rows_added == 2
    assert result.load_result.possible_duplicates == 1
    assert counted_amounts(connection, account) == [-1234, -7]


def test_a_second_identical_simplefin_sync_adds_nothing(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: a second identical SimpleFIN sync adds nothing."""
    account = simplefin_link(connection, "Card", "acc-1", [])
    use_simplefin(
        monkeypatch,
        tmp_path,
        {"acc-1": [replies.transaction("t-1", "-5.01", unix(DAY))]},
    )
    sync_simplefin(connection)

    report = sync_simplefin(connection, NOW + datetime.timedelta(hours=2))

    (result,) = report.results
    assert result.load_result.rows_added == 0
    assert counted_amounts(connection, account) == [-501]


def test_two_simplefin_accounts_share_one_request_and_get_an_upload_each(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: one request, one upload record per account."""
    first = simplefin_link(connection, "Card one", "acc-1", [])
    second = simplefin_link(connection, "Card two", "acc-2", [])
    row = replies.transaction("t-1", "-5.01", unix(DAY))
    transport = use_simplefin(monkeypatch, tmp_path, {"acc-1": [row], "acc-2": [row]})

    sync_simplefin(connection)

    assert len(transport.requests) == 1
    assert upload_count(connection, first) == 1
    assert upload_count(connection, second) == 1


def link_start_dates(
    connection: sqlite3.Connection,
) -> tuple[dict[int, datetime.date], dict[int, str]]:
    """Helper: `_start_dates` for every link, with SimpleFIN's 89-day limit."""
    return runner._start_dates(
        connection, links.list_links(connection), simplefin.PROVIDER, NOW.date()
    )


def test_a_confirmed_links_start_is_five_days_before_its_latest_row(
    connection: sqlite3.Connection,
) -> None:
    """Check: rows a bank sends late are still asked for."""
    simplefin_link(connection, "Card", "acc-1", [("2026-12-10", "SHOP", "3.21", "")])

    start_dates, needs_csv = link_start_dates(connection)

    assert list(start_dates.values()) == [datetime.date(2026, 12, 5)]
    assert needs_csv == {}


def test_an_account_with_no_rows_starts_at_the_limit_without_a_gap(
    connection: sqlite3.Connection,
) -> None:
    """Check: 90 days is raised to 89, and nothing is missing."""
    simplefin_link(connection, "Card", "acc-1", [])

    start_dates, needs_csv = link_start_dates(connection)

    assert list(start_dates.values()) == [NOW.date() - datetime.timedelta(days=89)]
    assert needs_csv == {}


def test_only_the_stale_account_gets_needs_csv_before(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: latest row 120 days old."""
    old = NOW.date() - datetime.timedelta(days=120)
    stale = simplefin_link(
        connection, "Stale", "acc-1", [(str(old), "SHOP", "3.21", "")]
    )
    fresh = simplefin_link(
        connection, "Fresh", "acc-2", [("2026-12-10", "SHOP", "3.21", "")]
    )
    use_simplefin(monkeypatch, tmp_path, {"acc-1": [], "acc-2": []})

    results = by_account(sync_simplefin(connection))

    limit_date = str(NOW.date() - datetime.timedelta(days=89))
    assert results[stale].needs_csv_before == limit_date
    assert results[fresh].needs_csv_before is None
    stored = connection.execute(
        "SELECT needs_csv_before FROM sync_run_accounts WHERE account_id = ?", (stale,)
    ).fetchone()
    assert stored[0] == limit_date


@pytest.mark.parametrize(
    ("raised", "recorded"),
    [("access_turned_off", "access_turned_off"), ("made_up", "unexpected_error")],
)
def test_stop_all_accounts_stops_every_account_with_a_known_reason(
    connection: sqlite3.Connection, raised: str, recorded: str
) -> None:
    """Check: an unknown reason is never stored as given."""
    link_two_accounts(connection)
    provider, _ = fake_provider({}, fetch_error=StopAllAccounts(raised))

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    assert [result.reason for result in report.results] == [recorded, recorded]


def test_rows_in_the_wrong_currency_are_reply_refused(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: an UploadError from `to_parsed_rows` stores nothing."""
    first, second = link_two_accounts(connection)
    rows = {
        "fake-1": [fake_row("a-1", DAY, -450, "Shop", currency="EUR")],
        "fake-2": invented_rows("b", 1),
    }
    provider, transport = fake_provider(rows)
    use_transport(monkeypatch, transport)

    results = by_account(
        runner.run_sync(connection, "button", {"simplefin": provider}, NOW)
    )

    assert results[first].reason == "reply_refused"
    assert results[second].outcome == "done"
    assert upload_count(connection, first) == 0


# --- the sign check in the runner -----------------------------------------------

THREE_PURCHASES = [
    ("2026-12-02", "SHOP ONE", "10.01", ""),
    ("2026-12-05", "SHOP TWO", "20.03", ""),
    ("2026-12-09", "SHOP THREE", "30.07", ""),
]


def three_synced(sign: str = "-") -> list[dict]:
    """Helper: the same three purchases as SimpleFIN would send them."""
    return [
        replies.transaction("s-1", sign + "10.01", unix(datetime.date(2026, 12, 2))),
        replies.transaction("s-2", sign + "20.03", unix(datetime.date(2026, 12, 5))),
        replies.transaction("s-3", sign + "30.07", unix(datetime.date(2026, 12, 9))),
    ]


def test_a_flipped_account_stores_nothing_beside_a_correct_one(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: scenarios 1-2, in one reply."""
    good = simplefin_link(connection, "Good", "acc-1", THREE_PURCHASES, "unchecked")
    flipped = simplefin_link(
        connection, "Flipped", "acc-2", THREE_PURCHASES, "unchecked"
    )
    use_simplefin(
        monkeypatch, tmp_path, {"acc-1": three_synced(), "acc-2": three_synced("")}
    )

    results = by_account(sync_simplefin(connection))

    assert results[good].outcome == "done"
    # The row of 2 December is before the CSV sync start point; the other two
    # are stored and marked as duplicates, so each purchase still counts once.
    assert results[good].load_result.rows_added == 2
    assert results[good].load_result.possible_duplicates == 2
    assert counted_amounts(connection, good) == [-3007, -2003, -1001]
    assert (results[flipped].outcome, results[flipped].reason) == (
        "stopped",
        "sign_mismatch",
    )
    assert upload_count(connection, flipped) == 1  # only its CSV
    assert counted_amounts(connection, flipped) == [-3007, -2003, -1001]
    statuses = {
        link.account_id: link.sign_status for link in links.list_links(connection)
    }
    assert statuses == {good: "confirmed", flipped: "refused"}


def test_a_new_link_with_no_overlapping_csv_rows_stores_nothing(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: a new link with no overlapping CSV rows stores nothing."""
    account = simplefin_link(connection, "Card", "acc-1", [], "unchecked")
    use_simplefin(monkeypatch, tmp_path, {"acc-1": three_synced()})

    results = by_account(sync_simplefin(connection))

    assert results[account].reason == "sign_unchecked"
    assert upload_count(connection, account) == 0


def test_a_confirmed_link_is_refused_when_a_later_reply_disagrees(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: every sync is re-checked."""
    account = simplefin_link(connection, "Card", "acc-1", THREE_PURCHASES)
    use_simplefin(monkeypatch, tmp_path, {"acc-1": three_synced("")})

    results = by_account(sync_simplefin(connection))

    assert results[account].reason == "sign_mismatch"
    (link,) = links.list_links(connection)
    assert link.sign_status == "refused"


@pytest.mark.parametrize("status", ["unchecked", "refused"])
def test_a_link_that_is_not_confirmed_asks_for_the_whole_window(
    connection: sqlite3.Connection, status: str
) -> None:
    """Check: 90 days raised to 89, and that is not a gap."""
    simplefin_link(connection, "Card", "acc-1", THREE_PURCHASES, status)

    start_dates, needs_csv = link_start_dates(connection)

    assert list(start_dates.values()) == [NOW.date() - datetime.timedelta(days=89)]
    assert needs_csv == {}


def test_rows_before_the_csv_start_point_prove_the_sign_but_are_not_stored(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: the wide first request never stores old rows."""
    csv_rows = [
        ("2026-10-02", "SHOP ONE", "10.01", ""),
        ("2026-10-05", "SHOP TWO", "20.03", ""),
        ("2026-10-09", "SHOP THREE", "30.07", ""),
        ("2026-12-09", "SHOP FOUR", "40.09", ""),
    ]
    account = simplefin_link(connection, "Card", "acc-1", csv_rows, "unchecked")
    use_simplefin(
        monkeypatch,
        tmp_path,
        {
            "acc-1": [
                replies.transaction("o-1", "-10.01", unix(datetime.date(2026, 10, 2))),
                replies.transaction("o-2", "-20.03", unix(datetime.date(2026, 10, 5))),
                replies.transaction("o-3", "-30.07", unix(datetime.date(2026, 10, 9))),
                replies.transaction("n-1", "-1.11", unix(datetime.date(2026, 12, 14))),
            ]
        },
    )

    results = by_account(sync_simplefin(connection))

    assert results[account].load_result.rows_added == 1
    assert results[account].load_result.before_start_skipped == 3
    (link,) = links.list_links(connection)
    assert link.sign_status == "confirmed"


# --- SimpleFIN's errors in the runner -------------------------------------------


def stored_text(connection: sqlite3.Connection) -> str:
    """Helper: every value of every table, as one long text."""
    return "\n".join(connection.iterdump())


def test_a_bank_login_error_stops_only_that_banks_accounts(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: SimpleFIN's own text is stored nowhere."""
    fine = simplefin_link(connection, "Fine", "acc-1", THREE_PURCHASES)
    locked = simplefin_link(connection, "Locked", "acc-2", THREE_PURCHASES)
    replies.save_invented_access_address(monkeypatch, tmp_path)
    text = replies.reply(
        [
            replies.account("acc-1", "Fine", "con-1", "USD", three_synced()),
            replies.account("acc-2", "Locked", "con-2", "USD", three_synced()),
        ],
        [],
        [replies.error("con.auth", conn_id="con-2")],
    )
    replies.use_transport(monkeypatch, replies.FakeTransport(text))

    results = by_account(sync_simplefin(connection))

    assert results[fine].outcome == "done"
    assert results[locked].reason == "bank_login_needed"
    assert upload_count(connection, locked) == 1  # only its CSV
    assert replies.INVENTED_ERROR_MESSAGE not in stored_text(connection)


@pytest.mark.parametrize(
    ("status_code", "kind", "reason"),
    [
        (403, "refused", "access_turned_off"),
        (402, "unexpected_answer", "subscription_needs_attention"),
    ],
)
def test_an_http_refusal_stops_every_simplefin_account(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status_code: int,
    kind: str,
    reason: str,
) -> None:
    """Check: scenarios 2-3."""
    simplefin_link(connection, "Card one", "acc-1", [])
    simplefin_link(connection, "Card two", "acc-2", [])
    replies.save_invented_access_address(monkeypatch, tmp_path)
    error = web.ServiceError("SimpleFIN", kind, status_code)
    replies.use_transport(monkeypatch, replies.FakeTransport(error=error))

    report = sync_simplefin(connection)

    assert [result.reason for result in report.results] == [reason, reason]


def test_no_access_address_stops_every_simplefin_account_as_not_set_up(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: links without a saved secret."""
    simplefin_link(connection, "Card one", "acc-1", [])
    replies.use_secrets_folder(monkeypatch, tmp_path)

    report = sync_simplefin(connection)

    assert [result.reason for result in report.results] == ["not_set_up"]


# --- How many requests a day costs ----------------------------------------------


def test_a_normal_day_stays_under_six_requests_and_the_25th_is_refused(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: every purpose counts against the same 24."""
    simplefin_link(connection, "Card", "acc-1", THREE_PURCHASES)
    transport = use_simplefin(monkeypatch, tmp_path, {"acc-1": three_synced()})
    providers = {"simplefin": simplefin.PROVIDER}
    morning = NOW.replace(hour=6, minute=30)
    day = [
        ("daily", morning),
        ("startup", morning + datetime.timedelta(hours=3)),
        ("startup", morning + datetime.timedelta(hours=3, minutes=20)),
        ("startup", morning + datetime.timedelta(hours=3, minutes=40)),
        ("button", morning + datetime.timedelta(hours=8)),
    ]
    for started_by, moment in day:
        runner.run_sync(connection, started_by, providers, moment)

    sent = len(transport.requests)
    assert 0 < sent <= 6

    evening = morning + datetime.timedelta(hours=12)
    other_purposes = ["connect", "account_list", "month_check", "sample"]
    for number in range(24 - sent):
        sync_records.record_request(
            connection,
            None,
            "simplefin",
            evening,
            other_purposes[number % len(other_purposes)],
        )

    report = runner.run_sync(connection, "button", providers, evening)

    assert [result.reason for result in report.results] == ["request_limit_reached"]
    assert len(transport.requests) == sent


# --- the rate fetch after a sync ----------------------------------------------------


def rate_fetches(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every recorded rate fetch, without its time."""
    rows = connection.execute(
        "SELECT run_id, rates_stored, failed, failed_currencies FROM rate_fetches"
    ).fetchall()
    return [tuple(row) for row in rows]


def test_rates_are_fetched_once_after_the_rows_are_stored(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the rows of this very sync are already covered."""
    link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)
    addresses = []

    def download(address: str) -> str:
        addresses.append(address)
        return '{"base": "EUR", "rates": {"2026-12-10": {"USD": 1.08}}}'

    report = runner.run_sync(connection, "button", providers, NOW, download)

    assert len(addresses) == 1
    assert "symbols=USD" in addresses[0]
    assert rate_fetches(connection) == [(report.run_id, 1, 0, "")]


@pytest.mark.parametrize(
    ("error", "codes"),
    [(TimeoutError("SECRET"), "USD"), (RuntimeError("SECRET"), "")],
)
def test_a_failed_rate_fetch_never_changes_the_sync(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    codes: str,
) -> None:
    """Check: for an expected failure and for a bug; the lock is freed."""
    link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)

    def fail(address: str) -> str:
        raise error

    report = runner.run_sync(connection, "button", providers, NOW, fail)

    assert {result.outcome for result in report.results} == {"done"}
    assert rate_fetches(connection) == [(report.run_id, 0, 1, codes)]
    assert_run_closed(connection, report.run_id)


def test_a_run_that_synced_nothing_fetches_no_rates(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no links, and every link skipped."""

    def fail(address: str) -> str:
        raise AssertionError("no rates should be asked for")

    runner.run_sync(connection, "button", {}, NOW, fail)
    link_two_accounts(connection)
    for link in links.list_links(connection):
        links.set_automatic_sync(connection, link.link_id, False)
    runner.run_sync(connection, "daily", {}, NOW, fail)
    assert rate_fetches(connection) == []


def test_the_automatic_gap_must_be_a_positive_whole_number_or_none() -> None:
    """Check: a nonsense setting is refused when the app loads."""
    assert Provider("simplefin", 24, no_fetch).automatic_gap_hours is None
    for gap in (0, -6, True, 1.5):
        with pytest.raises(ValueError, match="automatic gap"):
            Provider("simplefin", 24, no_fetch, automatic_gap_hours=gap)


def test_simplefin_has_no_gap_so_its_daily_job_never_waits(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: SimpleFIN keeps its own rules."""
    assert simplefin.PROVIDER.automatic_gap_hours is None
    link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)
    for minute in range(2):
        moment = NOW + datetime.timedelta(minutes=minute)
        report = runner.run_sync(connection, "daily", providers, moment)
        assert {result.outcome for result in report.results} == {"done"}


def test_the_limit_sentence_reads_well_with_and_without_a_time() -> None:
    """Check: an account left over when the limit hit has no time to name."""
    reason = reasons.REASON_REQUEST_LIMIT_REACHED
    unknown = reasons.describe(reason, "Enable Banking")
    assert unknown == "Request limit reached for Enable Banking; try again later."

    known = reasons.describe(reason, "Enable Banking", "2026-12-16T05:30:00+00:00")
    shown = reasons.format_local("2026-12-16T05:30:00+00:00")
    assert known.endswith(f"try again after {shown}.")


def test_a_failing_category_job_does_not_fail_the_sync(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The accounts are done, and the app has a warning to show."""

    def fail(_connection: sqlite3.Connection) -> int:
        raise RuntimeError("invented failure text")

    monkeypatch.setattr(category_jobs, "refresh_monthly_charges", fail)
    first, second = link_two_accounts(connection)
    providers, transport = two_account_service()
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "daily", providers, NOW)

    results = by_account(report)
    assert [results[first].outcome, results[second].outcome] == ["done", "done"]
    assert results[first].load_result.rows_added == 2
    [warning] = category_jobs.warnings(connection)
    assert warning.startswith("The search for monthly charges failed")


# --- how many rows the service sent ----------------------------------------------


def stored_offered(connection: sqlite3.Connection, account: int) -> int | None:
    """Helper: the newest result's `rows_offered` for one account."""
    return connection.execute(
        "SELECT rows_offered FROM sync_run_accounts WHERE account_id = ?"
        " ORDER BY result_id DESC LIMIT 1",
        (account,),
    ).fetchone()[0]


def offered_rows() -> list:
    """Helper: two posted rows, one posted zero row and one pending row."""
    return [
        fake_row("o-1", DAY, -451, "Shop 1"),
        fake_row("o-2", DAY, -467, "Shop 2"),
        fake_row("o-3", DAY, 0, "Card check"),
        fake_row("o-4", DAY, -999, "Not booked yet", is_posted=False),
    ]


def test_a_done_result_counts_the_posted_rows_that_are_not_zero(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: pending and zero rows are not counted; an empty reply counts 0."""
    first, second = link_two_accounts(connection)
    provider, transport = fake_provider({"fake-1": offered_rows(), "fake-2": []})
    use_transport(monkeypatch, transport)

    runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    assert stored_offered(connection, first) == 2
    assert stored_offered(connection, second) == 0


@pytest.mark.parametrize(
    ("csv_sign", "reason"),
    [(None, "sign_unchecked"), (1, "sign_mismatch")],
)
def test_a_result_stopped_by_the_sign_check_keeps_the_count(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    csv_sign: int | None,
    reason: str,
) -> None:
    """Check: nothing is stored, yet the number of rows sent is known."""
    account = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    links.link_account(connection, account, "simplefin", "fake-1")
    if csv_sign is not None:
        # The same sizes as CREDITS (money in), the opposite of what was sent.
        file_bytes = capital_one_card_file(
            [
                ("2026-12-10", "SHOP 1", "", "4.51"),
                ("2026-12-10", "SHOP 2", "", "4.67"),
            ]
        )
        uploads.load_upload(connection, account, "seed.csv", file_bytes)
    provider, transport = fake_provider({"fake-1": offered_rows()})
    use_transport(monkeypatch, transport)

    report = runner.run_sync(connection, "button", {"simplefin": provider}, NOW)

    assert report.results[0].reason == reason
    assert stored_offered(connection, account) == 2


@pytest.mark.parametrize(
    "options",
    [
        {"per_account": {"fake-1": "consent_expired"}},
        {"transport_error": web.ServiceError("SimpleFIN", web.KIND_UNREACHABLE, None)},
    ],
)
def test_a_result_with_no_rows_read_has_no_count(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    options: dict,
) -> None:
    """Check: a failed request leaves the count empty."""
    first, _second = link_two_accounts(connection)
    providers, transport = two_account_service(**options)
    use_transport(monkeypatch, transport)

    runner.run_sync(connection, "button", providers, NOW)

    assert stored_offered(connection, first) is None


def test_a_skipped_result_and_a_brokerage_result_have_no_count(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: neither reads any rows."""
    first, second = link_two_accounts(connection)
    for link in links.list_links(connection):
        if link.account_id == first:
            links.set_automatic_sync(connection, link.link_id, False)
    brokerage = records.add_account(
        connection, "Invest", "Test Bank", "p1", "USD", "schwab_brokerage"
    )
    links.link_account(connection, brokerage, "simplefin", "fake-3")
    provider, transport = fake_provider({"fake-2": invented_rows("b"), "fake-3": []})
    use_transport(monkeypatch, transport)

    runner.run_sync(connection, "daily", {"simplefin": provider}, NOW)

    assert stored_offered(connection, first) is None
    assert stored_offered(connection, brokerage) is None
