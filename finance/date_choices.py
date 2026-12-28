"""The date choices of a chart: this year, last month, last 7 days, or a custom range.

Each chart on Overview has its own date menu. The app remembers the CHOICE ("this
year"), not the dates, so a page that stays open over New Year is right again at the
next drawing. This module turns a choice into its two dates, and into words.

Nothing here reads the database or the clock: the caller says which day it is, so a
test can pretend it is January 1.
"""

import calendar
import datetime

THIS_YEAR = "this_year"
LAST_MONTH = "last_month"
LAST_7_DAYS = "last_7_days"
CUSTOM = "custom"
# The choices most charts offer. A chart with a list of its own says so (`Visual`).
DATE_CHOICES = (THIS_YEAR, LAST_MONTH, LAST_7_DAYS, CUSTOM)
# The month we are in and the eleven before it. Only balance charts offer it.
LAST_12_MONTHS = "last_12_months"
# All days up to today. Only the Investments page offers it.
EVERYTHING = "everything"
# A fixed day long before any row the app can hold. A real day keeps every other rule
# about dates simple, and the date boxes can show it.
FIRST_DAY_OF_EVERYTHING = datetime.date(1990, 1, 1)

_MONTHS_IN_A_YEAR = 12

# "Last 7 days" is today and the six days before it.
_DAYS_BEFORE_TODAY = 6


def _last_month(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    """Give the first and last day of the month before today's."""
    # The day before the first of this month is always the last day of the month
    # before, however long that month is, and also in January.
    last_day = today.replace(day=1) - datetime.timedelta(days=1)
    return last_day.replace(day=1), last_day


def _last_12_months(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    """Give the first day of the month eleven months ago, and today."""
    # Count months from year 0, so that going back over a New Year needs no special
    # case. `divmod` then splits the count back into a year and a month (0 to 11).
    month_number = today.year * _MONTHS_IN_A_YEAR + today.month - 1
    year, month_from_zero = divmod(month_number - 11, _MONTHS_IN_A_YEAR)
    return datetime.date(year, month_from_zero + 1, 1), today


def dates_of(
    choice: str,
    today: datetime.date,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
) -> tuple[datetime.date, datetime.date]:
    """Turn a choice into its first and last day.

    Args:
        choice: One of `DATE_CHOICES`, `LAST_12_MONTHS` or `EVERYTHING`.
        today: Today's date.
        start: The first day, for a custom range only.
        end: The last day, for a custom range only.

    Returns:
        The first and last day, both included.

    Raises:
        ValueError: If the choice is unknown, or a custom range lacks a date or
            starts after it ends.
    """
    if choice == THIS_YEAR:
        return datetime.date(today.year, 1, 1), datetime.date(today.year, 12, 31)
    if choice == LAST_MONTH:
        return _last_month(today)
    if choice == LAST_7_DAYS:
        return today - datetime.timedelta(days=_DAYS_BEFORE_TODAY), today
    if choice == LAST_12_MONTHS:
        return _last_12_months(today)
    if choice == EVERYTHING:
        return FIRST_DAY_OF_EVERYTHING, today
    if choice != CUSTOM:
        raise ValueError(f"choice must be one of {DATE_CHOICES}; got {choice!r}")
    if start is None or end is None:
        raise ValueError("a custom range needs a start and an end")
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    return start, end


def _day_text(day: datetime.date, with_year: bool) -> str:
    """Write a day such as "Nov 3" or "Nov 3, 2026".

    `calendar` is used for the month's name. The day number is written without a
    leading zero, which Python's own date formatting cannot do on every computer.
    """
    text = f"{calendar.month_abbr[day.month]} {day.day}"
    return f"{text}, {day.year}" if with_year else text


def short_day(day: datetime.date, today: datetime.date) -> str:
    """Write a day as "Nov 3", with its year only when that is not this year."""
    return _day_text(day, with_year=day.year != today.year)


def short_range(first: datetime.date, last: datetime.date, today: datetime.date) -> str:
    """Write two days as "Nov 17 to Nov 27", or one day alone when they are the same.

    Unlike `range_text`, it leaves this year out, for sentences about recent days.
    """
    if first == last:
        return short_day(first, today)
    return f"{short_day(first, today)} to {short_day(last, today)}"


def range_text(start: datetime.date, end: datetime.date) -> str:
    """Write a range, naming a year only once when both days are in it.

    Args:
        start: The first day.
        end: The last day.

    Returns:
        "Nov 3 to Dec 12, 2026", "Dec 20, 2025 to Jan 5, 2026", or "Nov 3, 2026" when
        both are the same day.
    """
    if start == end:
        return _day_text(end, with_year=True)
    first = _day_text(start, with_year=start.year != end.year)
    return f"{first} to {_day_text(end, with_year=True)}"


def describe(choice: str, start: datetime.date, end: datetime.date) -> str:
    """Write a choice so that it can follow a word such as "Spent".

    Args:
        choice: One of `DATE_CHOICES`, `LAST_12_MONTHS` or `EVERYTHING`.
        start: The first day the choice stands for.
        end: The last day.

    Returns:
        "in 2026", "in November 2026", "in the last 7 days", "up to today" or
        "Nov 3 to Dec 12, 2026".
    """
    if choice == THIS_YEAR:
        return f"in {start.year}"
    if choice == LAST_MONTH:
        return f"in {calendar.month_name[start.month]} {start.year}"
    if choice == LAST_7_DAYS:
        return "in the last 7 days"
    if choice == LAST_12_MONTHS:
        return "in the last 12 months"
    if choice == EVERYTHING:
        return "up to today"
    return range_text(start, end)
