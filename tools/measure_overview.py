"""Measure how long a page of visuals takes to open, on the invented household.

    .venv/bin/python tools/measure_overview.py
    .venv/bin/python tools/measure_overview.py --page /investments

Without `--page` it measures Overview. It builds an invented database in a temporary
folder, starts the app on it, opens the page five times in the Chrome already on this
computer, and prints two times:

* until the first chart is there, and
* until every chart inside the window is there.

Each opening starts with nothing kept in memory, like the first one after the app was
started. The *middle* of the five values is the one to compare: one slow run, because
the computer was busy, does not change it.

It cannot measure the real database: it takes no path, and it uses the same checks as
`tools/screenshots.py`, which refuses any database that was not invented.
"""

import argparse
import datetime
import statistics
import sys
import tempfile
from pathlib import Path

# A script in tools/ does not see the project's own folders by itself.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import database  # noqa: E402
from finance import credentials  # noqa: E402
from tools import screenshots  # noqa: E402

HOW_MANY_TIMES = 5
WINDOW = {"width": 1440, "height": 900}

# Runs in the page from its very start. It looks at every new picture on the screen
# (about 60 a second) and notes when a chart is there. `performance.now()` counts the
# milliseconds since the page was asked for.
NOTE_THE_TIMES = """
window.measured = {};
(function look() {
  const places = Array.from(document.querySelectorAll("[data-place]"));
  const seen = places.filter((one) => one.getBoundingClientRect().top < innerHeight);
  // A Plotly chart is there once its lines and bars are drawn, not just its place.
  const isThere = (one) => one.querySelector('[data-state="drawn"]') &&
    Array.from(one.querySelectorAll(".dash-graph")).every(
      (graph) => graph.querySelector(".main-svg")
    );
  if (!measured.first && places.some(isThere)) measured.first = performance.now();
  if (seen.length && seen.every(isThere)) measured.visible = performance.now();
  if (!measured.visible) requestAnimationFrame(look);
})();
"""


def open_once(browser: object, address: str, page_path: str) -> tuple[float, float]:
    """Open a page in a fresh browser window and time it.

    Args:
        browser: A Playwright browser.
        address: The app's address.
        page_path: The page to open, such as "/investments".

    Returns:
        Milliseconds until the first chart, and until all visible charts.
    """
    # Forget what an earlier opening has read, so that each one is a first one.
    database._kept = None
    context = browser.new_context(viewport=WINDOW)
    context.route("**/*", screenshots._block_outside)
    context.add_init_script(NOTE_THE_TIMES)
    page = context.new_page()
    try:
        page.goto(address + page_path)
        page.wait_for_function("window.measured.visible !== undefined")
        measured = page.evaluate("window.measured")
        return measured["first"], measured["visible"]
    finally:
        context.close()


def main(argv: list[str] | None = None) -> int:
    """Build the sample, open the page several times, and print the middle values.

    Args:
        argv: The arguments (without the program name); None uses the real ones.

    Returns:
        0 when it was measured.
    """
    parser = argparse.ArgumentParser(description="Time a page on invented data.")
    parser.add_argument("--page", default="/", metavar="/path")
    page_path = parser.parse_args(argv).page
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as temporary:
        # An empty secrets folder: the app can find no saved bank connection.
        credentials.SECRETS_FOLDER = Path(temporary) / "secrets"
        sample = screenshots.build_sample(Path(temporary), datetime.date.today())
        screenshots.check_database(sample)
        with screenshots.running_app(sample) as (address, _pages):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chrome")
                # The first opening also starts parts of the server. It is not counted.
                open_once(browser, address, page_path)
                times = [
                    open_once(browser, address, page_path)
                    for _ in range(HOW_MANY_TIMES)
                ]
                browser.close()

    for name, values in zip(
        ("First chart", "Visible charts"), zip(*times, strict=True), strict=True
    ):
        listed = ", ".join(f"{value / 1000:.2f}" for value in values)
        middle = statistics.median(values) / 1000
        print(f"{name}: {middle:.2f} s (each time: {listed})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
