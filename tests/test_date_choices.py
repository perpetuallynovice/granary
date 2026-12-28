"""Tests for the date choices of a chart."""

import datetime

import pytest

from finance import date_choices

Day = datetime.date


@pytest.mark.parametrize(
    ("choice", "today", "expected"),
    [
        ("this_year", Day(2026, 12, 24), (Day(2026, 1, 1), Day(2026, 12, 31))),
        ("this_year", Day(2027, 1, 1), (Day(2027, 1, 1), Day(2027, 12, 31))),
        # In January, last month is in the year before.
        ("last_month", Day(2027, 1, 31), (Day(2026, 12, 1), Day(2026, 12, 31))),
        # 2028 is a leap year, 2027 is not.
        ("last_month", Day(2028, 3, 31), (Day(2028, 2, 1), Day(2028, 2, 29))),
        ("last_month", Day(2027, 3, 1), (Day(2027, 2, 1), Day(2027, 2, 28))),
        # Today and the six days before it, over a new year.
        ("last_7_days", Day(2027, 1, 3), (Day(2026, 12, 28), Day(2027, 1, 3))),
    ],
)
def test_a_choice_gives_its_dates(choice: str, today: Day, expected: tuple) -> None:
    """The first and the last day are both included."""
    assert date_choices.dates_of(choice, today) == expected


def test_a_custom_range_gives_its_own_dates() -> None:
    """One day is a range too."""
    day = Day(2026, 11, 3)
    assert date_choices.dates_of("custom", Day(2026, 12, 24), day, day) == (day, day)


@pytest.mark.parametrize(
    ("choice", "start", "end"),
    [
        ("custom", Day(2026, 5, 2), Day(2026, 5, 1)),
        ("custom", None, Day(2026, 5, 1)),
        ("custom", Day(2026, 5, 1), None),
        ("yesterday", None, None),
    ],
)
def test_a_bad_choice_is_refused(choice: str, start: Day, end: Day) -> None:
    """From after To, a missing date and an unknown choice."""
    with pytest.raises(ValueError):
        date_choices.dates_of(choice, Day(2026, 12, 24), start, end)


@pytest.mark.parametrize(
    ("choice", "start", "end", "words"),
    [
        ("this_year", Day(2026, 1, 1), Day(2026, 12, 31), "in 2026"),
        ("last_month", Day(2026, 11, 1), Day(2026, 11, 30), "in November 2026"),
        ("last_7_days", Day(2026, 12, 18), Day(2026, 12, 24), "in the last 7 days"),
        ("custom", Day(2026, 11, 3), Day(2026, 12, 12), "Nov 3 to Dec 12, 2026"),
        ("custom", Day(2025, 12, 20), Day(2026, 1, 5), "Dec 20, 2025 to Jan 5, 2026"),
        ("custom", Day(2026, 11, 3), Day(2026, 11, 3), "Nov 3, 2026"),
    ],
)
def test_the_words(choice: str, start: Day, end: Day, words: str) -> None:
    """The words follow "Spent"."""
    assert date_choices.describe(choice, start, end) == words


@pytest.mark.parametrize(
    ("today", "first"),
    [
        # In January the range starts in February of the year before.
        (Day(2027, 1, 5), Day(2026, 2, 1)),
        (Day(2026, 12, 25), Day(2026, 1, 1)),
        # A leap day, and a month with 31 days.
        (Day(2028, 2, 29), Day(2027, 3, 1)),
        (Day(2026, 10, 31), Day(2025, 11, 1)),
    ],
)
def test_the_last_12_months_start_on_a_first_and_end_today(
    today: Day, first: Day
) -> None:
    """Twelve months in all: the one we are in and the eleven before it."""
    assert date_choices.dates_of("last_12_months", today) == (first, today)


def test_the_last_12_months_in_words() -> None:
    """It follows a word such as "Held"."""
    words = date_choices.describe("last_12_months", Day(2026, 1, 1), Day(2026, 12, 25))
    assert words == "in the last 12 months"


def test_the_usual_four_choices_are_unchanged() -> None:
    """Check: older charts do not get the new choice."""
    assert date_choices.DATE_CHOICES == (
        "this_year",
        "last_month",
        "last_7_days",
        "custom",
    )


def test_everything_goes_from_a_fixed_first_day_to_today() -> None:
    """Before any row the app can hold, and never into the future."""
    today = datetime.date(2026, 12, 25)

    start, end = date_choices.dates_of(date_choices.EVERYTHING, today)

    assert (start, end) == (datetime.date(1990, 1, 1), today)
    assert date_choices.describe(date_choices.EVERYTHING, start, end) == "up to today"
    # The charts that offer the usual choices do not get it by themselves.
    assert date_choices.EVERYTHING not in date_choices.DATE_CHOICES
