"""One browser test for the small clean-up: the tables fit 1440 px.

Whether a table scrolls sideways is decided by the browser, so only a browser can
check it. The app runs on the invented household and cannot use the internet.
"""

import contextlib
import datetime
import logging
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app import database
from finance import credentials, db, records, sample_data, transfers
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

# One test does not earn a browser worker of its own: it shares the Transactions one,
# so no extra Chrome runs beside the others.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("transactions")]

# True when a table is showing and no column of it is outside its frame.
FITS = """
(id) => {
  const grid = document.getElementById(id);
  const view = grid && grid.querySelector(".ag-center-cols-viewport");
  const columns = grid && grid.querySelector(".ag-center-cols-container");
  return Boolean(view && view.clientWidth > 0 && grid.querySelector(".ag-row")
    && columns.scrollWidth <= view.clientWidth);
}
"""


def _add_two_possible_pairs(path: Path) -> None:
    """Add money out that could match either of two accounts, so a choice waits."""
    connection = db.connect(path)
    try:
        today = datetime.date.today()
        for name, cents in (("Out", -12_345), ("In A", 12_345), ("In B", 12_345)):
            account = records.add_account(
                connection,
                name,
                sample_data.SAMPLE_BANK,
                sample_data.SAMPLE_PERSON_IDS[0],
                "USD",
                account_type="checking",
            )
            records.add_transaction(connection, account, today, cents, "USD", "MOVE")
        transfers.detect_transfers(connection)
    finally:
        connection.close()


@contextlib.contextmanager
def _serving(dash_app: object) -> Iterator[str]:
    """Serve the app on a free port for the length of a `with` block."""
    server = make_server("127.0.0.1", 0, dash_app.server, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


def test_the_tables_fit_and_an_empty_one_is_a_line(
    dash_app: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: at 1440 px every column shows; no rows means one line, no table."""
    sample = screenshots.build_sample(tmp_path, datetime.date.today())
    _add_two_possible_pairs(sample)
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

        page.goto(address + "/transfers")
        page.wait_for_function(FITS, arg="transfer-pairs-grid")
        page.wait_for_function(FITS, arg="transfer-choices-grid")

        # No item is selected yet, so the linked rows are one line.
        page.goto(address + "/items")
        page.wait_for_function(FITS, arg="items-grid")
        assert page.locator("#items-rows-grid-empty").is_visible()
        assert page.locator("#items-rows-grid").is_hidden()
        page.locator("#items-grid .ag-row").first.click()
        page.wait_for_function(FITS, arg="items-rows-grid")

        page.goto(address + "/locations")
        page.wait_for_function(FITS, arg="flights-grid")
        browser.close()
