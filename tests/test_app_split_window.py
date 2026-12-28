"""Tests for the window that divides an account, and its callbacks. All invented.

The callbacks are called directly, as Dash would call them. `dash.ctx` says what was
clicked and holds the switches with their ids, so the tests set it by hand.
"""

import types

import dash
import pytest
from dash.exceptions import PreventUpdate
from drawn_visual import parts_of, words_in
from investment_stand_in import add_brokerage, save_day

from app import database
from app.components import split_window as view
from app.components import split_window_callbacks as callbacks
from finance import account_splits
from finance.account_splits import BAD_PERCENT_TEXT, NOT_POSSIBLE_TEXT
from finance.money_purpose import (
    CASH_KEY,
    CURRENT_USE,
    METHOD_HOLDINGS,
    METHOD_PERCENTAGE,
    SAVINGS,
)

INDEX_KEY = ("symbol", "AAA1")
FUNDS = [("AAA1", "Invented Index Fund", 400_000, 300_000)]
KEYS = (INDEX_KEY, CASH_KEY)


@pytest.fixture
def brokerage(data_page: object) -> int:
    """An account with $4,000 in a fund and $1,000.01 of cash that is not listed."""
    with database.open_connection() as connection:
        account_id = add_brokerage(connection)
        save_day(connection, account_id, "2026-12-25", 500_001, FUNDS)
    return account_id


def switches(*ticked: list[str]) -> list[dict]:
    """The two switches as Dash lists them, with their ticked boxes."""
    return [
        {"id": view.mark_id(*key), "property": "value", "value": value}
        for key, value in zip(KEYS, ticked, strict=True)
    ]


def set_context(monkeypatch: pytest.MonkeyPatch, **values: object) -> None:
    """Set what Dash would tell a callback."""
    monkeypatch.setattr(dash, "ctx", types.SimpleNamespace(**values))


def press(monkeypatch: pytest.MonkeyPatch, account_id: int, value: int | None) -> tuple:
    """Press "Change" beside an account."""
    button = view.open_id("place", account_id, view.SPOT_CHANGE)
    set_context(monkeypatch, triggered_id=button, triggered=[{"value": value}])
    return callbacks.open_window([value])


def follow(
    monkeypatch: pytest.MonkeyPatch,
    account_id: int,
    method: str,
    percent: str,
    *ticked: list[str],
) -> tuple:
    """Change something in the window."""
    set_context(monkeypatch, inputs_list=[{}, {}, switches(*ticked)])
    return callbacks.follow_choices(method, percent, [], str(account_id))


def save(
    monkeypatch: pytest.MonkeyPatch,
    account: object,
    method: str,
    percent: str,
    *ticked: list[str],
) -> tuple:
    """Press Save with three visuals on the page; two of them are this one."""
    set_context(monkeypatch, states_list=[{}, {}, switches(*ticked)])
    keys = [view.VISUAL_KEY, "value-over-time", view.VISUAL_KEY]
    return callbacks.save(1, method, percent, [], str(account), [1, 1, None], keys)


def read_split(account_id: int) -> account_splits.SplitWindow:
    """Read what is stored."""
    with database.open_connection() as connection:
        return account_splits.read_window(connection, account_id)


