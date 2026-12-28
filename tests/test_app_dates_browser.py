"""Tests for typing a date, in a real browser.

The rule: what a date box shows is what is saved, or the save is refused. What
happens to typed text when a key is pressed is decided in the browser, so only a
browser can check it. These tests start the app on the invented household, open it
in the Chrome already on this computer, and are skipped when there is none.
"""

import datetime
import logging
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from page_waits import COUNT_REQUESTS, wait_until_still
from test_app_transactions_browser import serving

from app import database
from finance import credentials, db
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("dates")]


@dataclass
class OpenApp:
    """The running sample app: an open browser page and the brokerage account."""

    page: object
    address: str
    account_id: int


def _one(sql: str, *values: object) -> object:
    """Give the first value of a query on the app's database."""
    with database.open_connection() as connection:
        row = connection.execute(sql, values).fetchone()
    return None if row is None else row[0]


@pytest.fixture(scope="module")
def app(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[OpenApp]:
    """Serve the invented household and open it in Chrome."""
    folder = tmp_path_factory.mktemp("dates")
    sample = screenshots.build_sample(folder, datetime.date.today())
    screenshots.check_database(sample)
    connection = db.connect(sample)
    account_id = connection.execute(
        "SELECT account_id FROM accounts WHERE account_type IS NULL ORDER BY 1"
    ).fetchone()[0]
    connection.close()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(credentials, "SECRETS_FOLDER", folder / "secrets")
        patch.setattr(database, "_database_path", database._database_path)
        database.prepare_database(sample)
        with serving(dash_app) as address, playwright_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome")
            except playwright_api.Error:
                pytest.skip("Google Chrome is not installed on this computer")
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.route("**/*", screenshots._block_outside)
            context.add_init_script(COUNT_REQUESTS)
            page = context.new_page()
            page.set_default_timeout(15_000)
            yield OpenApp(page, address, account_id)
            browser.close()


def _open_form(app: OpenApp) -> None:
    """Open the brokerage account and unfold "Add a past value"."""
    app.page.goto(f"{app.address}/data/accounts?open={app.account_id}")
    app.page.get_by_text("Add a past value", exact=True).click()
    wait_until_still(app.page)


def test_a_date_typed_over_an_old_one_is_saved_after_escape(app: OpenApp) -> None:
    """Check: the day in the box is the day stored, though Tab was never pressed."""
    _open_form(app)
    box = app.page.locator("#history-date")
    box.click()
    app.page.keyboard.type("2001-01-31")
    app.page.keyboard.press("Tab")
    box.click()
    box.press("ControlOrMeta+a")
    app.page.keyboard.type("2002-02-28")
    app.page.keyboard.press("Escape")
    app.page.locator("#history-amount").fill("123.45")
    app.page.locator("#history-save").click()
    wait_until_still(app.page)

    assert box.input_value() == "2002-02-28"
    stored = _one("SELECT value_date FROM past_values WHERE value_cents = 12345")
    assert stored == "2002-02-28"


def test_an_unreadable_date_is_refused_not_replaced(app: OpenApp) -> None:
    """Check: the old day is never saved in place of what the box shows."""
    _open_form(app)
    before = _one("SELECT COUNT(*) FROM past_values")
    box = app.page.locator("#history-date")
    box.fill("2003-03-31")
    box.fill("2003-03-3x")
    box.press("Escape")
    app.page.locator("#history-amount").fill("55.00")
    app.page.locator("#history-save").click()
    wait_until_still(app.page)

    assert box.input_value() == "2003-03-3x"
    assert "is not a date" in app.page.locator("#history-message").inner_text()
    assert _one("SELECT COUNT(*) FROM past_values") == before


def test_the_calendar_writes_into_the_box_and_covers_nothing_while_typing(
    app: OpenApp,
) -> None:
    """Check: typing never opens it; it closes when a day is picked."""
    _open_form(app)
    calendar = app.page.locator(".dash-datepicker-calendar")
    box = app.page.locator("#history-date")
    box.click()
    app.page.keyboard.type("2004-04-30")
    wait_until_still(app.page)
    assert calendar.count() == 0

    app.page.locator(".fern-add-fold .dash-datepicker-input-wrapper").click()
    calendar.wait_for()
    calendar.locator("td", has_text="15").first.click()
    wait_until_still(app.page)
    assert box.input_value() == "2004-04-15"
    assert calendar.count() == 0

    # The keyboard opens it too, picks the day before, and returns to the box.
    box.press("ArrowDown")
    calendar.wait_for()
    wait_until_still(app.page)
    app.page.keyboard.press("ArrowLeft")
    app.page.keyboard.press("Enter")
    wait_until_still(app.page)
    assert box.input_value() == "2004-04-14"
    assert box.evaluate("(one) => one === document.activeElement")


def test_a_schwab_field_saves_what_it_shows_after_escape(app: OpenApp) -> None:
    """Check: this box saves by itself, when it is left."""
    roth = _one("SELECT account_id FROM accounts WHERE name = 'K Roth'")
    app.page.goto(f"{app.address}/data/accounts?open={roth}")
    wait_until_still(app.page)
    box = app.page.locator(".fern-file-day .fern-typed-date > input")
    earlier = datetime.date.fromisoformat(box.input_value()) - datetime.timedelta(1)

    box.fill(earlier.isoformat())
    box.press("Escape")
    wait_until_still(app.page)

    sql = (
        "SELECT runs_through FROM uploads WHERE account_id = ?"
        " AND runs_through IS NOT NULL"
    )
    assert _one(sql, roth) == earlier.isoformat()
