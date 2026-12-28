"""Small checks on the values inside a bank-data service's reply.

The readers for SimpleFIN (`simplefin_reply.py`, `simplefin_balances.py`) and for
Enable Banking (`enable_banking_reply.py`) ask the same questions ("is this a
plain number in text?", "is this a believable time?"), so the questions live
here once and the readers can never disagree.

Nothing here keeps or prints a value from a reply: an error names only WHAT was
wrong, because the value itself is private bank data.
"""

import datetime
import re

from finance import money

# The clock a Unix time is read in to get a calendar date. UTC gives the same
# date whether the computer is in Germany or the US.
REPLY_DATE_ZONE = datetime.UTC

# A number as both services write it: digits, an optional minus, an optional
# point.
AMOUNT_PATTERN = re.compile(r"-?[0-9]+(\.[0-9]+)?")

# An ISO currency code such as USD. SimpleFIN uses a web address for custom
# "currencies" (points, miles), which the app does not take.
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")

CENT_DECIMAL_PLACES = 2

# 1 January 2100 in Unix seconds. A larger time is nonsense, and Python cannot
# turn a very large one into a date at all.
LATEST_SENSIBLE_SECONDS = 4_102_444_800


class ShapeError(Exception):
    """Something in a reply is the wrong shape. The message is safe to print."""


def is_text(value: object) -> bool:
    """Say whether a value is text with something in it."""
    return isinstance(value, str) and bool(value.strip())


def is_seconds(value: object) -> bool:
    """Say whether a value is a believable time in Unix seconds (0 included)."""
    # `True` counts as the number 1 in Python, so it is refused first.
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return 0 <= value <= LATEST_SENSIBLE_SECONDS


def is_currency(value: object) -> bool:
    """Say whether a value is a three-letter currency code."""
    return isinstance(value, str) and CURRENCY_PATTERN.fullmatch(value) is not None


def utc_day(moment: int) -> datetime.date:
    """Turn a time in Unix seconds into its UTC calendar day.

    Args:
        moment: A time that `is_seconds` accepts.

    Returns:
        The day.
    """
    return datetime.datetime.fromtimestamp(moment, REPLY_DATE_ZONE).date()


def exact_units(value: object, decimal_places: int, what: str) -> int:
    """Turn a number written as text into a whole number of small units.

    Zeros at the end of the decimals carry no value, so `"1.5000"` is fine as
    cents. Any other digit past the allowed places is refused, never rounded.

    Args:
        value: The value from the reply.
        decimal_places: 2 for cents, 8 for hundred-millionths of a share.
        what: What the number is, for the message, such as "its balance".

    Returns:
        The number in units of `10 ** -decimal_places`.

    Raises:
        ShapeError: If it is not text, not a plain number, or too precise.
    """
    if not isinstance(value, str) or AMOUNT_PATTERN.fullmatch(value) is None:
        raise ShapeError(f"{what} is not a plain number in text")
    whole, point, decimals = value.partition(".")
    kept = decimals.rstrip("0")
    if len(kept) > decimal_places:
        raise ShapeError(f"{what} has more than {decimal_places} decimals")
    text = whole + point + kept if kept else whole
    return money.parse_decimal_text(text, decimal_places)
