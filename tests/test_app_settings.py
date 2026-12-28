"""Tests for the Settings page: its cards, warning and callbacks (invented data only).

A callback is an ordinary function, so the tests call it directly with what Dash
would pass; no browser is needed.
"""

import datetime
import json
import sqlite3
from collections.abc import Iterator

import dash
import household
import pytest
from conftest import seed_test_categories

from app import theme
from app.components import review_actions, review_view, settings_view
from app.components.settings_view import MONTHLY_DEFAULT, REFUNDS, component_id
from app.database import open_connection
from finance import (
    categories,
    change_preview,
    db,
    people,
    records,
    review_queue,
    same_shop,
    settings,
    shortcuts,
)

STARTING_REFUNDS = "Refunds & Rewards"
STARTING_DEFAULT = "uncategorized"
SAVE_REFUNDS = component_id(settings_view.SAVE_TYPE, REFUNDS)
SAVE_DEFAULT = component_id(settings_view.SAVE_TYPE, MONTHLY_DEFAULT)
CONFIRM_REFUNDS = component_id(settings_view.CONFIRM_TYPE, REFUNDS)
CONFIRM_DEFAULT = component_id(settings_view.CONFIRM_TYPE, MONTHLY_DEFAULT)


@pytest.fixture
def settings_page(data_page: object) -> Iterator[object]:
    """The Settings page module, on its own database with two rows that can move."""
    import sys

    with open_connection() as connection:
        seed_test_categories(connection)
        account = records.add_account(
            connection, "Checking", "Test Bank", "p1", "USD", account_type="checking"
        )
        money_in = records.add_transaction(
            connection, account, datetime.date(2026, 3, 2), 34001, "USD", "BONUS"
        )
        records.set_override(connection, money_in, category="gifts")
        monthly = records.add_transaction(
            connection, account, datetime.date(2026, 5, 9), -1307, "USD", "STREAMING"
        )
        connection.execute(
            "INSERT INTO monthly_charges VALUES (?, 'STREAMING', 1307, 'USD', 3)",
            (monthly,),
        )
    yield sys.modules[dash.page_registry["pages.settings"]["module"]]


def stored() -> settings.Settings:
    """Helper: both settings as they are in the page's database."""
    with open_connection() as connection:
        return settings.read_settings(connection)


def walk(component: object) -> list:
    """Helper: a component and everything inside it."""
    parts = [component]
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str):
        return parts
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        parts.extend(walk(child))
    return parts


def part_with_id(component: object, component_type: str, setting: str) -> object:
    """Helper: the one part of a page or warning with this id."""
    wanted = component_id(component_type, setting)
    [found] = [part for part in walk(component) if getattr(part, "id", None) == wanted]
    return found


def lines_of(warning: object) -> list[str]:
    """Helper: the sentences of a warning."""
    return [part.children for part in walk(warning) if type(part).__name__ == "P"]


# --- The page ---------------------------------------------------------------------


def test_the_page_holds_exactly_six_cards(settings_page: object) -> None:
    """Check: with the stored choices chosen."""
    page = settings_page.layout()

    cards = [
        part
        for part in walk(page)
        if getattr(part, "className", None) == theme.CARD_CLASS
    ]
    # The first one is the People card, the second one the starting day.
    assert len(cards) == 6
    refunds = part_with_id(page, settings_view.CHOICE_TYPE, REFUNDS)
    default = part_with_id(page, settings_view.CHOICE_TYPE, MONTHLY_DEFAULT)
    assert (refunds.multi, refunds.value) == (True, [STARTING_REFUNDS])
    assert (default.clearable, default.value) == (False, STARTING_DEFAULT)


def test_a_stored_name_that_is_not_listed_is_offered_and_marked() -> None:
    """Check: the first edge case; listed names carry no mark."""
    options = settings_view.choice_options(["food", "misc"], ["misc", "Old name"])

    assert options == [
        {"label": "food", "value": "food"},
        {"label": "misc", "value": "misc"},
        {"label": "Old name (not in your list yet)", "value": "Old name"},
    ]


