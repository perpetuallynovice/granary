"""Where the app's database is, and how callbacks open it.

Key ideas for a beginner:

- A *context manager* is something you use in a `with` block; it runs setup
  when the block starts and cleanup when it ends, even after an error.
  `open_connection` is one, the same pattern as `db.write_transaction`.
- Every callback opens its OWN connection and closes it when done. SQLite
  connections must not be shared between the web server's threads, and a
  fresh connection each time keeps that rule simple (constitution
  ARCHITECTURE).

This is the only module in `app/` allowed to name `sqlite3` connections or
`finance.db`.
"""

import contextlib
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

from finance import backup, db, people
from finance.kept_results import ChangeWatcher, KeptResults

DEFAULT_DATABASE_PATH = Path("data/finance.db")

# The chosen database file. It stays None until `prepare_database` runs.
_database_path: Path | None = None

# The results Overview keeps in memory, with the file they were read from. The lock
# stops two requests from making them at the same moment.
_kept: tuple[Path, ChangeWatcher, KeptResults] | None = None
_kept_lock = threading.Lock()


def prepare_database(database_path: Path) -> None:
    """Create the database file if needed and remember where it is.

    A new file gets the whole layout, and only the few rows every database starts with.

    Args:
        database_path: Where the SQLite file lives (or should be created).

    Raises:
        migrations.OldDatabaseError: If an older version of the app made it.
    """
    global _database_path

    # The `data/` folder may not exist on a first run.
    database_path.parent.mkdir(parents=True, exist_ok=True)

    db.open_or_create(database_path).close()
    _database_path = database_path


def back_up_before_merge() -> Path:
    """Copy the database into the backups folder, just before two categories merge.

    A merge cannot be undone from the data itself, so this copy is the way back.

    Returns:
        The new file.

    Raises:
        RuntimeError: If `prepare_database` has not run yet.
        backup.BackupError: If there is no database to copy.
        sqlite3.Error: If SQLite cannot read it.
        OSError: If the copy cannot be written (a full disk, for example).
    """
    if _database_path is None:
        raise RuntimeError("prepare_database must run before back_up_before_merge")
    folder = _database_path.parent / backup.BACKUP_FOLDER_NAME
    return backup.back_up(_database_path, folder, label="before-merge")


@contextlib.contextmanager
def open_connection() -> Iterator[sqlite3.Connection]:
    """Open a new connection for one callback and close it afterwards.

    Yields:
        A connection with WAL mode and foreign keys on.

    Raises:
        RuntimeError: If `prepare_database` has not run yet.
    """
    if _database_path is None:
        raise RuntimeError("prepare_database must run before open_connection")

    connection = db.connect(_database_path)
    try:
        yield connection
    finally:
        connection.close()


def read_household() -> people.Household:
    """Give the people of the household, for a callback that needs their names.

    Nearly every screen asks for them, so they are kept in memory until something in the
    database changes (`kept_results`).

    Returns:
        The household.
    """

    def read() -> people.Household:
        """Open a connection and read it."""
        with open_connection() as connection:
            return people.read_household(connection)

    return kept_results().get(("household",), read)


def kept_results() -> KeptResults:
    """Give the memory in which charts keep what they read.

    It belongs to one database file. When the app is given another file, the old memory
    is thrown away, so figures of one file never appear with another.

    This holds the ONE connection that stays open while the app runs. It reads no data:
    it only asks SQLite whether anybody changed the file (`finance/kept_results.py`).

    Returns:
        The memory for the app's database.

    Raises:
        RuntimeError: If `prepare_database` has not run yet.
    """
    global _kept
    if _database_path is None:
        raise RuntimeError("prepare_database must run before kept_results")
    with _kept_lock:
        if _kept is not None and _kept[0] != _database_path:
            _kept[1].close()
            _kept = None
        if _kept is None:
            watcher = ChangeWatcher(_database_path)
            _kept = (_database_path, watcher, KeptResults(watcher))
        return _kept[2]
