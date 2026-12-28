"""Tests for finance/attention.py: what the menu points out. All data invented."""

import datetime
import sqlite3

import pytest
from conftest import insert_cross_source_pair
from fake_provider import link_two_accounts
from test_duplicates import mark

from finance import attention, category_jobs, duplicates, records, uploads
from finance.sync import problems
from finance.sync import records as sync_records

UTC = datetime.UTC
NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)
DAY = datetime.date(2026, 12, 10)


def read(connection: sqlite3.Connection, installed: bool = False):
    """Helper: read at the fixed time."""
    return attention.read(connection, installed, NOW)


def add_row(connection: sqlite3.Connection, account: int, text: str) -> int:
    """Helper: one manual row that no rule knows, so it waits for review."""
    return records.add_transaction(connection, account, DAY, -500, "USD", text)


def add_run(
    connection: sqlite3.Connection,
    account: int,
    when: datetime.datetime,
    outcome: str,
    reason: str | None = None,
) -> None:
    """Helper: record one finished run with one account's result."""
    upload_id = None
    if outcome == "done":
        upload_id = uploads.load_sync(connection, account, "simplefin", []).upload_id
    run_id = sync_records.start_run(connection, "button", when)
    sync_records.record_result(
        connection, run_id, account, "simplefin", outcome, reason, upload_id, now=when
    )
    sync_records.finish_run(connection, run_id, when)


def test_an_empty_database_points_nothing_out(connection: sqlite3.Connection) -> None:
    """Check: no counts, no dot and no "Synced" day."""
    assert read(connection) == attention.Attention(0, 0, False, None)


def test_waiting_rows_and_duplicates_are_counted(
    connection: sqlite3.Connection,
) -> None:
    """Check: the counts are those of the Review and Duplicates pages."""
    card = records.add_account(connection, "K Card", "Test Bank", "p1", "USD")
    # One purchase that arrived twice (CSV and sync) and is marked, plus one
    # unknown row of its own.
    csv_row, synced_row = insert_cross_source_pair(
        connection, card, -450, "2026-12-01", "2026-12-02"
    )
    add_row(connection, card, "SHOP TWO")
    mark(connection, synced_row, csv_row)

    found = read(connection)

    # The row marked as a duplicate leaves the view, so two rows still wait
    # (the CSV half and the manual row).
    assert (found.review_count, found.duplicate_count) == (2, 1)
    assert found.duplicate_count == duplicates.count_waiting(connection)


def test_a_category_job_warning_needs_you(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a failed or stopped category job shows the dot."""
    monkeypatch.setattr(category_jobs, "warnings", lambda *_: ["A job failed."])

    assert read(connection).data_needs_you is True


def test_the_daily_job_going_quiet_needs_you(connection: sqlite3.Connection) -> None:
    """Check: with linked accounts, the daily warning shows the dot."""
    link_two_accounts(connection)

    assert read(connection, installed=False).data_needs_you is False
    assert read(connection, installed=True).data_needs_you is True


def test_a_warning_that_is_not_shown_does_not_count(
    connection: sqlite3.Connection,
) -> None:
    """Check: with no linked account there is no daily warning."""
    assert read(connection, installed=True).data_needs_you is False


def test_an_account_that_needs_renewing_needs_you(
    connection: sqlite3.Connection,
) -> None:
    """Check: a stopped sync that only a person can fix shows the dot."""
    first, _second = link_two_accounts(connection)
    add_run(connection, first, NOW, "stopped", "access_turned_off")

    assert read(connection).data_needs_you is True


def test_the_last_sync_day_ignores_stopped_and_skipped_runs(
    connection: sqlite3.Connection,
) -> None:
    """Check: only a result that worked moves "Synced"."""
    first, _second = link_two_accounts(connection)
    worked = NOW - datetime.timedelta(days=3)
    add_run(connection, first, worked, "done")
    add_run(connection, first, NOW - datetime.timedelta(days=1), "stopped", "bad_key")
    add_run(connection, first, NOW, "skipped", "recently_synced")

    assert read(connection).last_sync_day == worked.astimezone().date()


def test_the_dot_shows_exactly_when_the_yellow_box_has_a_line(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: both read the same list."""
    assert read(connection).data_needs_you is False

    line = problems.Problem("A line.", None, "Short")
    monkeypatch.setattr(problems, "list_problems", lambda *_: [line])

    assert read(connection).data_needs_you is True
