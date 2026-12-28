"""Tests for `finance/sample_brokerage.py` (invented Schwab files).

The files must parse with the REAL Schwab brokerage parser into exactly the
rows of its tables.
"""

from pathlib import Path

import pytest

from finance import sample_brokerage
from finance.parsers import get_format
from finance.parsers.common import decode_csv_bytes, parse_text


def _parse(path: Path) -> list:
    """Parse one written file with the real brokerage parser."""
    return parse_text(
        decode_csv_bytes(path.read_bytes()), get_format("schwab_brokerage")
    )


def test_both_files_parse_into_their_rows(tmp_path: Path) -> None:
    """Check: 16 and 5 rows, newest first, as-of date, negative quantity."""
    individual_path, roth_path = sample_brokerage.write_invented_files(tmp_path)

    individual = _parse(individual_path)
    roth = _parse(roth_path)
    assert len(individual) == 16
    assert len(roth) == 5

    # Newest first, like Schwab.
    assert individual[0].action == "Sell"
    assert individual[0].symbol == "CCC1"
    assert individual[-1].action == "Funds Received"
    assert individual[-1].amount_cents == 600000

    # The "as of" date and the negative journal quantity survive parsing.
    assert roth[0].as_of_date.isoformat() == "2026-07-15"
    assert roth[0].activity_date.isoformat() == "2026-07-16"
    journal_quantities = [
        row.quantity_ten_thousandths for row in individual if row.action == "Journal"
    ]
    assert -32100 in journal_quantities

    # A sale with fees keeps its exact price and fee.
    sale = next(
        row for row in individual if row.symbol == "AAA1" and row.action == "Sell"
    )
    assert sale.price_ten_thousandths == 1250050
    assert sale.fees_cents == 6
    assert sale.amount_cents == 150000


def test_running_again_refuses_to_overwrite(tmp_path: Path) -> None:
    """Check: a second run raises and leaves the first files alone."""
    paths = sample_brokerage.write_invented_files(tmp_path)
    before = paths[0].read_bytes()
    with pytest.raises(FileExistsError):
        sample_brokerage.write_invented_files(tmp_path)
    assert paths[0].read_bytes() == before


def test_file_names_cannot_escape_the_folder(tmp_path: Path) -> None:
    """Check: every written file sits directly inside the folder given."""
    folder = tmp_path / "inner"
    for path in sample_brokerage.write_invented_files(folder):
        assert path.parent == folder


def test_main_returns_zero_then_one(tmp_path: Path) -> None:
    """Check: the command line succeeds once and refuses the second time."""
    target = str(tmp_path / "x")
    assert sample_brokerage.main([target]) == 0
    assert sample_brokerage.main([target]) == 1
