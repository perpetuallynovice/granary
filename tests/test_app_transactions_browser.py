"""Tests for the Transactions list in a real browser.

Which columns fit, and what a resize keeps, is decided by code running in the
browser (`app/assets/transactions_list.js`), so only a browser can check it. These
tests start the app on the invented household, open it in the Chrome already on
this computer, and are skipped when there is none. The app cannot use the
internet while they run.

One browser and one app serve every test here, which keeps the file quick. A
*fixture* with `scope="module"` is what shares them.
"""

import contextlib
import datetime
import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from page_waits import COUNT_REQUESTS, wait_until_still
from werkzeug.serving import make_server

from app import database
from finance import credentials, db, people, records, sample_data
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

# These tests drive Chrome. Side by side, one worker runs them all with one browser:
# a Chrome for every worker would keep the whole computer busy.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("transactions")]

WIDTHS = [890, 900, 1440, 1510, 1530, 1650, 1830, 1920, 2040, 2330, 2560, 700]
ALWAYS = ["description", "amount_cents", "txn_date", "category", "account_name"]
WIDER = ["category_group", "paid_by", "place_choice", "item_text", "notes"]
BIG_TEXT = "SAMPLE BIG PAYMENT"
NO_RATE_TEXT = "SAMPLE PAYMENT IN FRANCS"
JOINT_TEXT = "SAMPLE JOINT PAYMENT"
BIG_CENTS = -1_234_567
# The people of the sample, by id.
FIRST, SECOND = sample_data.SAMPLE_PERSON_IDS
BOTH = f"{FIRST}+{SECOND}"
# Characters that mean something to a web page, and one that needs two units of text.
HARD_NAME = '<b>Mi"ra</b> 🦊'

GRID_CALL = """
async (script) => {
  const api = await window.dash_ag_grid.getApiAsync("transactions-grid");
  return new Function("api", script)(api);
}
"""


@dataclass
class OpenApp:
    """The running sample app: an open browser page and its database."""

    page: object
    address: str
    database: Path


def _add_hard_rows(database: Path) -> None:
    """Add a very long amount and an amount in a currency without a rate."""
    connection = db.connect(database)
    try:
        account = connection.execute(
            "SELECT account_id FROM accounts WHERE name = 'K Card'"
        ).fetchone()[0]
        francs = records.add_account(
            connection,
            "K Francs",
            sample_data.SAMPLE_BANK,
            FIRST,
            "CHF",
            account_type="checking",
        )
        today = datetime.date.today()
        records.add_transaction(connection, account, today, BIG_CENTS, "USD", BIG_TEXT)
        records.add_transaction(connection, francs, today, -500, "CHF", NO_RATE_TEXT)
        joint = records.add_account(
            connection,
            "Joint",
            sample_data.SAMPLE_BANK,
            BOTH,
            "USD",
            account_type="checking",
        )
        # Weeks old, so tests that change the newest row leave this one alone.
        earlier = today - datetime.timedelta(days=45)
        records.add_transaction(connection, joint, earlier, -700, "USD", JOINT_TEXT)
    finally:
        connection.close()


