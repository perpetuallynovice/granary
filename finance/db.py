"""Opening the database and running changes safely.

Key ideas for a beginner:

- WAL mode ("write-ahead logging") lets readers keep reading while one
  writer writes. The Dash app needs it.
- Foreign keys link rows (a transaction points at its account). SQLite
  checks those links only if asked, on every new connection.
- Autocommit means each statement is saved immediately unless we explicitly
  start a database transaction.
- A database transaction groups several changes so they all happen or none
  do. `write_transaction` below is how this app does that.
- `open_or_create` is the way into a database for every program that may make or change
  one. It looks at the file first, without changing it, and refuses a database that an
  older version of the app made.
- `create_schema` then does up to three things, in this order: all tables (`schema.sql`,
  only for a new file), later changes of the layout (`migrations.py`), and the views
  (`views.sql`). The views come last because they read every column.
"""

import datetime
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from finance import migrations, word_match

SCHEMA_PATH = Path(__file__).parent / "schema.sql"
VIEWS_PATH = Path(__file__).parent / "views.sql"

NO_DATABASE_MESSAGE = "there is none yet; open the app once, which makes it"


def connect(database_path: str | Path) -> sqlite3.Connection:
    """Open a new connection with this app's settings.

    Args:
        database_path: Where the SQLite file lives (it is created if missing).

    Returns:
        A connection in autocommit mode, with foreign keys on, WAL journal
        mode, rows that can be read by column name, and the `rule_matches`
        SQL function registered.
    """
    connection = sqlite3.connect(database_path, autocommit=True)
    connection.row_factory = sqlite3.Row

    # Both settings are per connection, so they are set every time.
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")

    _register_functions(connection)
    return connection


