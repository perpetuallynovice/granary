"""Tests for the guard that keeps tools away from the real database.

The "real database" here is always a stand-in in a temporary folder.
"""

import os
import sqlite3
from pathlib import Path

import pytest

from finance import real_database


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An invented file that plays the part of the real database."""
    path = tmp_path / "finance.db"
    path.write_bytes(b"")
    monkeypatch.setattr(real_database, "REAL_DATABASE_PATH", path)
    return path


def test_recognizes_every_name_for_the_file(stand_in: Path) -> None:
    """Check: a symlink, hard link, capitals and `file:` address are all seen."""
    soft = stand_in.parent / "soft.db"
    soft.symlink_to(stand_in)
    hard = stand_in.parent / "hard.db"
    os.link(stand_in, hard)
    detour = stand_in.parent / ".." / stand_in.parent.name / "finance.db"

    for name in (stand_in, soft, hard, detour, f"file:{stand_in}?mode=ro"):
        assert real_database.is_real_database(name), name


def test_other_files_are_not_the_real_one(stand_in: Path) -> None:
    """Check: other files and the in-memory database are left alone."""
    other = stand_in.parent / "sample.db"
    other.write_bytes(b"")

    assert not real_database.is_real_database(other)
    assert not real_database.is_real_database(":memory:")


def test_a_missing_real_database_is_still_recognized(stand_in: Path) -> None:
    """Check: a tool must not CREATE the real database either."""
    stand_in.unlink()

    assert real_database.is_real_database(stand_in.parent / "FINANCE.DB")


def test_copies_of_the_real_database_count_too(stand_in: Path) -> None:
    """Check: older copies and backups hold the same real rows."""
    data = stand_in.parent

    assert real_database.is_real_database(data / "finance.before-travel.db")
    assert real_database.is_real_database(data / "backups" / "any-name.db")


def test_the_tests_cannot_read_bank_files() -> None:
    """Check: the second hook in conftest.py (the file need not exist)."""
    path = real_database.PROJECT_FOLDER / "data" / "bank-files" / "invented.csv"

    with pytest.raises(RuntimeError, match="bank files"):
        path.read_text()


def test_the_tests_themselves_cannot_open_it(stand_in: Path) -> None:
    """Check: the hook in conftest.py refuses any connection to it."""
    with pytest.raises(RuntimeError, match="real database"):
        sqlite3.connect(stand_in)
