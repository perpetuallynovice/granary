"""Tests for the parts of the Map's measuring tool that need no browser."""

from pathlib import Path

import pytest
from household import start_people

from finance import db, records
from tools import measure_map


def test_refuses_a_database_that_was_not_invented(tmp_path: Path) -> None:
    """Check: the tool only ever starts the app on invented data."""
    path = tmp_path / "other.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    records.add_account(connection, "Everyday", "Some Other Bank", "p1", "USD")
    connection.close()

    with pytest.raises(ValueError, match="not invented"):
        measure_map.measure(None, path, "Refused", False)


def test_percentile_is_one_of_the_values() -> None:
    """Check: 95% of one to a hundred stay at or below 95."""
    values = [float(number) for number in range(100, 0, -1)]

    assert measure_map.percentile(values, 0.95) == 95.0
    assert measure_map.percentile([7.0], 0.95) == 7.0