@contextlib.contextmanager
def serving(dash_app: object) -> Iterator[str]:
    """Serve the app on a free port for the length of a `with` block.

    The tests' one app is served, not a new one: making a second app in the same
    Python process would register every page twice.
    """
    server = make_server("127.0.0.1", 0, dash_app.server, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture(scope="module")
def app(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[OpenApp]:
    """Serve the invented household and open it in Chrome."""
    folder = tmp_path_factory.mktemp("browser")
    sample = screenshots.build_sample(folder, datetime.date.today())
    _add_hard_rows(sample)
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
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.route("**/*", screenshots._block_outside)
            context.add_init_script(COUNT_REQUESTS)
            page = context.new_page()
            page.set_default_timeout(15_000)
            yield OpenApp(page, address, sample)
            browser.close()


# True once no list on the page is wider than its frame. While a cell is being edited
# the columns wait on purpose, so there is nothing to wait for.
COLUMNS_FIT = """() => document.querySelector(".ag-cell-inline-editing") || Array.from(
  document.querySelectorAll(".ag-center-cols-viewport")
).every((box) => box.scrollWidth - box.clientWidth <= 1)"""
# True once the rows that a filter took away have really left. They fade out first, and
# meanwhile two rows have the same number.
NO_ROW_IS_LEAVING = """() => {
  const list = ".ag-center-cols-container .ag-row";
  const rows = Array.from(document.querySelectorAll(list));
  return new Set(rows.map((row) => row.getAttribute("row-index"))).size === rows.length;
}"""


def settle(page: object) -> None:
    """Wait until the page has drawn and the columns have been fitted.

    It waits for the fitting, but not for ever: columns that never fit still fail the
    test that measures.
    """
    page.wait_for_function(screenshots.PAGE_IS_DRAWN)
    page.wait_for_function(NO_ROW_IS_LEAVING)
    wait_until_still(page)
    # A test that measures the columns gives the clearer message.
    with contextlib.suppress(playwright_api.TimeoutError):
        page.wait_for_function(COLUMNS_FIT, timeout=5_000)


def fresh(app: OpenApp, width: int) -> None:
    """Load Transactions anew in a window of this width."""
    app.page.set_viewport_size({"width": width, "height": 900})
    app.page.goto(app.address + "/transactions")
    app.page.wait_for_selector('#transactions-grid .ag-row [col-id="description"]')
    settle(app.page)


def resize(app: OpenApp, width: int) -> None:
    """Change the width of the open window."""
    app.page.set_viewport_size({"width": width, "height": 900})
    settle(app.page)


def grid(app: OpenApp, script: str) -> object:
    """Run a few lines of JavaScript that use the grid's `api`."""
    return app.page.evaluate(GRID_CALL, script)


def shown_columns(app: OpenApp) -> list[str]:
    """Give the IDs of the columns on screen."""
    return grid(app, "return api.getAllDisplayedColumns().map((c) => c.getColId());")


def check_layout(app: OpenApp, width: int) -> None:
    """Check: the right columns for the width, nothing cut and no sideways scroll."""
    columns = shown_columns(app)
    wanted = [name for name in ALWAYS if name != "account_name" or width >= 890]
    if width < 760:
        wanted.remove("txn_date")
    assert [name for name in columns if name in ALWAYS] == wanted, width
    # The wider columns join in a fixed order, so those shown are the first few.
    wider = [name for name in columns if name in WIDER]
    assert wider == WIDER[: len(wider)], width
    assert "arrow" in columns, width
    overflow = app.page.evaluate(
        """() => {
          const box = document.querySelector(
            "#transactions-grid .ag-center-cols-viewport");
          const page = document.documentElement;
          return [box.scrollWidth - box.clientWidth,
                  page.scrollWidth - page.clientWidth];
        }"""
    )
    assert max(overflow) <= 1, (width, overflow)
    cut = app.page.evaluate(
        """() => Array.from(document.querySelectorAll(
              '#transactions-grid .ag-row [col-id="amount_cents"],'
              + ' #transactions-grid .ag-row [col-id="txn_date"]'))
            .filter((cell) => cell.scrollWidth > cell.clientWidth)
            .map((cell) => cell.textContent)"""
    )
    assert cut == [], width


def test_columns_fit_every_width_on_a_fresh_load(app: OpenApp) -> None:
    """Check: also with -12,345.67 USD in the list."""
    counts = []
    for width in WIDTHS:
        fresh(app, width)
        check_layout(app, width)
        counts.append(len([c for c in shown_columns(app) if c in WIDER]))

    assert counts[0] == 0
    assert counts[WIDTHS.index(2560)] == len(WIDER)


def test_columns_follow_a_resize(app: OpenApp) -> None:
    """Check: the same columns after resizing as on a fresh load."""
    fresh(app, 1440)
    for width in WIDTHS:
        resize(app, width)
        check_layout(app, width)


def open_first_row(app: OpenApp) -> None:
    """Press the arrow of the first row."""
    app.page.locator('#transactions-grid .ag-row[row-index="0"] .fern-arrow').click()
    app.page.wait_for_selector(".fern-opened")


def test_a_resize_keeps_what_you_were_doing(app: OpenApp) -> None:
    """Check: sort, filter, ticks, the opened row and a half-typed note."""
    fresh(app, 1440)
    grid(
        app,
        """api.applyColumnState({state: [{colId: "txn_date", sort: "asc"}]});
           api.setFilterModel({description: {
             filterType: "text", type: "contains", filter: "SAMPLE"}});
           api.getDisplayedRowAtIndex(1).setSelected(true);""",
    )
    open_first_row(app)
    note = app.page.locator('.fern-line[data-line="note"] input, .fern-note')
    note.first.fill("half a no")

    for width in (1920, 900, 1440, 2560):
        resize(app, width)
        state = grid(
            app,
            """return [
                 api.getColumnState().find((c) => c.colId === "txn_date").sort,
                 Object.keys(api.getFilterModel()),
                 api.getSelectedRows().length];""",
        )
        assert state == ["asc", ["description"], 1], width
        assert app.page.locator(".fern-opened").count() == 1, width
        assert note.first.input_value() == "half a no", width


def test_a_resize_does_not_end_a_cell_edit(app: OpenApp) -> None:
    """Check: the columns wait while a cell is being edited."""
    fresh(app, 1920)
    cell = app.page.locator('#transactions-grid .ag-row[row-index="0"]')
    cell.locator('[col-id="category"]').dblclick()

    resize(app, 1440)

    assert grid(app, "return api.getEditingCells().length;") == 1
    app.page.keyboard.press("Escape")
    settle(app.page)
    check_layout(app, 1440)


def converted(app: OpenApp) -> list:
    """Give each shown row's converted cents, in the order on screen."""
    return grid(
        app,
        """const found = [];
           api.forEachNodeAfterFilterAndSort(
             (node) => found.push(node.data.converted_cents));
           return found;""",
    )


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_amount_sorts_by_value_with_no_rate_last(app: OpenApp, direction) -> None:
    """Check: the converted value decides; a row without a rate is last."""
    fresh(app, 1440)
    grid(
        app,
        "api.applyColumnState({state: [{colId: 'amount_cents',"
        f" sort: '{direction}'}}], defaultState: {{sort: null}}}});",
    )

    values = converted(app)

    with_rate = [value for value in values if value is not None]
    assert values == with_rate + [None] * (len(values) - len(with_rate))
    assert len(values) > len(with_rate)
    assert with_rate == sorted(with_rate, reverse=direction == "desc")


def test_amount_is_filtered_by_the_number_shown(app: OpenApp) -> None:
    """Check: the filter reads the row's own amount."""
    fresh(app, 1440)
    grid(
        app,
        "api.setFilterModel({amount_cents: {filterType: 'number',"
        f" type: 'equals', filter: {BIG_CENTS}}}}});",
    )

    texts = grid(
        app,
        """const found = [];
           api.forEachNodeAfterFilter(
             (node) => found.push(node.data.description));
           return found;""",
    )

    assert texts == [BIG_TEXT]


def filter_people(app: OpenApp, text: str) -> None:
    """Keep only the rows whose Paid by reads exactly like this."""
    model = {"paid_by": {"filterType": "text", "type": "equals", "filter": text}}
    grid(app, f"api.setFilterModel({json.dumps(model)});")
    settle(app.page)


def rename_second(app: OpenApp, name: str) -> None:
    """Give the sample's second person another name."""
    connection = db.connect(app.database)
    try:
        people.rename_person(connection, SECOND, name)
    finally:
        connection.close()


def test_a_person_is_shown_by_name_as_typed_and_stored_by_id(app: OpenApp) -> None:
    """Check: a name is text, never code; the cell, filter and drop-down all have it."""
    old_name = sample_data.SAMPLE_PEOPLE[1][0]
    rename_second(app, HARD_NAME)
    try:
        fresh(app, 1920)
        filter_people(app, HARD_NAME)
        cells = app.page.locator('#transactions-grid .ag-cell[col-id="paid_by"]')
        assert set(cells.all_inner_texts()) == {HARD_NAME}
        assert app.page.locator("#transactions-grid .ag-cell b").count() == 0

        # The drop-down inside the table lists every name.
        cells.first.dblclick()
        app.page.locator(".ag-cell-inline-editing .ag-picker-field-wrapper").click()
        choices = app.page.locator(".ag-popup .ag-list-item")
        choices.first.wait_for()
        assert choices.all_inner_texts() == [sample_data.SAMPLE_PEOPLE[0][0], HARD_NAME]
        app.page.keyboard.press("Escape")

        row_key = grid(app, "return api.getDisplayedRowAtIndex(0).data.row_key;")
        open_first_row(app)
        box = app.page.locator('.fern-line[data-line="paid_by"] select')
        assert box.locator("option:checked").inner_text() == HARD_NAME
        box.select_option(label=sample_data.SAMPLE_PEOPLE[0][0])
        settle(app.page)
    finally:
        rename_second(app, old_name)

    connection = sqlite3.connect(app.database)
    try:
        stored = connection.execute(
            "SELECT paid_by FROM overrides WHERE transaction_id = ?",
            (int(row_key.split("-")[0]),),
        ).fetchone()
    finally:
        connection.close()
    assert stored == (FIRST,)


def test_a_filter_on_a_hidden_column_is_named_and_can_be_cleared(app: OpenApp) -> None:
    """Check: "Also filtered by ... Clear" above the list."""
    fresh(app, 1920)
    grid(
        app,
        """api.setFilterModel({paid_by: {
             filterType: "text", type: "contains", filter: "Kira"}});""",
    )

    resize(app, 900)

    line = app.page.locator("#transactions-also")
    assert "Also filtered by Paid by." in line.inner_text()
    app.page.locator("#transactions-also-clear").click()
    settle(app.page)
    assert grid(app, "return Object.keys(api.getFilterModel());") == []
    assert line.is_hidden()


def stored_note(app: OpenApp, row_key: str) -> str | None:
    """Helper: the note stored for a whole row."""
    connection = sqlite3.connect(app.database)
    try:
        found = connection.execute(
            "SELECT notes FROM overrides WHERE transaction_id = ?",
            (int(row_key.split("-")[0]),),
        ).fetchone()
    finally:
        connection.close()
    return None if found is None else found[0]


def test_the_arrow_and_the_note_work_from_the_keyboard(app: OpenApp) -> None:
    """Check: Enter opens the row; Enter saves a note and Esc takes typing back."""
    fresh(app, 1440)
    row_key = grid(app, "return api.getDisplayedRowAtIndex(0).data.row_key;")
    arrow = app.page.locator('#transactions-grid .ag-row[row-index="0"] .fern-arrow')
    arrow.focus()
    app.page.keyboard.press("Enter")
    note = app.page.locator('.fern-line[data-line="note"] input')

    note.fill("kept")
    note.press("Enter")
    settle(app.page)
    assert stored_note(app, row_key) == "kept"

    note.fill("thrown away")
    note.press("Escape")
    assert note.input_value() == "kept"


def test_the_opened_rows_change_and_the_refund_mark_open_windows(app: OpenApp) -> None:
    """Check: "Change" opens Categories; "Refund?" opens its window, not the row."""
    fresh(app, 1440)
    # "Change" is beside the group on a row that has extra categories.
    grid(
        app,
        """api.setFilterModel({description: {
             filterType: "text", type: "contains", filter: "DINER"}});
           api.applyColumnState({state: [{colId: "txn_date", sort: "asc"}]});""",
    )
    # The rows filtered away fade out first.
    settle(app.page)
    open_first_row(app)
    app.page.locator('.fern-line[data-line="group"] .fern-line-link').click()
    app.page.wait_for_selector(".modal.show")

    fresh(app, 1440)
    app.page.locator("#transactions-grid .fern-likely").first.click()
    app.page.wait_for_selector(".modal.show")
    assert app.page.locator(".fern-opened").count() == 0


def test_a_joint_accounts_payer_names_both_people(app: OpenApp) -> None:
    """Check: the box says both names, and one person can still be chosen."""
    fresh(app, 1440)
    grid(
        app,
        """api.setFilterModel({description: {
             filterType: "text", type: "contains", filter: "JOINT"}});""",
    )
    settle(app.page)
    shown = grid(app, "return api.getDisplayedRowAtIndex(0).data.description;")
    assert shown == JOINT_TEXT
    open_first_row(app)
    box = app.page.locator('.fern-line[data-line="paid_by"] select')

    assert box.input_value() == BOTH
    assert box.locator("option:checked").inner_text() == "Kira and Lennox"


def shown_dates(app: OpenApp) -> list[str]:
    """Give each shown row's date, in the order on screen."""
    return grid(
        app,
        """const found = [];
           api.forEachNodeAfterFilterAndSort(
             (node) => found.push(node.data.txn_date));
           return found;""",
    )


@pytest.mark.parametrize("width", [700, 1440])
def test_the_list_opens_with_the_newest_rows_first(app: OpenApp, width: int) -> None:
    """Check: newest at the top, also where the Date column has left."""
    fresh(app, width)

    dates = shown_dates(app)

    assert dates == sorted(dates, reverse=True)
    assert dates[0] != dates[-1]
    assert app.page.locator("#transactions-also").is_hidden()


def test_a_sort_you_choose_replaces_newest_first(app: OpenApp) -> None:
    """Check: a click on the Date heading turns it round, and it stays."""
    fresh(app, 1440)
    app.page.locator('#transactions-grid .ag-header-cell[col-id="txn_date"]').click()
    app.page.locator('#transactions-grid .ag-header-cell[col-id="txn_date"]').click()
    settle(app.page)
    chosen = shown_dates(app)

    resize(app, 900)
    app.page.locator("#transactions-search").fill("SAMPLE")
    app.page.keyboard.press("Enter")
    settle(app.page)

    assert chosen == sorted(chosen)
    assert shown_dates(app) == sorted(shown_dates(app))


# Where the list and the pinned filter bar stand once the page is scrolled to the list.
LIST_IN_VIEW = """() => {
  const list = document.getElementById("transactions-grid");
  const line = document.querySelector(".fern-transactions-line");
  const height = document.querySelector(".fern-filter-bar").offsetHeight;
  // The pinned bar stands 8px under the window's top, with 8px of page color around it.
  window.scrollBy({
    top: line.getBoundingClientRect().top - (8 + height + 8), behavior: "instant",
  });
  const box = list.getBoundingClientRect();
  return {
    height: box.height,
    below_bar: line.getBoundingClientRect().top - document
      .querySelector(".fern-filter-bar").getBoundingClientRect().bottom,
    under_list: window.innerHeight - box.bottom,
  };
}"""


@pytest.mark.parametrize("window_height", [900, 1200])
def test_the_list_and_its_windows_use_the_windows_height(
    app: OpenApp, window_height: int
) -> None:
    """Check: 051 and 054, the line and the list fill the window below the bar."""
    app.page.set_viewport_size({"width": 1440, "height": window_height})
    app.page.goto(app.address + "/transactions")
    app.page.wait_for_selector('#transactions-grid .ag-row [col-id="description"]')
    settle(app.page)

    shown = app.page.evaluate(LIST_IN_VIEW)

    assert shown["height"] > 600
    assert 0 <= shown["below_bar"] <= 10, shown
    assert 0 <= shown["under_list"] <= 10, shown

    # With the list at its last row, the wheel goes on to move the page.
    app.page.evaluate("() => window.scrollTo(0, 0)")
    app.page.mouse.move(700, window_height - 100)
    grid(app, "api.ensureIndexVisible(api.getDisplayedRowCount() - 1, 'bottom');")
    app.page.mouse.wheel(0, 5000)
    app.page.wait_for_function("() => window.scrollY > 0")

    app.page.evaluate("() => window.scrollTo(0, 0)")
    app.page.locator("#transactions-grid .fern-likely").first.click()
    app.page.locator("#refund-window .ag-root-wrapper").wait_for(state="attached")
    app.page.locator("#refund-pick-another").click()
    results = app.page.locator("#refund-results")
    results.wait_for()
    assert results.bounding_box()["height"] == max(260, window_height - 560)
    link = app.page.locator("#refund-link").bounding_box()
    assert link["y"] + link["height"] <= window_height
