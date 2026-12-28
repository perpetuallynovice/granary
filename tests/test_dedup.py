"""Tests for duplicate detection in `finance/dedup.py` (invented rows)."""

import dataclasses
import datetime
import string

from finance.dedup import (
    FIELD_SEPARATOR,
    _hash_fields,
    activity_fingerprint,
    bank_fingerprint,
    normalize_description,
    number_occurrences,
)
from finance.parsers.common import ParsedActivityRow, ParsedBankRow

SHA256_HEX_LENGTH = 64

BASE_ROW = ParsedBankRow(
    row_number=2,
    txn_date=datetime.date(2026, 3, 4),
    amount_cents=-450,
    description="Test Cafe",
    is_posted=True,
)

# An invented brokerage purchase: 10 shares of a made-up fund at 25.50.
BASE_ACTIVITY = ParsedActivityRow(
    row_number=2,
    activity_date=datetime.date(2026, 3, 4),
    as_of_date=None,
    action="Buy",
    symbol="TSTX",
    description="Test Index Fund",
    quantity_ten_thousandths=100_000,
    price_ten_thousandths=255_000,
    fees_cents=0,
    amount_cents=-25_500,
)


def test_normalize_description() -> None:
    """Check: lower-case, trimmed, and single spaces; input left unchanged."""
    original = "  Test   CAFE "
    assert normalize_description(original) == "test cafe"
    assert original == "  Test   CAFE "


def test_fingerprint_ignores_case_and_spacing() -> None:
    """Check: description case and spacing do not change the fingerprint."""
    messy = dataclasses.replace(BASE_ROW, description="  TEST   cafe ")
    assert bank_fingerprint(messy) == bank_fingerprint(BASE_ROW)


def test_fingerprint_changes_with_date_amount_or_description() -> None:
    """Check: a different date, amount, or description gives a new fingerprint."""
    base = bank_fingerprint(BASE_ROW)
    other_date = dataclasses.replace(BASE_ROW, txn_date=datetime.date(2026, 3, 5))
    other_amount = dataclasses.replace(BASE_ROW, amount_cents=-451)
    other_description = dataclasses.replace(BASE_ROW, description="Test Cafes")
    assert bank_fingerprint(other_date) != base
    assert bank_fingerprint(other_amount) != base
    assert bank_fingerprint(other_description) != base


def test_fingerprint_ignores_row_number_and_posted_flag() -> None:
    """Check: the same row on another line of a later file still matches."""
    moved = dataclasses.replace(BASE_ROW, row_number=40, is_posted=False)
    assert bank_fingerprint(moved) == bank_fingerprint(BASE_ROW)


def test_fingerprint_is_64_lower_case_hex_characters() -> None:
    """Check: a SHA-256 fingerprint is 64 characters of 0-9 and a-f."""
    fingerprint = bank_fingerprint(BASE_ROW)
    assert len(fingerprint) == SHA256_HEX_LENGTH
    for character in fingerprint:
        assert character in string.hexdigits.lower()


def test_number_occurrences() -> None:
    """Check: repeats are numbered 1, 2, 3 in the order they appear."""
    assert number_occurrences(["a", "b", "a", "a"]) == [1, 1, 2, 3]
    assert number_occurrences([]) == []


def test_activity_fingerprint_ignores_case_and_spacing() -> None:
    """Check: description case and spacing do not change an activity fingerprint."""
    messy = dataclasses.replace(BASE_ACTIVITY, description="  TEST  index   FUND ")
    assert activity_fingerprint(messy) == activity_fingerprint(BASE_ACTIVITY)


def test_activity_fingerprint_changes_with_each_identity_field() -> None:
    """Check: changing any one identity field gives a new fingerprint."""
    base = activity_fingerprint(BASE_ACTIVITY)
    changed_rows = [
        dataclasses.replace(BASE_ACTIVITY, activity_date=datetime.date(2026, 3, 5)),
        dataclasses.replace(BASE_ACTIVITY, action="Sell"),
        dataclasses.replace(BASE_ACTIVITY, symbol="TSTY"),
        dataclasses.replace(BASE_ACTIVITY, description="Test Bond Fund"),
        dataclasses.replace(BASE_ACTIVITY, quantity_ten_thousandths=100_001),
        dataclasses.replace(BASE_ACTIVITY, price_ten_thousandths=255_001),
        dataclasses.replace(BASE_ACTIVITY, fees_cents=1),
        dataclasses.replace(BASE_ACTIVITY, amount_cents=-25_501),
    ]
    for changed_row in changed_rows:
        assert activity_fingerprint(changed_row) != base


def test_activity_fingerprint_tells_missing_from_zero() -> None:
    """Check: an empty Amount (None) and an Amount of 0 are different rows."""
    missing_amount = dataclasses.replace(BASE_ACTIVITY, amount_cents=None)
    zero_amount = dataclasses.replace(BASE_ACTIVITY, amount_cents=0)
    assert activity_fingerprint(missing_amount) != activity_fingerprint(zero_amount)


def test_activity_fingerprint_ignores_as_of_date_and_row_number() -> None:
    """Check: the "as of" date and file line do not change the fingerprint."""
    moved = dataclasses.replace(
        BASE_ACTIVITY, row_number=40, as_of_date=datetime.date(2026, 3, 2)
    )
    assert activity_fingerprint(moved) == activity_fingerprint(BASE_ACTIVITY)


def test_activity_fingerprint_is_64_lower_case_hex_characters() -> None:
    """Check: an activity fingerprint is also a 64-character SHA-256 in hex."""
    fingerprint = activity_fingerprint(BASE_ACTIVITY)
    assert len(fingerprint) == SHA256_HEX_LENGTH
    for character in fingerprint:
        assert character in string.hexdigits.lower()


# --- bank reference fingerprints --------------------------------------------


def test_different_references_give_different_fingerprints() -> None:
    """Check: same date, amount and text but different bank IDs are two rows."""
    first = dataclasses.replace(BASE_ROW, bank_reference="AAA111")
    second = dataclasses.replace(BASE_ROW, bank_reference="BBB222")
    assert bank_fingerprint(first) != bank_fingerprint(second)


def test_same_reference_gives_same_fingerprint_whatever_else_changes() -> None:
    """Check: the bank's ID alone decides identity when there is one."""
    first = dataclasses.replace(BASE_ROW, bank_reference="AAA111")
    second = dataclasses.replace(
        BASE_ROW,
        bank_reference="AAA111",
        txn_date=datetime.date(2026, 5, 6),
        amount_cents=-999,
        description="Another Place",
    )
    assert bank_fingerprint(first) == bank_fingerprint(second)


def test_empty_reference_keeps_the_old_fingerprint() -> None:
    """Check: rows without a bank ID hash exactly as they always did."""
    expected = _hash_fields(["2026-03-04", "-450", normalize_description("Test Cafe")])
    assert bank_fingerprint(BASE_ROW) == expected


def test_reference_cannot_collide_with_joined_fields() -> None:
    """Check: a reference that looks like joined fields still differs."""
    look_alike = FIELD_SEPARATOR.join(["2026-03-04", "-450", "test cafe"])
    with_reference = dataclasses.replace(BASE_ROW, bank_reference=look_alike)
    assert bank_fingerprint(with_reference) != bank_fingerprint(BASE_ROW)
