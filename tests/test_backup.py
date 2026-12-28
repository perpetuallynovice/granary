"""Tests for backing up and restoring. All data is invented."""

import datetime
import sqlite3
from pathlib import Path

import pytest
from household import IDS

from finance import backup, db, sample_data

NOW = datetime.datetime(2026, 12, 18, 9, 30, 0)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    """A database holding the invented sample household."""
    path = tmp_path / "finance.db"
    connection = db.connect(path)
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    connection.close()
    return path


def contents(path: Path) -> dict[str, list[tuple]]:
    """Helper: every row of every table."""
    connection = sqlite3.connect(path)
    names = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
    ]
    # Table names come from the database's own list, so this is safe.
    tables = {
        name: connection.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall()
        for name in names
    }
    connection.close()
    return tables


def add_account(path: Path, name: str) -> None:
    """Helper: make a change that can be seen."""
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(
        "INSERT INTO accounts (name, bank, owner, currency) VALUES (?, ?, ?, ?)",
        (name, "Sample Bank", "p1", "USD"),
    )
    connection.close()


def test_round_trip_gives_back_every_table(database: Path) -> None:
    """Check: back up, change, restore."""
    folder = database.parent / "backups"
    before = contents(database)

    copy = backup.back_up(database, folder, NOW)
    add_account(database, "Added later")
    safety_copy = backup.restore(copy, database, folder, NOW)

    assert copy.name == "finance-2026-12-18-093000.db"
    assert contents(database) == before
    assert safety_copy.name == "finance-2026-12-18-093000-before-restore.db"
    assert len(contents(safety_copy)["accounts"]) == len(before["accounts"]) + 1
    # The app can open the restored file and use WAL mode again.
    connection = db.connect(database)
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    connection.close()


def test_includes_changes_still_in_the_wal_file(database: Path) -> None:
    """Check: a copy taken while the app is open misses nothing."""
    open_app = db.connect(database)
    open_app.execute(
        "INSERT INTO accounts (name, bank, owner, currency) VALUES (?, ?, ?, ?)",
        ("Just typed", "Sample Bank", "p1", "USD"),
    )

    copy = backup.back_up(database, database.parent / "backups", NOW)
    open_app.close()

    assert any("Just typed" in row for row in contents(copy)["accounts"])
    assert list(copy.parent.iterdir()) == [copy]


def test_two_backups_in_one_second_are_both_kept(database: Path) -> None:
    """Check: an older backup is never overwritten."""
    folder = database.parent / "backups"

    first = backup.back_up(database, folder, NOW)
    second = backup.back_up(database, folder, NOW)

    assert first != second
    assert second.name == "finance-2026-12-18-093000-2.db"


def test_a_missing_database_creates_nothing(tmp_path: Path) -> None:
    """Check: a wrong path is refused and leaves no empty file."""
    with pytest.raises(backup.BackupError, match="no database"):
        backup.back_up(tmp_path / "finance.db", tmp_path / "backups", NOW)

    assert list(tmp_path.iterdir()) == []


def make_bad_file(database: Path, kind: str) -> Path:
    """Helper: build one of the files a restore must refuse."""
    path = database.parent / "bad.db"
    if kind == "missing":
        return path
    if kind == "itself":
        return database
    if kind == "not a database":
        path.write_text("invented words, not a database " * 100)
        return path

    connection = sqlite3.connect(path, autocommit=True)
    if kind == "another program's":
        connection.execute("CREATE TABLE recipes (title TEXT)")
    else:
        for table in sorted(backup.REQUIRED_TABLES):
            # Names from the module's own fixed set.
            connection.execute(f"CREATE TABLE {table} (x INTEGER)")
        connection.execute("PRAGMA user_version = 999")
    connection.close()
    return path


@pytest.mark.parametrize(
    "kind", ["missing", "itself", "not a database", "another program's", "newer"]
)
def test_restore_refuses_bad_files(database: Path, kind: str) -> None:
    """Check: nothing changes and no safety copy is needed."""
    before = contents(database)
    folder = database.parent / "backups"

    with pytest.raises(backup.BackupError):
        backup.restore(make_bad_file(database, kind), database, folder, NOW)

    assert contents(database) == before
    assert not folder.exists()


def test_a_busy_database_is_left_alone(database: Path) -> None:
    """Check: restore gives up instead of waiting forever."""
    folder = database.parent / "backups"
    copy = backup.back_up(database, folder, NOW)
    add_account(database, "Added later")
    before = contents(database)

    writer = sqlite3.connect(database, autocommit=True)
    writer.execute("BEGIN IMMEDIATE")
    with pytest.raises((backup.BackupError, sqlite3.OperationalError)):
        backup.restore(copy, database, folder, NOW)
    writer.execute("ROLLBACK")
    writer.close()

    assert contents(database) == before


def test_command_backs_up_and_prints_no_rows(
    database: Path, capsys: pytest.CaptureFixture
) -> None:
    """Check: command backs up and prints no rows."""
    assert backup.main(["--database", str(database)]) == 0

    output = capsys.readouterr().out
    assert "Backed up to" in output
    assert "SAMPLE" not in output


def test_command_needs_the_typed_word(database: Path) -> None:
    """Check: any other answer changes nothing."""
    copy = backup.back_up(database, database.parent / "backups", NOW)
    add_account(database, "Added later")
    before = contents(database)
    arguments = ["--database", str(database), "--restore", str(copy)]

    typing = {"at_a_keyboard": lambda: True}
    assert backup.main(arguments, ask=lambda question: "yes", **typing) == 1
    assert contents(database) == before

    assert backup.main(arguments, ask=lambda question: "restore", **typing) == 0
    assert contents(database) != before


def test_a_piped_answer_cannot_restore(database: Path) -> None:
    """Check: only a person at a keyboard can restore."""
    copy = backup.back_up(database, database.parent / "backups", NOW)
    add_account(database, "Added later")
    before = contents(database)

    result = backup.main(
        ["--database", str(database), "--restore", str(copy)],
        ask=lambda question: "restore",
        at_a_keyboard=lambda: False,
    )

    assert result == 1
    assert contents(database) == before


def test_nothing_can_write_while_the_safety_copy_is_made(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no row can slip in between the safety copy and the restore."""
    folder = database.parent / "backups"
    copy = backup.back_up(database, folder, NOW)
    real_back_up = backup.back_up
    refused = []

    def back_up_while_a_sync_tries_to_write(*arguments: object) -> Path:
        other = sqlite3.connect(database, timeout=0, autocommit=True)
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            refused.append(True)
        other.close()
        return real_back_up(*arguments)

    monkeypatch.setattr(backup, "back_up", back_up_while_a_sync_tries_to_write)
    safety_copy = backup.restore(copy, database, folder, NOW)

    assert refused == [True]
    assert safety_copy.is_file()


def test_command_reports_a_missing_database(tmp_path: Path) -> None:
    """Check: exit status 1, no traceback."""
    assert backup.main(["--database", str(tmp_path / "none.db")]) == 1
