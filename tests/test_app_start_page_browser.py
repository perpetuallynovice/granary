"""Tests for the first steps of an empty app, in a real browser.

One test walks from nothing to the first chart in Chrome, using only what is on the
screen. The tests that need no browser are in `test_app_start_page.py`.
All names and amounts are invented.
"""

import datetime
import logging
from collections.abc import Iterator
from pathlib import Path

import dash
import pytest
from conftest import schwab_checking_file
from page_waits import COUNT_REQUESTS, wait_until_still
from test_app_transactions_browser import serving

from app import database
from app.components import start_page
from finance import credentials, db
from tools import screenshots


@pytest.fixture
def empty_file(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Give the app a new database, as somebody has it who starts it the first time."""
    path = tmp_path / "new.db"
    connection = db.connect(path)
    db.create_schema(connection)
    connection.close()
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    monkeypatch.setattr(database, "_database_path", path)
    return path


@pytest.fixture
def tab(empty_file: Path) -> Iterator[tuple[object, list[str]]]:
    """Open a tab, and collect every address outside this computer it asks for."""
    api = pytest.importorskip("playwright.sync_api")
    outside: list[str] = []
    with api.sync_playwright() as play:
        try:
            browser = play.chromium.launch(channel="chrome")
        except api.Error:
            pytest.skip("Google Chrome is not installed on this computer")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.route("**/*", screenshots._block_outside)
        context.on(
            "request",
            lambda request: (
                outside.append(request.url)
                if request.url.startswith("http") and "127.0.0.1" not in request.url
                else None
            ),
        )
        context.add_init_script(COUNT_REQUESTS)
        # A missing part is noticed soon, instead of after half a minute.
        context.set_default_timeout(10_000)
        yield context.new_page(), outside
        browser.close()


@pytest.mark.slow
@pytest.mark.xdist_group("transactions")
def test_from_nothing_to_the_first_chart(
    tab: tuple[object, list[str]], dash_app: dash.Dash, tmp_path: Path
) -> None:
    """Check: only links on the screen, and nothing from outside."""
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    browser_page, outside = tab
    today = datetime.date.today()
    bank_file = tmp_path / "bank.csv"
    row = (today.strftime("%m/%d/%Y"), "Posted", "Test Cafe", "$5.00", "")
    bank_file.write_bytes(schwab_checking_file([row]))
    with serving(dash_app) as address:
        browser_page.goto(address)
        browser_page.locator(f"#{start_page.NAME_ID}").fill("Quillonde")
        browser_page.keyboard.press("Enter")
        browser_page.get_by_role("heading", name="Welcome, Quillonde").wait_for()

        browser_page.get_by_role("button", name="Add an account").click()
        browser_page.locator("#new-account-name").fill("Everyday account")
        assert not browser_page.locator("#new-account-owner").is_visible()
        browser_page.locator("#new-account-bank").fill("Bank")
        browser_page.locator("#new-account-format").select_option("schwab_checking")
        browser_page.get_by_role("button", name="Add account").click()

        browser_page.get_by_role("button", name="Upload a file").click()
        browser_page.locator("#upload-account").select_option(index=1)
        browser_page.locator("#upload-file input[type=file]").set_input_files(bank_file)
        browser_page.locator("#upload-result .alert-success").wait_for()

        browser_page.get_by_role("link", name="Overview").first.click()
        browser_page.locator('[data-state="drawn"]').first.wait_for()
        wait_until_still(browser_page)
        assert browser_page.locator(f"#{start_page.HOLDER_ID}").count() == 0
        # Only what can be seen: the bar with the dates keeps its choices out of sight.
        assert "Quillonde" not in browser_page.inner_text("body")
    assert outside == []
