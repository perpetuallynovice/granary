"""Is this file the real database?

Every tool that must never touch real data asks this one question.

The tests, the sample builder and the screenshot script work on invented data
only (constitution, PRIVACY). Each of them asks `is_real_database` before it
opens a file, so a mistyped path cannot mix invented rows into real ones.

A word for a beginner: two different paths can lead to the same file. A
*symbolic link* is a small file that points at another one, a *hard link* is a
second name for the same file, and this Mac also ignores capital letters in
names. So comparing the text of two paths is not enough.
"""

import os
from pathlib import Path
from urllib.parse import unquote, urlparse

PROJECT_FOLDER = Path(__file__).resolve().parent.parent

# The file the app uses when no other is named. Tests point this elsewhere.
REAL_DATABASE_PATH = PROJECT_FOLDER / "data" / "finance.db"


def _plain_path(database: str | bytes | os.PathLike) -> str:
    """Turn anything `sqlite3.connect` accepts into an ordinary path.

    Args:
        database: A path, or a `file:` address such as `file:/a/b.db?mode=ro`.

    Returns:
        The path as text.
    """
    text = os.fsdecode(database)
    if text.startswith("file:"):
        return unquote(urlparse(text).path)
    return text


def _is_inside(path: str, folder: Path) -> bool:
    """Say whether a lower-case full path lies inside a folder."""
    return path.startswith(str(folder.resolve()).lower() + os.sep)


def is_real_database(database: str | bytes | os.PathLike) -> bool:
    """Say whether a path leads to the real database or a copy of it.

    Copies are the files named `finance.*` beside it and everything in
    `backups/`: they hold the same real rows.

    Args:
        database: A path or `file:` address.

    Returns:
        True when it is the real file (by any name) or one of its copies.
    """
    path = Path(_plain_path(database))

    # `samefile` asks the operating system, so it sees through both kinds of
    # link. It only works when both files exist.
    if (
        path.exists()
        and REAL_DATABASE_PATH.exists()
        and path.samefile(REAL_DATABASE_PATH)
    ):
        return True

    # Otherwise compare the full paths, ignoring capital letters as macOS does.
    full = str(path.resolve()).lower()
    data_folder = REAL_DATABASE_PATH.parent
    beside = full.startswith(str(data_folder.resolve() / "finance.").lower())
    return beside or _is_inside(full, data_folder / "backups")
