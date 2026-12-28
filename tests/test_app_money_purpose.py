"""Tests for the visual "What the money is for". All data is invented."""

import json
import sqlite3

import pytest
from drawn_visual import (
    draw,
    fix_today,
    headings_in,
    parts_of,
    pieces_of,
    with_class,
    words_in,
)
from investment_stand_in import add_brokerage, save_day, type_value

from app import theme
from app.components import split_window
from app.visuals import money_purpose as module
from finance import account_splits
from finance.money_purpose import (
    CURRENT_USE,
    METHOD_HOLDINGS,
    METHOD_PERCENTAGE,
    SAVINGS,
)

INDEX_FUND = ("AAA1", "Invented Index Fund", 400_000, 300_000)
BOND_FUND = ("BBB1", "Invented Bond Fund", 100_000, 90_000)
EMPTY_FUND = ("EEE1", "Invented Empty Fund", 0, 2_500)


@pytest.fixture(autouse=True)
def today(dash_app: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's today is Dec 25, 2026."""
    fix_today(monkeypatch, module)


def split(connection: sqlite3.Connection, account_id: int, percent: str) -> None:
    """Divide an account by one percentage."""
    account_splits.save_split(connection, account_id, METHOD_PERCENTAGE, percent, {})


def test_lines_that_hold_nothing_are_left_out(connection: sqlite3.Connection) -> None:
    """The three purposes always stand there, the "not yet" lines only when needed."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-25", 500_000, [INDEX_FUND, BOND_FUND])
    undivided = words_in(draw(module.VISUAL, connection))
    split(connection, account_id, "60")
    divided = words_in(draw(module.VISUAL, connection))

    assert "Total value $5,000" in undivided
    assert "Not divided yet $5,000" in undivided
    assert "Not marked yet" not in undivided
    assert "Current use Counts as available cash $2,000" in divided
    assert "Short-term savings $3,000 Long-term $0" in divided
    assert "Not divided yet" not in divided
    assert "60% savings, 40% current use \u00b7 Change" in divided


def test_unmarked_holdings_are_named_with_a_button(
    connection: sqlite3.Connection,
) -> None:
    """The note names what needs a mark, never a holding worth $0.00."""
    account_id = add_brokerage(connection)
    funds = [INDEX_FUND, BOND_FUND, EMPTY_FUND]
    save_day(connection, account_id, "2026-12-25", 520_000, funds)
    marks = {("symbol", "AAA1"): SAVINGS}
    account_splits.save_split(connection, account_id, METHOD_HOLDINGS, "", marks)

    drawn = draw(module.VISUAL, connection)

    assert (
        "Invented Bond Fund and Cash not listed are not marked yet. Mark it"
        in words_in(drawn)
    )
    assert "Invented Empty Fund" not in words_in(drawn)
    assert "By holding \u00b7 Change" in words_in(drawn)
    ids = [part.id for part in parts_of(drawn) if getattr(part, "id", None)]
    assert ids == [
        split_window.open_id("place", account_id, split_window.SPOT_CHANGE),
        split_window.open_id("place", account_id, split_window.SPOT_NOTE),
    ]


def test_a_fully_marked_account_has_no_note(connection: sqlite3.Connection) -> None:
    """One mark for each holding and nothing left over."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-25", 400_000, [INDEX_FUND])
    marks = {("symbol", "AAA1"): CURRENT_USE}
    account_splits.save_split(connection, account_id, METHOD_HOLDINGS, "", marks)

    drawn = draw(module.VISUAL, connection)

    assert with_class(drawn, theme.PURPOSE_NOTE_CLASS) == []
    assert "Current use Counts as available cash $4,000" in words_in(drawn)


def test_a_piece_per_account_that_can_be_selected(
    connection: sqlite3.Connection,
) -> None:
    """Two accounts in one line are two pieces, and each names its account."""
    first = add_brokerage(connection)
    second = add_brokerage(connection, "L Brokerage", "p2")
    save_day(connection, first, "2026-12-25", 100_001)
    save_day(connection, second, "2026-12-25", 300_000)
    split(connection, first, "0")
    split(connection, second, "0")

    drawn = draw(module.VISUAL, connection)
    pieces = with_class(drawn, theme.HELD_PIECE_CLASS)

    assert [piece.title for piece in pieces] == [
        "K Brokerage: $1,000.01",
        "L Brokerage: $3,000.00",
    ]
    parts = [
        json.loads(piece.to_plotly_json()["props"]["data-part"]) for piece in pieces
    ]
    assert [part["account_id"] for part in parts] == [first, second]
    assert len({piece.style["backgroundColor"] for piece in pieces}) == 2


def test_owner_headings_only_with_two_owners(connection: sqlite3.Connection) -> None:
    """With one person nobody has to be named."""
    first = add_brokerage(connection)
    save_day(connection, first, "2026-12-25", 100_000)
    alone = headings_in(draw(module.VISUAL, connection))
    second = add_brokerage(connection, "L Brokerage", "p2")
    save_day(connection, second, "2026-12-25", 300_000)

    assert alone == []
    assert headings_in(draw(module.VISUAL, connection)) == ["Kira", "Lennox"]


def test_stars_and_typed_values(connection: sqlite3.Connection) -> None:
    """An unproven sign is marked wherever it counts; a typed value is hatched."""
    first = add_brokerage(connection)
    save_day(connection, first, "2026-12-25", -5_000)
    second = add_brokerage(connection, "K Roth", is_long_term=True)
    type_value(connection, second, "2026-12-25", 700_000)

    drawn = draw(module.VISUAL, connection)
    words = words_in(drawn)

    assert "Total value $6,950*" in words
    assert "Long-term $7,000" in words and "$7,000*" not in words
    assert "Not divided yet \u2212$50*" in words
    assert module.TYPED_WORDS in words
    [piece] = with_class(drawn, theme.HATCHED_CLASS)
    assert piece.title == "K Roth: $7,000.00"


def test_long_term_has_no_change_button(connection: sqlite3.Connection) -> None:
    """Money meant for later is not divided."""
    account_id = add_brokerage(connection, is_long_term=True)
    save_day(connection, account_id, "2026-12-25", 100_000)

    drawn = draw(module.VISUAL, connection)

    assert with_class(drawn, theme.PURPOSE_CHANGE_CLASS) == []


def test_an_old_balance_says_so(connection: sqlite3.Connection) -> None:
    """After a gap, the day stands beside the account."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-10", 100_000)

    assert "as of Dec 10" in words_in(draw(module.VISUAL, connection))


def test_no_value_and_no_rate_are_named(connection: sqlite3.Connection) -> None:
    """Accounts that cannot be shown are named, with or without others."""
    add_brokerage(connection)
    alone = words_in(draw(module.VISUAL, connection))
    euro = add_brokerage(connection, "L Depot", "p2", currency="EUR")
    save_day(connection, euro, "2026-12-25", 100_000, currency="EUR")
    both = list(pieces_of(draw(module.VISUAL, connection)))

    assert alone == "No value yet: K Brokerage"
    assert both == [
        "No value yet: K Brokerage",
        "Without L Depot (no exchange rate).",
    ]


def test_no_account_draws_nothing(connection: sqlite3.Connection) -> None:
    """The frame then writes the visual's own sentence."""
    assert draw(module.VISUAL, connection) is None
    assert module.VISUAL.can_show(connection) is False
