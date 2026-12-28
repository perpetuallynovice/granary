"""Time how smoothly the Map moves, on the invented household.

    .venv/bin/python tools/measure_map.py
    .venv/bin/python tools/measure_map.py --crowded

It builds an invented database in a temporary folder, starts the app on it, and opens
Overview in the Chrome already on this computer. It then drags the Map and scrolls to
zoom it, and writes down the time between one picture on the screen and the next. It
prints the middle value, the value that 95% of the pictures stay below, and the worst
one, at full width and at half width, and how long the Map took to appear.

For half width it places the Map beside Account Totals, inside this tool only.

With `--crowded` it adds 40 invented places and 60 flights to the invented database,
and opens a bundle before it measures: a harder case than the sample.

Like `tools/screenshots.py` it takes no database path, and it refuses any database that
was not invented.

Words for a beginner: a *picture* here is one redraw of the screen. A screen redraws
about 60 times a second, every 17 milliseconds. A drag looks smooth while no picture
takes much longer than that.
"""

import datetime
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

import dash

# A script in tools/ does not see the project's own folders by itself.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.visuals.visual import PlacedVisual  # noqa: E402
from finance import credentials, db, flights, people, places  # noqa: E402
from tools import screenshots  # noqa: E402

WINDOW = {"width": 1440, "height": 900}
MAP_PLACE = "overview-map"
BESIDE = PlacedVisual("overview-accounts", "account-totals")

DRAG_STEPS = 60
DRAG_STEP_PIXELS = 4
ZOOM_STEPS = 15
AFTER_ZOOM_MILLISECONDS = 200
SCROLL_AMOUNT = 120
STEP_MILLISECONDS = 16
ZOOM_STEP_MILLISECONDS = 50
SETTLE_MILLISECONDS = 1000
SHARE_BELOW = 0.95

MAP_SELECTOR = f'[data-place="{MAP_PLACE}"] .fern-map'
# The Map marks itself `data-ready` once it is drawn.
MAP_IS_READY = f"""
() => document.querySelector('[data-place="{MAP_PLACE}"] .fern-map[data-ready]')
  !== null
"""
# The bundle's line itself: its words may have no room.
BUNDLE_SELECTOR = f'[data-place="{MAP_PLACE}"] g.fern-map-bundle .fern-map-hit'

CROWD_PLACES = 40
CROWD_FLIGHTS = 60
# Every so many flights go between the first two airports, so that there is a bundle.
BUSY_ROUTE_EVERY = 4
CROWD_AIRPORTS = 12

# Note the time of every new picture until told to stop.
START_RECORDING = """
() => {
  window.gaps = [];
  window.recording = true;
  let last = null;
  const look = (now) => {
    if (last !== null) window.gaps.push(now - last);
    last = now;
    if (window.recording) requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
}
"""
STOP_RECORDING = "() => { window.recording = false; return window.gaps; }"


def crowd(database_path: Path, today: datetime.date) -> None:
    """Add 40 invented places with a stay this year, and 60 invented flights.

    Args:
        database_path: The invented database. Anything else is refused.
        today: Today's date.

    Raises:
        ValueError: If the database was not invented.
    """
    screenshots.check_database(database_path)
    connection = db.connect(database_path)
    try:
        everybody = people.read_household(connection).everyone_id
        for number in range(CROWD_PLACES):
            # Spread over the world in a loose grid.
            latitude = -40 + (number * 23) % 95
            longitude = -150 + (number * 67) % 310
            place = places.add_place(
                connection, f"Invented town {number}", latitude, longitude
            )
            connection.execute(
                "INSERT INTO stays (place_id, person, start_date, end_date)"
                " VALUES (?, ?, ?, ?)",
                (
                    place,
                    everybody,
                    f"{today.year}-01-01",
                    f"{today.year}-01-{number % 20 + 2:02d}",
                ),
            )
        codes = [f"Q{chr(65 + n)}Z" for n in range(CROWD_AIRPORTS)]
        for number, code in enumerate(codes):
            latitude, longitude = -30 + number * 7, -140 + number * 26
            flights.save_airport(
                connection, code, f"Invented {code}", latitude, longitude
            )
        for number in range(CROWD_FLIGHTS):
            start, end = codes[0], codes[1]
            if number % BUSY_ROUTE_EVERY:
                start = codes[number % CROWD_AIRPORTS]
                end = codes[(number * 5 + 1) % CROWD_AIRPORTS]
                if start == end:
                    end = codes[(number + 3) % CROWD_AIRPORTS]
            # Three in four have been flown; the others are still to come.
            day = today + datetime.timedelta(days=(number % 4 - 2) * 40 - 1)
            day = max(day, datetime.date(today.year, 1, 1))
            flights.add_flight(connection, start, end, flights.ONE_WAY, day)
        connection.commit()
    finally:
        connection.close()


def percentile(values: list[float], share: float) -> float:
    """Give the value that `share` of the values are at or below.

    Args:
        values: At least one number.
        share: Between 0 and 1, such as 0.95.

    Returns:
        One of the values.
    """
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)) - 1, 0)]


def summary(name: str, gaps: list[float]) -> str:
    """Write one line of results, in milliseconds."""
    middle = statistics.median(gaps)
    below = percentile(gaps, SHARE_BELOW)
    return f"  {name}: middle {middle:.0f}, 95% {below:.0f}, worst {max(gaps):.0f} ms"


