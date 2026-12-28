"""Picture the app's pages, filled with the invented household.

    .venv/bin/python tools/screenshots.py specs/<feature>
    .venv/bin/python tools/screenshots.py specs/<feature> --page /review --page /
    .venv/bin/python tools/screenshots.py specs/<feature> --page /transactions \
        --width 1920 --open-row "HARBOUR"
    .venv/bin/python tools/screenshots.py specs/<feature> --page / --select "Food"

For every page it saves a full-length picture at a wide and a narrow window
into `<feature folder>/screenshots/` (plus one picture of Review with the side
bar held open), and beside each a small `.json` file of
measurements (sideways scrolling, fonts, colors, column headings, cut-off
text) that a checker can read without opening a browser.

It can only ever show invented data. There is no option to choose a database:
each run builds a fresh sample in a temporary folder, points the secrets
folder at an empty one, and refuses any connection that leaves this computer.

Words for a beginner: *Playwright* is a library that drives a web browser from
Python, here the Chrome already installed. *Headless* means the browser runs
without a window.
"""

import argparse
import contextlib
import datetime
import json
import logging
import re
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

PROJECT_FOLDER = Path(__file__).resolve().parent.parent

# Running a file inside `tools/` does not put the project on Python's search
# path, so add it before importing the app's own packages.
sys.path.insert(0, str(PROJECT_FOLDER))

from finance import (  # noqa: E402  (must come after the path line above)
    credentials,
    db,
    real_database,
    sample_data,
    sample_redesign,
)

WINDOW_WIDTHS = (1440, 900)
WINDOW_HEIGHT = 900
HOST = "127.0.0.1"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# How long one page may take to load and finish drawing.
PAGE_TIMEOUT_MILLISECONDS = 30_000
# Charts animate briefly after their data arrives.
SETTLE_MILLISECONDS = 700

# The one extra picture: this page with the cursor resting on the side bar, so
# that the open bar can be checked too.
SIDE_BAR_PAGE = "/review"
SIDE_BAR_SELECTOR = ".fern-side-bar"
SIDE_BAR_PICTURE_SUFFIX = "-sidebar"

# `--open-row` clicks the arrow of the first list row that holds the given text.
ROW_SELECTOR = ".ag-center-cols-container .ag-row"
ARROW_SELECTOR = '[col-id="arrow"] button'
OPEN_PICTURE_SUFFIX = "-open"
# A part of a chart that can be selected (a line of the list beside the ring).
PART_SELECTOR = "button[data-part]"
SELECTED_PICTURE_SUFFIX = "-selected"

# A long list only draws the rows near the screen, so the wanted row is scrolled
# to first. Runs inside the page; does nothing on a page without such a list.
SCROLL_TO_ROW = """
async (text) => {
  const names = ["transactions-grid", "review-grid"];
  const name = names.find((one) => document.getElementById(one));
  if (!name) return;
  const api = await window.dash_ag_grid.getApiAsync(name);
  let found = null;
  api.forEachNodeAfterFilterAndSort((node) => {
    if (!found && String(node.data.description).includes(text)) found = node;
  });
  if (found) api.ensureNodeVisible(found, "middle");
}
"""

# True once Dash has no callback running and nothing still shows as loading.
PAGE_IS_DRAWN = """
() => document.title !== "Updating..."
    && document.querySelector('[data-dash-is-loading="true"]') === null
    && Array.from(document.querySelectorAll('[data-place] .dash-graph'))
      .every((graph) => graph.querySelector(".main-svg"))
    && Array.from(document.querySelectorAll(".fern-map"))
      .every((map) => map.hasAttribute("data-ready"))
    && document.querySelector('#_pages_content')?.children.length > 0
"""

# Some tables, and the charts of Overview, are only drawn once they have been near the
# screen. So walk down the page a window at a time, wait for each chart in the window
# (but not for ever), and come back to the top.
SCROLL_THROUGH_PAGE = """
async () => {
  const pause = () => new Promise((done) => setTimeout(done, 150));
  for (let y = 0; y < document.documentElement.scrollHeight;
       y += window.innerHeight) {
    window.scrollTo(0, y);
    await pause();
    const isWaiting = () => Array.from(
      document.querySelectorAll('[data-state="outline"]')
    ).some((one) => one.getBoundingClientRect().top < window.innerHeight);
    for (let i = 0; i < 100 && isWaiting(); i += 1) await pause();
  }
  window.scrollTo(0, 0);
}
"""

