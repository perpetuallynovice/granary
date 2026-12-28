"""Keep the answers of slow questions, without ever giving an old one.

Overview shows many charts, and most of them add up the same rows. Reading those rows
once and keeping them in memory makes the page fast. The danger is showing yesterday's
figure after something changed, so this module notices EVERY change first:

* `ChangeWatcher` asks SQLite "has anybody changed the file?". SQLite answers with
  `PRAGMA data_version`, a number that changes when ANOTHER connection saved something:
  a callback of this app, the bank sync in another program, or a restored backup. That
  is why the watcher keeps one connection open for itself. It reads no data.
* `KeptResults` stores each answer together with the file's state from BEFORE the
  answer was read. An answer is used again only while the state is still the same. If
  something is saved during the read, the state no longer fits, so the next request
  reads again.

Two words for a beginner:

- A *thread* is one of several jobs a program does at the same time. The web server
  answers each request in its own thread.
- A *lock* makes threads take turns: whoever comes second waits.

Everything lives in memory only. It is gone when the app stops, and nothing is written
to the database or to a file.
"""

import copy
import os
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from pathlib import Path

import pandas as pd

from finance import db

# How many answers are kept at most. The one unused for the longest time goes first.
MOST_KEPT_RESULTS = 200

# Which file it is (device and inode, the numbers the computer knows a file by), its
# size, when it was last written, how often it was opened, and SQLite's change number.
State = tuple[int, int, int, int, int, int]


class ChangeWatcher:
    """Tells whether the database changed, whoever changed it."""

    def __init__(self, database_path: Path) -> None:
        """Remember which file to watch. It is opened at the first question.

        Args:
            database_path: The database file.
        """
        self._path = database_path
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._file: tuple[int, int] | None = None
        self._times_opened = 0

    def state(self) -> State:
        """Ask for the file's state now. Two equal answers mean: nothing changed.

        Returns:
            Six numbers that are only ever compared with an earlier answer.

        Raises:
            OSError: If the file is gone.
            sqlite3.Error: If SQLite cannot open or ask it.
        """
        with self._lock:
            details = os.stat(self._path)
            file = (details.st_dev, details.st_ino)
            # A replaced file is a new file under the old name. The open connection
            # still looks at the old one, so it has to be opened again.
            if self._connection is None or file != self._file:
                self._reopen(file)
            row = self._connection.execute("PRAGMA data_version").fetchone()
            # Copying another file over this one keeps its inode, and SQLite may not
            # notice it. The size and the time of the last write give it away.
            written = (details.st_size, details.st_mtime_ns)
            return (*file, *written, self._times_opened, row[0])

    def _reopen(self, file: tuple[int, int]) -> None:
        """Open the file (again). Call this only while holding the lock."""
        self._close_connection()
        # The number starts again for each connection, so the count of openings is
        # part of the state too.
        self._connection = db.connect_read_only(self._path, any_thread=True)
        self._file = file
        self._times_opened += 1

    def _close_connection(self) -> None:
        """Close the connection if there is one."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def close(self) -> None:
        """Stop watching. A later question opens the file again."""
        with self._lock:
            self._close_connection()


def _own_copy[T](value: T) -> T:
    """Copy an answer, so that whoever gets it cannot change the kept one.

    Args:
        value: A table, a list of rows, or any other answer.

    Returns:
        A copy that shares nothing changeable with the original.
    """
    if isinstance(value, pd.DataFrame):
        return value.copy()
    # Rows hold only text and numbers, which cannot be changed in place. Copying each
    # dict is therefore enough, and many times faster than `deepcopy`.
    if isinstance(value, list) and all(isinstance(item, dict) for item in value):
        return [dict(item) for item in value]
    return copy.deepcopy(value)


class _Turn:
    """The lock of one key, and how many threads are using it."""

    def __init__(self) -> None:
        """Start with nobody waiting."""
        self.lock = threading.Lock()
        self.users = 0


class KeptResults:
    """A limited number of answers, each used only while nothing has changed."""

    def __init__(self, watcher: ChangeWatcher, most: int = MOST_KEPT_RESULTS) -> None:
        """Start with nothing kept.

        Args:
            watcher: Tells whether the database changed.
            most: How many answers to keep at most.
        """
        self._watcher = watcher
        self._most = most
        # An OrderedDict remembers the order; the longest unused answer is in front.
        self._kept: OrderedDict[Hashable, tuple[State, object]] = OrderedDict()
        self._turns: dict[Hashable, _Turn] = {}
        self._lock = threading.Lock()

    def get[T](self, key: Hashable, read: Callable[[], T]) -> T:
        """Give the kept answer, or read it when there is none that still counts.

        Threads that ask for the same key at the same time take turns, so the answer
        is read once. When `read` fails, the error goes to the caller and nothing is
        kept.

        Args:
            key: Everything that decides the answer: which question, all its settings,
                and today's date.
            read: Reads the answer. It must open its own connection.

        Returns:
            The answer, as the caller's own copy.
        """
        with self._lock:
            turn = self._turns.setdefault(key, _Turn())
            turn.users += 1
        try:
            with turn.lock:
                return self._get_in_turn(key, read)
        finally:
            # The last thread out removes the lock, so the list of locks cannot grow.
            with self._lock:
                turn.users -= 1
                if turn.users == 0:
                    del self._turns[key]

    def _get_in_turn[T](self, key: Hashable, read: Callable[[], T]) -> T:
        """Do the work of `get`, while no other thread works on the same key."""
        # The state comes BEFORE the read. The other way round, a change made during
        # the read would be missed, and the old answer would look new.
        try:
            state = self._watcher.state()
        except OSError, sqlite3.Error:
            # Without a state nothing can be trusted later, so nothing is kept.
            return read()

        with self._lock:
            kept = self._kept.get(key)
            if kept is not None and kept[0] == state:
                self._kept.move_to_end(key)
                return _own_copy(kept[1])

        value = read()
        with self._lock:
            self._kept[key] = (state, value)
            self._kept.move_to_end(key)
            while len(self._kept) > self._most:
                self._kept.popitem(last=False)
        return _own_copy(value)

    def clear(self) -> None:
        """Forget everything that is kept."""
        with self._lock:
            self._kept.clear()

    def __len__(self) -> int:
        """Say how many answers are kept."""
        with self._lock:
            return len(self._kept)