def test_uncategorized_is_offered_first_and_transfer_never(
    settings_page: object,
) -> None:
    """Check: the monthly card, whatever is stored; the refund card lacks both."""
    page = settings_page.layout()
    offered = part_with_id(page, settings_view.CHOICE_TYPE, MONTHLY_DEFAULT).options
    assert offered[0] == {"label": "Uncategorized", "value": "uncategorized"}
    values = [option["value"] for option in offered]
    assert values.count("uncategorized") == 1
    assert "transfer" not in values
    assert "misc" in values

    refunds = part_with_id(page, settings_view.CHOICE_TYPE, REFUNDS).options
    assert not {"uncategorized", "transfer"} & {each["value"] for each in refunds}

    # Another stored value: still first, and an unlisted one stays marked.
    options = settings_view.monthly_default_options(["food"], "Old name")
    assert [option["label"] for option in options] == [
        "Uncategorized",
        "food",
        "Old name (not in your list yet)",
    ]


# --- Save, Confirm, Cancel --------------------------------------------------------


def test_saving_an_untouched_choice_says_so(settings_page: object) -> None:
    """Check: on both cards."""
    for choice, button in (
        ([STARTING_REFUNDS], SAVE_REFUNDS),
        (STARTING_DEFAULT, SAVE_DEFAULT),
    ):
        message = settings_page.save_choice(1, choice, button)
        assert message.children == settings_view.NOTHING_TO_SAVE_MESSAGE


def test_a_change_that_moves_nothing_is_saved_at_once(settings_page: object) -> None:
    """Check: no row is filed under "misc", so there is nothing to ask."""
    message = settings_page.save_choice(1, ["misc", STARTING_REFUNDS], SAVE_REFUNDS)

    assert message.children == settings_view.SAVED_MESSAGE
    assert stored().refund_categories == ("misc", STARTING_REFUNDS)


def test_a_refund_change_warns_first_and_saves_on_confirm(
    settings_page: object,
) -> None:
    """Check: the words and the amounts."""
    choice = [STARTING_REFUNDS, "gifts"]

    warning = settings_page.save_choice(1, choice, SAVE_REFUNDS)

    assert lines_of(warning) == [
        "This changes past figures: 1 transaction, Mar 2026.",
        "Income goes down by 340.01 USD and spending goes down by 340.01 USD.",
        "What you kept stays the same.",
    ]
    assert stored().refund_categories == (STARTING_REFUNDS,)

    held = part_with_id(warning, settings_view.WARNED_CHOICE_TYPE, REFUNDS).value
    message = settings_page.confirm_choice(1, held, CONFIRM_REFUNDS)

    assert message.children == settings_view.SAVED_MESSAGE
    assert stored().refund_categories == ("gifts", STARTING_REFUNDS)


def test_a_default_change_warns_with_the_moved_amount(settings_page: object) -> None:
    """Check: for the monthly default, then Confirm."""
    warning = settings_page.save_choice(1, "utilities", SAVE_DEFAULT)

    assert lines_of(warning) == [
        "This changes past figures: 1 transaction, May 2026.",
        "13.07 USD moves from Uncategorized to utilities.",
        "These charges still wait on Review.",
    ]
    assert stored().monthly_default == STARTING_DEFAULT
    held = part_with_id(warning, settings_view.WARNED_CHOICE_TYPE, MONTHLY_DEFAULT)
    settings_page.confirm_choice(1, held.value, CONFIRM_DEFAULT)
    assert stored().monthly_default == "utilities"


def test_cancel_stores_nothing_and_shows_the_stored_choice(
    settings_page: object,
) -> None:
    """Check: cancel stores nothing and shows the stored choice."""
    settings_page.save_choice(1, ["gifts"], SAVE_REFUNDS)

    message, value = settings_page.cancel_choice(
        1, component_id(settings_view.CANCEL_TYPE, REFUNDS)
    )

    assert message is None
    assert value == [STARTING_REFUNDS]
    assert stored().refund_categories == (STARTING_REFUNDS,)


def test_changing_the_choice_takes_the_warning_away(settings_page: object) -> None:
    """Check: a warning about another choice would mislead."""
    assert settings_page.clear_message(["gifts"]) is None


def test_giving_up_an_unlisted_name_says_how_to_get_it_back(
    settings_page: object,
) -> None:
    """Check: a stored name that is not listed here could not be re-chosen."""
    with open_connection() as connection:
        connection.execute("UPDATE app_settings SET value = 'Old name'")
    warning = settings_page.save_choice(1, "utilities", SAVE_DEFAULT)
    assert settings_view.given_up_line("Old name") in lines_of(warning)

    with open_connection() as connection:
        categories.add_category(connection, "Old name", "Test other")
    warning = settings_page.save_choice(1, "utilities", SAVE_DEFAULT)
    assert settings_view.given_up_line("Old name") not in lines_of(warning)


