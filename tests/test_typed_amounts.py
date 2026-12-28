"""Tests for amounts a person types.

A typed comma may only separate thousands. All values here are invented.
"""

from pathlib import Path

import pytest
from household import start_people

from app.components import flights_view, savings_view
from finance import (
    break_up,
    db,
    items,
    manual_entries,
    projections,
    search,
)
from finance.money import (
    COMMA_ADVICE,
    MAXIMUM_TYPED_CENTS,
    TOO_LARGE_ADVICE,
    AmountTooLargeError,
    MisplacedCommaError,
    parse_cents,
    parse_typed_cents,
)


@pytest.mark.parametrize(
    ("text", "expected_cents"),
    [
        ("19.99", 1999),
        ("1,999.00", 199900),
        ("1,999", 199900),
        ("1,234,567.89", 123456789),
        ("-1,999.5", -199950),
        ("$1,999.00", 199900),
        (" 0.07 ", 7),
    ],
)
def test_good_typed_amounts(text: str, expected_cents: int) -> None:
    """Check: well-formed typed amounts give exact cents."""
    assert parse_typed_cents(text) == expected_cents


@pytest.mark.parametrize(
    "text",
    ["19,99", "1,99", "19,9", "1,9999", "12,34.56", "0,999", ",99", "1,999,00",
     "1.999,00", "1,,999", "1,999,", "-$19,99", "1, 999"],
)  # fmt: skip
def test_misplaced_commas_are_refused(text: str) -> None:
    """Check: a comma that is not a thousands separator asks for a dot."""
    with pytest.raises(MisplacedCommaError, match="19.99"):
        parse_typed_cents(text)


@pytest.mark.parametrize(
    "text", ["", "   ", "nan", "NaN", "inf", "-inf", "Infinity", "1e5", "19.999",
             "1,999.999"],
)  # fmt: skip
def test_other_bad_typed_amounts_are_refused(text: str) -> None:
    """Check: empty, not-a-number, infinity and three decimals are refused."""
    with pytest.raises(ValueError):
        parse_typed_cents(text)


def test_bank_file_parsing_is_unchanged() -> None:
    """Check: the bank reader still drops commas, as before."""
    assert parse_cents("19,99") == 199900


def test_split_line_and_shared_cost_ask_for_a_dot() -> None:
    """Check: breaking up a receipt refuses a decimal comma."""
    lines = [break_up.SplitLine("19,99"), break_up.SplitLine("1.00")]

    problems = break_up.find_line_problems(2099, lines)

    assert f"Line 1: {COMMA_ADVICE}" in problems
    assert break_up.remaining_cents(2099, lines) is None
    with pytest.raises(break_up.BreakUpError, match="19.99"):
        break_up.lines_with_shared_cost([break_up.SplitLine("1.00")], "0,50")


def test_estimate_one_off_and_flight_cost_ask_for_a_dot() -> None:
    """Check: the other typed amount boxes refuse a decimal comma."""
    with pytest.raises(items.ItemError, match="19.99"):
        items._parse_estimate("19,99 EUR", "EUR")
    cents, message = projections.read_one_off("19,99")
    assert cents == 0
    assert COMMA_ADVICE in message
    assert projections._read_override("19,99") == (None, False)
    with pytest.raises(ValueError, match="19.99"):
        flights_view.parse_manual_cost("19,99", "EUR")


def test_cash_entry_with_decimal_comma_is_not_saved(tmp_path: Path) -> None:
    """Check: adding and editing a cash entry both refuse `19,99`."""
    connection = db.connect(tmp_path / "invented.db")
    db.create_schema(connection)
    start_people(connection)
    connection.execute(
        "INSERT INTO accounts (account_id, name, bank, account_type, currency, owner)"
        " VALUES (1, 'Invented cash', 'Invented', 'checking', 'EUR', 'p1')"
    )

    problems = manual_entries.add_manual_entry_from_form(
        connection, "2026-03-01", 1, "out", "19,99", "invented bike"
    )

    assert problems == [f"Amount: {COMMA_ADVICE}"]
    count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 0
    with pytest.raises(manual_entries.ManualEditError, match="19.99"):
        manual_entries._read_edit_amount("-19,99 EUR", "EUR")
    assert manual_entries._read_edit_amount("-1,999.00 EUR", "EUR") == -199900
    connection.close()


