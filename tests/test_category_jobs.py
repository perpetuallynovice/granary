"""Tests for `finance/category_jobs.py`: the two jobs and their warnings.

Invented data only. A job is made to fail by swapping its function for one that raises.
"""

import datetime
import sqlite3

import pytest
from conftest import effective_row

from app.components import job_warnings
from finance import category_jobs, db, manual_entries, records, transfers
from finance.category_jobs import MONTHLY_JOB, SHOP_MEMORY_JOB, JobResults
from finance.sync import records as sync_records

EVENING = datetime.datetime(2026, 12, 18, 18, 30)
NEXT_MORNING = datetime.datetime(2026, 12, 19, 6, 31)

# What an invented error says. It must never be stored or shown.
ERROR_TEXT = "PRIVATE SHOP 12.34"


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "K Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


def add_upload(
    connection: sqlite3.Connection,
    account_id: int,
    rows_added: int = 1,
    uploaded_at: str = "2026-12-18T09:00:00",
) -> int:
    """Helper: note an upload, as if it had added that many rows."""
    return connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
        " duplicates_skipped) VALUES (?, ?, 'invented.csv', ?, 0)",
        (account_id, uploaded_at, rows_added),
    ).lastrowid


def add_monthly_shop(connection: sqlite3.Connection, card: int) -> list[int]:
    """Helper: three charges a month apart that no rule names."""
    days = (datetime.date(2026, 8, 1), datetime.date(2026, 8, 31))
    days += (datetime.date(2026, 9, 30),)
    return [
        records.add_transaction(connection, card, day, -999, "USD", "SAMPLE STREAM")
        for day in days
    ]


def add_known_shop(connection: sqlite3.Connection, card: int) -> int:
    """Helper: a shop with one category by hand, and its new row (returned)."""
    day = datetime.date(2026, 10, 1)
    old = records.add_transaction(connection, card, day, -500, "USD", "CORNER BAKERY 1")
    records.save_correction(connection, old, None, "category", "dining")
    return records.add_transaction(
        connection, card, day, -700, "USD", "CORNER BAKERY 2"
    )


def break_job(monkeypatch: pytest.MonkeyPatch, job: str) -> None:
    """Helper: make one job raise an error after it has already changed something."""

    def half_done(connection: sqlite3.Connection) -> int:
        connection.execute("DELETE FROM category_suggestions")
        connection.execute("DELETE FROM monthly_charges")
        raise RuntimeError(ERROR_TEXT)

    name = {
        MONTHLY_JOB: "refresh_monthly_charges",
        SHOP_MEMORY_JOB: "refresh_shop_memory",
    }[job]
    monkeypatch.setattr(category_jobs, name, half_done)


# --- What a run does -------------------------------------------------------------


def test_a_run_does_both_jobs_and_counts_them(connection, card) -> None:
    """The monthly charges are found and the known shop is filled in."""
    monthly = add_monthly_shop(connection, card)
    new = add_known_shop(connection, card)

    assert category_jobs.run_jobs(connection, EVENING) == JobResults(1, 3)

    row = effective_row(connection, new)
    assert (row["category"], row["category_source"]) == ("dining", "remembered")
    for row_id in monthly:
        assert effective_row(connection, row_id)["category_source"] == "monthly"


def test_a_run_is_recorded_with_its_time_counts_and_newest_upload(
    connection, card
) -> None:
    """When, how many rows, whether it worked, and what it had seen."""
    add_monthly_shop(connection, card)
    add_known_shop(connection, card)
    upload = add_upload(connection, card)
    assert category_jobs.last_run(connection, SHOP_MEMORY_JOB) is None

    category_jobs.run_jobs(connection, EVENING)

    memory = category_jobs.last_run(connection, SHOP_MEMORY_JOB)
    monthly = category_jobs.last_run(connection, MONTHLY_JOB)
    assert memory == category_jobs.JobRun(False, "2026-12-18T18:30:00", 1, upload)
    assert monthly == category_jobs.JobRun(False, "2026-12-18T18:30:00", 3, upload)


def test_record_good_run_is_undone_with_the_callers_transaction(connection) -> None:
    """The note is part of the caller's change: if that is undone, so is the note."""
    with pytest.raises(RuntimeError), db.write_transaction(connection):
        category_jobs.record_good_run(connection, SHOP_MEMORY_JOB, 5, EVENING)
        raise RuntimeError("stop")
    assert category_jobs.last_run(connection, SHOP_MEMORY_JOB) is None


