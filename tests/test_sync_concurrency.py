"""Tests that two syncs, or a sync and a CSV upload, never clash.

Each thread opens its OWN connection to one shared database file (a connection
must not be shared between threads), and a `threading.Barrier` makes them start
at the same moment. All data is invented; the fake service stands in for a bank.
"""

import datetime
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import capital_one_card_file, copy_of
from fake_provider import fake_provider, fake_row, link_two_accounts, use_transport
from sync_stand_in import synced_row

from finance import db, records, uploads
from finance.sync import links, runner
from finance.sync import records as sync_records

DAY = datetime.date(2026, 12, 10)


def run_together(jobs: list[Callable[[sqlite3.Connection], Any]], path: Path) -> list:
    """Helper: run each job on its own thread and connection, started together.

    Args:
        jobs: Functions that take a connection and return a value.
        path: The shared database file.

    Returns:
        Each job's return value, in the order of `jobs`.
    """
    barrier = threading.Barrier(len(jobs))
    results: list[Any] = [None] * len(jobs)

    def work(position: int) -> None:
        connection = db.connect(path)
        try:
            barrier.wait()
            results[position] = jobs[position](connection)
        finally:
            connection.close()

    threads = [
        threading.Thread(target=work, args=(number,)) for number in range(len(jobs))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


@pytest.fixture
def shared_database(
    tmp_path: Path, empty_template: sqlite3.Connection
) -> tuple[Path, sqlite3.Connection]:
    """A database FILE with two linked accounts, plus a connection to it."""
    path = tmp_path / "shared.db"
    connection = copy_of(empty_template, path)
    link_two_accounts(connection)
    return path, connection


def test_two_button_syncs_at_once_run_only_one(
    shared_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: one runs, the other is refused, rows once."""
    path, connection = shared_database
    rows = {
        "fake-1": [fake_row("c-1", DAY, -450, "Shop")],
        "fake-2": [fake_row("c-2", DAY, -90, "Shop two")],
    }
    # The service answers the first sync only after the second one was refused, so the
    # two really overlap, however busy the computer is.
    one_was_refused = threading.Event()
    provider, transport = fake_provider(rows, answer_after=one_was_refused)
    use_transport(monkeypatch, transport)

    def sync(own_connection: sqlite3.Connection) -> runner.SyncReport:
        report = runner.run_sync(own_connection, "button", {"simplefin": provider})
        if report.already_running is not None:
            one_was_refused.set()
        return report

    first, second = run_together([sync, sync], path)

    reports = [first, second]
    ran = [report for report in reports if report.run_id is not None]
    refused = [report for report in reports if report.already_running is not None]
    assert len(ran) == 1
    assert len(refused) == 1
    assert refused[0].already_running.started_by == "button"
    assert len(transport.requests) == 1
    stored = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert stored == 2
    assert connection.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 1


def test_a_startup_sync_is_refused_while_the_daily_job_runs(
    shared_database: tuple[Path, sqlite3.Connection],
) -> None:
    """Check: the lock is shared between the app and the daily job."""
    path, connection = shared_database
    now = datetime.datetime.now().astimezone()
    assert isinstance(sync_records.start_run(connection, "daily", now), int)

    report = runner.run_sync(db.connect(path), "startup", {})

    assert report.already_running is not None
    assert report.already_running.started_by == "daily"
    assert report.results == []


def test_a_csv_upload_and_a_sync_of_the_same_purchases_count_each_once(
    tmp_path: Path,
    empty_template: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: each purchase is counted once, marks made."""
    path = tmp_path / "race.db"
    setup = copy_of(empty_template, path)
    card = records.add_account(
        setup, "Race card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    link_id = links.link_account(setup, card, "simplefin", "fake-1")
    # The sync may run before the CSV is in, so its signs are already proven.
    confirmed_at = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
    links.set_sign_status(setup, link_id, "confirmed", confirmed_at)
    csv_bytes = capital_one_card_file(
        [
            ("2026-12-03", "STARBUCKS #123 SEATTLE", "4.50", ""),
            ("2026-12-04", "EXAMPLE MARKET", "12.34", ""),
            ("2026-12-05", "SAMPLE BAKERY", "7.77", ""),
        ]
    )
    synced = [
        synced_row("race-1", datetime.date(2026, 12, 4), -450, "Starbucks"),
        synced_row("race-2", datetime.date(2026, 12, 5), -1234, "Example Market"),
        synced_row("race-3", datetime.date(2026, 12, 6), -777, "Sample Bakery"),
    ]
    provider, transport = fake_provider({"fake-1": synced})
    use_transport(monkeypatch, transport)

    def upload(own_connection: sqlite3.Connection) -> object:
        return uploads.load_upload(
            own_connection,
            card,
            "race.csv",
            csv_bytes,
            datetime.datetime(2026, 12, 8, 9, 0),
        )

    def sync(own_connection: sqlite3.Connection) -> object:
        return runner.run_sync(own_connection, "button", {"simplefin": provider})

    run_together([upload, sync], path)

    counted = setup.execute("SELECT COUNT(*) FROM v_effective_transactions").fetchone()[
        0
    ]
    stored = setup.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    marks = setup.execute("SELECT COUNT(*) FROM possible_duplicates").fetchone()[0]
    assert stored == 6
    assert marks == 3
    assert counted == 3
