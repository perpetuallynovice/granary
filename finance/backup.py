"""Back up the database, and put a backup back.

    python -m finance.backup                      # make a dated copy
    python -m finance.backup --restore <file>     # put a copy back

Copies go into a `backups` folder beside the database (`data/backups/`).

A word for a beginner: a SQLite database is not always just one file. In *WAL
mode* the newest changes sit in a second file beside it until SQLite moves them
in, so copying only the main file can lose them. SQLite's *backup API*
(`Connection.backup`) reads the database the way a query does, so the copy is
complete even while the app is open (constitution: never a plain file copy).

Nothing here prints what is in the rows, and nothing reads the secrets folder.
"""

import argparse
import contextlib
import datetime
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

from finance import db, migrations
from finance.app_name import APP_TITLE

DEFAULT_DATABASE_PATH = Path("data/finance.db")
BACKUP_FOLDER_NAME = "backups"

# A file without these tables is some other program's database.
REQUIRED_TABLES = frozenset({"accounts", "transactions", "uploads"})

# What you must type before a restore replaces the database.
CONFIRMATION_WORD = "restore"

# How often a busy database is tried again before giving up, and the pause
# between steps of a copy: together about two seconds of waiting.
MAX_BUSY_STEPS = 200
STEP_PAUSE_SECONDS = 0.01

# SQLite's result codes for "someone else is using the database".
SQLITE_BUSY = 5
SQLITE_LOCKED = 6


class BackupError(Exception):
    """A backup or restore was refused. The message says why."""


def _open_existing(path: Path) -> sqlite3.Connection:
    """Open a database that must already exist.

    Args:
        path: The database file.

    Returns:
        A connection. `mode=rw` stops SQLite creating an empty file when the
        path is wrong.

    Raises:
        BackupError: If there is no file there.
    """
    if not path.is_file():
        raise BackupError(f"there is no database at {path}")
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)


def _give_free_name(partial: Path, folder: Path, stem: str) -> Path:
    """Name a finished copy without ever overwriting another one.

    Args:
        partial: The finished copy under its temporary name.
        folder: The backups folder.
        stem: The wanted file name without `.db`.

    Returns:
        The final path, with `-2`, `-3` and so on if the name was taken.
    """
    number = 1
    while True:
        ending = "" if number == 1 else f"-{number}"
        final = folder / f"{stem}{ending}.db"
        try:
            # `os.link` adds a second name and FAILS if that name exists,
            # unlike a rename, which would silently replace the older backup.
            os.link(partial, final)
        except FileExistsError:
            number += 1
            continue
        partial.unlink()
        return final


def back_up(
    database_path: Path,
    folder: Path,
    now: datetime.datetime | None = None,
    label: str = "",
) -> Path:
    """Write a dated copy of a database.

    Args:
        database_path: The database to copy.
        folder: Where copies go (created if missing).
        now: The time in the file name (tests pass a fixed one).
        label: Extra text at the end of the name, such as `before-restore`.

    Returns:
        The new file.

    Raises:
        BackupError: If there is no database to copy.
        sqlite3.Error: If SQLite cannot read it.
    """
    moment = now or datetime.datetime.now()
    stem = f"{database_path.stem}-{moment:%Y-%m-%d-%H%M%S}"
    if label:
        stem = f"{stem}-{label}"

    with contextlib.closing(_open_existing(database_path)) as source:
        folder.mkdir(parents=True, exist_ok=True)

        # Copy under a temporary name first, so an interrupted backup never
        # looks like a finished one.
        partial = folder / f".{stem}.partial"
        partial.unlink(missing_ok=True)
        try:
            with contextlib.closing(sqlite3.connect(partial)) as copy:
                source.backup(
                    copy,
                    progress=_stop_when_busy_too_long(),
                    sleep=STEP_PAUSE_SECONDS,
                )
                # Turn WAL off in the copy so it is one self-contained file.
                copy.execute("PRAGMA journal_mode = DELETE")
            return _give_free_name(partial, folder, stem)
        finally:
            partial.unlink(missing_ok=True)


def check_backup_file(backup_path: Path, database_path: Path) -> None:
    """Refuse a file that should not replace the database.

    Args:
        backup_path: The file to restore from.
        database_path: The database it would replace.

    Raises:
        BackupError: If the file is missing, is the database itself, is
            damaged, is not this app's database, or is from a newer or an older app.
    """
    if not backup_path.is_file():
        raise BackupError(f"there is no file at {backup_path}")
    if database_path.exists() and backup_path.samefile(database_path):
        raise BackupError("that file is the database itself, not a backup")

    try:
        # Opened only to look, so a refused file stays as it is too.
        looking = db.connect_without_a_trace(backup_path)
        with contextlib.closing(looking) as connection:
            # `integrity_check` reads every page and answers "ok" if sound.
            health = connection.execute("PRAGMA integrity_check").fetchone()[0]
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            version = migrations.current_version(connection)
    except sqlite3.DatabaseError as error:
        raise BackupError("that file is damaged or is not a database") from error

    if health != "ok":
        raise BackupError("that file is damaged")
    if not REQUIRED_TABLES <= tables:
        raise BackupError(f"that file is not a {APP_TITLE} database")
    if version > migrations.LATEST_LAYOUT:
        raise BackupError("that file is from a newer version of the app")
    if version < migrations.STARTING_LAYOUT:
        raise BackupError(str(migrations.OldDatabaseError(version)))


