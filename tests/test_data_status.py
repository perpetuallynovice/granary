"""Tests for finance/data_status.py: the headline and account lines.

All data is invented.
"""

import datetime
import sqlite3

import pytest
from conftest import schwab_brokerage_file
from problem_stand_in import NOW, add_run, linked_account, upload_csv

from finance import category_jobs, data_status, records, schwab_files, uploads
from finance.sync import records as sync_records
from finance.sync import snapshots


def read(
    connection: sqlite3.Connection, installed: bool = False, minutes: int = 60
) -> data_status.Overview:
    """Helper: the overview, an hour after `NOW` unless said otherwise."""
    later = NOW + datetime.timedelta(minutes=minutes)
    return data_status.read_overview(connection, installed, later)


def line_of(overview: data_status.Overview, account: int) -> tuple[str, str]:
    """Helper: one account's dot and words."""
    [line] = [item for item in overview.lines if item.account_id == account]
    return line.dot, line.text


def synced_rows(count: int) -> list:
    """Helper: invented posted rows with odd cents."""
    from sync_stand_in import synced_row

    day = datetime.date(2026, 12, 10)
    return [
        synced_row(f"row-{number}", day, -(101 + number), f"Shop {number}", "USD")
        for number in range(count)
    ]


def run_with_new_rows(
    connection: sqlite3.Connection, account: int, count: int, minutes: int = 0
) -> None:
    """Helper: a `done` run whose upload added `count` rows."""
    moment = NOW + datetime.timedelta(minutes=minutes)
    loaded = uploads.load_sync(
        connection,
        account,
        "simplefin",
        synced_rows(count),
        moment.astimezone().replace(tzinfo=None),
    )
    run_id = sync_records.start_run(connection, "button", moment)
    sync_records.record_result(
        connection,
        run_id,
        account,
        "simplefin",
        "done",
        None,
        loaded.upload_id,
        now=moment,
    )
    reading = snapshots.AccountSnapshot("USD", moment.date(), 1, None, None)
    snapshots.insert_snapshot(
        connection, account, run_id, "simplefin", reading, True, moment
    )
    sync_records.finish_run(connection, run_id, moment)


def test_an_empty_database_has_no_accounts(connection: sqlite3.Connection) -> None:
    """Check: the edge case."""
    overview = read(connection)

    assert overview.headline == "No accounts linked"
    assert overview.lines == []
    assert overview.last_sync_text is None


def test_linked_but_never_synced(connection: sqlite3.Connection) -> None:
    """Check: its own headline and line."""
    account = linked_account(connection)

    overview = read(connection)

    assert overview.headline == "No sync yet"
    assert line_of(overview, account) == ("waiting", "Not synced yet")


def test_a_good_sync_is_up_to_date_with_the_new_count(
    connection: sqlite3.Connection,
) -> None:
    """Check: headline, time, count and the green line."""
    account = linked_account(connection)
    run_with_new_rows(connection, account, 5)

    overview = read(connection)

    assert overview.headline == "Up to date"
    local = NOW.astimezone()
    assert overview.last_sync_text == f"Today, {local:%H:%M} · 5 new transactions"
    assert overview.new_count == 5
    assert line_of(overview, account) == ("ok", "5 new")


def test_an_older_sync_is_dated_and_nothing_new_is_said(
    connection: sqlite3.Connection,
) -> None:
    """Check: not "Today" the next day."""
    account = linked_account(connection)
    add_run(connection, {account: ("done", None)})

    overview = read(connection, minutes=60 * 48)

    assert overview.last_sync_text.startswith("16 Dec 2026, ")
    assert overview.last_sync_text.endswith("· 0 new transactions")
    assert line_of(overview, account) == ("ok", "Nothing new")


def test_a_run_that_only_skipped_keeps_the_earlier_time_and_count(
    connection: sqlite3.Connection,
) -> None:
    """Check: the edge case."""
    account = linked_account(connection)
    run_with_new_rows(connection, account, 1)
    before = read(connection).last_sync_text

    add_run(connection, {account: ("skipped", "recently_synced")}, minutes=30)

    assert read(connection).last_sync_text == before
    assert before.endswith("1 new transaction")


def test_a_brokerage_account_says_its_balance_is_saved(
    connection: sqlite3.Connection,
) -> None:
    """Check: it never has new transactions."""
    account = linked_account(connection, "Invest", export_format="schwab_brokerage")
    add_run(connection, {account: ("done", None)})

    assert line_of(read(connection), account) == ("ok", "Balance saved")


def test_an_unlinked_account_says_how_current_its_csv_is(
    connection: sqlite3.Connection,
) -> None:
    """Check: with and without rows."""
    empty = records.add_account(connection, "Empty", "Test Bank", "p1", "USD")
    loaded = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    upload_csv(connection, loaded)

    overview = read(connection)

    assert line_of(overview, empty) == ("waiting", "Nothing loaded yet")
    assert line_of(overview, loaded) == ("waiting", "CSV: current through 1 Dec 2026")


