"""Running a sync on a separate thread, so opening the app never waits for one.

A *thread* is a second line of work inside one program. The page code keeps
running on the main thread while the sync runs on its own. A *daemon thread*
is one Python does not wait for when the program ends: closing the app never
hangs on a sync that is still talking to a bank.

The constitution says a sync "never blocks or breaks start-up". So:

* the thread is started and left alone (`start_in_background` returns at once);
* the thread opens its OWN database connection (a connection must not be
  shared between threads);
* any error inside it is caught and shown as one plain line naming only the
  kind of error, never its message (a message could hold an address or token).
"""

import threading
from pathlib import Path

from finance import db
from finance.sync import runner
from finance.sync.providers import Provider

THREAD_NAME = "start-up-bank-sync"


def _run_in_thread(
    database_path: Path, started_by: str, providers: dict[str, Provider] | None
) -> None:
    """The work the background thread does: one sync, on its own connection.

    Args:
        database_path: The SQLite file.
        started_by: What started the sync (`startup` for the app).
        providers: Service word -> provider, or None for the app's own.
    """
    try:
        connection = db.connect(database_path)
        try:
            runner.run_sync(connection, started_by, providers)
        finally:
            connection.close()
    except Exception as error:
        # Name only the type of the error: its text could hold anything.
        print(f"Start-up bank sync stopped: unexpected error ({type(error).__name__})")


def start_in_background(
    database_path: Path,
    started_by: str,
    providers: dict[str, Provider] | None = None,
) -> threading.Thread:
    """Start a sync on a daemon thread and return at once.

    Args:
        database_path: The SQLite file.
        started_by: What started the sync (`startup` for the app).
        providers: Service word -> provider; tests pass fakes.

    Returns:
        The running thread. The app ignores it; tests `join()` it to wait.
    """
    thread = threading.Thread(
        target=_run_in_thread,
        args=(database_path, started_by, providers),
        name=THREAD_NAME,
        daemon=True,
    )
    thread.start()
    return thread
