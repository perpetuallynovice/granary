"""Tests for finance/sync/status.py: what the sync records say for the pages.

All data is invented; times are fixed.
"""

import datetime
import sqlite3

import pytest
from conftest import capital_one_card_file
from fake_provider import fake_provider, fake_row, link_two_accounts, use_transport

from finance import fx, uploads
from finance.sync import links, records, runner, status

UTC = datetime.UTC
NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)
DAY = datetime.date(2026, 12, 10)


def sync_with(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    started_by: str = "button",
    now: datetime.datetime = NOW,
    **options: object,
) -> runner.SyncReport:
    """Helper: run a fake sync of two accounts and return the report."""
    rows = {
        "fake-1": [
            fake_row("a-1", DAY, -450, "Shop one"),
            fake_row("a-2", DAY, -90, "Two"),
        ],
        "fake-2": [fake_row("b-1", DAY, -77, "Shop three", is_posted=False)],
    }
    provider, transport = fake_provider(rows, **options)
    use_transport(monkeypatch, transport)
    return runner.run_sync(connection, started_by, {"simplefin": provider}, now)


def lines(connection: sqlite3.Connection) -> list[str]:
    """Helper: the sentence of every gap, as account names."""
    return [row["account_name"] for row in status.gap_rows(connection)]


def test_the_requests_of_the_newest_sync_are_counted(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: nothing before the first sync, then one request per service."""
    link_two_accounts(connection)
    assert status.requests_in_last_run(connection) == {}

    sync_with(connection, monkeypatch)

    assert status.requests_in_last_run(connection) == {"simplefin": 1}


def test_a_button_sync_says_nothing_unless_something_is_odd(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the page shows the result; only "already running" is a line."""
    link_two_accounts(connection)
    report = sync_with(connection, monkeypatch)
    assert status.describe_report(report) == []

    records.start_run(connection, "daily", NOW + datetime.timedelta(hours=2))
    refused = runner.run_sync(
        connection, "button", {}, NOW + datetime.timedelta(hours=2, minutes=1)
    )
    [line] = status.describe_report(refused)
    assert line.startswith("A sync is already running (started by daily job,")


def test_a_loads_gap_warning_is_still_said() -> None:
    """Check: the warning is not stored anywhere else."""
    loaded = uploads.LoadResult(
        upload_id=1,
        first_date=DAY,
        last_date=DAY,
        rows_added=2,
        duplicates_skipped=0,
        pending_skipped=0,
        gap_warning="Gap: some invented days may be missing.",
    )
    result = runner.AccountSyncResult(
        1, "Fake card one", "simplefin", "done", None, loaded, None, "2026-09-18"
    )

    said = status.describe_report(runner.SyncReport(1, None, [result], {}))

    assert said == [
        "Fake card one (SimpleFIN): Gap: some invented days may be missing."
    ]


def daily(
    connection: sqlite3.Connection, installed: bool, now: datetime.datetime = NOW
) -> str | None:
    """Helper: the daily job warning."""
    return status.daily_warning(connection, installed, now)


def add_daily_run(connection: sqlite3.Connection, when: datetime.datetime) -> None:
    """Helper: record one finished `daily` run at a time."""
    run_id = records.start_run(connection, "daily", when)
    assert isinstance(run_id, int)
    records.finish_run(connection, run_id, when)


def test_the_daily_warning_when_the_job_never_ran(
    connection: sqlite3.Connection,
) -> None:
    """Check: installed and no daily run ever."""
    assert daily(connection, True) == (
        "The daily sync has never run. macOS may be blocking it;"
        " see 'Daily job' in docs/SETUP.md."
    )


def test_the_daily_warning_after_37_hours_but_not_after_35(
    connection: sqlite3.Connection,
) -> None:
    """Check: the 36-hour rule, with the date in local time."""
    add_daily_run(connection, NOW - datetime.timedelta(hours=35))
    assert daily(connection, True) is None

    loud = daily(connection, True, NOW + datetime.timedelta(hours=2))

    expected_date = (
        (NOW - datetime.timedelta(hours=35)).astimezone().strftime("%d %b %Y")
    )
    assert loud.startswith(f"The daily sync has not run since {expected_date}.")


def test_no_daily_warning_when_the_job_is_not_installed(
    connection: sqlite3.Connection,
) -> None:
    """Check: no job means no warning, old run or none."""
    add_daily_run(connection, NOW - datetime.timedelta(days=10))

    assert daily(connection, False) is None


# --- days a service cannot reach ----------------------------------------------


def done_with_gap(connection: sqlite3.Connection, account: int) -> None:
    """Helper: record a `done` sync of an account that left a gap."""
    loaded = uploads.load_sync(connection, account, "simplefin", [])
    run_id = records.start_run(connection, "button", NOW)
    records.record_result(
        connection,
        run_id,
        account,
        "simplefin",
        "done",
        None,
        loaded.upload_id,
        now=NOW,
        needs_csv_before="2026-09-18",
    )
    records.finish_run(connection, run_id, NOW)


def test_a_gap_is_listed_until_a_csv_is_uploaded(
    connection: sqlite3.Connection,
) -> None:
    """Check: a gap is listed until a CSV is uploaded."""
    first, _ = link_two_accounts(connection)
    done_with_gap(connection, first)

    assert lines(connection) == ["Fake card one"]

    csv_file = capital_one_card_file([("2026-09-10", "SHOP", "3.21", "")])
    uploads.load_upload(connection, first, "invented.csv", csv_file)
    assert lines(connection) == []


def test_a_gap_is_still_listed_after_the_next_good_sync(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the next day's sync has no gap of its own, but the hole remains."""
    first, _ = link_two_accounts(connection)
    done_with_gap(connection, first)

    sync_with(connection, monkeypatch, now=NOW + datetime.timedelta(days=1))

    assert "Fake card one" in lines(connection)


def test_an_unlinked_accounts_gap_is_not_listed(
    connection: sqlite3.Connection,
) -> None:
    """Check: only linked accounts appear."""
    first, _ = link_two_accounts(connection)
    done_with_gap(connection, first)
    link = next(
        link for link in links.list_links(connection) if link.account_id == first
    )

    links.unlink_account(connection, link.link_id)

    assert lines(connection) == []


# --- the rate warning ---------------------------------------------------------------


def test_a_failed_rate_fetch_warns_until_one_works(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a failed rate fetch warns until one works."""
    link_two_accounts(connection)
    assert status.rate_warning(connection) is None

    def fail(address: str) -> str:
        raise TimeoutError

    with monkeypatch.context() as patched:
        patched.setattr(fx, "download_rates", fail)
        sync_with(connection, patched)
    warning = status.rate_warning(connection)
    assert "could not be updated after the last sync (USD)" in warning

    sync_with(connection, monkeypatch)
    assert status.rate_warning(connection) is None


def test_a_rate_fetch_that_left_no_record_counts_as_failed(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: never silent, even when the note itself could not be written."""
    link_two_accounts(connection)
    sync_with(connection, monkeypatch)
    assert status.rate_warning(connection) is None

    def busy(*_args: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(records, "record_rate_fetch", busy)
        report = sync_with(connection, patched)
    assert {result.outcome for result in report.results} == {"done"}
    assert status.rate_warning(connection) is not None


def test_syncs_from_before_rates_were_recorded_give_no_warning(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: an older run has no record, and that is not a failure."""
    link_two_accounts(connection)
    sync_with(connection, monkeypatch)
    connection.execute("DELETE FROM rate_fetches")
    assert status.rate_warning(connection) is None