@pytest.mark.parametrize(
    ("broken", "other"),
    [(MONTHLY_JOB, SHOP_MEMORY_JOB), (SHOP_MEMORY_JOB, MONTHLY_JOB)],
)
def test_a_failing_job_keeps_its_old_results_and_the_other_job_runs(
    connection, card, monkeypatch, broken: str, other: str
) -> None:
    """Half of a failed job is taken back; the other job is recorded as done."""
    add_monthly_shop(connection, card)
    add_known_shop(connection, card)
    category_jobs.run_jobs(connection, EVENING)
    tables = (
        "SELECT * FROM monthly_charges ORDER BY transaction_id",
        "SELECT transaction_id, category, source FROM category_suggestions",
        "SELECT * FROM transactions ORDER BY transaction_id",
    )
    before = [[tuple(row) for row in connection.execute(sql)] for sql in tables]
    old_count = category_jobs.last_run(connection, broken).row_count

    break_job(monkeypatch, broken)
    results = category_jobs.run_jobs(connection, NEXT_MORNING)

    expected = {MONTHLY_JOB: JobResults(1, None), SHOP_MEMORY_JOB: JobResults(None, 3)}
    assert results == expected[broken]
    after = [[tuple(row) for row in connection.execute(sql)] for sql in tables]
    assert after == before
    failed_run = category_jobs.last_run(connection, broken)
    assert failed_run.failed
    assert failed_run.finished_at == "2026-12-19T06:31:00"
    assert failed_run.row_count == old_count
    assert not category_jobs.last_run(connection, other).failed


def test_an_errors_text_is_never_stored_or_shown(connection, monkeypatch) -> None:
    """An error could quote a real row, so only "failed" is kept."""
    break_job(monkeypatch, SHOP_MEMORY_JOB)
    category_jobs.run_jobs(connection, EVENING)
    stored = [
        tuple(row) for row in connection.execute("SELECT * FROM category_job_runs")
    ]
    assert ERROR_TEXT not in str(stored)
    assert ERROR_TEXT not in str(category_jobs.warnings(connection))


# --- The warnings ------------------------------------------------------------------


def test_a_new_database_has_no_warning(connection, card) -> None:
    """Nothing was uploaded yet, so nothing can have stopped."""
    assert category_jobs.warnings(connection) == []


@pytest.mark.parametrize(
    ("broken", "label"),
    [
        (SHOP_MEMORY_JOB, "Shop memory"),
        (MONTHLY_JOB, "The search for monthly charges"),
    ],
)
def test_a_failed_job_is_named_until_it_works_again(
    connection, monkeypatch, broken: str, label: str
) -> None:
    """One warning that names the job and what to press; then it goes."""
    with monkeypatch.context() as patch:
        break_job(patch, broken)
        category_jobs.run_jobs(connection, EVENING)
    assert category_jobs.warnings(connection) == [
        f"{label} failed the last time it ran."
        " Press 'Run shop memory again' on the Review page."
    ]

    category_jobs.run_jobs(connection, NEXT_MORNING)
    assert category_jobs.warnings(connection) == []


def test_rows_that_no_job_has_seen_give_a_warning(connection, card) -> None:
    """An upload with rows and no finished job after it means "stopped"."""
    category_jobs.run_jobs(connection, EVENING)
    add_upload(connection, card)
    warnings = category_jobs.warnings(connection)
    assert len(warnings) == 2
    assert warnings[0].startswith(
        "Shop memory has not run since the newest rows arrived."
    )
    category_jobs.run_jobs(connection, NEXT_MORNING)
    assert category_jobs.warnings(connection) == []


def test_a_sync_without_new_rows_is_no_reason_to_warn(connection, card) -> None:
    """A sync that only saved a balance leaves the jobs nothing to do."""
    add_upload(connection, card)
    category_jobs.run_jobs(connection, EVENING)
    add_upload(connection, card, rows_added=0)
    assert category_jobs.warnings(connection) == []


def test_a_changed_clock_cannot_hide_a_stopped_job(connection, card) -> None:
    """Upload numbers are compared, not times."""
    add_upload(connection, card)
    category_jobs.run_jobs(connection, NEXT_MORNING)
    add_upload(connection, card, uploaded_at="2020-01-01T00:00:00")
    assert len(category_jobs.warnings(connection)) == 2


def test_a_failure_that_cannot_be_written_down_is_still_noticed(
    connection, card, monkeypatch
) -> None:
    """When even the note fails, the job has still not seen the newest upload."""
    category_jobs.run_jobs(connection, EVENING)
    add_upload(connection, card)
    break_job(monkeypatch, SHOP_MEMORY_JOB)
    monkeypatch.setattr(category_jobs, "_RECORD_FAILED_RUN_SQL", "NOT SQL (?, ?, ?)")

    assert category_jobs.run_jobs(connection, NEXT_MORNING).remembered_count is None

    [warning] = category_jobs.warnings(connection)
    assert warning.startswith("Shop memory has not run since the newest rows arrived.")


def test_the_warning_box_shows_each_sentence_or_nothing() -> None:
    """The box holds one line per job, and is not there when all is well."""
    assert job_warnings.build([]) is None
    box = job_warnings.build(["First.", "Second."])
    assert [line.children for line in box.children] == ["First.", "Second."]


# --- Changes that have no upload number ---------------------------------------------


