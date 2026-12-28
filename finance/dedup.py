"""Recognising rows the app has already stored, so uploads never double up.

Bank exports overlap: a file for March 1-31 and a later one for March 15 -
April 15 both contain March 15-31. Uploading both must store each of those
transactions once. Capital One and Schwab give no transaction ID, so we build
our own identity for each of their rows from what it contains. easybank does
give one (its `Referenznummer`); when a row carries the bank's own ID we use
that instead.

Concepts used here:

- A *hash* (here SHA-256) turns any text into a fixed-length summary, its
  *fingerprint*. The same input always gives the same fingerprint, and
  different inputs practically never collide. A bank row's fingerprint is
  made from its date, amount, and description. A brokerage activity row's
  fingerprint also includes its action, symbol, quantity, price, and fees.
- The *occurrence* counter handles real repeats. Two coffees for 4.50 on the
  same day have the same fingerprint, but both happened. Walking a file in
  order, the first gets occurrence 1 and the second occurrence 2. A later
  file with the same two coffees adds nothing; one showing three adds only
  the third.

The description is normalized (lower case, single spaces) only for the
fingerprint. The stored description is always the bank's original text.
"""

import dataclasses
import hashlib

from finance.parsers.common import ParsedActivityRow, ParsedBankRow

# Fields are joined with the ASCII "unit separator" (character 31), a control
# character made for exactly this job. It never appears in bank text, so
# ("ab", "c") and ("a", "bc") can never produce the same joined string.
FIELD_SEPARATOR = "\x1f"

# The first piece of a reference-based fingerprint. It keeps such a
# fingerprint from ever equalling a date/amount/description one, even if a
# bank ID happened to look like the joined text of those three fields.
BANK_REFERENCE_MARKER = "bank-reference"


def normalize_description(description: str) -> str:
    """Make a description comparable: lower case, trimmed, single spaces.

    Banks sometimes change the case or spacing of the same description
    between exports, which should not make a row look new.

    Args:
        description: The bank's description text.

    Returns:
        A new string; the input is not changed.
    """
    # `casefold` is a stronger `lower` that also handles letters such as the
    # German "ß". `split()` with no argument splits on any run of whitespace
    # and drops spaces at both ends, so joining with " " collapses them.
    return " ".join(description.casefold().split())


def _hash_fields(fields: list[str]) -> str:
    """Join the fields with the separator and return their SHA-256 in hex.

    Args:
        fields: The text pieces that make up a row's identity.

    Returns:
        64 lower-case hexadecimal characters.
    """
    joined = FIELD_SEPARATOR.join(fields)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def bank_fingerprint(row: ParsedBankRow) -> str:
    """Return the fingerprint of a bank row.

    When the bank gave its own ID (`bank_reference`), that ID alone is the
    identity: it stays the same even if the bank later changes the date or
    text of a row that was pending. Otherwise the fingerprint is made from the
    date, amount, and description.

    The row number and posted flag are left out on purpose: the same
    transaction sits on a different line in a later file and must still
    match.

    Args:
        row: A parsed bank row.

    Returns:
        64 lower-case hexadecimal characters.
    """
    if row.bank_reference:
        return _hash_fields([BANK_REFERENCE_MARKER, row.bank_reference])

    return _hash_fields(
        [
            row.txn_date.isoformat(),
            str(row.amount_cents),
            normalize_description(row.description),
        ]
    )


def booking_day_fingerprint(row: ParsedBankRow) -> str | None:
    """Return the fingerprint a row would have if it were dated by its booking.

    A reader can learn to date a row better: "DIG. KARTE (APPLE PAY)" rows were
    stored under their booking day until 2026-12-19, and are now dated by their
    purchase. The date is part of the fingerprint, so the same purchase in the
    next file would look new. Stored bank rows are never changed, so the upload
    also looks for the row under this older identity.

    Args:
        row: A parsed bank row.

    Returns:
        The other fingerprint, or None when the row can have only one: it
        carries the bank's own ID, or it is dated by its booking day anyway.
    """
    if row.bank_reference or row.booked_on in (None, row.txn_date):
        return None
    return bank_fingerprint(dataclasses.replace(row, txn_date=row.booked_on))


def _optional_number_text(value: int | None) -> str:
    """Write an optional number as text, using "" when it is missing.

    Args:
        value: A whole number, or None when the file left the cell empty.

    Returns:
        The number as text (for example "0" or "-25500"), or "" for None.
    """
    # WHY: an empty cell and a cell holding 0 mean different things (a
    # dividend row has no quantity, while a zero fee is a real zero). Writing
    # None as "" and 0 as "0" keeps the two from sharing a fingerprint.
    if value is None:
        return ""
    return str(value)


def activity_fingerprint(row: ParsedActivityRow) -> str:
    """Return the fingerprint of a brokerage activity row.

    It covers the date, action, symbol, description, quantity, price, fees,
    and amount. The row number and the "as of" date are left out on purpose:
    the same activity sits on a different line in a later file, and the
    "as of" note does not make it a different activity.

    Args:
        row: A parsed brokerage activity row.

    Returns:
        64 lower-case hexadecimal characters.
    """
    return _hash_fields(
        [
            row.activity_date.isoformat(),
            row.action,
            row.symbol,
            normalize_description(row.description),
            _optional_number_text(row.quantity_ten_thousandths),
            _optional_number_text(row.price_ten_thousandths),
            _optional_number_text(row.fees_cents),
            _optional_number_text(row.amount_cents),
        ]
    )


def number_occurrences(fingerprints: list[str]) -> list[int]:
    """Number repeated fingerprints 1, 2, 3, ... in the order they appear.

    Args:
        fingerprints: One fingerprint per row, in file order.

    Returns:
        A list of the same length; e.g. `["a", "b", "a"]` gives `[1, 1, 2]`.
    """
    # How many times each fingerprint has been seen so far.
    seen_counts: dict[str, int] = {}
    occurrences = []
    for fingerprint in fingerprints:
        seen_counts[fingerprint] = seen_counts.get(fingerprint, 0) + 1
        occurrences.append(seen_counts[fingerprint])
    return occurrences