def test_giving_up_an_unlisted_refund_category_says_so_too(
    settings_page: object,
) -> None:
    """Check: the same line on the refund card, beside the amounts that move."""
    warning = settings_page.save_choice(1, ["gifts"], SAVE_REFUNDS)
    assert settings_view.given_up_line(STARTING_REFUNDS) in lines_of(warning)


def test_newly_drawn_buttons_do_nothing(settings_page: object) -> None:
    """Check: Dash also calls these when the buttons appear, with no click yet."""
    held = json.dumps(["gifts"])
    unchanged = dash.no_update

    assert settings_page.save_choice(None, ["gifts"], SAVE_REFUNDS) is unchanged
    assert settings_page.confirm_choice(None, held, CONFIRM_REFUNDS) is unchanged
    assert settings_page.cancel_choice(None, CONFIRM_REFUNDS) == (unchanged, unchanged)
    assert stored().refund_categories == (STARTING_REFUNDS,)


def test_an_emptied_list_may_arrive_as_none(settings_page: object) -> None:
    """Check: the refund list can be emptied, whichever way Dash says so."""
    settings_page.save_choice(1, None, SAVE_REFUNDS)
    assert stored().refund_categories == ()


# --- Refusals ---------------------------------------------------------------------


def test_a_category_deleted_meanwhile_is_refused(settings_page: object) -> None:
    """Check: the last edge case, at Save and between the warning and Confirm."""
    with open_connection() as connection:
        categories.delete_category(connection, "misc")

    refused = settings_page.save_choice(1, ["misc"], SAVE_REFUNDS)
    at_confirm = settings_page.confirm_choice(1, json.dumps("misc"), CONFIRM_DEFAULT)

    for message in (refused, at_confirm):
        assert message.color == theme.ERROR_COLOR
        assert "'misc' is not in the category list" in message.children
    assert stored() == settings.Settings((STARTING_REFUNDS,), STARTING_DEFAULT)


@pytest.mark.parametrize(
    ("code", "words"),
    [
        (sqlite3.SQLITE_BUSY, settings_view.BUSY_MESSAGE),
        (sqlite3.SQLITE_READONLY, settings_view.FAILED_MESSAGE),
    ],
)
def test_a_database_problem_gives_a_message_and_changes_nothing(
    settings_page: object, monkeypatch: pytest.MonkeyPatch, code: int, words: str
) -> None:
    """Check: "try again" only when a sync holds the lock; the page never crashes."""

    def locked(*_arguments: object) -> None:
        error = sqlite3.OperationalError("invented")
        error.sqlite_errorcode = code
        raise error

    monkeypatch.setattr(db, "write_transaction", locked)
    monkeypatch.setattr(change_preview, "_always_undone", locked)

    held = json.dumps(["gifts"])
    for message in (
        settings_page.save_choice(1, ["gifts"], SAVE_REFUNDS),
        settings_page.confirm_choice(1, held, CONFIRM_REFUNDS),
    ):
        assert message.children == words
    assert stored().refund_categories == (STARTING_REFUNDS,)


# --- Wording ----------------------------------------------------------------------


def test_the_warning_has_one_line_per_currency() -> None:
    """Check: euros and dollars apart, up and down, and a change that cancels out."""
    summary = change_preview.ChangeSummary(
        12,
        "2026-03",
        "2026-12",
        (
            change_preview.CurrencyChange("EUR", 1999, 1999, 0),
            change_preview.CurrencyChange("NZD", 0, 0, 0),
            change_preview.CurrencyChange("USD", -34000, -34000, 0),
        ),
    )

    assert settings_view.refund_warning_lines(summary) == [
        "This changes past figures: 12 transactions, Mar 2026 to Dec 2026.",
        "Income goes up by 19.99 EUR and spending goes up by 19.99 EUR.",
        "In NZD, total income and spending stay the same.",
        "Income goes down by 340.00 USD and spending goes down by 340.00 USD.",
        "What you kept stays the same.",
    ]


# --- Review, with the starting default --------------------------------------------