def _drag(page: object, x: float, y: float) -> list[float]:
    """Drag the Map to and fro and give the gaps between pictures."""
    page.mouse.move(x, y)
    page.evaluate(START_RECORDING)
    page.mouse.down()
    for step in range(1, DRAG_STEPS + 1):
        # Out for the first half, back for the second, so the Map stays in view.
        along = min(step, DRAG_STEPS - step) * DRAG_STEP_PIXELS
        page.mouse.move(x - along, y + along / 2)
        page.wait_for_timeout(STEP_MILLISECONDS)
    page.mouse.up()
    return page.evaluate(STOP_RECORDING)


def _zoom(page: object, x: float, y: float) -> list[float]:
    """Scroll in and then out over the Map and give the gaps between pictures."""
    page.mouse.move(x, y)
    page.evaluate(START_RECORDING)
    for step in range(ZOOM_STEPS):
        inward = step < ZOOM_STEPS * 2 // 3
        page.mouse.wheel(0, -SCROLL_AMOUNT if inward else SCROLL_AMOUNT)
        page.wait_for_timeout(ZOOM_STEP_MILLISECONDS)
    # Long enough for the words to be placed, short enough not to count rest.
    page.wait_for_timeout(AFTER_ZOOM_MILLISECONDS)
    return page.evaluate(STOP_RECORDING)


def measure_page(
    browser: object, address: str, open_bundle: bool
) -> tuple[float, list, list]:
    """Open Overview at its Map and time it.

    Args:
        browser: A Playwright browser.
        address: The app's address.
        open_bundle: Open a bundle of flights before measuring.

    Returns:
        Seconds until the Map appeared once it was asked for, the gaps while
        dragging, and the gaps while zooming.
    """
    context = browser.new_context(viewport=WINDOW)
    context.route("**/*", screenshots._block_outside)
    page = context.new_page()
    asked: list[float] = []

    def note_request(request: object) -> None:
        """Note when the page first asks Python to draw the Map."""
        body = request.post_data or ""
        if "_dash-update-component" in request.url and _asks_for_map(body):
            asked.append(time.perf_counter())

    page.on("request", note_request)
    try:
        # "/#map" leads to the Map, which is then the first chart asked for.
        page.goto(address + "/#map")
        page.wait_for_function(MAP_IS_READY)
        appeared = time.perf_counter() - asked[0]

        # Let the other charts finish, so only the Map is measured.
        page.wait_for_load_state("networkidle")
        page.locator(MAP_SELECTOR).first.scroll_into_view_if_needed()
        page.wait_for_timeout(SETTLE_MILLISECONDS)
        if open_bundle:
            page.locator(BUNDLE_SELECTOR).first.focus()
            page.keyboard.press("Enter")
            page.wait_for_timeout(SETTLE_MILLISECONDS)
        box = page.locator(MAP_SELECTOR).first.bounding_box()
        x = box["x"] + box["width"] / 2
        y = box["y"] + box["height"] / 2
        return appeared, _drag(page, x, y), _zoom(page, x, y)
    finally:
        context.close()


def _asks_for_map(body: str) -> bool:
    """Say whether a request to Dash is the one that draws the Map."""
    if "visual-turn" not in body:
        return False
    inputs = json.loads(body).get("inputs", [])
    return MAP_PLACE in json.dumps(inputs)


def measure(browser: object, database_path: Path, label: str, is_crowded: bool) -> None:
    """Start the app on an invented database and print the Map's times at both widths.

    The app is started once: Dash hands its callbacks to the first app only.

    Args:
        browser: A Playwright browser.
        database_path: The invented database.
        label: What is added to the headings.
        is_crowded: Open a bundle of flights before measuring.

    Raises:
        ValueError: If the database was not invented.
    """
    screenshots.check_database(database_path)
    with screenshots.running_app(database_path) as (address, _pages):
        # The page reads its list of charts from its own module each time it is built.
        dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
        full_list = dashboard.OVERVIEW_VISUALS
        half_list = (BESIDE, PlacedVisual(MAP_PLACE, "map-places", anchor="map"))
        for width, visuals in (("Full", full_list), ("Half", half_list)):
            dashboard.OVERVIEW_VISUALS = visuals
            appeared, drag, zoom = measure_page(browser, address, is_crowded)
            print(f"{width} width{label} (the Map appeared after {appeared:.2f} s)")
            print(summary("drag", drag))
            print(summary("zoom", zoom))
        dashboard.OVERVIEW_VISUALS = full_list


def main(argv: list[str] | None = None) -> int:
    """Build the sample and time the Map at both widths.

    Args:
        argv: The arguments, or None to use the real command line.

    Returns:
        0.
    """
    from playwright.sync_api import sync_playwright

    is_crowded = "--crowded" in (sys.argv[1:] if argv is None else argv)
    label = " (crowded, a bundle open)" if is_crowded else ""

    with tempfile.TemporaryDirectory() as temporary:
        # An empty secrets folder: the app can find no saved bank connection.
        credentials.SECRETS_FOLDER = Path(temporary) / "secrets"
        sample = screenshots.build_sample(Path(temporary), datetime.date.today())
        if is_crowded:
            crowd(sample, datetime.date.today())
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            measure(browser, sample, label, is_crowded)
            browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
