"""Tests in Chrome that every page opens for households of every size.

Only a browser runs all of a page's callbacks as they really run, and in their order.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

import dash
import other_households
import pytest
from page_waits import COUNT_REQUESTS, wait_until_still
from test_app_transactions_browser import serving

from app import database
from finance import credentials
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("transactions")]


@pytest.fixture(params=other_households.HOUSEHOLDS)
def household_file(
    request: pytest.FixtureRequest,
    dash_app: dash.Dash,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Make one of the households and give the app its database."""
    path = tmp_path / "people.db"
    other_households.make(path, request.param)
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    monkeypatch.setattr(database, "_database_path", path)
    return path


@pytest.fixture
def chrome() -> Iterator[object]:
    """Open Chrome without a window; no address outside this computer answers."""
    with playwright_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch(channel="chrome")
        except playwright_api.Error:
            pytest.skip("Google Chrome is not installed on this computer")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.route("**/*", screenshots._block_outside)
        context.add_init_script(COUNT_REQUESTS)
        yield context
        browser.close()


def test_every_page_opens_without_an_error(
    household_file: Path, dash_app: dash.Dash, chrome: object
) -> None:
    """Check: no callback and no script breaks.

    A callback that breaks answers with a number from 500 up, and a script that breaks
    writes to the browser's console.
    """
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    wrong = []
    with serving(dash_app) as address:
        for path in [one["path"] for one in dash.page_registry.values()]:
            tab = chrome.new_page()
            tab.on(
                "response",
                lambda answer, path=path: (
                    wrong.append((path, answer.url)) if answer.status >= 500 else None
                ),
            )
            tab.on(
                "pageerror",
                lambda error, path=path: wrong.append((path, str(error))),
            )
            tab.goto(address + path)
            tab.wait_for_function(screenshots.PAGE_IS_DRAWN)
            tab.evaluate(screenshots.SCROLL_THROUGH_PAGE)
            wait_until_still(tab)
            assert tab.locator('[data-state="failed"]').count() == 0, path
            tab.close()
    assert wrong == []
