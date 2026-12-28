"""Tests for the keyboard shortcuts in a real browser.

A key press goes through the browser's own code (`app/assets/shortcuts.js`), so it can
only be checked in a browser. Every test looks at the database as well as at the screen:
a shortcut that acts when it must not would file a row unseen.

The app and most helpers are those of `test_app_review_browser.py`. Each test ends with
Undo or with nothing stored, so the order does not matter.
"""

import threading
from collections.abc import Callable, Iterator

import pytest
from page_waits import KEYS_ACT_AGAIN_MS, wait_until, wait_until_still
from test_app_review_browser import (
    OVERFLOW,
    OpenApp,
    database_as_text,
    go_to_shop,
    linked,
    open_cards,
    playwright_api,
    sample_app,
    settle,
    shop,
    stored_choices,
    type_a_category,
    undo_on_card,
    wait_for_message,
    waiting,
)

from app.components import review_actions
from finance import db, settings, shortcuts

# These tests drive Chrome. Side by side, one worker runs them all with one browser:
# a Chrome for every worker would keep the whole computer busy.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("shortcuts")]

ACCEPT_BUTTON = ".fern-review-card-accept"
# The longest a save waits for its test.
LONGEST_SAVE_SECONDS = 15


@pytest.fixture(scope="module")
def app(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[OpenApp]:
    """One app and one browser for every test in this file."""
    with sample_app(dash_app, tmp_path_factory.mktemp("shortcuts")) as running:
        yield running


@pytest.fixture(autouse=True)
def usual_keys(app: OpenApp) -> Iterator[None]:
    """Give every test the usual keys, switched on, and no delayed rows."""
    yield
    with_database(app, shortcuts.reset_keys)
    with_database(app, lambda connection: settings.set_shortcuts_on(connection, True))
    app.page.evaluate("window.sessionStorage.clear()")


def with_database(app: OpenApp, change: Callable) -> object:
    """Call a function with a connection to the sample's database."""
    connection = db.connect(app.database)
    try:
        return change(connection)
    finally:
        connection.close()


def press(page: object, key: str, text: str) -> None:
    """Press a key once and wait for the message it must bring."""
    page.keyboard.press(key)
    wait_for_message(page, text)
    let_it_finish(page)


def let_it_finish(page: object) -> None:
    """Wait until whatever a press did is sent, saved and drawn, and keys act again."""
    wait_until_still(page, KEYS_ACT_AGAIN_MS)


def nothing_happens(app: OpenApp, *keys: str) -> None:
    """Press keys and check that neither the database nor the card changes."""
    page = app.page
    before = (database_as_text(app), shop(page), page.url)
    for key in keys:
        page.keyboard.press(key)
        let_it_finish(page)
    assert (database_as_text(app), shop(page), page.url) == before


def hold(page: object, key: str, times: int = 25) -> None:
    """Hold a key down: the browser then reports it again and again."""
    for _ in range(times):
        page.keyboard.down(key)
        page.wait_for_timeout(40)
    page.keyboard.up(key)


def hold_past_the_next_card(page: object, key: str) -> None:
    """Hold a key until its card is decided, and for a second after that."""
    first = shop(page)

    def is_next_card() -> bool:
        """Press on, and look whether another shop is on the card."""
        page.keyboard.down(key)
        return shop(page) != first

    wait_until(page, is_next_card)
    hold(page, key)


def slow_choice(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Make every choice wait until the test sets the event this gives."""
    real, may_finish = review_actions.choose, threading.Event()

    def slow(*arguments: object, **named: object) -> object:
        """Wait, then save as always."""
        may_finish.wait(LONGEST_SAVE_SECONDS)
        return real(*arguments, **named)

    monkeypatch.setattr(review_actions, "choose", slow)
    return may_finish


# --- Each key ---------------------------------------------------------------------


def test_each_key_does_what_its_button_does(app: OpenApp) -> None:
    """Check: without touching the mouse."""
    page = open_cards(app)
    before, count, first = stored_choices(app), waiting(app), shop(page)
    assert page.locator(ACCEPT_BUTTON).get_attribute("title") == "Shortcut: Enter"
    press(page, "Enter", "saved as")
    assert waiting(app) == count - 1 and shop(page) != first
    press(page, "u", "Undone.")
    assert (stored_choices(app), shop(page)) == (before, first)
    everything = database_as_text(app)
    press(page, "ArrowRight", f"{first} delayed.")
    assert shop(page) != first and database_as_text(app) == everything
    press(page, "Shift+U", "Undone.")
    assert (database_as_text(app), shop(page)) == (everything, first)


def test_five_cards_without_the_mouse(app: OpenApp) -> None:
    """Check: the focus always comes back to the card."""
    page = open_cards(app)
    before, count = stored_choices(app), waiting(app)
    decided = 0
    while decided < 5:
        if page.locator(ACCEPT_BUTTON).count():
            press(page, "Enter", "saved as")
            decided += 1
        else:
            press(page, "ArrowRight", "delayed.")
        assert page.evaluate(
            "document.activeElement.classList.contains('fern-review-card')"
        )
    assert waiting(app) == count - 5
    # Only the last choice can be taken back; the others are put back by hand.
    press(page, "u", "Undone.")
    put_back(app, before)


def put_back(app: OpenApp, before: list[tuple]) -> None:
    """Remove the hand choices a test made on rows that had none."""
    known = {row[0] for row in before}

    def remove(connection: object) -> None:
        """Delete each new choice."""
        for row in stored_choices(app):
            if row[0] not in known:
                connection.execute(
                    "DELETE FROM overrides WHERE transaction_id = ?", (row[0],)
                )

    with_database(app, remove)
    assert stored_choices(app) == before


def test_enter_on_refunds_only_opens_the_window(app: OpenApp) -> None:
    """Check: one press, and Enter held for a second."""
    page = open_cards(app, "?show=refunds&view=cards")
    before, first = database_as_text(app), shop(page)
    links = linked(app)
    for press_enter in (
        lambda: page.keyboard.press("Enter"),
        lambda: hold(page, "Enter"),
    ):
        press_enter()
        page.wait_for_selector("#review-cards-refund-window", state="visible")
        playwright_api.expect(page.locator("#review-cards-refund-link")).to_be_enabled()
        let_it_finish(page)
        # No button has the focus, so another Enter links nothing either.
        assert page.evaluate("document.activeElement.tagName") != "BUTTON"
        hold(page, "Enter")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("u")
        let_it_finish(page)
        assert page.locator("#review-cards-refund-window").is_visible()
        page.locator("#review-cards-refund-cancel").click()
        page.wait_for_selector("#review-cards-refund-window", state="hidden")
        let_it_finish(page)
        page.evaluate("document.activeElement.blur()")
    assert (linked(app), database_as_text(app), shop(page)) == (links, before, first)


# --- Settings: a changed key, and the switch -----------------------------------------


def open_settings(app: OpenApp, width: int = 1440) -> object:
    """Load the Settings page and give it."""
    page = app.page
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{app.address}/settings")
    page.wait_for_selector("[data-shortcut-action]")
    settle(page)
    return page


def key_button(page: object, action: str) -> object:
    """Find the button of one action on Settings."""
    return page.locator(f'[data-shortcut-action="{action}"]')


def says(page: object, text: str) -> None:
    """Wait until the card's message holds this text."""
    playwright_api.expect(page.locator("#settings-shortcuts-message")).to_contain_text(
        text
    )


def test_a_changed_key_and_reset(app: OpenApp) -> None:
    """Check: set on Settings, used and named in Review Mode."""
    page = open_settings(app)
    button = key_button(page, shortcuts.ACCEPT)
    button.click()
    assert button.inner_text() == "Press a key"
    # Shift alone is not the answer yet.
    page.keyboard.press("Shift")
    assert button.inner_text() == "Press a key"
    page.keyboard.press("Space")
    says(page, "Saved.")
    playwright_api.expect(key_button(page, shortcuts.ACCEPT)).to_have_text(
        "Space", use_inner_text=True
    )

    page = open_cards(app)
    before, first = stored_choices(app), shop(page)
    assert page.locator(ACCEPT_BUTTON).get_attribute("title") == "Shortcut: Space"
    nothing_happens(app, "Enter")
    press(page, "Space", "saved as")
    assert page.evaluate("window.scrollY") == 0
    press(page, "u", "Undone.")
    assert (stored_choices(app), shop(page)) == (before, first)

    page = open_settings(app)
    page.locator("#settings-shortcuts-reset").click()
    says(page, "The usual keys are back.")
    playwright_api.expect(key_button(page, shortcuts.ACCEPT)).to_have_text(
        "Enter", use_inner_text=True
    )
    page = open_cards(app)
    press(page, "Enter", "saved as")
    press(page, "u", "Undone.")
    assert stored_choices(app) == before


def test_refused_keys_and_a_click_elsewhere(app: OpenApp) -> None:
    """Check: the edge cases; the old key stays."""
    page = open_settings(app)
    keys = {
        "u": "U is already used for: Take back the last choice.",
        "Tab": "Tab and Esc are needed for moving around.",
        "Escape": "Tab and Esc are needed for moving around.",
        "Control+k": "Choose a key without Cmd, Ctrl or Alt.",
    }
    for key, answer in keys.items():
        key_button(page, shortcuts.ACCEPT).click()
        page.keyboard.press(key)
        says(page, answer)
        assert key_button(page, shortcuts.ACCEPT).inner_text() == "Enter"
    key_button(page, shortcuts.ACCEPT).click()
    page.locator("h1").first.click()
    assert key_button(page, shortcuts.ACCEPT).inner_text() == "Enter"
    page.keyboard.press("k")
    let_it_finish(page)
    assert with_database(app, shortcuts.read_keys)[shortcuts.ACCEPT] == "Enter"


def test_turned_off(app: OpenApp) -> None:
    """Check: no key acts and no hover text names one."""
    page = open_settings(app)
    page.locator("#settings-shortcuts-switch").click()
    says(page, "Saved.")
    playwright_api.expect(key_button(page, shortcuts.ACCEPT)).to_be_disabled()
    page = open_cards(app)
    assert page.locator("[data-shortcut]").count() == 0
    assert "Shortcut" not in page.content()
    nothing_happens(app, "Enter", "ArrowRight", "u")


def test_settings_never_scrolls_sideways(app: OpenApp) -> None:
    """Check: the new cards fit at 900 and 1440 px."""
    for width in (900, 1440):
        assert max(open_settings(app, width).evaluate(OVERFLOW)) <= 0, width


# --- Where the keys must do nothing ---------------------------------------------------


def test_nothing_while_typing_a_category(app: OpenApp) -> None:
    """Check: "u" is a letter there, and Enter belongs to the list."""
    page = open_cards(app)
    before, first = database_as_text(app), shop(page)
    type_a_category(page, "u")
    page.keyboard.press("ArrowRight")
    let_it_finish(page)
    assert (database_as_text(app), shop(page)) == (before, first)


def test_nothing_while_the_list_is_open(app: OpenApp) -> None:
    """Check: also when the focus has left the open list's search box."""
    page = open_cards(app)
    page.locator(".fern-review-card-pick .dash-dropdown").click()
    page.wait_for_selector(".dash-dropdown-search:focus")
    page.evaluate("document.activeElement.blur()")
    assert page.locator(".dash-dropdown-content").is_visible()
    nothing_happens(app, "ArrowRight", "u")


def test_nothing_while_the_categories_window_is_open(app: OpenApp) -> None:
    """Check: for "+ add another"."""
    page = open_cards(app)
    page.locator(".fern-review-card >> text=+ add another").click()
    page.wait_for_selector("#review-cards-categories-window", state="visible")
    let_it_finish(page)
    page.evaluate("document.activeElement.blur()")
    nothing_happens(app, "Enter", "ArrowRight", "u")
    assert page.locator("#review-cards-categories-window").is_visible()


def test_nothing_while_the_offer_window_is_open(app: OpenApp) -> None:
    """Check: for "file the rest", whose rows must be confirmed."""
    page = open_cards(app)
    before = stored_choices(app)
    for _ in range(2):
        go_to_shop(page, "TEA HARBOUR")
        type_a_category(page, "Eating")
        page.locator(".dash-dropdown-option").first.click()
        wait_for_message(page, "saved as Eating Out")
    page.locator("text=File the other 4 the same way?").click()
    page.wait_for_selector("#same-shop-window", state="visible")
    let_it_finish(page)
    nothing_happens(app, "Enter", "ArrowRight", "u")
    hold(page, "Enter")
    let_it_finish(page)
    assert page.locator("#same-shop-window").is_visible()
    assert len(stored_choices(app)) == len(before) + 2
    put_back(app, before)


def test_a_held_key_decides_one_card(app: OpenApp) -> None:
    """Check: also on a button that has the focus."""
    page = open_cards(app)
    before, count = stored_choices(app), waiting(app)
    hold_past_the_next_card(page, "Enter")
    wait_for_message(page, "saved as")
    let_it_finish(page)
    assert waiting(app) == count - 1
    undo_on_card(page)

    page.locator(ACCEPT_BUTTON).focus()
    hold_past_the_next_card(page, "Enter")
    wait_for_message(page, "saved as")
    let_it_finish(page)
    assert waiting(app) == count - 1
    undo_on_card(page)
    assert stored_choices(app) == before


@pytest.mark.parametrize("start", ["key", "mouse"])
def test_nothing_while_a_choice_is_being_saved(
    app: OpenApp, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    """Check: with a slow save, begun by key and by mouse."""
    page = open_cards(app)
    before, count = stored_choices(app), waiting(app)
    may_finish = slow_choice(monkeypatch)
    if start == "key":
        page.keyboard.press("Enter")
    else:
        page.locator(ACCEPT_BUTTON).click()
    for key in ("Enter", "ArrowRight", "u", "Enter"):
        page.keyboard.press(key)
        page.wait_for_timeout(150)
    may_finish.set()
    wait_for_message(page, "saved as")
    let_it_finish(page)
    assert waiting(app) == count - 1
    assert "saved as" in page.locator(".fern-review-card-message").inner_text()
    undo_on_card(page)
    assert stored_choices(app) == before


def test_nothing_with_cmd_ctrl_or_alt(app: OpenApp) -> None:
    """Check: Cmd and the arrow is the browser's own Forward."""
    open_cards(app)
    keys = [f"{held}+{key}" for held in ("Meta", "Control", "Alt") for key in
            ("Enter", "ArrowRight", "u")]  # fmt: skip
    nothing_happens(app, *keys)


def test_nothing_without_a_suggestion_or_a_last_choice(app: OpenApp) -> None:
    """Check: for Enter and U."""
    page = open_cards(app)
    nothing_happens(app, "u")
    for _ in range(60):
        if not page.locator(ACCEPT_BUTTON).count():
            break
        press(page, "ArrowRight", "delayed.")
    assert not page.locator(ACCEPT_BUTTON).count()
    nothing_happens(app, "Enter")


def test_nothing_on_all_done(app: OpenApp) -> None:
    """Check: on a page with no card left."""
    page = open_cards(app, "?show=money-in&view=cards")
    before = stored_choices(app)
    while page.locator(".fern-review-card").count():
        type_a_category(page, "Groc")
        left = page.locator(".fern-dup-top").inner_text()
        page.locator(".dash-dropdown-option").first.click()
        page.wait_for_function(
            "(old) => document.querySelector('.fern-dup-top').innerText !== old",
            arg=left,
        )
        settle(page)
    everything = database_as_text(app)
    for key in ("Enter", "ArrowRight"):
        page.keyboard.press(key)
        let_it_finish(page)
    assert "All done" in page.locator("#review-card").inner_text()
    assert database_as_text(app) == everything
    # The last choice can still be taken back.
    press(page, "u", "Undone.")
    put_back(app, before)


# --- And where they must work again ---------------------------------------------------


def test_the_keys_work_again_after_a_failed_save(
    app: OpenApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the edge case; the same card, and the next press saves."""
    page = open_cards(app)
    before, first = stored_choices(app), shop(page)

    def broken(*_arguments: object, **_named: object) -> None:
        """Stand in for a save that fails."""
        raise RuntimeError("invented failure")

    with monkeypatch.context() as patch:
        patch.setattr(review_actions, "choose", broken)
        with page.expect_response(lambda answer: answer.status == 500):
            page.keyboard.press("Enter")
        let_it_finish(page)
    assert (stored_choices(app), shop(page)) == (before, first)
    press(page, "Enter", "saved as")
    press(page, "u", "Undone.")
    assert stored_choices(app) == before


def test_a_button_reached_with_tab_keeps_its_enter(app: OpenApp) -> None:
    """Check: Enter on the focused Delay button delays and accepts nothing."""
    page = open_cards(app)
    before, first = stored_choices(app), shop(page)
    for _ in range(12):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.innerText") == "Delay":
            break
    assert page.evaluate("document.activeElement.innerText") == "Delay"
    press(page, "Enter", f"{first} delayed.")
    assert stored_choices(app) == before
