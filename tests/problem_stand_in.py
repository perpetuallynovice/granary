"""Writing invented sync results straight into the records, for tests.

The tests of the yellow box and of the Sync & upload headline need many shapes
of "what happened in a sync". Running a fake sync for each would hide the one
fact a test is about, so these helpers write the run and its results directly,
through the same functions the runner uses.

All data is invented.
"""

import datetime
import sqlite3

from conftest import capital_one_card_file

from finance import records, uploads
from finance.sync import links, snapshots
from finance.sync import records as sync_records

UTC = datetime.UTC
NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)


def linked_account(
    connection: sqlite3.Connection,
    name: str = "K Card",
    service: str = "simplefin",
    export_format: str = "capital_one_card",
    owner: str = "p1",
    sign_status: str = "confirmed",
) -> int:
    """Add an invented account and link it, long before `NOW`."""
    account = records.add_account(
        connection, name, "Test Bank", owner, "USD", export_format
    )
    linked_at = NOW - datetime.timedelta(days=30)
    link_id = links.link_account(connection, account, service, f"id-{name}", linked_at)
    if sign_status != "unchecked":
        links.set_sign_status(connection, link_id, sign_status, linked_at)
    return account


def add_run(
    connection: sqlite3.Connection,
    results: dict[int, tuple],
    minutes: int = 0,
    started_by: str = "button",
    finish: bool = True,
) -> int:
    """Record one run.

    Args:
        connection: An open test database.
        results: Account id -> `(outcome, reason)`, optionally followed by a
            dictionary of extra `record_result` arguments (`service`,
            `rows_offered`, `needs_csv_before`, `try_again_after`, or
            `no_balance` for a result whose balance was not saved).
        minutes: How long after `NOW` the run happened.
        started_by: `button`, `startup` or `daily`.
        finish: False leaves the run running, as a killed program would.

    Returns:
        The run's id.
    """
    moment = NOW + datetime.timedelta(minutes=minutes)
    run_id = sync_records.start_run(connection, started_by, moment)
    for account, (outcome, reason, *rest) in results.items():
        extra = dict(rest[0]) if rest else {}
        service = extra.pop("service", "simplefin")
        has_balance = not extra.pop("no_balance", False)
        upload_id = None
        if outcome == "done":
            upload_id = _empty_upload(connection, account, service, moment)
        sync_records.record_result(
            connection,
            run_id,
            account,
            service,
            outcome,
            reason,
            upload_id,
            now=moment,
            **extra,
        )
        # A real sync saves a balance for every account it could read. Without
        # one here, every test would also report "no balance was saved".
        if outcome != "skipped" and has_balance:
            _save_balance(connection, run_id, account, service, moment)
    if finish:
        sync_records.finish_run(connection, run_id, moment)
    return run_id


def _empty_upload(
    connection: sqlite3.Connection,
    account: int,
    service: str,
    moment: datetime.datetime,
) -> int:
    """Make the upload a `done` result points at, with no rows in it."""
    synced_at = moment.astimezone().replace(tzinfo=None)
    brokerage = {
        link.account_id for link in links.list_links(connection) if link.is_brokerage
    }
    if account in brokerage:
        load = uploads.record_balance_only_sync
        return load(connection, account, service, synced_at).upload_id
    return uploads.load_sync(connection, account, service, [], synced_at).upload_id


def _save_balance(
    connection: sqlite3.Connection,
    run_id: int,
    account: int,
    service: str,
    moment: datetime.datetime,
) -> None:
    """Save one invented balance for a run."""
    reading = snapshots.AccountSnapshot("USD", moment.date(), 12345, None, None)
    snapshots.insert_snapshot(
        connection, account, run_id, service, reading, True, moment
    )


def upload_csv(connection: sqlite3.Connection, account: int, minutes: int = 0) -> None:
    """Load a one-row invented card CSV, `minutes` after `NOW`."""
    moment = NOW + datetime.timedelta(minutes=minutes)
    file_bytes = capital_one_card_file([("2026-12-01", "SHOP", "3.21", "")])
    uploaded_at = moment.astimezone().replace(tzinfo=None)
    uploads.load_upload(connection, account, "invented.csv", file_bytes, uploaded_at)