# Runs inside the page and reads what the look checker needs.
MEASURE_PAGE = """
() => {
  const visible = (el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0
      && getComputedStyle(el).visibility !== "hidden";
  };
  const hex = (color) => {
    const parts = color.match(/[\\d.]+/g);
    if (!parts || (parts.length === 4 && Number(parts[3]) === 0)) return null;
    return "#" + parts.slice(0, 3)
      .map((n) => Math.round(Number(n)).toString(16).padStart(2, "0")).join("");
  };
  const fonts = new Set(), texts = new Set(), backgrounds = new Set();
  const clipped = [];
  for (const el of document.querySelectorAll("body *")) {
    if (!visible(el)) continue;
    const style = getComputedStyle(el);
    const background = hex(style.backgroundColor);
    if (background) backgrounds.add(background);
    const ownText = [...el.childNodes]
      .filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim();
    if (!ownText) continue;
    fonts.add(style.fontFamily.split(",")[0].replaceAll('"', "").trim());
    const color = hex(style.color);
    if (color) texts.add(color);
    if (style.overflow !== "visible" && el.scrollWidth > el.clientWidth + 1) {
      clipped.push(ownText.slice(0, 80));
    }
  }
  const grids = [...document.querySelectorAll(".ag-root-wrapper")].filter(visible);
  const charts = [...document.querySelectorAll(".js-plotly-plot")].filter(visible);
  return {
    page_width: document.documentElement.scrollWidth,
    fonts: [...fonts].sort(),
    text_colors: [...texts].sort(),
    background_colors: [...backgrounds].sort(),
    grid_columns: grids.map((grid) =>
      [...grid.querySelectorAll(".ag-header-cell-text")].map((h) => h.textContent)),
    clipped_text: clipped,
    charts: charts.map((chart) => {
      const box = chart.getBoundingClientRect();
      return {x: Math.round(box.x), y: Math.round(box.y + window.scrollY),
              width: Math.round(box.width), height: Math.round(box.height)};
    }),
  };
}
"""


def page_name(path: str) -> str:
    """Turn a page's address into a file name (`/` becomes `overview`).

    An address may say what to open, such as `/data?open=accounts`; that is
    kept in the name (`data-open-accounts`), without characters a file name
    should not hold.
    """
    page, _, query = path.partition("?")
    name = page.strip("/").replace("/", "-") or "overview"
    if query:
        name += "-" + re.sub(r"[^A-Za-z0-9_]+", "-", query).strip("-")
    return name


def unknown_pages(wanted: list[str], every_page: list[str]) -> list[str]:
    """List the asked-for addresses whose page the app does not have."""
    return [path for path in wanted if path.partition("?")[0] not in every_page]


def is_local_address(address: object) -> bool:
    """Say whether a network address stays on this computer.

    Args:
        address: What Python is about to connect to: `(host, port, ...)` for
            a network connection, or a file path for a local socket.

    Returns:
        True when nothing leaves the computer.
    """
    if not isinstance(address, tuple):
        return True
    return address[0] in LOCAL_HOSTS


def _refuse_outside_connections(event: str, arguments: tuple) -> None:
    """Audit hook: stop Python connecting to anything but this computer."""
    if event == "socket.connect" and not is_local_address(arguments[1]):
        raise RuntimeError("the screenshot run must not use the internet")


def check_database(database_path: Path) -> None:
    """Refuse to show anything but the invented household.

    Args:
        database_path: The database about to be opened by the app.

    Raises:
        ValueError: If it is the real database or holds any account that is
            not from the invented bank.
        migrations.OldDatabaseError: If an older version of the app made it.
    """
    if real_database.is_real_database(database_path):
        raise ValueError("refused: that is the real database")

    db.check_layout(database_path)
    connection = db.connect(database_path)
    try:
        other_banks = connection.execute(
            "SELECT COUNT(*) FROM accounts WHERE bank <> ?",
            (sample_data.SAMPLE_BANK,),
        ).fetchone()[0]
    finally:
        connection.close()
    if other_banks:
        raise ValueError("refused: the database holds accounts that are not invented")


def build_sample(folder: Path, as_of: datetime.date) -> Path:
    """Make a fresh invented database in `folder` and give its path."""
    database_path = folder / "sample.db"
    connection = db.open_or_create(database_path)
    try:
        sample_data.create_sample_household(connection)
        sample_redesign.add_redesign_layer(connection, as_of)
        sample_redesign.add_refund_examples(connection, as_of)
        sample_redesign.add_review_examples(connection, as_of)
    finally:
        connection.close()
    return database_path