def test_opening_fills_the_window(
    brokerage: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every holding has a line, and so has the cash that is not listed."""
    is_open, title, content, message = press(monkeypatch, brokerage, 1)

    assert (is_open, title, message) == (True, "Divide K Brokerage", None)
    words = words_in(content)
    assert "Invented Index Fund $4,000" in words
    assert "Cash not listed $1,000" in words
    assert view.ALWAYS_WORDS in words


def test_a_button_that_only_appeared_opens_nothing(
    brokerage: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dash also calls when the visual is drawn again."""
    with pytest.raises(PreventUpdate):
        press(monkeypatch, brokerage, None)


def test_an_account_that_cannot_be_divided_is_refused(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such as one that is gone."""
    is_open, _title, content, message = press(monkeypatch, 99, 1)

    assert (is_open, content) == (True, [])
    assert words_in(message) == NOT_POSSIBLE_TEXT


def test_the_totals_follow_the_marks(
    brokerage: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is stored by it, and a mark can be taken away again."""
    marks_hidden, percent_hidden, _rest, live = follow(
        monkeypatch, brokerage, METHOD_HOLDINGS, "", [SAVINGS], []
    )
    none = follow(monkeypatch, brokerage, METHOD_HOLDINGS, "", [], [])[3]
    everything = follow(
        monkeypatch, brokerage, METHOD_HOLDINGS, "", [SAVINGS], [CURRENT_USE]
    )[3]

    assert (marks_hidden, percent_hidden) == (False, True)
    assert words_in(live) == (
        "Cash not listed is not marked yet. Until you mark it, it is not available"
        " cash. Current use $0 Short-term savings $4,000 Not marked yet $1,000"
        " K Brokerage $5,000"
    )
    assert "are not marked yet. Until you mark them, they are not" in words_in(none)
    assert words_in(everything) == (
        "Current use $1,000 Short-term savings $4,000 K Brokerage $5,000"
    )
    assert all(line.purpose is None for line in read_split(brokerage).lines)


def test_the_totals_follow_the_percentage(
    brokerage: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rest is worked out; half typed text shows dashes and no message."""
    hidden_marks, hidden_percent, rest, live = follow(
        monkeypatch, brokerage, METHOD_PERCENTAGE, "60", [], []
    )
    _, _, no_rest, unknown = follow(
        monkeypatch, brokerage, METHOD_PERCENTAGE, "6x", [], []
    )

    assert (hidden_marks, hidden_percent, rest) == (True, False, "40")
    assert "Current use $2,000 Short-term savings $3,000" in words_in(live)
    assert no_rest == view.UNKNOWN
    assert words_in(unknown).startswith("Current use \u2013 Short-term savings \u2013")


def test_save_stores_and_draws_every_copy_again(
    brokerage: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only this visual is drawn again, and not a copy whose turn has not come."""
    is_open, message, turns = save(
        monkeypatch, brokerage, METHOD_HOLDINGS, "", [SAVINGS], []
    )

    assert (is_open, message) == (False, None)
    assert turns == [2, dash.no_update, dash.no_update]
    marks = {line.key: line.purpose for line in read_split(brokerage).lines}
    assert marks == {INDEX_KEY: SAVINGS, CASH_KEY: None}

    save(monkeypatch, brokerage, METHOD_HOLDINGS, "", [], [])
    assert all(line.purpose is None for line in read_split(brokerage).lines)


@pytest.mark.parametrize("typed", ["", "6x", "101", "-1", "33.3"])
def test_a_refused_percentage_stores_nothing(
    brokerage: int, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    """The window stays open and says what to type."""
    is_open, message, turns = save(
        monkeypatch, brokerage, METHOD_PERCENTAGE, typed, [], []
    )

    assert is_open is True
    assert words_in(message) == BAD_PERCENT_TEXT
    assert turns == [dash.no_update] * 3
    assert read_split(brokerage).savings_percent is None


def test_a_changed_account_number_is_refused(
    brokerage: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser could send anything."""
    is_open, message, _turns = save(monkeypatch, "x", METHOD_PERCENTAGE, "60", [], [])
    assert is_open is True
    assert words_in(message) == NOT_POSSIBLE_TEXT


def test_cancel_and_an_appearing_save_button(data_page: object) -> None:
    """Cancel only closes; Save waits for a real click."""
    assert callbacks.cancel(1) is False
    with pytest.raises(PreventUpdate):
        callbacks.save(None, "", "", [], "1", [], [])


def test_without_holdings_the_percentage_is_offered(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There is nothing to mark, and the window says so."""
    with database.open_connection() as connection:
        account_id = add_brokerage(connection)
        save_day(connection, account_id, "2026-12-25", 100_000, None)

    _, _, content, _ = press(monkeypatch, account_id, 1)

    assert view.NO_HOLDINGS_WORDS in words_in(content)


def test_another_currency_is_written_with_its_code() -> None:
    """The window shows the account's own currency."""
    assert view.amount_words(964_000, "EUR") == "9,640 EUR"
    assert view.amount_words(964_000, "USD") == "$9,640"


def test_the_window_starts_closed_and_empty() -> None:
    """Its contents only come with a click."""
    window = view.build()
    assert window.is_open is False
    [content] = [
        part for part in parts_of(window) if getattr(part, "id", "") == view.CONTENT_ID
    ]
    assert getattr(content, "children", None) is None
