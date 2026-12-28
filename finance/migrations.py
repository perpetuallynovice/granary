"""The number of the database's layout, and the steps that change it later.

Key ideas for a beginner:

- The *layout* is what a database looks like without its rows: the tables, their columns
  and rules, and so on. `schema.sql` makes the whole of it for a new database.
- `PRAGMA user_version` is a whole number SQLite stores inside the database file for the
  app's own use. The app keeps the number of the layout there.
- A *migration* is a `.sql` file that changes the layout of a database that is already
  in use, once, and then writes the next number into it. `schema.sql` cannot do that: it
  only runs on an empty file.
- The list of migrations is written out by hand below, instead of scanning a folder, so
  the order is visible and a stray file is never run.

There is no migration at the moment: `schema.sql` makes layout 31, and that is the
newest. The next change of the layout is a file that starts with `BEGIN;` and ends with
`PRAGMA user_version = 32;` and `COMMIT;`. It goes into the list, and `schema.sql` stays
as it is. Then a new database and one in use take the same last step.

A database below layout 31 was made by an older version of the app. The steps it would
need are gone, so it is refused, and nothing in it is changed (`OldDatabaseError`).
"""

import sqlite3
from pathlib import Path

# The layout that `schema.sql` makes.
STARTING_LAYOUT = 31

# The steps from there on: the first one here makes layout 32, and so on. Add new ones
# at the END; never reorder or edit one that somebody's database may already have had.
MIGRATIONS: list[Path] = []

LATEST_LAYOUT = STARTING_LAYOUT + len(MIGRATIONS)


class OldDatabaseError(RuntimeError):
    """A database that an older version of the app made, which this one cannot use.

    Its text holds nothing from the database but the number, so every program may print
    it.
    """

    def __init__(self, layout: int, needed: int = STARTING_LAYOUT) -> None:
        """Write the one sentence every program shows.

        Args:
            layout: The number the database has.
            needed: The lowest number that would do.
        """
        super().__init__(
            f"This database was made by an older version of the app: it has layout"
            f" {layout}, this version needs layout {needed}, and nothing was changed."
        )


def has_tables(connection: sqlite3.Connection) -> bool:
    """Say whether a database holds any table. One without is a new, empty file.

    Args:
        connection: An open connection.
    """
    # `sqlite_master` is SQLite's own list of everything in the file.
    row = connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'")
    return row.fetchone() is not None


def run_sql_file(connection: sqlite3.Connection, path: Path) -> None:
    """Run a `.sql` file that carries its own BEGIN/COMMIT, all or nothing.

    Used for `schema.sql`, `views.sql`, and every migration. It lives here
    (not in `db.py`) because `db.py` imports this module, not the other way
    round.

    Args:
        connection: An open connection from `db.connect()`.
        path: The SQL file to run.

    Raises:
        sqlite3.Error: If the file cannot be applied (rolled back first).
    """
    try:
        connection.executescript(path.read_text(encoding="utf-8"))
    except sqlite3.Error:
        # The file's own BEGIN may still be open; undo it so nothing sticks.
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def current_version(connection: sqlite3.Connection) -> int:
    """Read the number of a database's layout.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The database's `PRAGMA user_version` (0 for a new, empty file).
    """
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _apply_one(connection: sqlite3.Connection, number: int, path: Path) -> None:
    """Run one migration file, all or nothing, and check it set the version.

    The `PRAGMA user_version = N` line lives inside the `.sql` file because
    PRAGMA cannot take `?` parameters, and SQL is never built from f-strings.
    The check afterwards catches a migration that forgot that line.

    Args:
        connection: An open connection from `db.connect()`.
        number: The number of the layout it makes.
        path: The `.sql` file to run.

    Raises:
        sqlite3.Error: If the file cannot be applied (rolled back first).
        RuntimeError: If the file did not set `user_version` to `number`.
    """
    run_sql_file(connection, path)

    version_after = current_version(connection)
    if version_after != number:
        raise RuntimeError(
            f"migration {path.name} left user_version at {version_after}, "
            f"expected {number}; add 'PRAGMA user_version = {number};' to it"
        )


def apply_migrations(
    connection: sqlite3.Connection, migration_paths: list[Path] | None = None
) -> int:
    """Run every migration this database has not had yet, in order.

    Args:
        connection: An open connection from `db.connect()`, on layout
            `STARTING_LAYOUT` or later.
        migration_paths: The migration files, in order. Left out, it is
            `MIGRATIONS`; tests pass their own files (for example a broken
            one) instead.

    Returns:
        The number of the layout reached.

    Raises:
        sqlite3.Error: If a migration fails; earlier ones stay applied.
        RuntimeError: If a migration file forgets to set `user_version`.
    """
    if migration_paths is None:
        migration_paths = MIGRATIONS

    # Skip numbers the database already has, so running this twice is safe.
    for number, path in enumerate(migration_paths, start=STARTING_LAYOUT + 1):
        if number <= current_version(connection):
            continue
        _apply_one(connection, number, path)
    return current_version(connection)
