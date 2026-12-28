"""Tests for the Review page in a real browser.

What the page's own browser code does (which columns fit, the opened row, this tab's
code) can only be checked in a browser. The app and the browser are the same kind as in
`test_app_transactions_browser.py`: an invented household, the Chrome on this computer,
and no internet.

Each test ends with Undo, or works on rows of its own, so the order does not matter.
"""

import contextlib
import datetime
import logging
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from page_waits import COUNT_REQUESTS
from test_app_transactions_browser import serving, settle

from app import database
from finance import credentials, db, queries
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

# These tests drive Chrome. Side by side, one worker runs them all with one browser:
# a Chrome for every worker would keep the whole computer busy.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("review")]

GRID_CALL = """
async (script) => {
  const api = await window.dash_ag_grid.getApiAsync("review-grid");
  return new Function("api", script)(api);
}
"""
OVERFLOW = """() => {
  const box = document.querySelector("#review-grid .ag-center-cols-viewport");
  const page = document.documentElement;
  return [box ? box.scrollWidth - box.clientWidth : 0,
          page.scrollWidth - page.clientWidth];
}"""


@dataclass
class OpenApp:
    """The running sample app: the browser, its open page, and the database."""

    browser: object
    page: object
    address: str
    database: Path


@contextlib.contextmanager
def sample_app(dash_app: object, folder: Path) -> Iterator[OpenApp]:
    """Serve the invented household and open it in Chrome.

    Args:
        dash_app: The tests' one app.
        folder: An empty folder for the database.

    Yields:
        The running app. The test is skipped when Chrome is not installed.
    """
    sample = screenshots.build_sample(folder, datetime.date.today())
    screenshots.check_database(sample)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(credentials, "SECRETS_FOLDER", folder / "secrets")
        # Remembered first, so the other tests get their database back afterwards.
        patch.setattr(database, "_database_path", database._database_path)
        database.prepare_database(sample)
        with serving(dash_app) as address, playwright_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome")
            except playwright_api.Error:
                pytest.skip("Google Chrome is not installed on this computer")
            page = new_tab(browser)
            yield OpenApp(browser, page, address, sample)
            browser.close()