def add_deleted_rows(database_path: Path, as_of: datetime.date) -> None:
    """Delete a few invented rows, so the page "Deleted" has something to picture.

    This is not part of `build_sample`: tests use that one and count its rows.
    """
    connection = db.connect(database_path)
    try:
        sample_redesign.add_deleted_examples(connection, as_of)
    finally:
        connection.close()


@contextlib.contextmanager
def running_app(database_path: Path) -> Iterator[tuple[str, list[str]]]:
    """Serve the app on a free port for the length of a `with` block.

    `app.main.main` is deliberately NOT used: it starts a bank sync.

    Args:
        database_path: The invented database.

    Yields:
        The app's address and every page path in menu order.
    """
    import dash
    from werkzeug.serving import make_server

    from app import main

    # The server would otherwise print a line for every file it sends.
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    dash_app = main.create_app(database_path)
    pages = [page["path"] for page in dash.page_registry.values()]

    # Port 0 means "any free port", so a running real app is never pictured.
    server = make_server(HOST, 0, dash_app.server, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{HOST}:{server.server_port}", pages
    finally:
        server.shutdown()
        thread.join()


def _block_outside(route: object) -> None:
    """Let the browser fetch from this computer only."""
    if urlparse(route.request.url).hostname in LOCAL_HOSTS:
        route.continue_()
    else:
        route.abort()


def _grow_window(page: object, width: int) -> None:
    """Make the window as tall as the page before picturing it, if that is safe.

    Chrome can leave a table far below the window blank in a full-page picture.
    A window as tall as the page avoids that. A page that sizes itself from the
    window would stretch, so its height changes; then the window is put back.

    Args:
        page: A Playwright page that has finished drawing.
        width: The window width in pixels.
    """
    height = page.evaluate("() => document.documentElement.scrollHeight")
    page.set_viewport_size({"width": width, "height": max(height, WINDOW_HEIGHT)})
    page.wait_for_timeout(SETTLE_MILLISECONDS)

    new_height = page.evaluate("() => document.documentElement.scrollHeight")
    if new_height > max(height, WINDOW_HEIGHT):
        page.set_viewport_size({"width": width, "height": WINDOW_HEIGHT})
        page.wait_for_timeout(SETTLE_MILLISECONDS)


def picture_name(
    path: str,
    width: int,
    open_side_bar: bool,
    open_row: str | None = None,
    select: str | None = None,
) -> str:
    """Name one picture's files, such as `review-sidebar-1440`."""
    suffix = SIDE_BAR_PICTURE_SUFFIX if open_side_bar else ""
    extras = ((OPEN_PICTURE_SUFFIX, open_row), (SELECTED_PICTURE_SUFFIX, select))
    for extra, text in extras:
        if text:
            words = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
            suffix += f"{extra}-{words}"
    return f"{page_name(path)}{suffix}-{width}"


def _open_row(page: object, text: str) -> None:
    """Click the arrow of the first list row holding `text`, and let it open."""
    page.evaluate(SCROLL_TO_ROW, text)
    page.wait_for_timeout(SETTLE_MILLISECONDS)
    row = page.locator(ROW_SELECTOR, has_text=text).first
    row.locator(ARROW_SELECTOR).click()
    page.wait_for_function(PAGE_IS_DRAWN)
    page.wait_for_timeout(SETTLE_MILLISECONDS)


def _select_part(page: object, text: str) -> None:
    """Click the part of a chart that holds `text`, and let the page follow."""
    page.locator(PART_SELECTOR, has_text=text).first.click()
    page.mouse.move(0, 0)
    page.wait_for_timeout(SETTLE_MILLISECONDS)
    page.wait_for_function(PAGE_IS_DRAWN)


def photograph(
    browser: object,
    address: str,
    path: str,
    width: int,
    folder: Path,
    open_side_bar: bool = False,
    open_row: str | None = None,
    select: str | None = None,
) -> None:
    """Save one page at one width, with its measurements.

    Args:
        browser: A Playwright browser.
        address: The app's address.
        path: The page to open, such as `/review`.
        width: The window width in pixels.
        folder: Where the two files go.
        open_side_bar: Rest the cursor on the side bar before picturing, so it
            is shown open.
        open_row: Open the list row holding this text before picturing.
        select: Select the part of a chart holding this text before picturing.

    Raises:
        RuntimeError: If the page reported an error. The picture is kept so it
            can be looked at.
    """
    context = browser.new_context(viewport={"width": width, "height": WINDOW_HEIGHT})
    context.route("**/*", _block_outside)
    page = context.new_page()
    page.set_default_timeout(PAGE_TIMEOUT_MILLISECONDS)

    # Collect anything that went wrong while the page drew itself.
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response",
        lambda reply: (
            reply.status >= 400
            and errors.append(f"HTTP {reply.status} from {urlparse(reply.url).path}")
        ),
    )

    try:
        page.goto(address + path, wait_until="networkidle")
        page.wait_for_function(PAGE_IS_DRAWN)
        page.evaluate("() => document.fonts.ready.then(() => true)")
        page.evaluate(SCROLL_THROUGH_PAGE)
        page.wait_for_function(PAGE_IS_DRAWN)
        page.wait_for_timeout(SETTLE_MILLISECONDS)

        if open_row:
            _open_row(page, open_row)
        if select:
            _select_part(page, select)

        stem = folder / picture_name(path, width, open_side_bar, open_row, select)
        if open_side_bar:
            page.hover(SIDE_BAR_SELECTOR)
            page.wait_for_timeout(SETTLE_MILLISECONDS)
        # Measure first, in the ordinary window a person would have.
        measured = {"page": path, "window_width": width}
        measured.update(page.evaluate(MEASURE_PAGE))
        _grow_window(page, width)
        # Resizing can move the bar away from under the cursor.
        if open_side_bar:
            page.hover(SIDE_BAR_SELECTOR)
            page.wait_for_timeout(SETTLE_MILLISECONDS)
        page.screenshot(path=f"{stem}.png", full_page=True)
        measured["errors"] = errors
        Path(f"{stem}.json").write_text(json.dumps(measured, indent=2) + "\n")
    finally:
        context.close()

    if errors:
        raise RuntimeError("; ".join(errors))