def test_an_unlinked_brokerage_says_how_far_its_files_reach(
    connection: sqlite3.Connection,
) -> None:
    """Check: the day the file runs through; and a file that covers no full day."""
    known = records.add_account(
        connection, "Invest", "Test Bank", "p1", "USD", "schwab_brokerage"
    )
    unknown = records.add_account(
        connection, "Fresh", "Test Bank", "p1", "USD", "schwab_brokerage"
    )
    row = ["Cash Dividend", "TEST", "TEST FUND", "", "", "", "$1.23"]
    loaded_at = datetime.datetime(2026, 12, 14, 9, 0)
    for account, day in ((known, "12/01/2026"), (unknown, "12/14/2026")):
        file_bytes = schwab_brokerage_file([[day, *row]])
        result = uploads.load_upload(
            connection, account, "a.csv", file_bytes, loaded_at
        )
        if account == known:
            schwab_files.set_runs_through(
                connection, result.upload_id, datetime.date(2026, 12, 13)
            )

    overview = read(connection)

    assert line_of(overview, known) == ("waiting", "CSV: current through 13 Dec 2026")
    assert line_of(overview, unknown) == (
        "waiting",
        "CSV: loaded, but no complete day known yet",
    )


@pytest.mark.parametrize(
    ("offered", "words"),
    [
        (0, "Not checked yet: needs 3 more transactions"),
        (2, "Not checked yet: needs 1 more transaction"),
        (None, "Not checked yet"),
    ],
)
def test_a_waiting_account_says_what_it_needs_and_is_still_up_to_date(
    connection: sqlite3.Connection, offered: int | None, words: str
) -> None:
    """Check: waiting is not a failure."""
    account = linked_account(connection, sign_status="unchecked")
    stop = ("stopped", "sign_unchecked", {"rows_offered": offered})
    add_run(connection, {account: stop})

    overview = read(connection)

    assert overview.headline == "Up to date"
    assert line_of(overview, account) == ("waiting", words)


def test_after_its_csv_a_waiting_account_waits_for_the_next_sync(
    connection: sqlite3.Connection,
) -> None:
    """Check: after its CSV a waiting account waits for the next sync."""
    account = linked_account(connection, sign_status="unchecked")
    add_run(connection, {account: ("stopped", "sign_unchecked", {"rows_offered": 9})})
    assert read(connection).headline == "1 thing needs you"
    assert line_of(read(connection), account) == ("needs_you", "Needs a CSV")

    upload_csv(connection, account, minutes=10)

    overview = read(connection)
    assert overview.headline == "Up to date"
    assert line_of(overview, account) == (
        "waiting",
        "CSV added: checked at the next sync",
    )


def test_two_problems_are_two_things(connection: sqlite3.Connection) -> None:
    """Check: the plural, and the account's line takes the first."""
    account = linked_account(connection)
    gap = {"needs_csv_before": "2026-12-09"}
    add_run(connection, {account: ("done", None, gap)})
    add_run(connection, {account: ("stopped", "unreachable")}, minutes=1)

    overview = read(connection)

    assert overview.headline == "2 things need you"
    assert line_of(overview, account) == ("needs_you", "Not read")


@pytest.mark.parametrize(
    "reason", ["unreachable", "request_limit_reached", "bank_pause", "reply_refused"]
)
def test_a_failed_account_is_never_up_to_date_even_after_a_skip(
    connection: sqlite3.Connection, reason: str
) -> None:
    """Check: a failed account is never up to date even after a skip."""
    good = linked_account(connection, "Good")
    bad = linked_account(connection, "Bad")
    add_run(connection, {good: ("done", None), bad: ("stopped", reason)})
    skip = ("skipped", "automatic_sync_off")
    add_run(connection, {good: ("done", None), bad: skip}, minutes=1)

    overview = read(connection)

    assert overview.headline == "1 thing needs you"
    assert line_of(overview, bad)[0] == "needs_you"


@pytest.mark.parametrize("job", ["rates", "daily", "category", "balance", "run"])
def test_a_failed_job_is_never_up_to_date(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, job: str
) -> None:
    """Check: for each job."""
    account = linked_account(connection)
    run_id = add_run(connection, {account: ("done", None)})
    assert read(connection).headline == "Up to date"

    installed = job == "daily"
    if job == "rates":
        sync_records.record_rate_fetch(connection, run_id, NOW, 0, [], True)
    if job == "category":
        monkeypatch.setattr(category_jobs, "warnings", lambda *_: ["A job failed."])
    if job == "balance":
        snapshots.record_save_failure(connection, run_id, account)
    if job == "run":
        add_run(connection, {}, minutes=1, finish=False)

    assert read(connection, installed, minutes=60).headline == "1 thing needs you"


def test_a_running_sync_is_said_when_nothing_else_is(
    connection: sqlite3.Connection,
) -> None:
    """Check: "Syncing now"."""
    account = linked_account(connection)
    add_run(connection, {account: ("done", None)}, minutes=-60)
    add_run(connection, {}, finish=False)

    assert read(connection, minutes=1).headline == "Syncing now"


def test_reading_the_overview_changes_nothing(
    connection: sqlite3.Connection,
) -> None:
    """Check: reading the overview changes nothing."""
    account = linked_account(connection)
    run_with_new_rows(connection, account, 2)
    before = connection.total_changes

    read(connection)

    assert connection.total_changes == before
