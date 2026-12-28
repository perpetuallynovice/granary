"""Tests for finance/sync/reasons.py and finance/sync/records.py.

All data is invented. Times are fixed aware datetimes, never the real clock.
"""

import datetime
import re
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from finance import web
from finance.sync import reasons, records

UTC = datetime.UTC
START = datetime.datetime(2026, 12, 16, 5, 30, 0, tzinfo=UTC)

# The codes that no single service owns.
GENERAL_CODES = {
    "recently_synced",
    "automatic_sync_off",
    "no_reader",
    "not_set_up",
    "unsafe_secret",
    "consent_expired",
    "account_not_in_reply",
    "reply_refused",
    "refused",
    "not_found",
    "too_many_requests",
    "service_trouble",
    "unexpected_answer",
    "unreachable",
    "timed_out",
    "not_secure",
    "request_limit_reached",
    "unexpected_error",
    # Enable Banking's own.
    "history_too_short",
    "bank_pause",
    "bad_key",
    "no_lasting_reference",
    "bank_asked_recently",
}


def words_in_check(connection: sqlite3.Connection, table: str, column: str) -> set[str]:
    """Helper: the quoted words in a table's `<column> IN (...)` CHECK."""
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()[0]
    match = re.search(rf"{column} IN \(([^)]*)\)", sql)
    assert match is not None
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


# --- reasons --------------------------------------------------------------------


def test_every_general_reason_has_text() -> None:
    """Check: every code is in `REASON_TEXT`."""
    assert GENERAL_CODES <= set(reasons.REASON_TEXT)


def test_describe_fills_in_the_service_and_the_time() -> None:
    """Check: the service label and a local time end up in the sentence."""
    assert reasons.describe("not_set_up", "SimpleFIN") == "SimpleFIN is not set up yet."
    stored = "2026-12-16T05:30:00+00:00"
    sentence = reasons.describe("request_limit_reached", "SimpleFIN", stored)
    assert "SimpleFIN" in sentence
    assert reasons.format_local(stored) in sentence


def test_describe_refuses_an_unknown_code() -> None:
    """Check: a code outside the list raises ValueError."""
    with pytest.raises(ValueError):
        reasons.describe("carrier_pigeon", "SimpleFIN")


def test_started_by_and_outcome_words_match_the_database(
    connection: sqlite3.Connection,
) -> None:
    """Check: the words in `reasons` equal the CHECK lists in `schema.sql`."""
    started_by = {
        reasons.STARTED_BY_BUTTON,
        reasons.STARTED_BY_STARTUP,
        reasons.STARTED_BY_DAILY,
    }
    outcomes = {reasons.OUTCOME_DONE, reasons.OUTCOME_SKIPPED, reasons.OUTCOME_STOPPED}
    assert words_in_check(connection, "sync_runs", "started_by") == started_by
    assert words_in_check(connection, "sync_run_accounts", "outcome") == outcomes
    assert set(reasons.STARTED_BY_LABELS) == started_by


def test_every_service_error_kind_is_a_reason_with_the_same_message() -> None:
    """Check: a ServiceError's kind is a reason code and its text matches."""
    for kind in web.SERVICE_ERROR_MESSAGES:
        error = web.ServiceError("SimpleFIN", kind, None)
        assert reasons.reason_for_service_error(error) == kind
        assert reasons.describe(kind, "SimpleFIN") == str(error)


# --- sync_time ------------------------------------------------------------------


def test_sync_time_is_utc_for_naive_utc_and_berlin_times() -> None:
    """Check: every input becomes UTC text with +00:00."""
    berlin = datetime.datetime(2026, 12, 16, 6, 30, tzinfo=ZoneInfo("Europe/Berlin"))
    assert records.sync_time(START) == "2026-12-16T05:30:00+00:00"
    assert records.sync_time(berlin) == "2026-12-16T05:30:00+00:00"

    naive = datetime.datetime(2026, 7, 1, 12, 0, 0)
    stored = records.sync_time(naive)
    assert stored.endswith("+00:00")
    assert datetime.datetime.fromisoformat(stored) == naive.astimezone()


# --- the lock and the run -------------------------------------------------------


def started(connection: sqlite3.Connection, now: datetime.datetime = START) -> int:
    """Helper: start a run and return its id."""
    result = records.start_run(connection, "button", now)
    assert isinstance(result, int)
    return result


def test_the_first_run_takes_the_lock(connection: sqlite3.Connection) -> None:
    """Check: a run row (running) and a lock row are written."""
    run_id = started(connection)

    run = connection.execute("SELECT * FROM sync_runs").fetchone()
    assert (run["run_id"], run["status"], run["finished_at"]) == (
        run_id,
        "running",
        None,
    )
    lock = connection.execute("SELECT * FROM sync_lock").fetchone()
    assert (lock["run_id"], lock["started_by"]) == (run_id, "button")