def _stop_when_busy_too_long(
    once_locked: Callable[[], None] | None = None,
) -> Callable[[int, int, int], None]:
    """Make the function `Connection.backup` calls after every step.

    `Connection.backup` retries a busy database forever; an error raised here
    stops it, and SQLite then undoes the half-made copy.

    Args:
        once_locked: Run once, after the first step that succeeds. From that
            step until the copy ends, nothing else can write to the target.

    Returns:
        The progress function.
    """
    busy_steps = 0
    locked_work_done = False

    def progress(status: int, remaining: int, total: int) -> None:
        nonlocal busy_steps, locked_work_done
        if status in (SQLITE_BUSY, SQLITE_LOCKED):
            busy_steps += 1
            if busy_steps > MAX_BUSY_STEPS:
                raise BackupError("the database is busy; quit the app and try again")
        elif once_locked is not None and not locked_work_done:
            locked_work_done = True
            once_locked()

    return progress


def restore(
    backup_path: Path,
    database_path: Path,
    folder: Path,
    now: datetime.datetime | None = None,
) -> Path | None:
    """Replace a database with a backup, after backing it up as it is now.

    The safety copy is made while the restore already holds the database's
    write lock. So a bank sync that starts in the middle cannot add rows that
    end up in neither the safety copy nor the restored database.

    Args:
        backup_path: The file to restore from.
        database_path: The database to replace.
        folder: Where the safety copy goes.
        now: The time in the safety copy's name.

    Returns:
        The safety copy, or None when there was no database to copy.

    Raises:
        BackupError: If the file is refused or the database is busy. The
            database is unchanged then.
    """
    check_backup_file(backup_path, database_path)
    existed = database_path.exists()
    safety_copies: list[Path] = []

    def make_safety_copy() -> None:
        if existed:
            safety_copies.append(back_up(database_path, folder, now, "before-restore"))

    with (
        contextlib.closing(_open_existing(backup_path)) as source,
        contextlib.closing(sqlite3.connect(database_path)) as target,
    ):
        # In WAL mode others can still READ the old data while it is being
        # replaced, which is what lets the safety copy be made mid-restore.
        target.execute("PRAGMA journal_mode = WAL")

        # One page per step, so the function above runs while there is still
        # work left. The whole copy is still applied all or nothing.
        source.backup(
            target,
            pages=1,
            progress=_stop_when_busy_too_long(make_safety_copy),
            sleep=STEP_PAUSE_SECONDS,
        )
    return safety_copies[0] if safety_copies else None


def main(
    argv: list[str] | None = None,
    ask: Callable[[str], str] = input,
    at_a_keyboard: Callable[[], bool] = lambda: sys.stdin.isatty(),
) -> int:
    """Run the command line.

    Args:
        argv: The arguments (without the program name); None uses the real ones.
        ask: Asks a question and returns the answer (tests replace it).
        at_a_keyboard: Says whether a person is typing. A restore is refused
            otherwise, so no script or tool can pipe the answer in.

    Returns:
        0 on success, 1 when something was refused.
    """
    parser = argparse.ArgumentParser(description="Back up or restore the database.")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--restore", type=Path, metavar="FILE")
    arguments = parser.parse_args(argv)
    folder = arguments.database.parent / BACKUP_FOLDER_NAME

    try:
        if arguments.restore is None:
            print(f"Backed up to {back_up(arguments.database, folder)}")
            return 0

        if not at_a_keyboard():
            raise BackupError("run a restore yourself, in Terminal")
        check_backup_file(arguments.restore, arguments.database)
        print(f"This replaces everything in {arguments.database}.")
        print("Quit the app first.")
        if ask(f"Type {CONFIRMATION_WORD} to go on: ").strip() != CONFIRMATION_WORD:
            print("Nothing was changed.")
            return 1
        safety_copy = restore(arguments.restore, arguments.database, folder)
    except (BackupError, sqlite3.Error, OSError) as error:
        print(f"Refused: {error}", file=sys.stderr)
        return 1

    print(f"Restored {arguments.restore}.")
    if safety_copy is not None:
        print(f"The database as it was is in {safety_copy}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