@pytest.fixture(scope="module")
def app(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[OpenApp]:
    """One app and one browser for every test in this file."""
    with sample_app(dash_app, tmp_path_factory.mktemp("review")) as running:
        yield running


def new_tab(browser: object) -> object:
    """Open a tab with a memory of its own that cannot reach the internet."""
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.route("**/*", screenshots._block_outside)
    context.add_init_script(COUNT_REQUESTS)
    page = context.new_page()
    page.set_default_timeout(15_000)
    return page


def open_list(app: OpenApp, width: int = 1440, query: str = "") -> object:
    """Load the list anew in a window of this width, and give the page."""
    page = app.page
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{app.address}/review{query}")
    page.wait_for_selector("#review-grid .ag-row")
    settle(page)
    return page


def grid(page: object, script: str) -> object:
    """Run a few lines of JavaScript that use the list's `api`."""
    return page.evaluate(GRID_CALL, script)


def descriptions(page: object) -> list[str]:
    """Give the rows' descriptions in the order they are shown."""
    return grid(
        page,
        "const all = []; api.forEachNodeAfterFilterAndSort("
        "(node) => all.push(node.data.description)); return all;",
    )


def waiting(app: OpenApp) -> int:
    """Count the waiting rows in the database."""
    connection = db.connect(app.database)
    try:
        return queries.count_review_rows(connection)
    finally:
        connection.close()


def stored_choices(app: OpenApp) -> list[tuple]:
    """Give every hand choice in the database."""
    connection = sqlite3.connect(app.database)
    try:
        return connection.execute(
            "SELECT * FROM overrides ORDER BY transaction_id"
        ).fetchall()
    finally:
        connection.close()


def message(page: object) -> str:
    """Give the sentence on the line above the list."""
    return page.locator("#review-bulk-done-text").inner_text()


def test_the_columns_fit_at_every_width(app: OpenApp) -> None:
    """Check: at 1440, 900 and 700 px."""
    every = ["description", "amount_cents", "suggestion", "txn_date", "place_name"]
    leaves = {1440: [], 900: [], 880: ["place_name"], 700: ["place_name", "txn_date"]}
    for width, gone in leaves.items():
        page = open_list(app, width)
        shown = grid(
            page, "return api.getAllDisplayedColumns().map((c) => c.getColId());"
        )
        wanted = [name for name in every if name not in gone]
        assert [name for name in shown if name in every] == wanted, width
        assert shown[-1] == "arrow", width
        assert max(page.evaluate(OVERFLOW)) <= 1, width
        assert page.locator("text=Review Mode").is_visible()
        assert not page.locator("#review-accept").is_visible()
        # No date bar: the page ignores dates.
        assert not page.locator("#filter-bar").is_visible()


def test_a_likely_purchase_shows_its_whole_date(app: OpenApp) -> None:
    """Check: the button may cut a long shop name, never the date after it."""
    cut = """(all) => all.filter((one) => {
      const chip = one.getBoundingClientRect();
      const date = one.lastElementChild.getBoundingClientRect();
      return date.right > chip.right || date.bottom > chip.bottom
        || !/^\\d{4}-\\d\\d-\\d\\d\\?$/.test(one.lastElementChild.innerText);
    }).length"""
    for width in (1440, 900):
        page = open_list(app, width, "?show=refunds")
        assert page.locator(".fern-purchase").count() > 0
        assert page.eval_on_selector_all(".fern-purchase", cut) == 0, width
        assert max(page.evaluate(OVERFLOW)) <= 1, width


def test_the_opened_row(app: OpenApp) -> None:
    """Check: the lines, and Location and Date only while not columns."""
    page = open_list(app)
    row = page.locator("#review-grid .ag-row", has_text="CAT CAFE").first
    row.locator('[col-id="arrow"] button').click()
    settle(page)
    names = page.eval_on_selector_all(
        ".fern-line", "(all) => all.map((one) => one.dataset.line)"
    )
    assert names[-3:] == ["category", "why", "account"]
    assert max(page.evaluate(OVERFLOW)) <= 1
    page.set_viewport_size({"width": 700, "height": 900})
    settle(page)
    assert page.locator('.fern-line[data-line="date"]').is_visible()
    assert max(page.evaluate(OVERFLOW)) <= 1


def test_choose_in_the_opened_row_and_undo(app: OpenApp) -> None:
    """Check: saved at once; a cancelled window saves nothing."""
    page = open_list(app)
    before, rows = stored_choices(app), descriptions(page)
    row = page.locator("#review-grid .ag-row", has_text="CAT CAFE").first
    row.locator('[col-id="arrow"] button').click()
    box = page.locator(".fern-opened select")

    # "+ add another" opens the window, twice in a row, and Cancel stores nothing.
    for _again in range(2):
        box.select_option("+ add another")
        page.wait_for_selector("#review-categories-window", state="visible")
        settle(page)
        page.keyboard.press("Escape")
        page.locator("#review-categories-cancel").click()
        page.wait_for_selector("#review-categories-window", state="hidden")
        assert stored_choices(app) == before

    box.select_option("Eating Out")
    page.wait_for_function(
        "() => document.querySelector('#review-bulk-done-text')"
        ".innerText.includes('saved as Eating Out')"
    )
    settle(page)
    assert "CAT CAFE" not in " ".join(descriptions(page))
    page.locator("#review-bulk-undo").click()
    page.wait_for_function(
        "() => document.querySelector('#review-bulk-done-text').innerText === 'Undone.'"
    )
    settle(page)
    assert (stored_choices(app), descriptions(page)) == (before, rows)


def test_tick_accept_and_undo(app: OpenApp) -> None:
    """Check: with all rows ticked."""
    page = open_list(app)
    before, rows, count = stored_choices(app), descriptions(page), waiting(app)
    page.locator("#review-grid .ag-header-select-all input").click()
    settle(page)
    assert page.locator("#review-bulk-count").inner_text() == f"{count} ticked"
    page.locator("#review-accept").click()
    page.wait_for_function(
        "() => document.querySelector('#review-bulk-done-text')"
        ".innerText.startsWith('Accepted')"
    )
    settle(page)
    assert waiting(app) < count
    assert not page.locator("#review-accept").is_visible()
    # The side bar's number of waiting rows follows.
    assert str(waiting(app)) in page.locator(".fern-side-bar").inner_text()

    page.locator("#review-bulk-undo").click()
    page.wait_for_function(
        "() => document.querySelector('#review-bulk-done-text').innerText === 'Undone.'"
    )
    settle(page)
    assert (stored_choices(app), descriptions(page)) == (before, rows)


def test_change_category_for_ticked_rows(app: OpenApp) -> None:
    """Check: the window of Transactions works on this page too."""
    page = open_list(app)
    before = stored_choices(app)
    for number in (0, 1):
        page.locator("#review-grid .ag-row input").nth(number).click()
    page.locator("#review-bulk-change").click()
    page.wait_for_selector("#review-bulk-window", state="visible")
    page.locator("#review-bulk-choice").select_option("Eating Out")
    page.locator("#review-bulk-save").click()
    page.wait_for_selector("#review-bulk-window", state="hidden")
    settle(page)
    assert message(page) == "Changed 2 rows to Eating Out."
    page.locator("#review-bulk-undo").click()
    settle(page)
    assert stored_choices(app) == before


def test_the_filters_and_the_box_change_the_address(app: OpenApp) -> None:
    """Check: the browser's Back button."""
    page = open_list(app)
    page.locator("a", has_text="Money in").first.click()
    page.wait_for_url("**/review?show=money-in")
    settle(page)
    page.locator("#review-own").click()
    page.wait_for_url("**/review?show=money-in&own=1")
    settle(page)
    assert page.locator("#review-own").is_checked()
    page.go_back()
    page.wait_for_url("**/review?show=money-in")
    settle(page)
    assert not page.locator("#review-own").is_checked()


# --- Review Mode ------------------------------------------------------------------


def open_cards(app: OpenApp, query: str = "?view=cards", width: int = 1440) -> object:
    """Load Review Mode anew and give the page."""
    page = app.page
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{app.address}/review{query}")
    page.wait_for_selector(".fern-review-card")
    settle(page)
    return page


def shop(page: object) -> str:
    """Give the shop on the card."""
    return page.locator(".fern-review-card h2").inner_text()


def wait_for_message(page: object, text: str) -> None:
    """Wait until the line under the card holds this text."""
    page.wait_for_function(
        "(text) => document.querySelector('.fern-review-card-message')"
        "?.innerText.includes(text)",
        arg=text,
    )
    settle(page)


def draws_a_card(response: object) -> bool:
    """Say whether an answer of the app holds a new card."""
    asked = response.request.post_data or ""
    return response.status == 200 and "review-card.children" in asked


def click_and_wait(page: object, target: object, text: str) -> None:
    """Click something that saves, and wait for the app's own answer to that click.

    Waiting for the text alone is not enough: the last message may hold it already.
    """
    with page.expect_response(draws_a_card):
        target.click()
    wait_for_message(page, text)


def press_delay(page: object) -> None:
    """Press Delay on the card."""
    button = page.locator(".fern-review-card >> text=Delay")
    click_and_wait(page, button, f"{shop(page)} delayed.")


def type_a_category(page: object, letters: str) -> None:
    """Open "Pick another category" and type, once its search box has the focus."""
    page.locator(".fern-review-card-pick .dash-dropdown").click()
    page.wait_for_selector(".dash-dropdown-search:focus")
    page.keyboard.type(letters)
    page.wait_for_function(
        "(typed) => document.activeElement?.value === typed", arg=letters
    )
    settle(page)


def undo_on_card(page: object) -> None:
    """Press Undo under the card."""
    button = page.locator(".fern-review-card-message >> text=Undo")
    click_and_wait(page, button, "Undone.")


def test_one_click_accepts_and_brings_the_next_card(app: OpenApp) -> None:
    """Check: one click accepts and brings the next card."""
    page = open_cards(app)
    before, count, first = stored_choices(app), waiting(app), shop(page)
    assert not page.locator(".fern-side-bar").is_visible()
    assert not page.locator("#filter-bar").is_visible()
    click_and_wait(page, page.locator(".fern-review-card-accept"), "saved as")
    assert waiting(app) == count - 1
    assert shop(page) != first
    assert f"{count - 1} left" in page.locator(".fern-dup-top").inner_text()

    undo_on_card(page)
    assert (stored_choices(app), shop(page)) == (before, first)


def test_type_to_pick_another_category(app: OpenApp) -> None:
    """Check: letters narrow the list and a choice is saved."""
    page = open_cards(app)
    before = stored_choices(app)
    type_a_category(page, "Groc")
    options = page.locator(".dash-dropdown-option")
    assert options.count() == 1
    click_and_wait(page, options.first, "saved as Groceries")
    undo_on_card(page)
    assert stored_choices(app) == before


def test_add_another_on_a_card(app: OpenApp) -> None:
    """Check: the window opens with the suggestion and saves."""
    page = open_cards(app)
    before, first = stored_choices(app), shop(page)
    page.locator(".fern-review-card >> text=+ add another").click()
    page.wait_for_selector("#review-cards-categories-window", state="visible")
    settle(page)
    main = page.locator("#review-cards-categories-main")
    assert main.input_value() == "Eating Out"
    page.keyboard.press("Escape")
    click_and_wait(
        page, page.locator("#review-cards-categories-save"), "saved as Eating Out"
    )
    page.wait_for_selector("#review-cards-categories-window", state="hidden")
    undo_on_card(page)
    assert (stored_choices(app), shop(page)) == (before, first)


def test_the_card_fits_and_leads_back(app: OpenApp) -> None:
    """Check: for the card, and "Back to list"."""
    for width in (1440, 900, 700):
        page = open_cards(app, width=width)
        assert max(page.evaluate(OVERFLOW)) <= 0, width
    page.locator("text=Back to list").click()
    page.wait_for_selector("#review-grid .ag-row")
    settle(page)
    page.locator("a", has_text="Review Mode").click()
    page.wait_for_selector(".fern-review-card")


def database_as_text(app: OpenApp) -> str:
    """Write the whole database as SQL text, to see whether anything changed."""
    connection = sqlite3.connect(app.database)
    try:
        return "\n".join(connection.iterdump())
    finally:
        connection.close()


def test_delay_lasts_as_long_as_the_tab(app: OpenApp) -> None:
    """Check: after another page, a reload, and in a new tab."""
    before = database_as_text(app)
    page = open_cards(app)
    first = shop(page)
    press_delay(page)
    second = shop(page)
    assert second != first

    page.goto(f"{app.address}/transactions")
    page = open_list(app)
    last = "return api.getDisplayedRowAtIndex(api.getDisplayedRowCount() - 1).data"
    assert grid(page, f"{last}.description") == first
    assert grid(page, f"{last}.delayed_mark") == "delayed"
    page = open_cards(app)
    page.reload()
    page.wait_for_selector(".fern-review-card")
    assert shop(page) == second

    other = new_tab(app.browser)
    other.goto(f"{app.address}/review?view=cards")
    other.wait_for_selector(".fern-review-card")
    assert shop(other) == first
    other.context.close()
    assert database_as_text(app) == before
    # The delay must not reach the other tests.
    page.evaluate("window.sessionStorage.clear()")


def test_a_tinted_card(app: OpenApp) -> None:
    """Check: what Claude decided comes as a tinted card and can be accepted."""
    page = open_cards(app, "?own=1&view=cards")
    before = stored_choices(app)
    for _ in range(60):
        if page.locator(".fern-review-card-own").count():
            break
        press_delay(page)
    assert "Claude decided" in page.locator(".fern-review-card-accept").inner_text()
    first = shop(page)
    click_and_wait(page, page.locator(".fern-review-card-accept"), "saved as")
    undo_on_card(page)
    assert (stored_choices(app), shop(page)) == (before, first)
    page.evaluate("window.sessionStorage.clear()")


# --- Refunds ------------------------------------------------------------------------


def linked(app: OpenApp) -> int:
    """Count the refund links in the database."""
    connection = sqlite3.connect(app.database)
    try:
        return connection.execute("SELECT COUNT(*) FROM refund_links").fetchone()[0]
    finally:
        connection.close()


def test_link_a_refund_in_the_list_and_undo(app: OpenApp) -> None:
    """Check: with the real grid and window."""
    page = open_list(app, query="?show=refunds")
    before, count = linked(app), len(descriptions(page))
    page.locator(".fern-purchase").first.click()
    page.wait_for_selector("#review-refund-window", state="visible")
    link = page.locator("#review-refund-link")
    playwright_api.expect(link).to_be_enabled()
    assert "If you link them" in page.locator("#review-refund-changes").inner_text()
    assert linked(app) == before
    link.click()
    page.wait_for_selector("#review-refund-window", state="hidden")
    settle(page)
    assert message(page).startswith("Linked to its purchase.")
    assert len(descriptions(page)) == count - 1
    page.locator("#review-bulk-undo").click()
    settle(page)
    assert (linked(app), len(descriptions(page))) == (before, count)


def test_link_a_refund_on_a_card_and_undo(app: OpenApp) -> None:
    """Check: the same on a card, and Cancel links nothing."""
    page = open_cards(app, "?show=refunds&view=cards")
    before, first = linked(app), shop(page)
    page.locator(".fern-review-card-accept").click()
    page.wait_for_selector("#review-cards-refund-window", state="visible")
    settle(page)
    page.locator("#review-cards-refund-cancel").click()
    page.wait_for_selector("#review-cards-refund-window", state="hidden")
    assert (linked(app), shop(page)) == (before, first)

    page.locator(".fern-review-card-accept").click()
    link = page.locator("#review-cards-refund-link")
    playwright_api.expect(link).to_be_enabled()
    click_and_wait(page, link, "Linked to its purchase.")
    assert linked(app) > before
    undo_on_card(page)
    assert (linked(app), shop(page)) == (before, first)


# --- "File the rest the same way" -----------------------------------------------------


def go_to_shop(page: object, name: str) -> None:
    """Press Delay until this shop's card shows."""
    for _ in range(60):
        if shop(page).startswith(name):
            return
        press_delay(page)
    raise AssertionError(f"no card of {name}")


def test_file_the_rest_of_a_shop(app: OpenApp) -> None:
    """Check: with the real window."""
    page = open_cards(app)
    before = stored_choices(app)
    for _ in range(2):
        go_to_shop(page, "TEA HARBOUR")
        type_a_category(page, "Eating")
        option = page.locator(".dash-dropdown-option").first
        click_and_wait(page, option, "saved as Eating Out")
    after_two = stored_choices(app)
    assert len(after_two) == len(before) + 2

    question = page.locator("text=File the other 4 the same way?")
    question.click()
    page.wait_for_selector("#same-shop-window", state="visible")
    settle(page)
    boxes = page.locator("#same-shop-rows input")
    assert boxes.count() == 4 and all(box.is_checked() for box in boxes.all())
    assert stored_choices(app) == after_two
    boxes.first.click()
    file = page.locator("#same-shop-file")
    playwright_api.expect(file).to_have_text("File 3 rows")
    for width in (900, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert max(page.evaluate(OVERFLOW)) <= 0
    click_and_wait(page, file, "Filed 3 rows as Eating Out.")
    assert len(stored_choices(app)) == len(after_two) + 3
    undo_on_card(page)
    assert stored_choices(app) == after_two

    # Put the household back as it was: the other tests share it.
    connection = sqlite3.connect(app.database)
    known = {tuple(row) for row in before}
    for row in after_two:
        if tuple(row) not in known:
            connection.execute(
                "DELETE FROM overrides WHERE transaction_id = ?", (row[0],)
            )
    connection.commit()
    connection.close()
    assert stored_choices(app) == before
    page.evaluate("window.sessionStorage.clear()")


def message_under_card(page: object) -> str:
    """Give the line under the card."""
    return page.locator(".fern-review-card-message").inner_text()


def turn_order(page: object, words: str) -> None:
    """Press the order link and wait until it names the other order."""
    other = "Newest first" if words == "Oldest first" else "Oldest first"
    with page.expect_response(draws_a_card):
        page.locator(f"button >> text={words}").click()
    page.wait_for_selector(f"button >> text={other}")
    settle(page)


def test_turning_the_order_keeps_undo_and_survives_a_reload(app: OpenApp) -> None:
    """Check: 057, the card turns in place, and the address keeps the choice."""
    before = stored_choices(app)
    page = open_cards(app)
    click_and_wait(page, page.locator(".fern-review-card-accept"), "saved as")
    bar = page.locator(".fern-dup-progress").get_attribute("value")
    message_before, newest = message_under_card(page), shop(page)

    turn_order(page, "Oldest first")

    oldest = shop(page)
    assert oldest != newest and "order=oldest" in page.url
    assert message_under_card(page) == message_before
    assert page.locator(".fern-dup-progress").get_attribute("value") == bar
    turn_order(page, "Newest first")
    assert "order=" not in page.url and shop(page) == newest
    turn_order(page, "Oldest first")
    undo_on_card(page)
    assert stored_choices(app) == before

    page.reload()
    page.wait_for_selector("button >> text=Newest first")
    settle(page)
    assert shop(page) == oldest