def test_a_fresh_lock_refuses_a_second_run_and_writes_nothing(
    connection: sqlite3.Connection,
) -> None:
    """Check: one minute later the second run gets the holder and no new row."""
    started(connection)

    second = records.start_run(
        connection, "daily", START + datetime.timedelta(minutes=1)
    )

    assert second == records.LockHolder("button", "2026-12-16T05:30:00+00:00")
    assert connection.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 1


def test_a_lock_of_exactly_15_minutes_is_still_fresh(
    connection: sqlite3.Connection,
) -> None:
    """Check: the boundary: 15 minutes holds, 15 minutes and 1 second does not."""
    first = started(connection)

    at_limit = records.start_run(
        connection, "daily", START + datetime.timedelta(minutes=15)
    )
    assert isinstance(at_limit, records.LockHolder)

    later = START + datetime.timedelta(minutes=15, seconds=1)
    second = records.start_run(connection, "daily", later)
    assert isinstance(second, int)
    assert second != first
    statuses = [
        row["status"]
        for row in connection.execute("SELECT status FROM sync_runs ORDER BY run_id")
    ]
    assert statuses == ["abandoned", "running"]
    assert connection.execute("SELECT run_id FROM sync_lock").fetchone()[0] == second


def test_finishing_a_run_gives_the_lock_back(connection: sqlite3.Connection) -> None:
    """Check: finished_at and status are set, and the lock row is gone."""
    run_id = started(connection)

    records.finish_run(connection, run_id, START + datetime.timedelta(seconds=30))

    run = connection.execute("SELECT * FROM sync_runs").fetchone()
    assert run["status"] == "finished"
    assert run["finished_at"] == "2026-12-16T05:30:30+00:00"
    assert connection.execute("SELECT COUNT(*) FROM sync_lock").fetchone()[0] == 0
    assert isinstance(records.start_run(connection, "daily", START), int)


def test_finishing_an_abandoned_run_keeps_the_new_owners_lock(
    connection: sqlite3.Connection,
) -> None:
    """Check: a late finish of a taken-over run does not free the new lock."""
    old_run = started(connection)
    new_run = records.start_run(
        connection, "daily", START + datetime.timedelta(minutes=20)
    )
    assert isinstance(new_run, int)

    records.finish_run(connection, old_run, START + datetime.timedelta(minutes=21))

    assert connection.execute("SELECT run_id FROM sync_lock").fetchone()[0] == new_run


# --- results --------------------------------------------------------------------