def test_savings_page_asks_for_a_dot_only_for_a_comma() -> None:
    """Check: the dot advice appears for a comma and not for other problems."""
    comma = projections.ResaleChoice(1, "Tent", None, None, projections.MISPLACED_COMMA)
    other = projections.ResaleChoice(2, "Kayak", None, None, projections.UNREADABLE)

    text = savings_view.resale_summary([comma, other], "EUR")

    assert "use a dot for cents, such as 19.99: Tent." in text
    assert "can't be read: Kayak." in text


@pytest.mark.parametrize(
    ("query", "expected_cents"),
    [
        ("1,999.00", 199900),
        ("-1,999", 199900),
        ("19.99", 1999),
        ("19,99", None),
        ("nan", None),
        ("19.999", None),
    ],
)
def test_amount_search_follows_the_typed_rules(
    query: str, expected_cents: int | None
) -> None:
    """Check: the search reads thousands commas and never a decimal comma."""
    assert search._typed_cents(query) == expected_cents


def test_search_words_drop_only_thousands_commas() -> None:
    """Check: `1,999.00` can match the text `1999.00`; `19,99` is left alone."""
    assert search.query_words("-1,999.00 tent 19,99") == ["1999.00", "tent", "19,99"]


@pytest.mark.parametrize(
    "text", ["100,000,000,000.01", "-100000000000.01", "9" * 40, "9" * 2_000_000]
)
def test_huge_typed_amounts_are_refused(text: str) -> None:
    """Check: an absurdly large number says so instead of crashing."""
    with pytest.raises(AmountTooLargeError, match="too large"):
        parse_typed_cents(text)


def test_largest_typed_amount_and_leading_zeros_are_accepted() -> None:
    """Check: the limit itself is allowed and zeros do not count towards it."""
    assert parse_typed_cents("-100,000,000,000.00") == -MAXIMUM_TYPED_CENTS
    assert parse_typed_cents("0000000000000019.99") == 1999


def test_every_typed_box_says_too_large(tmp_path: Path) -> None:
    """Check: each screen that takes an amount shows the same clear message."""
    huge = "9" * 40
    connection = db.connect(tmp_path / "invented.db")
    db.create_schema(connection)
    start_people(connection)

    problems = manual_entries.add_manual_entry_from_form(
        connection, "2026-03-01", 1, "out", huge, "invented bike"
    )
    connection.close()

    assert f"Amount: {TOO_LARGE_ADVICE}" in problems
    with pytest.raises(manual_entries.ManualEditError, match="too large"):
        manual_entries._read_edit_amount(f"-{huge}", "EUR")
    with pytest.raises(items.ItemError, match="too large"):
        items._parse_estimate(huge, "EUR")
    with pytest.raises(ValueError, match="too large"):
        flights_view.parse_manual_cost(huge, "EUR")
    with pytest.raises(break_up.BreakUpError, match="too large"):
        break_up.lines_with_shared_cost([break_up.SplitLine("1.00")], huge)
    lines = [break_up.SplitLine(huge)]
    assert f"Line 1: {TOO_LARGE_ADVICE}" in break_up.find_line_problems(100, lines)
    assert TOO_LARGE_ADVICE in projections.read_one_off(huge)[1]
    assert projections._read_override(huge) == (None, False)
    assert search._typed_cents(huge) is None


def test_search_still_finds_a_name_written_with_a_comma() -> None:
    """Check: `1,000` finds text that writes it with or without the comma."""
    for query in ("1,000", "1000"):
        words = search.query_words(query)
        assert search._has_every_word("1,000 islands tent", words)
    assert not search._has_every_word("19,99 tent", search.query_words("1999"))


def test_unchanged_amount_saves_nothing_even_on_a_transfer_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: pressing Enter on an untouched amount raises no warning."""
    connection = db.connect(tmp_path / "invented.db")
    db.create_schema(connection)
    start_people(connection)
    connection.execute(
        "INSERT INTO accounts (account_id, name, bank, account_type, currency, owner)"
        " VALUES (1, 'Invented cash', 'Invented', 'checking', 'EUR', 'p1')"
    )
    connection.execute(
        "INSERT INTO transactions (transaction_id, account_id, txn_date,"
        " amount_cents, currency, description, source)"
        " VALUES (1, 1, '2026-03-01', -3000, 'EUR', 'invented', 'manual')"
    )
    # Pretend the row is half of a confirmed transfer.
    monkeypatch.setattr(manual_entries, "is_in_confirmed_pair", lambda *_: True)

    manual_entries.edit_manual_row(connection, 1, "amount", "-30.00 EUR")

    with pytest.raises(manual_entries.ManualEditError, match="transfer"):
        manual_entries.edit_manual_row(connection, 1, "amount", "-31.00 EUR")
    connection.close()