def test_accept_suggestion_leaves_an_undecided_monthly_charge_waiting(
    settings_page: object,
) -> None:
    """Check: "uncategorized" is never saved as a hand choice by the Accept button."""
    with open_connection() as connection:
        queue = review_queue.read_queue(connection, review_queue.SHOW_ALL, False)
        rows = review_view.grid_rows(queue)
        [monthly] = [row for row in rows if row["why"] == "Monthly charge"]

        outcome = review_actions.accept_ticked(connection, [monthly])

        assert outcome.text == "1 ticked row has no suggestion and stays."
        after = review_queue.read_queue(connection, review_queue.SHOW_ALL, False)
        rows_after = review_view.grid_rows(after)
        saved = connection.execute(
            "SELECT 1 FROM overrides WHERE category = 'uncategorized'"
        ).fetchone()
    assert rows_after == rows
    assert saved is None


# --- "Offer to file the rest the same way" --------------------------------------------


def test_the_offer_card(settings_page: object) -> None:
    """Check: on at first, and no line about shops without any."""
    page = settings_page.layout()
    [switch] = [
        part
        for part in walk(page)
        if getattr(part, "id", None) == settings_view.OFFER_SWITCH_ID
    ]
    assert switch.value is True
    assert not settings_view.can_show_shops_not_offered([])
    assert "Ask again" not in str(page)
    assert settings_view.MONTHLY_NOTE in str(page)

    assert "Saved." in str(settings_page.turn_offer(False))
    with open_connection() as connection:
        assert not settings.is_offering_same_shop(connection)
    assert "Saved." in str(settings_page.turn_offer(True))
    with open_connection() as connection:
        assert settings.is_offering_same_shop(connection)


def test_ask_again(settings_page: object) -> None:
    """Check: the shops are named, and one click forgets them all."""
    with open_connection() as connection:
        for shop in ("KUESTENMARKT", "BACKHAUS HAFEN"):
            same_shop.stop_offering(connection, shop)
    page = str(settings_page.layout())
    assert "Not asked for: BACKHAUS HAFEN, KUESTENMARKT." in page
    # The link was only just drawn, or is not there: nothing happens.
    for clicks in ([0], []):
        assert settings_page.ask_again(clicks) == (dash.no_update, dash.no_update)
    line, message = settings_page.ask_again([1])
    assert line == [] and "Saved." in str(message)
    with open_connection() as connection:
        assert same_shop.list_not_offered(connection) == []


