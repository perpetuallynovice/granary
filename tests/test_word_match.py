"""Tests for whole-word rule matching (invented text only)."""

import pytest

from finance import word_match


@pytest.mark.parametrize(
    ("description", "pattern", "expected"),
    [
        # A name inside a longer word is another shop.
        ("THE OLD BREWERY", "REWE", 0),
        ("REWE MARKT 123", "REWE", 1),
        ("GRABOWSKI BAKERY", "GRAB", 0),
        ("GRAB*RIDE 1234", "GRAB", 1),
        ("SAFEWAY FUEL0815", "SAFEWAY FUEL", 1),
        ("SAFEWAYS", "SAFEWAY", 0),
        ("AMZ*MKTP US", "AMZ*", 1),
        ("XAMZ*1", "AMZ*", 0),
        ("SQ *REWE", "REWE", 1),
        ("REWE", "REWE", 1),
        ("BÄCKEREI", "BÄCKEREI", 1),
        # A later occurrence is found even when an earlier one fails the test.
        ("BREWER REWE", "REWE", 1),
        ("BREWER REWEX", "REWE", 0),
    ],
)
def test_the_examples(description: str, pattern: str, expected: int) -> None:
    """Check: each example gives exactly this answer."""
    assert word_match.rule_matches(description, pattern) == expected


def test_capitals_are_ignored_on_both_sides() -> None:
    """Check: matching does not care about capitals."""
    assert word_match.rule_matches("Rewe Markt", "REWE") == 1
    assert word_match.rule_matches("REWE MARKT", "rewe") == 1


@pytest.mark.parametrize(("description", "pattern"), [(None, "A"), ("A", None)])
def test_missing_text_never_matches(description: str | None, pattern: str | None):
    """Check: None on either side is 0, never an error."""
    assert word_match.rule_matches(description, pattern) == 0


def test_the_result_is_a_whole_number() -> None:
    """Check: SQLite has no boolean, so the answer is the int 0 or 1."""
    assert type(word_match.rule_matches("REWE", "REWE")) is int
    assert type(word_match.rule_matches("OTHER", "REWE")) is int


@pytest.mark.parametrize(
    ("description", "pattern", "expected"),
    [
        ("PAY.PAL SHOP", "PAY.PAL", 1),
        ("PAYXPAL SHOP", "PAY.PAL", 0),
        ("A+B STORE", "A+B", 1),
        ("AAB STORE", "A+B", 0),
        ("SHOP (ONE)", "(ONE)", 1),
    ],
)
def test_punctuation_in_a_rule_means_only_itself(
    description: str, pattern: str, expected: int
) -> None:
    """Check: `.`, `+` and brackets in a rule are matched literally."""
    assert word_match.rule_matches(description, pattern) == expected


def test_digits_may_follow_a_word_but_not_precede_it() -> None:
    """Check: the end check is for letters only; the start check covers digits."""
    assert word_match.rule_matches("REWE123", "REWE") == 1
    assert word_match.rule_matches("123REWE", "REWE") == 0


def test_an_underscore_counts_as_a_word_break() -> None:
    """Check: `_` is neither a letter nor a digit, so it separates words."""
    assert word_match.rule_matches("SHOP_REWE_1", "REWE") == 1
