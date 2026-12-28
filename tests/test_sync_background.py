"""Tests for finance/sync/background.py: the start-up sync on its own thread.

Fake service only; no request reaches the network; all data is invented.
"""

import datetime
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from conftest import copy_of
from fake_provider import fake_provider, fake_row, link_two_accounts, use_transport

from finance import web
from finance.sync import background, problems, runner

DAY = datetime.date(2026, 12, 10)
ROWS = {"fake-1": [fake_row("a-1", DAY, -450, "Shop")], "fake-2": []}


@pytest.fixture
def linked_database(
    tmp_path: Path, empty_template: sqlite3.Connection
) -> tuple[Path, sqlite3.Connection]:
    """A database FILE with two linked accounts, plus a connection to it."""
    path = tmp_path / "background.db"
    connection = copy_of(empty_template, path)
    link_two_accounts(connection)
    return path, connection


@pytest.mark.stopwatch
def test_starting_returns_at_once_while_the_sync_is_slow(
    linked_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: a service that has not answered yet never delays the caller."""
    path, connection = linked_database
    answer = threading.Event()
    provider, transport = fake_provider(ROWS, answer_after=answer)
    use_transport(monkeypatch, transport)

    started_at = time.monotonic()
    thread = background.start_in_background(path, "startup", {"simplefin": provider})
    elapsed = time.monotonic() - started_at

    assert elapsed < 1
    assert thread.daemon is True
    answer.set()
    thread.join(timeout=30)
    assert not thread.is_alive()
    run = connection.execute("SELECT started_by, status FROM sync_runs").fetchone()
    assert tuple(run) == ("startup", "finished")
    outcomes = connection.execute("SELECT outcome FROM sync_run_accounts").fetchall()
    assert [row[0] for row in outcomes] == ["done", "done"]


def test_an_unreachable_service_is_recorded_not_shown(
    linked_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: both accounts say they could not reach the service."""
    path, connection = linked_database
    error = web.ServiceError("SimpleFIN", "unreachable", None)
    provider, transport = fake_provider(ROWS, transport_error=error)
    use_transport(monkeypatch, transport)

    background.start_in_background(path, "startup", {"simplefin": provider}).join(30)

    found = problems.list_problems(connection, daily_job_installed=False)
    assert [line.text.split(": ", 1)[1] for line in found] == [
        "Could not reach SimpleFIN"
    ] * 2
    assert capsys.readouterr().out == ""


def test_a_bug_in_a_reader_is_recorded_and_its_text_never_printed(
    linked_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: unexpected_error is recorded; nothing is printed."""
    path, connection = linked_database
    provider, transport = fake_provider(
        ROWS, fetch_error=RuntimeError("invented secret text")
    )
    use_transport(monkeypatch, transport)

    background.start_in_background(path, "startup", {"simplefin": provider}).join(30)

    reasons_stored = connection.execute(
        "SELECT reason FROM sync_run_accounts"
    ).fetchall()
    assert {row[0] for row in reasons_stored} == {"unexpected_error"}
    assert "invented secret text" not in capsys.readouterr().out


def test_a_crash_of_the_sync_itself_prints_one_line_with_only_the_type(
    linked_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: if `run_sync` raises, the thread prints the type name and ends."""
    path, _ = linked_database

    def explode(*arguments: object, **keywords: object) -> None:
        raise RuntimeError("invented secret text")

    monkeypatch.setattr(runner, "run_sync", explode)

    thread = background.start_in_background(path, "startup", {})
    thread.join(30)

    output = capsys.readouterr().out
    assert output == "Start-up bank sync stopped: unexpected error (RuntimeError)\n"
    assert "invented" not in output
    assert threading.active_count() >= 1
