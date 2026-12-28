"""Tests for the visual "Holdings and dividends", all three views. Data is invented."""

import datetime
import sqlite3

import pytest
from drawn_visual import EVER, TODAY, YEAR, draw, figure_in, fix_today, words_in
from investment_stand_in import add_brokerage, load_file, save_day

from app.figures.added_by_year import year_label
from app.visuals import holdings_dividends as module
from finance.investment_figures import PartYear

HOLDINGS = {"view": module.VIEW_HOLDINGS}
DIVIDENDS = {"view": module.VIEW_DIVIDENDS}
ADDED = {"view": module.VIEW_ADDED}
FUNDS = [
    ("AAA1", "Invented Index Fund", 400_000, 300_000),
    ("BBB1", "Invented Bond Fund", 100_000, None),
    ("EEE1", "Invented Empty Fund", 0, 2_500),
]
ROWS = [
    ("2025-11-20", "Funds Received", "", "", "$8,000.00"),
    ("2026-03-02", "Cash Dividend", "AAA1", "", "$45.01"),
    ("2026-04-01", "Wire Sent", "", "", "-$500.00"),
]


@pytest.fixture(autouse=True)
def today(dash_app: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's today is Dec 25, 2026."""
    fix_today(monkeypatch, module)


# --- Holdings --------------------


def test_holdings_with_their_gain(connection: sqlite3.Connection) -> None:
    """A holding without a cost, or worth $0.00, has a dash instead of a gain."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-25", 500_000, FUNDS)

    words = words_in(draw(module.VISUAL, connection, EVER, HOLDINGS))

    assert words.startswith("On Dec 25, 2026 Value Since bought K Brokerage")
    assert "$4,000 +$1,000" in words
    assert "$1,000 \u2013" in words
    assert "$0 \u2013" in words


def test_accounts_with_different_days(connection: sqlite3.Connection) -> None:
    """Each account then names its own day."""
    first = add_brokerage(connection)
    second = add_brokerage(connection, "K Roth")
    save_day(connection, first, "2026-12-25", 500_000, FUNDS)
    save_day(connection, second, "2026-12-20", 400_000, FUNDS[:1])

    words = words_in(draw(module.VISUAL, connection, EVER, HOLDINGS))

    assert words.startswith("Value Since bought K Brokerage On Dec 25, 2026")
    assert "K Roth On Dec 20, 2026" in words


def test_dates_without_holdings(connection: sqlite3.Connection) -> None:
    """It says since when there are any."""
    account_id = add_brokerage(connection)
    never = words_in(draw(module.VISUAL, connection, EVER, HOLDINGS))
    save_day(connection, account_id, "2026-12-17", 500_000, FUNDS)
    earlier = (datetime.date(2026, 1, 1), datetime.date(2026, 6, 30))
    before = words_in(draw(module.VISUAL, connection, earlier, HOLDINGS))
    after = words_in(draw(module.VISUAL, connection, (TODAY, TODAY), HOLDINGS))

    assert never == module.NO_HOLDINGS_YET_TEXT
    assert before == "No holdings were saved before Dec 17, 2026."
    assert after == module.NO_HOLDINGS_TEXT


@pytest.mark.parametrize(
    ("stored", "words"),
    [
        (3_000_000_000, "30 shares"),
        (100_000_000, "1 share"),
        (218_450_000_000, "2,184.5 shares"),
        (1, "0.00000001 shares"),
        (-250_000_000, "\u22122.5 shares"),
    ],
)
def test_shares_without_needless_zeros(stored: int, words: str) -> None:
    """Shares are whole hundred-millionths, never floats."""
    assert module.shares_words(stored) == words


# --- Dividends --------------------


def test_dividends_per_month(connection: sqlite3.Connection) -> None:
    """One bar in March. The account has files but no balance yet, and still a color."""
    account_id = add_brokerage(connection)
    load_file(connection, account_id, ROWS, runs_through="2026-12-24")

    drawn = draw(module.VISUAL, connection, YEAR, DIVIDENDS)
    [bars] = figure_in(drawn).data

    assert [day.isoformat() for day in bars.x][2] == "2026-03-01"
    assert bars.xperiod == "M1"
    assert [str(one) for one in bars.y if one is not None] == ["45.01"]
    assert bars.hovertext[2] == "K Brokerage, March 2026: $45.01"
    assert bars.meta["account_id"] == account_id
    assert "Known up to Dec 24, from your Schwab files." in words_in(drawn)


def test_a_long_time_is_shown_by_year(connection: sqlite3.Connection) -> None:
    """Above 60 months, and it says so."""
    account_id = add_brokerage(connection)
    old = [("2020-01-02", "Cash Dividend", "AAA1", "", "$10.00")]
    load_file(connection, account_id, old, runs_through="2026-12-24")

    drawn = draw(module.VISUAL, connection, EVER, DIVIDENDS)

    [bars] = figure_in(drawn).data
    assert bars.x[0] == datetime.date(2020, 1, 1)
    assert bars.xperiod == "M12"
    assert bars.hovertext[0] == "K Brokerage, 2020: $10.00"
    assert module.BY_YEAR_WORDS in words_in(drawn)


def test_no_dividends_and_no_file(connection: sqlite3.Connection) -> None:
    """Two different reasons, two sentences."""
    account_id = add_brokerage(connection)
    without = words_in(draw(module.VISUAL, connection, YEAR, DIVIDENDS))
    load_file(connection, account_id, ROWS[:1], runs_through="2026-12-24")
    none = words_in(draw(module.VISUAL, connection, YEAR, DIVIDENDS))

    assert without == module.NO_ROWS_TEXT
    assert none.startswith(module.NO_DIVIDENDS_TEXT)


def test_missing_days_are_named(connection: sqlite3.Connection) -> None:
    """Days between two files that neither of them has."""
    account_id = add_brokerage(connection)
    first = [("2026-01-02", "Cash Dividend", "AAA1", "", "$1.00")]
    second = [("2026-03-21", "Cash Dividend", "AAA1", "", "$1.00")]
    load_file(connection, account_id, first, "2026-03-10", "2026-03-03")
    load_file(connection, account_id, second, runs_through="2026-12-24")

    words = words_in(draw(module.VISUAL, connection, YEAR, DIVIDENDS))

    assert "Not in your files: Mar 4 to Mar 20." in words


# --- Added by year --------------------


def test_added_by_year(connection: sqlite3.Connection) -> None:
    """Added above the line, taken out below it, and never one minus the other."""
    account_id = add_brokerage(connection)
    load_file(connection, account_id, ROWS, runs_through="2026-12-24")

    added, taken_out = figure_in(draw(module.VISUAL, connection, EVER, ADDED)).data

    assert list(added.x) == ["2025<br>from Nov 20", "2026<br>until Dec 24"]
    assert [str(one) for one in added.y if one is not None] == ["8000.00"]
    assert [str(one) for one in taken_out.y if one is not None] == ["-500.00"]
    assert list(taken_out.text) == ["", "\u2212$500"]
    assert taken_out.hovertext[1] == "K Brokerage, 2026, taken out: $500.00"
    assert added.marker.color != taken_out.marker.color


def test_no_money_added(connection: sqlite3.Connection) -> None:
    """A sentence instead of an empty chart."""
    account_id = add_brokerage(connection)
    load_file(connection, account_id, ROWS[1:2], runs_through="2026-12-24")

    words = words_in(draw(module.VISUAL, connection, YEAR, ADDED))

    assert words.startswith(module.NO_MONEY_TEXT)


def test_the_words_of_a_part_year() -> None:
    """The days stand below the year."""
    first, last = datetime.date(2026, 2, 3), datetime.date(2026, 11, 16)
    assert year_label(2026, None) == "2026"
    assert year_label(2026, PartYear(first, last)) == "2026<br>Feb 3 to Nov 16"
    assert year_label(2026, PartYear(first, None)) == "2026<br>from Feb 3"


def test_an_account_whose_files_start_later_is_named(
    connection: sqlite3.Connection,
) -> None:
    """The words under the year speak for all accounts, so this one needs its own."""
    first = add_brokerage(connection)
    second = add_brokerage(connection, "K Roth")
    load_file(connection, first, ROWS, runs_through="2026-12-24")
    load_file(connection, second, ROWS[2:], runs_through="2026-12-24")

    words = words_in(draw(module.VISUAL, connection, EVER, ADDED))

    assert "K Roth: in your files from Apr 1." in words
    assert "K Brokerage: in your files from" not in words


def test_everything_sold_and_a_holding_in_another_currency(
    connection: sqlite3.Connection,
) -> None:
    """Neither account vanishes without a word."""
    sold = add_brokerage(connection)
    save_day(connection, sold, "2026-12-24", 500_000, [])
    foreign = add_brokerage(connection, "K Roth")
    save_day(connection, foreign, "2026-12-24", 9, FUNDS, fund_currency="EUR")

    words = words_in(draw(module.VISUAL, connection, EVER, HOLDINGS))

    assert "K Brokerage No holdings on this day." in words
    assert "Without K Roth (a holding is in another currency)." in words
