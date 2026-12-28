"""Cutting a bank description down to the merchant's name.

How it fits the app: banks wrap the merchant's name in boilerplate. A Sparkasse
card row ends with a time stamp and a card tail, a PayPal row names
"PayPal Europe" and a reference code, a terminal (ELV) row ends with a long
reference and a legal sentence, an easybank row is padded with spaces and ends
with a country code. Comparing the WHOLE text would mostly compare that boilerplate,
which every row of one bank shares, instead of the merchant.

`merchant_text()` keeps only the merchant part. `recurring.merchant_key()` reads it,
and shop memory (`finance/shop_memory.py`), the search for monthly charges and
Claude's "same merchant" context all use that key. The stored description is never
changed: the text is worked out again every time it is needed.

Beginner concepts used below:

- A *shape* is one bank's habit of writing a description. We recognise a shape
  by its text (not by which account the row is on), so this function takes just
  a string and tests need no database.
- A *regular expression* (regex) is a small pattern language for text. Each
  one below is a named constant with a comment saying what it matches.
- A *lookahead* (`(?=...)`) is a regex part that checks what comes next without
  using it up.

This module imports no other `finance` module, so `recurring.py` can import it
without a circular import.
"""

import re

# What every PayPal row without a shop name is reduced to. Such a row says
# nothing about the real merchant, so shop memory leaves it out.
PAYPAL_MERCHANT = "PAYPAL"

# The bank's name for PayPal as it appears in the payee part of a row.
_PAYPAL_PAYEE = "PayPal Europe"

# What separates the parts of a description (the parser joins them with this).
_PART_SEPARATOR = " / "

# A Sparkasse card row ends with " / <date>T<time> Debitk.<n> <yyyy-mm>". The
# group `payee` is everything before that tail.
_CARD_TAIL = re.compile(
    r"^(?P<payee>.*?) / \d{4}-\d{2}-\d{2}T\d{2}:\d{2} Debitk\.\d+ \d{4}-\d{2}$"
)

# A terminal (ELV) reference: the letters ELV followed by exactly 8 digits.
_ELV_REFERENCE = re.compile(r"\bELV\d{8}\b")

# A standalone number of 3 or more digits that is NOT the first word (it must
# follow a space). On a terminal row this is the store or terminal number,
# which is where the merchant's name ends.
_STORE_NUMBER = re.compile(r"\s\d{3,}(?=\s|$)")

# An easybank row: the merchant, a run of 2 or more spaces, then (maybe a town
# and) a two-capital-letter country code at the very end.
_PADDED_ROW = re.compile(r"^(?P<merchant>\S.*?)\s{2,}(?:.*\s)?[A-Z]{2}$")


def _paypal_merchant(description: str) -> str:
    """Read a PayPal row: the shop name, or `PAYPAL` when there is none.

    The bank parser puts the shop name FIRST when the note names one, so the
    text before the first separator is either the shop or "PayPal Europe".

    Args:
        description: The trimmed description.

    Returns:
        The merchant text, or "" when the row is not a PayPal row.
    """
    if _PAYPAL_PAYEE not in description:
        return ""

    first_part = description.split(_PART_SEPARATOR)[0].strip()
    if first_part.startswith(_PAYPAL_PAYEE):
        return PAYPAL_MERCHANT
    return first_part


def _card_merchant(description: str) -> str:
    """Read a Sparkasse card row: the payee, cut at its first slash.

    The payee looks like `Sample Apotheke//Musterstadt/DE`: the name, then the
    town and country between slashes. Only the name is wanted.

    Args:
        description: The trimmed description.

    Returns:
        The merchant text, or "" when the row is not a card row.
    """
    match = _CARD_TAIL.match(description)
    if match is None:
        return ""
    return match.group("payee").split("/")[0].strip()


def _elv_merchant(description: str) -> str:
    """Read a terminal (ELV) row: the name before the store number.

    Args:
        description: The trimmed description.

    Returns:
        The merchant text, or "" when the row is not a terminal row.
    """
    if _ELV_REFERENCE.search(description) is None:
        return ""

    # Everything before the first separator, then cut at the store number.
    first_part = description.split(_PART_SEPARATOR)[0]
    store_number = _STORE_NUMBER.search(first_part)
    if store_number is not None:
        first_part = first_part[: store_number.start()]
    return first_part.strip()


def _padded_merchant(description: str) -> str:
    """Read an easybank row: the text before the first run of spaces.

    Args:
        description: The trimmed description.

    Returns:
        The merchant text, or "" when the row is not a padded row.
    """
    match = _PADDED_ROW.match(description)
    if match is None:
        return ""
    return match.group("merchant").strip()


def merchant_text(description: str) -> str:
    """Reduce a bank description to the part that names the merchant.

    The shapes are tried in a fixed order (PayPal, Sparkasse card, terminal,
    easybank). A description that fits none is returned trimmed and unchanged.
    If a shape leaves nothing (a card row with an empty payee), the trimmed
    description is returned instead, so the result is never empty for a
    description with any visible character.

    Args:
        description: The bank's description, as stored.

    Returns:
        The merchant text.
    """
    trimmed = description.strip()

    for read_shape in (
        _paypal_merchant,
        _card_merchant,
        _elv_merchant,
        _padded_merchant,
    ):
        merchant = read_shape(trimmed)
        if merchant:
            return merchant
    return trimmed
