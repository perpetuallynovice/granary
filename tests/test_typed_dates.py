"""Tests for reading a typed date (`finance/typed_dates.py`)."""

import datetime

import pytest

from finance import typed_dates

NOV_30 = datetime.date(2025, 11, 30)


@pytest.mark.parametrize(
    "text", ["2025-11-30", " 2025-11-30 ", "Nov 30, 2025", "30 Nov 2025"]
)
def test_the_accepted_forms(text: str) -> None:
    """Check: each is the same day."""
    assert typed_dates.read_typed_date(text) == NOV_30


@pytest.mark.parametrize("text", [None, "", "   "])
def test_an_empty_box_is_no_day(text: str | None) -> None:
    """Check: empty is not an error here; each form decides."""
    assert typed_dates.read_typed_date(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "2025-11-31",
        "11/30/2025",
        "30.11.2025",
        "25-11-30",
        "0025-11-30",
        "2025-11-3x",
        "2025-11-3",
    ],
)
def test_anything_else_is_refused_by_name(text: str) -> None:
    """Check: the message shows what the box holds."""
    with pytest.raises(typed_dates.TypedDateError, match=text):
        typed_dates.read_typed_date(text)


def test_a_day_in_words() -> None:
    """Check: no leading zero."""
    assert typed_dates.day_text(datetime.date(2025, 3, 5)) == "Mar 5, 2025"
