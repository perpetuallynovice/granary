"""Tests that a database of an older version is refused, and stays the same.

The app makes layout 31 and knows only the steps after it. Every program that opens a
database therefore has to stop at an older one, say so, and leave the file as it was,
byte for byte. All data is invented.
"""

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import copy_of

from app import main
from finance import (
    backup,
    balance_report,
    category_load,
    category_report,
    db,
    investment_report,
    migrations,
)
from finance.sync import __main__ as sync_cli
from mcp_server import server
from tools import screenshots

OLDER_LAYOUTS = range(migrations.STARTING_LAYOUT)


@pytest.fixture
def make_file(
    tmp_path: Path, sample_template: sqlite3.Connection
) -> Callable[..., Path]:
    """Return a helper that writes the sample household with another layout number."""

    def make(layout: int, name: str = "old.db", wal: bool = True) -> Path:
        path = tmp_path / name
        connection = copy_of(sample_template, path)
        connection.execute(f"PRAGMA user_version = {layout:d}")
        # In WAL mode SQLite keeps new rows in a second file. The other mode, `DELETE`,
        # is what a plain copy made by another program may have.
        connection.execute(f"PRAGMA journal_mode = {'WAL' if wal else 'DELETE'}")
        connection.close()
        return path

    return make


def files_in(folder: Path) -> dict[str, bytes]:
    """Helper: every file in a folder with all its bytes."""
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}


def every_row(path: Path) -> dict[str, list[tuple]]:
    """Helper: all rows of all tables."""
    connection = sqlite3.connect(path)
    names = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
    ]
    # The names come from the database itself, never from outside.
    rows = {
        name: sorted(connection.execute(f"SELECT * FROM {name}").fetchall(), key=repr)
        for name in names
    }
    connection.close()
    return rows


# --- The check itself ----------------------------------------------------------------


@pytest.mark.parametrize("wal", [True, False])
@pytest.mark.parametrize("layout", OLDER_LAYOUTS)
def test_every_older_layout_is_refused_and_keeps_its_bytes(
    make_file: Callable[..., Path], tmp_path: Path, layout: int, wal: bool
) -> None:
    """Check: each number from 0 to 30, with the file in WAL mode and without."""
    path = make_file(layout, wal=wal)
    before = files_in(tmp_path)

    with pytest.raises(migrations.OldDatabaseError) as refusal:
        db.open_or_create(path)

    assert f"it has layout {layout}, this version needs layout 31" in str(refusal.value)
    assert "nothing was changed" in str(refusal.value)
    # The same files with the same bytes, and no new file beside them.
    assert files_in(tmp_path) == before


def test_a_refused_database_that_is_open_elsewhere_keeps_its_bytes(
    make_file: Callable[..., Path], tmp_path: Path
) -> None:
    """Check: the newest number may still be in the `-wal` file; it is read there."""
    path = make_file(31)
    other = db.connect(path)
    other.execute("PRAGMA user_version = 30")
    before = files_in(tmp_path)
    assert before["old.db-wal"]

    with pytest.raises(migrations.OldDatabaseError, match="layout 30"):
        db.open_or_create(path)

    after = files_in(tmp_path)
    assert after["old.db"] == before["old.db"]
    assert after["old.db-wal"] == before["old.db-wal"]
    other.close()


def test_create_schema_refuses_an_old_database_too(
    make_file: Callable[..., Path],
) -> None:
    """Check: a program that has the database open already cannot skip the check."""
    path = make_file(30)
    before = every_row(path)
    connection = db.connect(path)
    with pytest.raises(migrations.OldDatabaseError):
        db.create_schema(connection)
    assert migrations.current_version(connection) == 30
    connection.close()
    assert every_row(path) == before


def test_a_database_in_use_keeps_every_row(make_file: Callable[..., Path]) -> None:
    """Check: opening layout 31 again changes no table, however often."""
    path = make_file(31)
    before = every_row(path)
    assert before["transactions"]

    for _ in range(2):
        db.open_or_create(path).close()

    assert every_row(path) == before


@pytest.mark.parametrize("empty_file", [True, False])
def test_a_new_database_is_made(tmp_path: Path, empty_file: bool) -> None:
    """Check: no file and an empty file both become a database with the layout."""
    path = tmp_path / "new.db"
    if empty_file:
        path.touch()
    assert db.check_layout(path) is False

    connection = db.open_or_create(path)

    assert migrations.current_version(connection) == migrations.LATEST_LAYOUT
    connection.close()
    assert db.check_layout(path) is True