def test_record_result_refuses_bad_combinations_before_writing(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: bad reason, done+reason, done without upload, stopped without reason."""
    run_id = started(connection)
    cases = [
        ("stopped", "carrier_pigeon", None),
        ("done", "refused", 1),
        ("done", None, None),
        ("stopped", None, None),
        ("stopped", "refused", 1),
        ("finished", "refused", None),
    ]
    for outcome, reason, upload_id in cases:
        with pytest.raises(ValueError):
            records.record_result(
                connection, run_id, account_id, "simplefin", outcome, reason, upload_id
            )
    count = connection.execute("SELECT COUNT(*) FROM sync_run_accounts").fetchone()[0]
    assert count == 0


def insert_upload(connection: sqlite3.Connection, account_id: int) -> int:
    """Helper: one invented sync upload; return its id."""
    cursor = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
        " duplicates_skipped, method)"
        " VALUES (?, '2026-12-16T06:30:00', 'f', 0, 0, 'simplefin')",
        (account_id,),
    )
    return int(cursor.lastrowid)


def test_last_done_at_ignores_stopped_results(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the newest `done` result's time; stopped ones do not count."""
    assert records.last_done_at(connection, account_id) is None
    first = started(connection)
    records.record_result(
        connection, first, account_id, "simplefin", "done",
        upload_id=insert_upload(connection, account_id), now=START,
    )  # fmt: skip
    records.finish_run(connection, first, START)
    second = started(connection, START + datetime.timedelta(hours=2))
    records.record_result(
        connection, second, account_id, "simplefin", "stopped", "refused",
        now=START + datetime.timedelta(hours=2),
    )  # fmt: skip

    assert records.last_done_at(connection, account_id) == START


# --- requests -------------------------------------------------------------------


def test_requests_in_last_day_counts_a_rolling_24_hours(
    connection: sqlite3.Connection,
) -> None:
    """Check: 24h-1s counts, 24h+1s does not, oldest first, per service."""
    run_id = started(connection)
    now = START + datetime.timedelta(days=2)
    for seconds_ago in (24 * 3600 + 1, 24 * 3600 - 1, 60):
        records.record_request(
            connection,
            run_id,
            "simplefin",
            now - datetime.timedelta(seconds=seconds_ago),
        )
    records.record_request(connection, run_id, "enable_banking", now)

    counted = records.requests_in_last_day(connection, "simplefin", now)

    assert len(counted) == 2
    assert counted == sorted(counted)
    assert counted[0] == records.sync_time(
        now - datetime.timedelta(seconds=24 * 3600 - 1)
    )
    assert len(records.requests_in_last_day(connection, "enable_banking", now)) == 1


# --- request purposes -----------------------------------------------------------

ALL_PURPOSES = ("sync", "connect", "account_list", "month_check", "sample")


def test_purpose_words_match_the_schema(connection: sqlite3.Connection) -> None:
    """Check: the purpose constants equal the CHECK list in `schema.sql`."""
    assert set(records.PURPOSES) == set(ALL_PURPOSES)
    assert words_in_check(connection, "sync_requests", "purpose") == set(ALL_PURPOSES)
    assert records.PURPOSE_SYNC == "sync"
    assert records.PURPOSE_CONNECT == "connect"
    assert records.PURPOSE_ACCOUNT_LIST == "account_list"
    assert records.PURPOSE_MONTH_CHECK == "month_check"
    assert records.PURPOSE_SAMPLE == "sample"


def test_record_request_stores_each_purpose(connection: sqlite3.Connection) -> None:
    """Check: a sync request keeps its run; the other four have no run."""
    run_id = started(connection)
    records.record_request(connection, run_id, "simplefin", START)
    for purpose in ALL_PURPOSES[1:]:
        records.record_request(connection, None, "simplefin", START, purpose=purpose)

    stored = connection.execute(
        "SELECT run_id, purpose FROM sync_requests ORDER BY request_id"
    ).fetchall()
    assert [(row["run_id"], row["purpose"]) for row in stored] == [
        (run_id, "sync"),
        (None, "connect"),
        (None, "account_list"),
        (None, "month_check"),
        (None, "sample"),
    ]


def test_record_request_refuses_a_purpose_that_does_not_fit_its_run(
    connection: sqlite3.Connection,
) -> None:
    """Check: sync without a run, connect with a run, an unknown purpose."""
    run_id = started(connection)
    with pytest.raises(ValueError):
        records.record_request(connection, None, "simplefin", START)
    with pytest.raises(ValueError):
        records.record_request(
            connection, run_id, "simplefin", START, purpose="connect"
        )
    with pytest.raises(ValueError):
        records.record_request(connection, None, "simplefin", START, purpose="gossip")
    count = connection.execute("SELECT COUNT(*) FROM sync_requests").fetchone()[0]
    assert count == 0


def test_the_daily_count_counts_every_purpose(connection: sqlite3.Connection) -> None:
    """Check: requests outside a sync use up the same 24-hour allowance."""
    run_id = started(connection)
    records.record_request(connection, run_id, "simplefin", START)
    for purpose in ALL_PURPOSES[1:]:
        records.record_request(connection, None, "simplefin", START, purpose=purpose)

    later = START + datetime.timedelta(hours=1)
    assert len(records.requests_in_last_day(connection, "simplefin", later)) == 5


def test_record_result_keeps_needs_csv_before_on_a_done_result(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: stored on a done result; refused on a stopped one."""
    run_id = started(connection)
    records.record_result(
        connection, run_id, account_id, "simplefin", "done",
        upload_id=insert_upload(connection, account_id), now=START,
        needs_csv_before="2026-09-18",
    )  # fmt: skip
    stored = connection.execute(
        "SELECT needs_csv_before FROM sync_run_accounts"
    ).fetchone()
    assert stored["needs_csv_before"] == "2026-09-18"

    with pytest.raises(ValueError):
        records.record_result(
            connection, run_id, account_id, "simplefin", "stopped", "refused",
            now=START, needs_csv_before="2026-09-18",
        )  # fmt: skip
    count = connection.execute("SELECT COUNT(*) FROM sync_run_accounts").fetchone()[0]
    assert count == 1


# --- reason codes for SimpleFIN -------------------------------------------------

# Each code's sentence with service "SimpleFIN".
SIMPLEFIN_REASON_TEXT = {
    "bank_login_needed": "Log in to this bank again on SimpleFIN's site.",
    "access_turned_off": (
        "SimpleFIN access was turned off. Connect again under"
        " Data Management > Connections."
    ),
    "subscription_needs_attention": (
        "The SimpleFIN subscription needs attention; "
        "check your account on SimpleFIN's site."
    ),
    "bank_try_later": (
        "SimpleFIN could not read this account just now. The next sync tries again."
    ),
    "sign_mismatch": (
        "SimpleFIN's signs do not match your CSV for this account. Nothing was stored."
    ),
    "sign_unchecked": (
        "Upload a recent CSV for this account so SimpleFIN's signs can be checked "
        "(3 matching transactions are needed). Nothing was stored."
    ),
}


def test_the_simplefin_reasons_have_their_wording() -> None:
    """Check: the six codes exist and read exactly like this."""
    for code, sentence in SIMPLEFIN_REASON_TEXT.items():
        assert code in reasons.REASON_TEXT
        assert reasons.describe(code, "SimpleFIN") == sentence


def test_account_not_in_reply_says_to_link_again() -> None:
    """Check: the changed wording of `account_not_in_reply`."""
    assert (
        reasons.describe("account_not_in_reply", "SimpleFIN")
        == "SimpleFIN did not return this account; link it again."
    )
