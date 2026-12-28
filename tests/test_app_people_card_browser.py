"""One test in Chrome for the People card: adding somebody without the mouse.

Only a browser shows that Tab reaches the form, that the arrow keys change the color,
and that Enter saves. The invented household has two people, Kira and Lennox.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

import dash
import pytest
from household import start_people
from page_waits import COUNT_REQUESTS, wait_until_still
from test_app_transactions_browser import serving

from app import database
from finance import credentials, db, people
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("transactions")]


@pytest.fixture
def household_file(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Give the app a database with two people."""
    path = tmp_path / "people.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    connection.close()
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    monkeypatch.setattr(database, "_database_path", path)
    return path


@pytest.fixture
def page(household_file: Path) -> Iterator[object]:
    """Open one tab in Chrome; no address outside this computer answers."""
    with playwright_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch(channel="chrome")
        except playwright_api.Error:
            pytest.skip("Google Chrome is not installed on this computer")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.route("**/*", screenshots._block_outside)
        context.add_init_script(COUNT_REQUESTS)
        yield context.new_page()
        browser.close()


def press(page: object, *keys: str) -> None:
    """Press keys one after the other, and let the page answer each of them."""
    for key in keys:
        page.keyboard.press(key)
        wait_until_still(page)


def test_a_person_is_added_with_the_keyboard_and_can_own_an_account(
    page: object, household_file: Path, dash_app: dash.Dash
) -> None:
    """Check: from the button to their box on the Accounts page."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with serving(dash_app) as address:
        page.goto(f"{address}/settings")
        page.wait_for_function(screenshots.PAGE_IS_DRAWN)
        wait_until_still(page)
        page.get_by_role("button", name="Add a person").focus()
        press(page, "Enter")
        # The cursor already stands in the name box.
        page.keyboard.type("Tarek")
        # Tab goes to the chosen color, indigo; the arrow goes back to pink.
        press(page, "Tab", "ArrowLeft")
        assert page.locator("#people-color-note").inner_text() == (
            "Lennox gets indigo instead."
        )
        # Tab again: Save.
        press(page, "Tab", "Enter")
        said = page.locator("#people-card .alert").inner_text()
        assert "Tarek was added. Lennox now has indigo." in said

        page.goto(f"{address}/data/accounts")
        page.wait_for_function(screenshots.PAGE_IS_DRAWN)
        page.locator("summary", has_text="Add an account").click()
        page.get_by_role("checkbox", name="Tarek").check()
        page.get_by_role("checkbox", name="Lennox").check()
        wait_until_still(page)
        line = page.locator("#new-account-owner-line").inner_text()
        assert line == "Joint: Lennox and Tarek"

    connection = db.connect(household_file)
    household = people.read_household(connection)
    connection.close()
    assert [(one.name, one.color_family) for one in household.people] == [
        ("Kira", "green"),
        ("Lennox", "indigo"),
        ("Tarek", "pink"),
    ]


def test_a_second_person_can_be_chosen_without_reloading(
    page: object, household_file: Path, dash_app: dash.Dash
) -> None:
    """Check: from Settings through the menu to the bar's new choice."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    connection = db.connect(household_file)
    people.remove_person(connection, "p2")
    connection.close()
    with serving(dash_app) as address:
        page.goto(f"{address}/transactions")
        page.wait_for_function(screenshots.PAGE_IS_DRAWN)
        wait_until_still(page)
        assert not page.locator("#filter-person").is_visible()
        page.get_by_role("link", name="Settings").click()
        page.get_by_role("button", name="Add a person").click()
        page.locator("#people-name").fill("Tarek")
        press(page, "Enter")
        page.get_by_role("link", name="Transactions").first.click()
        choice = page.locator("#filter-person").get_by_role("radio", name="Tarek")
        choice.wait_for()
        choice.check()
        wait_until_still(page)
        assert choice.is_checked()