def open_or_create(database_path: Path) -> sqlite3.Connection:
    """Open the app's database, and make it first if there is none.

    The check comes before `connect`, because that switches WAL mode on, which already
    writes into a file that does not have it. So a refused file stays the same, byte for
    byte.

    Args:
        database_path: Where the SQLite file lives, or should be made.

    Returns:
        A connection as from `connect`, to a database with the newest layout.

    Raises:
        migrations.OldDatabaseError: If an older version of the app made it. Nothing was
            changed.
        sqlite3.Error: If it is no database, or cannot be opened.
    """
    check_layout(database_path)
    connection = connect(database_path)
    try:
        create_schema(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def check_layout(database_path: Path, needed: int = migrations.STARTING_LAYOUT) -> bool:
    """Look at a database's layout without changing anything.

    Args:
        database_path: The file. It does not have to exist.
        needed: The lowest layout that will do.

    Returns:
        True when there is something to read; False when there is no file yet, or an
        empty one.

    Raises:
        migrations.OldDatabaseError: If the layout is below `needed`.
        sqlite3.Error: If the file is no database, or cannot be opened.
    """
    if not database_path.is_file():
        return False
    connection = connect_without_a_trace(database_path)
    try:
        if not migrations.has_tables(connection):
            return False
        layout = migrations.current_version(connection)
    finally:
        connection.close()
    if layout < needed:
        raise migrations.OldDatabaseError(layout, needed)
    return True


def connect_without_a_trace(database_path: Path) -> sqlite3.Connection:
    """Open a database only to look at it, without leaving anything behind.

    Reading a database in WAL mode puts two small files beside it, even through a
    read-only connection. `immutable=1` promises SQLite that nobody else is writing, and
    then it needs neither. The promise holds when there is no `-wal` file: while the app
    or a sync has the database open, there is one, and then it is read the usual way.

    Args:
        database_path: The database file, which must exist.

    Returns:
        A read-only connection with none of the app's settings.
    """
    address = database_path.resolve().as_uri() + "?mode=ro"
    if not Path(f"{database_path.resolve()}-wal").exists():
        address += "&immutable=1"
    return sqlite3.connect(address, uri=True)


def connect_for_report(database_path: Path) -> sqlite3.Connection:
    """Open a database for a report, which reads it and never makes or changes one.

    Args:
        database_path: The database file.

    Returns:
        A connection as from `connect_read_only`.

    Raises:
        migrations.OldDatabaseError: If it does not have the newest layout.
        sqlite3.Error: If there is no database, or it cannot be read.
    """
    if not check_layout(database_path, migrations.LATEST_LAYOUT):
        raise sqlite3.OperationalError(NO_DATABASE_MESSAGE)
    return connect_read_only(database_path)


def connect_read_only(
    database_path: Path, any_thread: bool = False
) -> sqlite3.Connection:
    """Open a database so that SQLite itself refuses every change to it.

    For report commands: they can read `v_effective_transactions`, and they
    can neither change a row nor create a new database by a mistyped path.

    Args:
        database_path: The database file, which must exist.
        any_thread: True to let other threads use the connection too. The caller must
            then make them take turns (`kept_results.ChangeWatcher` does).

    Returns:
        A read-only connection whose rows can be read by column name.

    Raises:
        sqlite3.Error: If there is no such file.
    """
    # `mode=ro` means read-only. It also stops SQLite creating a missing database.
    address = database_path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(address, uri=True, check_same_thread=not any_thread)
    connection.row_factory = sqlite3.Row
    _register_functions(connection)
    return connection


def _register_functions(connection: sqlite3.Connection) -> None:
    """Give a connection the Python function the view needs.

    Args:
        connection: The connection; the function lasts as long as it does.
    """
    # A registered SQL function is a Python function SQLite may call from
    # inside a query. `v_effective_transactions` calls `rule_matches` to check
    # that a rule matches whole words. `deterministic=True` promises the same
    # inputs always give the same answer, which lets SQLite reuse results.
    # Tools outside the app (the `sqlite3` command line, DB Browser) do not
    # have this function, so they can read the tables but not that view.
    connection.create_function(
        "rule_matches", 2, word_match.rule_matches, deterministic=True
    )


@contextmanager
def write_transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Run a block of changes as one all-or-nothing database transaction.

    `BEGIN IMMEDIATE` takes the write lock right away, so nothing else can
    change the data between our checks and our commit.

    Args:
        connection: A connection from `connect()`.

    Yields:
        Nothing; run your statements inside the `with` block.

    Raises:
        Whatever the block raises, after rolling everything back.
    """
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        # BaseException (not just Exception) so even Ctrl+C rolls back
        # instead of leaving a half-finished transaction open.
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def is_busy_error(error: sqlite3.OperationalError) -> bool:
    """Say whether an error only means that something else is writing just now.

    SQLite uses the same Python error for very different troubles (a locked
    database, a full disk, a missing table), and tells them apart by a number.

    Args:
        error: The error that was raised.

    Returns:
        True for a locked database, where trying again later helps.
    """
    # The lowest 8 bits hold the main kind; the bits above only add detail.
    main_code = (getattr(error, "sqlite_errorcode", None) or 0) & 0xFF
    return main_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def create_schema(connection: sqlite3.Connection) -> None:
    """Give a new database its layout, or bring one in use up to date.

    Safe to repeat. `open_or_create` is the usual way here; tests call this by itself
    for a database in memory.

    Args:
        connection: A connection from `connect()`.

    Raises:
        migrations.OldDatabaseError: If an older version of the app made the database.
            Nothing was changed.
        sqlite3.Error: If a step cannot be applied.
    """
    # `schema.sql` is only for an empty file. One in use gets the later steps alone.
    if not migrations.has_tables(connection):
        migrations.run_sql_file(connection, SCHEMA_PATH)
    layout = migrations.current_version(connection)
    if layout < migrations.STARTING_LAYOUT:
        raise migrations.OldDatabaseError(layout)

    migrations.apply_migrations(connection)
    migrations.run_sql_file(connection, VIEWS_PATH)


def timestamp(now: datetime.datetime | None = None) -> str:
    """Write a time to the second, for columns such as `created_at`.

    Every stored time (`uploaded_at`, `fetched_at`, `created_at`) uses this,
    so they all look the same. Finer precision would only add noise.

    Args:
        now: The time to write, or None for the current time.

    Returns:
        ISO text such as `2026-10-31T09:00:00`.
    """
    moment = now or datetime.datetime.now()
    return moment.isoformat(timespec="seconds")