def test_a_later_step_reaches_a_database_in_use(
    make_file: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: the first future step runs once, on a used and on a new database."""
    step = tmp_path / "0032_invented.sql"
    step.write_text(
        "BEGIN;\nCREATE TABLE invented (x INTEGER) STRICT;\n"
        "INSERT INTO invented VALUES (1);\nPRAGMA user_version = 32;\nCOMMIT;\n"
    )
    monkeypatch.setattr(migrations, "MIGRATIONS", [step])
    for path in (make_file(31), tmp_path / "new.db"):
        db.open_or_create(path).close()
        connection = db.open_or_create(path)
        assert migrations.current_version(connection) == 32
        assert len(connection.execute("SELECT * FROM invented").fetchall()) == 1
        connection.close()


# --- Every program -------------------------------------------------------------------


def expected_message(layout: int) -> str:
    """Helper: the sentence every program shows."""
    return str(migrations.OldDatabaseError(layout))


def test_the_app_prints_the_message_and_starts_nothing(
    make_file: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: exit code 1 before the server and the background sync."""

    def must_not_start(*_arguments: object, **_keywords: object) -> None:
        raise AssertionError("nothing may start")

    monkeypatch.setattr(main, "Dash", must_not_start)
    monkeypatch.setattr(main.background, "start_in_background", must_not_start)
    path = make_file(30)
    before = path.read_bytes()

    with pytest.raises(SystemExit) as stopped:
        main.main(["--database", str(path)])

    assert stopped.value.code == 1
    assert capsys.readouterr().out.strip() == expected_message(30)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "command",
    [
        ["run"],
        ["balances"],
        ["simplefin-save-sample"],
        ["simplefin-check-month", "2026-10"],
        ["enable-banking-save-sample"],
        ["enable-banking-check-month", "2026-10"],
    ],
)
def test_the_sync_commands_stop_without_asking_a_bank(
    make_file: Callable[..., Path],
    command: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: exit code 1, the message, no request, the file unchanged."""

    def must_not_ask(*_arguments: object, **_keywords: object) -> None:
        raise AssertionError("no bank may be asked")

    monkeypatch.setattr(sync_cli.runner, "run_sync", must_not_ask)
    monkeypatch.setattr(sync_cli.simplefin, "fetch_range", must_not_ask)
    monkeypatch.setattr(sync_cli.enable_banking_sample, "fetch_sample", must_not_ask)
    monkeypatch.setattr(sync_cli.month_check, "check_month", must_not_ask)
    path = make_file(30)
    before = path.read_bytes()

    exit_code = sync_cli.main([*command, "--database", str(path)])

    assert exit_code == 1
    assert capsys.readouterr().out.strip() == expected_message(30)
    assert path.read_bytes() == before


def test_loading_the_category_files_is_refused(
    make_file: Callable[..., Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: exit code 1, the message, the file unchanged."""
    files = []
    for name, header in (
        ("categories.csv", "parent,category,meaning"),
        ("rules.csv", "pattern,category,review,note"),
    ):
        path = tmp_path / name
        path.write_text(header + "\n")
        files.append(str(path))
    database = make_file(30)
    before = database.read_bytes()

    assert category_load.main(["--database", str(database), *files]) == 1

    assert capsys.readouterr().err.strip() == expected_message(30)
    assert database.read_bytes() == before


@pytest.mark.parametrize(
    "program", [balance_report, category_report, investment_report, server]
)
def test_the_reports_and_the_claude_server_are_refused(
    make_file: Callable[..., Path],
    tmp_path: Path,
    program: object,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: the programs that only read a database; no file appears beside it."""
    path = make_file(30)
    before = files_in(tmp_path)

    assert program.main(["--database", str(path)]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert expected_message(30) in printed.err
    assert files_in(tmp_path) == before


def test_a_report_cannot_change_the_database(make_file: Callable[..., Path]) -> None:
    """Check: SQLite itself refuses a write through the connection of a report."""
    connection = db.connect_for_report(make_file(31))
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        connection.execute("DELETE FROM accounts")
    connection.close()


def test_the_pictures_are_refused(make_file: Callable[..., Path]) -> None:
    """Check: the tool that pictures the app looks before it opens."""
    path = make_file(30, wal=False)
    before = path.read_bytes()
    with pytest.raises(migrations.OldDatabaseError):
        screenshots.check_database(path)
    assert path.read_bytes() == before


@pytest.mark.parametrize("wal", [True, False])
@pytest.mark.parametrize("layout", [1, 17, 30])
def test_an_older_backup_replaces_nothing(
    make_file: Callable[..., Path], tmp_path: Path, layout: int, wal: bool
) -> None:
    """Check: both files keep their bytes, and no safety copy is made."""
    database = make_file(31, "finance.db")
    old = make_file(layout, "backup.db", wal=wal)
    before = files_in(tmp_path)

    with pytest.raises(backup.BackupError, match=f"it has layout {layout},"):
        backup.restore(old, database, tmp_path / "backups")

    assert files_in(tmp_path) == before
    assert not (tmp_path / "backups").exists()
