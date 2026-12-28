"""Double clicks in the windows of the Review page, in a real browser.

A second click on Save finds the work done already. If the app answered it, that answer
("1 was decided meanwhile") would replace the first one, and with it the Undo button.
So the buttons are off while saving. Every save here waits until the second click has
been made. So the click falls into it, as it does for a person with a slow computer.
"""

import threading
from collections.abc import Iterator

import pytest
from page_waits import wait_until
from test_app_review_browser import (
    OpenApp,
    go_to_shop,
    message,
    open_cards,
    open_list,
    playwright_api,
    sample_app,
    settle,
    stored_choices,
    type_a_category,
    wait_for_message,
)

from app.components import review_actions

# These tests drive Chrome. Side by side, one worker runs them all with one browser:
# a Chrome for every worker would keep the whole computer busy.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("review_double_click")]

# The longest a save waits for its second click.
LONGEST_SAVE_SECONDS = 15
BETWEEN_CLICKS_MS = 120


@pytest.fixture(scope="module")
def app(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[OpenApp]:
    """One app and one browser for every test in this file."""
    with sample_app(dash_app, tmp_path_factory.mktemp("double")) as running:
        yield running


class SlowAction:
    """One action of the page that is not done before the test says so.

    Attributes:
        calls: How often the app was asked for it.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        """Put this in the place of an action in `review_actions`."""
        self.calls = 0
        self._real = getattr(review_actions, name)
        # An *event* is a flag that one thread waits for and another one sets.
        self._may_finish = threading.Event()
        monkeypatch.setattr(review_actions, name, self)

    def __call__(self, *arguments: object, **named: object) -> object:
        """Count, wait for the test, then do the real thing."""
        self.calls += 1
        self._may_finish.wait(LONGEST_SAVE_SECONDS)
        return self._real(*arguments, **named)

    def hold(self) -> None:
        """Let the next calls wait again."""
        self._may_finish.clear()

    def finish(self) -> None:
        """Let the waiting call, and any other, go on."""
        self._may_finish.set()


def click_twice(page: object, button: str, action: SlowAction) -> None:
    """Click the same spot twice, as an impatient hand does."""
    target = page.locator(button)
    playwright_api.expect(target).to_be_enabled()
    # This waits until the opening window stands still; then the spot is known.
    target.click(trial=True)
    box = target.bounding_box()
    spot = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    target.click()
    wait_until(page, lambda: action.calls > 0)
    page.wait_for_timeout(BETWEEN_CLICKS_MS)
    page.mouse.click(*spot)
    # A second click that got through would have been sent by now.
    page.wait_for_timeout(BETWEEN_CLICKS_MS)
    action.finish()


def undo_in_the_list(page: object) -> None:
    """Press Undo above the list, which must be there."""
    page.locator("#review-bulk-undo").click()
    page.wait_for_function(
        "() => document.querySelector('#review-bulk-done-text').innerText === 'Undone.'"
    )


@pytest.mark.parametrize("view", ["list", "cards"])
def test_link_twice(app: OpenApp, monkeypatch, view: str) -> None:
    """Check: Link in the refund window, on both looks of the page."""
    action = SlowAction(monkeypatch, "link_refund")
    if view == "list":
        page = open_list(app, query="?show=refunds")
        page.locator(".fern-purchase").first.click()
        click_twice(page, "#review-refund-link", action)
        page.wait_for_selector("#review-refund-window", state="hidden")
        settle(page)
        assert message(page).startswith("Linked to its purchase.")
        undo_in_the_list(page)
    else:
        page = open_cards(app, "?show=refunds&view=cards")
        page.locator(".fern-review-card-accept").click()
        click_twice(page, "#review-cards-refund-link", action)
        wait_for_message(page, "Linked to its purchase.")
        settle(page)
        page.locator(".fern-review-card-message >> text=Undo").click()
        wait_for_message(page, "Undone.")
    assert action.calls == 1


def test_save_the_categories_window_twice(app: OpenApp, monkeypatch) -> None:
    """Check: "+ add another" in the list."""
    page = open_list(app)
    before = stored_choices(app)
    row = page.locator("#review-grid .ag-row", has_text="CAT CAFE").first
    row.locator('[col-id="arrow"] button').click()
    page.locator(".fern-opened select").select_option("+ add another")
    page.wait_for_selector("#review-categories-window", state="visible")
    # The window opens with its list of categories down, which covers Save.
    settle(page)
    if page.locator(".dash-dropdown-content").count():
        page.keyboard.press("Escape")
    action = SlowAction(monkeypatch, "choose")
    click_twice(page, "#review-categories-save", action)
    page.wait_for_selector("#review-categories-window", state="hidden")
    settle(page)
    assert "saved as" in message(page) and action.calls == 1
    undo_in_the_list(page)
    assert stored_choices(app) == before


def test_file_the_rest_twice(app: OpenApp, monkeypatch) -> None:
    """Check: "File 4 rows"; one Undo takes the whole group back."""
    page = open_cards(app)
    for _ in range(2):
        go_to_shop(page, "TEA HARBOUR")
        type_a_category(page, "Eating")
        page.locator(".dash-dropdown-option").first.click()
        wait_for_message(page, "saved as Eating Out")
    after_two = stored_choices(app)
    page.locator("text=File the other 4 the same way?").click()
    page.wait_for_selector("#same-shop-window", state="visible")
    action = SlowAction(monkeypatch, "file_the_rest")
    click_twice(page, "#same-shop-file", action)
    wait_for_message(page, "Filed 4 rows as Eating Out.")
    settle(page)
    assert action.calls == 1
    page.locator(".fern-review-card-message >> text=Undo").click()
    wait_for_message(page, "Undone.")
    assert stored_choices(app) == after_two
    # The rows delayed on the way must not reach the next test.
    page.evaluate("window.sessionStorage.clear()")


def test_dont_ask_again_twice(app: OpenApp, monkeypatch) -> None:
    """Check: the link in the "file the rest" window; its Undo asks again."""
    page = open_cards(app)
    # Twice, because the app asks after the second time.
    for _ in range(2):
        go_to_shop(page, "TEA HARBOUR")
        type_a_category(page, "Eating")
        page.locator(".dash-dropdown-option").first.click()
        wait_for_message(page, "saved as Eating Out")
    page.locator("text=/File the other .* the same way/").click()
    page.wait_for_selector("#same-shop-window", state="visible")
    action = SlowAction(monkeypatch, "stop_offering")
    click_twice(page, "#same-shop-stop", action)
    wait_for_message(page, "Not asking for TEA HARBOUR again.")
    settle(page)
    page.locator(".fern-review-card-message >> text=Undo").click()
    wait_for_message(page, "Undone.")
    assert action.calls == 1
    page.evaluate("window.sessionStorage.clear()")


def test_accept_twice_right_after_a_new_card(app: OpenApp, monkeypatch) -> None:
    """Check: a new card wakes other callbacks; they must not switch it on again."""
    page = open_cards(app)
    page.locator(".fern-review-card >> text=Delay").click()
    wait_for_message(page, "delayed.")
    action = SlowAction(monkeypatch, "choose")
    for number in range(1, 4):
        name = page.locator(".fern-review-card h2").inner_text()
        accept = page.locator(".fern-review-card-accept")
        if not accept.count():
            break
        box = accept.bounding_box()
        spot = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        # Clicks at once, and again while it saves; no wait for the new card to settle.
        page.mouse.click(*spot)
        for _ in range(4):
            page.wait_for_timeout(BETWEEN_CLICKS_MS)
            page.mouse.click(*spot)
        action.finish()
        page.wait_for_function(
            "(text) => document.querySelector('.fern-review-card-message')"
            ".innerText.includes(text)",
            arg=f"{name} saved as",
        )
        assert action.calls == number
        action.hold()
    assert action.calls
    page.evaluate("window.sessionStorage.clear()")


def test_undo_stays_after_it_failed(app: OpenApp, monkeypatch) -> None:
    """Check: a locked database; the button is still there and works then."""
    page = open_list(app)
    before = stored_choices(app)
    row = page.locator("#review-grid .ag-row", has_text="CAT CAFE").first
    row.locator("input").first.click()
    page.locator("#review-accept").click()
    page.wait_for_function(
        "() => document.querySelector('#review-bulk-done-text')"
        ".innerText.startsWith('Accepted')"
    )

    def locked(*_arguments: object) -> None:
        """Stand in for a database that a sync is writing."""
        raise review_actions.sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(review_actions.bulk_categories, "undo_change", locked)
        page.locator("#review-bulk-undo").click()
        page.wait_for_selector("#review-message .alert")
    settle(page)
    assert page.locator("#review-bulk-undo").is_visible()
    undo_in_the_list(page)
    assert stored_choices(app) == before