def test_a_busy_database_is_reported_by_the_switch(
    settings_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a sync is writing; the message says that nothing was changed."""

    def busy(*_arguments: object) -> None:
        """Stand in for a save while another program writes."""
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(settings, "set_offering_same_shop", busy)
    assert "Nothing was changed" in str(settings_page.turn_offer(False))


# --- "Keyboard shortcuts" -------------------------------------------------------------


def press(page: object, action: str, key: str, with_modifier: bool = False) -> str:
    """Helper: what the browser sends after a key; gives the message."""
    answer = {"action": action, "key": key, "with_modifier": with_modifier}
    return lines_and_text(page.change_key(json.dumps({**answer, "number": 1})))[1]


def lines_and_text(result: tuple) -> tuple[object, str]:
    """Helper: a callback's answer, the message as text."""
    return result[0], str(result[1].children)


def key_names(lines: object) -> list[str]:
    """Helper: the keys as the card shows them."""
    return [
        part.children
        for part in walk(lines)
        if getattr(part, "className", None) == "fern-key-name"
    ]


def test_the_shortcuts_card(settings_page: object) -> None:
    """Check: the words and the usual keys."""
    page = settings_page.layout()
    text = str(page)
    for words in (
        "Keyboard shortcuts",
        "For Review Mode.",
        "Accept the suggestion",
        "Take back the last choice",
        "Press a key",
        "Reset to the usual keys",
    ):
        assert words in text
    assert key_names(page) == ["Enter", "→", "U"]


def test_change_a_key_and_reset(settings_page: object) -> None:
    """Check: each message."""
    assert "Saved." in press(settings_page, shortcuts.UNDO, "Z")
    assert key_names(settings_page.layout()) == ["Enter", "→", "Z"]
    for key, held, message in (
        ("z", False, "Z is already used for: Take back the last choice."),
        ("Tab", False, "Tab and Esc are needed for moving around."),
        ("k", True, "Choose a key without Cmd, Ctrl or Alt."),
        ("Dead", False, "This key cannot be used. Choose another one."),
    ):
        assert message in press(settings_page, shortcuts.ACCEPT, key, held)
    assert key_names(settings_page.layout()) == ["Enter", "→", "Z"]

    assert settings_page.reset_keys(None) == (dash.no_update, dash.no_update)
    lines, message = lines_and_text(settings_page.reset_keys(1))
    assert key_names(lines) == ["Enter", "→", "U"]
    assert "The usual keys are back." in message
    assert settings_page.change_key(None) == (dash.no_update, dash.no_update)


def test_the_shortcuts_switch(settings_page: object) -> None:
    """Check: off keeps the keys on the screen, grey and not to be changed."""
    press(settings_page, shortcuts.UNDO, "z")
    lines, message = lines_and_text(settings_page.turn_shortcuts(False))
    assert "Saved." in message and key_names(lines) == ["Enter", "→", "Z"]
    assert "fern-shortcuts-off" in lines.className
    buttons = [part for part in walk(lines) if type(part).__name__ == "Button"]
    assert len(buttons) == 3 and all(button.disabled for button in buttons)
    with open_connection() as connection:
        assert not settings.are_shortcuts_on(connection)
    lines, _message = lines_and_text(settings_page.turn_shortcuts(True))
    assert "fern-shortcuts-off" not in lines.className


def test_a_busy_database_is_reported_by_the_shortcuts(
    settings_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: every button of the card says that nothing was changed."""

    def busy(*_arguments: object) -> None:
        """Stand in for a save while another program writes."""
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(shortcuts, "change_key", busy)
    monkeypatch.setattr(shortcuts, "reset_keys", busy)
    monkeypatch.setattr(settings, "set_shortcuts_on", busy)
    assert "Nothing was changed" in press(settings_page, shortcuts.UNDO, "z")
    for result in (settings_page.reset_keys(1), settings_page.turn_shortcuts(False)):
        assert "Nothing was changed" in lines_and_text(result)[1]


# --- The starting day of "Who carried what" -----------------------------------------


def stored_day() -> datetime.date | None:
    """Helper: the starting day in the page's database."""
    with open_connection() as connection:
        return settings.read_starting_day(connection)


def test_the_starting_day_is_saved_and_cleared(settings_page: object) -> None:
    """Check: the sentence stands there only while no day is set."""
    page = settings_page.layout()
    note = settings_view.NO_STARTING_DAY_NOTE
    assert note in [getattr(part, "children", None) for part in walk(page)]

    message, words = settings_page.save_starting_day(1, None, "2026-01-01")
    assert (message.children, words) == (settings_view.SAVED_MESSAGE, "")
    assert stored_day() == datetime.date(2026, 1, 1)
    page = settings_page.layout()
    [box] = [
        part
        for part in walk(page)
        if getattr(part, "id", None) == settings_view.STARTING_DAY_ID
    ]
    assert box.value == "2026-01-01"

    _message, words, box_text = settings_page.clear_starting_day(1)
    assert (words, box_text) == (note, "")
    assert stored_day() is None


@pytest.mark.parametrize("text", ["2999-01-01", "03/04/2025", "", None])
def test_a_day_that_cannot_be_used_is_refused(settings_page, text) -> None:
    """Check: later than today, unreadable, or empty; the stored day stays."""
    settings_page.save_starting_day(1, None, "2026-01-01")
    message, words = settings_page.save_starting_day(2, None, text)
    assert message.color == theme.ERROR_COLOR
    assert words is dash.no_update
    assert stored_day() == datetime.date(2026, 1, 1)


def test_one_person_alone_has_no_starting_day() -> None:
    """Check: the card needs somebody to share with."""
    assert not settings_view.can_show_starting_day(household.of("Ana"))
    assert settings_view.can_show_starting_day(household.of("Ana", "Ben"))


@pytest.mark.parametrize("day", [None, datetime.date(2026, 1, 1)])
def test_a_stored_day_stays_while_one_person_does_not_see_it(
    settings_page: object, day: datetime.date | None
) -> None:
    """Check: with and without a stored day."""
    with open_connection() as connection:
        people.remove_person(connection, "p2")
        settings.set_starting_day(connection, day, datetime.date(2026, 6, 1))
    ids = [getattr(part, "id", None) for part in walk(settings_page.layout())]
    assert settings_view.STARTING_DAY_ID not in ids
    assert stored_day() == day
