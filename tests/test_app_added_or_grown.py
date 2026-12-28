"""Tests for the visual "Added or grown". All data is invented.

The sums are tested in `test_market_movement.py`; here it is about the words and bars.
"""

import datetime
import sqlite3

import pytest
from drawn_visual import TODAY, draw, fix_today, headings_in, with_class, words_in
from investment_stand_in import add_brokerage, load_file, save_day

from app import theme
from app.visuals import added_or_grown as module
from finance.market_movement import (
    NOT_IN_FILES,
    ROW_WITHOUT_AMOUNT,
    SHARES_MOVED,
    UNKNOWN_ACTION,
    Reason,
)

# A file covers the days from its first row on, so this row starts it early.
FIRST_ROW = ("2026-01-05", "Bank Interest", "", "", "$1.00")
ROWS = [
    FIRST_ROW,
    ("2026-02-02", "Funds Received", "", "", "$1,500.00"),
    ("2026-03-02", "Cash Dividend", "AAA1", "", "$99.00"),
    ("2026-04-01", "Service Fee", "", "", "-$25.00"),
]


@pytest.fixture(autouse=True)
def today(dash_app: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's today is Dec 25, 2026."""
    fix_today(monkeypatch, module)


def grown_account(connection: sqlite3.Connection) -> int:
    """From $7,200 to $9,630, of which $1,500 was added; then one more day."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-01-15", 720_000)
    save_day(connection, account_id, "2026-12-24", 963_000)
    save_day(connection, account_id, "2026-12-25", 964_000)
    load_file(connection, account_id, ROWS, runs_through="2026-12-24")
    return account_id


def test_an_account_that_grew(connection: sqlite3.Connection) -> None:
    """Every line of the sketch."""
    grown_account(connection)

    words = words_in(draw(module.VISUAL, connection))

    assert words == (
        "K Brokerage Jan 15 to Dec 24 $7,200 \u2192 $9,630 Money added +$1,500"
        " Market movement Dividends $99 \u00b7 Fees \u2212$25 \u00b7 Prices +$856 +$930"
        " Since Dec 24, not sorted yet +$10"
        " Known up to Dec 24, from your Schwab files."
    )


def bar_widths(drawn: object) -> list[int]:
    """The bars' lengths in percent, from top to bottom."""
    bars = with_class(drawn, theme.INVEST_BAR_CLASS)
    return [int(bar.style["width"].rstrip("%")) for bar in bars]


def test_a_loss_longer_than_the_deposit(connection: sqlite3.Connection) -> None:
    """The bar follows the size; the sign stands at the amount."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-01-15", 720_000)
    save_day(connection, account_id, "2026-12-24", 570_000)
    load_file(connection, account_id, ROWS[:2], runs_through="2026-12-24")

    drawn = draw(module.VISUAL, connection)

    assert "Money added +$1,500" in words_in(drawn)
    assert "Prices \u2212$3,000 \u2212$3,000" in words_in(drawn)
    assert bar_widths(drawn) == [50, 100]


def test_money_taken_out_has_a_line_only_when_there_is_some(
    connection: sqlite3.Connection,
) -> None:
    """In the first account of this file there was none."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-01-15", 720_000)
    save_day(connection, account_id, "2026-12-24", 620_000)
    rows = [FIRST_ROW, ("2026-02-02", "Wire Sent", "", "", "-$1,000.00")]
    load_file(connection, account_id, rows, runs_through="2026-12-24")

    words = words_in(draw(module.VISUAL, connection))

    assert "Money added $0 Money taken out \u2212$1,000 Market movement $0" in words


def test_different_known_days_and_no_file(connection: sqlite3.Connection) -> None:
    """Each account then says how far its own files reach."""
    grown_account(connection)
    other = add_brokerage(connection, "L Brokerage", "p2")
    save_day(connection, other, "2026-12-01", 100_000)
    save_day(connection, other, "2026-12-25", 103_500)

    drawn = draw(module.VISUAL, connection)
    words = words_in(drawn)

    assert headings_in(drawn) == ["Kira", "Lennox"]
    assert "K Brokerage: known up to Dec 24, from your Schwab files." in words
    assert "L Brokerage: no Schwab file loaded yet." in words
    assert "$1,000 \u2192 $1,035 Since Dec 1, not sorted yet +$35" in words


def test_one_known_value(connection: sqlite3.Connection) -> None:
    """There is nothing to compare, and it says so."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-01", 100_000)

    words = words_in(draw(module.VISUAL, connection))

    assert words == (
        f"K Brokerage {module.TWO_VALUES_WORDS} No Schwab file loaded yet."
    )


def test_a_stretch_in_between_gives_its_reason(connection: sqlite3.Connection) -> None:
    """Two files with days missing between them."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-01-15", 720_000)
    save_day(connection, account_id, "2026-03-03", 730_000)
    save_day(connection, account_id, "2026-04-01", 742_000)
    save_day(connection, account_id, "2026-12-24", 750_000)
    first = [("2026-01-10", "Cash Dividend", "AAA1", "", "$1.00")]
    second = [("2026-03-21", "Cash Dividend", "AAA1", "", "$1.00")]
    load_file(connection, account_id, first, "2026-03-10", "2026-03-03")
    load_file(connection, account_id, second, runs_through="2026-12-24")

    words = words_in(draw(module.VISUAL, connection))

    assert "Mar 3 to Apr 1, not sorted" in words
    assert "Mar 4 to Mar 20 is in none of your Schwab files. +$120" in words


def test_the_words_of_each_reason() -> None:
    """Every reason has its own sentence."""
    span = (datetime.date(2026, 3, 4), datetime.date(2026, 3, 20))

    def words(*reason: object) -> str:
        return module.reason_words(Reason(*reason), TODAY)

    assert words(NOT_IN_FILES, (span,), ()) == (
        "Mar 4 to Mar 20 is in none of your Schwab files."
    )
    assert words(SHARES_MOVED, (), ()) == "Shares were moved in or out."
    assert words(UNKNOWN_ACTION, (), ("Invented Action",)) == (
        "The app does not know this action: Invented Action."
    )
    assert words(ROW_WITHOUT_AMOUNT, (), ()) == "A row has no amount."


def test_an_unproven_value_has_its_star(connection: sqlite3.Connection) -> None:
    """On the value and on everything worked out from it."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-01-15", -5_000)
    save_day(connection, account_id, "2026-12-24", 5_000)
    load_file(connection, account_id, [FIRST_ROW], runs_through="2026-12-24")

    words = words_in(draw(module.VISUAL, connection))

    assert "\u2212$50* \u2192 $50" in words
    assert "Money added $0 " in words
    assert "+$100*" in words


def test_no_account_with_a_value(connection: sqlite3.Connection) -> None:
    """The frame then writes the visual's own sentence."""
    assert draw(module.VISUAL, connection) is None


def test_a_file_without_a_complete_day(connection: sqlite3.Connection) -> None:
    """A file is loaded, so it is not called missing."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-24", 500_000)
    rows = [("2026-12-25", "Bank Interest", "", "", "$1.00")]
    load_file(connection, account_id, rows, loaded="2026-12-25")

    words = words_in(draw(module.VISUAL, connection))

    assert "Schwab file loaded, but no complete day known yet." in words
    assert "No Schwab file" not in words