def _stop_before_the_jobs(*_args: object, **_kwargs: object) -> None:
    """Stand in for transfer detection and raise, so the jobs are never reached."""
    raise RuntimeError(ERROR_TEXT)


def _add_cash_entry(connection: sqlite3.Connection, card: int) -> None:
    """Helper: type in one invented cash entry."""
    problems = manual_entries.add_manual_entry_from_form(
        connection, "2026-12-18", card, "out", "4.50", "SAMPLE KIOSK"
    )
    assert problems == []


def test_a_cash_entry_the_jobs_never_saw_gives_a_warning(
    connection, card, monkeypatch
) -> None:
    """The row is stored, the jobs are not reached, and the pages say so."""
    category_jobs.run_jobs(connection, EVENING)
    with monkeypatch.context() as patch:
        patch.setattr(transfers, "detect_transfers", _stop_before_the_jobs)
        with pytest.raises(RuntimeError):
            _add_cash_entry(connection, card)
    assert len(category_jobs.warnings(connection)) == 2

    category_jobs.run_jobs(connection, NEXT_MORNING)
    assert category_jobs.warnings(connection) == []


def test_an_edit_the_jobs_never_saw_gives_a_warning(
    connection, card, monkeypatch
) -> None:
    """Changing a cash entry counts as well; an untroubled one is silent."""
    _add_cash_entry(connection, card)
    assert category_jobs.warnings(connection) == []
    [row] = connection.execute("SELECT transaction_id FROM transactions").fetchall()

    monkeypatch.setattr(transfers, "detect_transfers", _stop_before_the_jobs)
    with pytest.raises(RuntimeError):
        manual_entries.edit_manual_row(
            connection, row["transaction_id"], "description", "OTHER KIOSK"
        )
    assert len(category_jobs.warnings(connection)) == 2


def test_only_the_job_that_worked_is_no_longer_due(
    connection, card, monkeypatch
) -> None:
    """A job that fails without a trace stays due; the other one is done."""
    break_job(monkeypatch, SHOP_MEMORY_JOB)
    monkeypatch.setattr(category_jobs, "_RECORD_FAILED_RUN_SQL", "NOT SQL (?, ?, ?)")
    _add_cash_entry(connection, card)
    [warning] = category_jobs.warnings(connection)
    assert warning.startswith("Shop memory has not run since the newest rows arrived.")


def test_the_due_note_is_undone_with_the_callers_change(connection) -> None:
    """The note and the row belong to one write: undone together."""
    with pytest.raises(RuntimeError), db.write_transaction(connection):
        category_jobs.mark_jobs_due(connection)
        raise RuntimeError("stop")
    assert category_jobs.warnings(connection) == []


SYNC_START = datetime.datetime(2026, 12, 19, 6, 30, tzinfo=datetime.UTC)


def _add_synced_upload(
    connection: sqlite3.Connection, card: int, stored_at: datetime.datetime
) -> None:
    """Helper: rows stored by a sync, with the time written as the real sync does."""
    local_time = stored_at.astimezone().replace(tzinfo=None)
    upload = add_upload(connection, card, uploaded_at=db.timestamp(local_time))
    connection.execute(
        "UPDATE uploads SET method = 'simplefin' WHERE upload_id = ?", (upload,)
    )


def test_a_running_sync_gives_no_false_warning(connection, card) -> None:
    """Between a sync's rows and its jobs all is well; a killed sync still shows."""
    run_id = sync_records.start_run(connection, "daily", SYNC_START)
    # A real sync gives its uploads exactly the time at which it started.
    _add_synced_upload(connection, card, SYNC_START)
    assert category_jobs.warnings(connection, SYNC_START) == []

    much_later = SYNC_START + datetime.timedelta(hours=1)
    assert len(category_jobs.warnings(connection, much_later)) == 2

    sync_records.finish_run(connection, run_id, SYNC_START)
    assert len(category_jobs.warnings(connection, SYNC_START)) == 2


@pytest.mark.parametrize("older_is_a_sync", [True, False])
def test_a_running_sync_does_not_hide_an_older_problem(
    connection, card, older_is_a_sync: bool
) -> None:
    """What was overdue before the sync began is still shown while it runs."""
    if older_is_a_sync:
        one_second_before = SYNC_START - datetime.timedelta(seconds=1)
        _add_synced_upload(connection, card, one_second_before)
    else:
        add_upload(connection, card)
    sync_records.start_run(connection, "startup", SYNC_START)
    _add_synced_upload(connection, card, SYNC_START)
    assert len(category_jobs.warnings(connection, SYNC_START)) == 2


def test_a_running_sync_does_not_hide_a_missed_cash_entry(connection) -> None:
    """A sync never writes the "due" notes, so they always count."""
    with db.write_transaction(connection):
        category_jobs.mark_jobs_due(connection)
    sync_records.start_run(connection, "startup", SYNC_START)
    assert len(category_jobs.warnings(connection, SYNC_START)) == 2
