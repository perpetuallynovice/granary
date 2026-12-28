"""One browser test for deleting: a row leaves and comes back by keyboard.

Where the keyboard is when a window opens is decided by the browser, so only a browser
can check it: "Cancel" must have the focus, so that Enter never deletes by accident. The
app runs on the invented household and cannot use the internet.
"""

import datetime
import logging
from pathlib import Path

import pytest
from test_app_cleanup_browser import _serving

from app import database
from finance import credentials
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

# One test does not earn a browser worker of its own: it shares the Transactions one,
# so no extra Chrome runs beside the others.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("transactions")]

TEXT = "SAMPLE CINEMA"
FIRST_ROW = f'#transactions-grid .ag-row:has-text("{TEXT}")'
FOCUSED = "(id) => document.activeElement && document.activeElement.id === id"
WINDOW = "#transactions-delete-window"


def _delete_and_undo(page: object) -> None:
    """Open the first cinema row, delete it with the keyboard, and take it back."""
    row = page.locator(FIRST_ROW).first
    row_id = row.get_attribute("row-id")
    this_row = page.locator(f'#transactions-grid .ag-row[row-id="{row_id}"]')
    row.locator(".fern-arrow").press("Enter")
    delete_line = page.locator('.fern-opened [data-line="delete"] button')

    # Enter on the focused button cancels.
    delete_line.press("Enter")
    page.wait_for_function(FOCUSED, arg="transactions-delete-cancel")
    assert TEXT in page.locator(f"{WINDOW} .modal-body").inner_text()
    page.keyboard.press("Enter")
    page.locator(WINDOW).wait_for(state="hidden")

    # Escape does too.
    delete_line.press("Enter")
    page.wait_for_function(FOCUSED, arg="transactions-delete-cancel")
    page.keyboard.press("Escape")
    page.locator(WINDOW).wait_for(state="hidden")
    assert this_row.count() == 1

    # "Delete" is the button before "Cancel".
    delete_line.press("Enter")
    page.wait_for_function(FOCUSED, arg="transactions-delete-cancel")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Enter")
    page.get_by_text("Deleted.", exact=True).wait_for()
    this_row.wait_for(state="detached")
    page.get_by_role("link", name="Deleted (1)").wait_for()

    page.locator("#transactions-bulk-undo").press("Enter")
    page.get_by_text("Undone. The transaction is back.").wait_for()
    this_row.wait_for(state="attached")
    page.get_by_role("link", name="Deleted (1)").wait_for(state="detached")


def test_delete_with_the_keyboard_and_undo(
    dash_app: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: with the keyboard alone."""
    sample = screenshots.build_sample(tmp_path, datetime.date.today())
    screenshots.check_database(sample)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    # Remembered first, so the other tests get their database back afterwards.
    monkeypatch.setattr(database, "_database_path", database._database_path)
    database.prepare_database(sample)

    with _serving(dash_app) as address, playwright_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except playwright_api.Error:
            pytest.skip("Google Chrome is not installed on this computer")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.route("**/*", screenshots._block_outside)
        page = context.new_page()
        page.set_default_timeout(15_000)
        page.goto(address + "/transactions")
        page.locator(FIRST_ROW).first.wait_for()
        _delete_and_undo(page)
        browser.close()