def photograph_all(
    address: str,
    paths: list[str],
    folder: Path,
    widths: tuple[int, ...] = WINDOW_WIDTHS,
    open_row: str | None = None,
    select: str | None = None,
) -> list[str]:
    """Picture every page at every width.

    Args:
        address: The app's address.
        paths: The pages.
        folder: Where the files go.
        widths: The window widths to picture each page at.
        open_row: Open the list row holding this text on each page.
        select: Select the part of a chart holding this text on each page.

    Returns:
        A line for each page that failed.
    """
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    failures = []
    with sync_playwright() as playwright:
        # `channel="chrome"` uses the installed Chrome, so nothing is downloaded.
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except PlaywrightError as error:
            return [f"could not start Google Chrome (is it installed?): {error}"]

        shots = [(path, width, False) for path in paths for width in widths]
        if SIDE_BAR_PAGE in paths:
            shots.append((SIDE_BAR_PAGE, widths[0], True))

        for path, width, open_side_bar in shots:
            name = picture_name(path, width, open_side_bar, open_row, select)
            try:
                photograph(
                    browser,
                    address,
                    path,
                    width,
                    folder,
                    open_side_bar,
                    open_row,
                    select,
                )
            except (PlaywrightError, RuntimeError) as error:
                failures.append(f"{name}: {error}")
            else:
                print(f"  {name}")
        browser.close()
    return failures


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Picture the app on invented data.")
    parser.add_argument("feature_folder", type=Path)
    parser.add_argument("--page", action="append", dest="pages", metavar="/path")
    parser.add_argument("--width", action="append", dest="widths", type=int)
    parser.add_argument("--open-row", metavar="TEXT")
    parser.add_argument("--select", metavar="TEXT")
    parser.add_argument(
        "--as-of", type=datetime.date.fromisoformat, default=datetime.date.today()
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Build the sample, start the app, and picture the pages.

    Args:
        argv: The arguments, or None to use the real command line.

    Returns:
        0 when every page was pictured cleanly, else 1.
    """
    arguments = parse_arguments(argv)
    folder = arguments.feature_folder / "screenshots"

    with tempfile.TemporaryDirectory() as temporary:
        # An empty secrets folder: the app can find no saved bank connection.
        credentials.SECRETS_FOLDER = Path(temporary) / "secrets"
        sys.addaudithook(_refuse_outside_connections)

        database_path = build_sample(Path(temporary), arguments.as_of)
        add_deleted_rows(database_path, arguments.as_of)
        check_database(database_path)

        with running_app(database_path) as (address, every_page):
            wanted = arguments.pages or every_page
            unknown = unknown_pages(wanted, every_page)
            if unknown:
                print(f"No such page: {', '.join(unknown)}", file=sys.stderr)
                return 1
            folder.mkdir(parents=True, exist_ok=True)
            widths = tuple(arguments.widths or WINDOW_WIDTHS)
            failures = photograph_all(
                address, wanted, folder, widths, arguments.open_row, arguments.select
            )

    for failure in failures:
        print(f"FAILED {failure}", file=sys.stderr)
    print(f"Pictures are in {folder}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
