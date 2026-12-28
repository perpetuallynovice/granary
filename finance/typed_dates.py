"""Reading a date the user typed.

Every date box in the app sends exactly the text it shows, and this one function
turns that text into a day. So a day is either saved as shown, or refused: there
is no second, hidden copy of the date that could differ from what is on screen.

Only forms that cannot be misread are taken. `03/04/2025` could be in March or
in April, so it is refused.
"""

import datetime
import re

# `strptime` patterns (Python's codes for the parts of a date): 2025-11-30,
# Nov 30, 2025 (how the app writes a day) and 30 Nov 2025.
ACCEPTED_FORMATS = ("%Y-%m-%d", "%b %d, %Y", "%d %b %Y")
# An earlier year is a typing slip, such as "0025".
EARLIEST_YEAR = 1900
# `strptime` also takes "2025-11-3", which may be a half-typed "2025-11-30".
SHORT_NUMBER_DATE = re.compile(r"\d{4}-(\d-\d{1,2}|\d{1,2}-\d)")
NOT_A_DATE_MESSAGE = "“{text}” is not a date. Type it like 2025-11-30."


class TypedDateError(ValueError):
    """The text in a date box is not a day. The message says how to type one."""


def read_typed_date(text: str | None) -> datetime.date | None:
    """Turn what a date box shows into a day.

    Args:
        text: The text of the box, or None when it was never filled.

    Returns:
        The day, or None for an empty box.

    Raises:
        TypedDateError: If the box holds anything else.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    if SHORT_NUMBER_DATE.fullmatch(cleaned):
        raise TypedDateError(NOT_A_DATE_MESSAGE.format(text=cleaned))
    for pattern in ACCEPTED_FORMATS:
        try:
            day = datetime.datetime.strptime(cleaned, pattern).date()
        except ValueError:
            continue
        if day.year >= EARLIEST_YEAR:
            return day
    raise TypedDateError(NOT_A_DATE_MESSAGE.format(text=cleaned))


def day_text(day: datetime.date) -> str:
    """Write a day for a message, such as "Nov 30, 2025"."""
    return f"{day:%b} {day.day}, {day.year}"
