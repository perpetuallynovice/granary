"""Browser tests of the Map on Overview: the year menu, moving, and flights.

Dragging, zooming, the year menu and the tick box happen in the browser, so these open
the page in Chrome on the invented household. Each test opens the page in a new tab.
"""

import contextlib
import datetime
import json
import logging
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import dash
import pytest
from page_waits import COUNT_REQUESTS, wait_until_still
from werkzeug.serving import make_server

from app import database
from app.visuals.visual import PlacedVisual
from finance import credentials, db
from tools import measure_map, screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

# These tests drive Chrome; one worker runs them all with one browser.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("visuals")]

PLACE = '[data-place="overview-map"]'
SECOND = '[data-place="overview-map-two"]'
THIS_YEAR = datetime.date.today().year
LAST_YEAR = THIS_YEAR - 1
# On January 1 nothing has been flown this year yet, so there is no bundle to open.
NEEDS_A_FLOWN_DAY = pytest.mark.skipif(
    datetime.date.today().timetuple().tm_yday == 1,
    reason="no flight of this year is flown on January 1",
)


def _fly_this_year(sample: Path, today: datetime.date) -> None:
    """Keep the sample's five flights to Sydney in this year, so they stay a bundle.

    The sample dates them some months back, which early in a year is last year.
    """
    with contextlib.closing(db.connect(sample)) as connection, connection:
        connection.execute(
            "UPDATE flights SET depart_date = max(depart_date, ?)"
            " WHERE origin_code = 'AKL' AND destination_code = 'SYD'"
            " AND depart_date >= ?",
            (
                datetime.date(today.year, 1, 1).isoformat(),
                (today - datetime.timedelta(days=300)).isoformat(),
            ),
        )


@pytest.fixture(scope="module")
def site(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, object]]:
    """Serve the invented household and start Chrome, once for this file."""
    folder = tmp_path_factory.mktemp("map-browser")
    sample = screenshots.build_sample(folder, datetime.date.today())
    screenshots.check_database(sample)
    _fly_this_year(sample, datetime.date.today())
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(credentials, "SECRETS_FOLDER", folder / "secrets")
        # Remembered first, so the other tests get their database back afterwards.
        patch.setattr(database, "_database_path", database._database_path)
        database.prepare_database(sample)
        server = make_server("127.0.0.1", 0, dash_app.server, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with playwright_api.sync_playwright() as p:
                try:
                    browser = p.chromium.launch(channel="chrome")
                except playwright_api.Error:
                    pytest.skip("Google Chrome is not installed on this computer")
                yield f"http://127.0.0.1:{server.server_port}", browser
                browser.close()
        finally:
            server.shutdown()
            thread.join()


class MapTab:
    """One browser tab on the sample app, with the few steps the tests share."""

    def __init__(self, page: object, address: str) -> None:
        """Keep what is asked of the app, and every script error."""
        self.page = page
        self.address = address
        self.draws: list[str] = []
        self.requests: list[str] = []
        self.errors: list[str] = []
        page.on("request", self._note)
        page.on("pageerror", lambda error: self.errors.append(str(error)))

    def _note(self, request: object) -> None:
        """Keep every request, and which places were asked to be drawn."""
        self.requests.append(request.url)
        body = request.post_data or ""
        if "_dash-update-component" in request.url and "visual-body" in body:
            output = json.loads(body)["output"]
            if "visual-body" in output:
                self.draws.append(json.dumps(json.loads(body)["outputs"]))

    def open(self, place: str = PLACE) -> None:
        """Open Overview at the Map and wait until it is drawn."""
        self.page.goto(self.address + "/#map")
        self.wait_for(place)

    def wait_for(self, place: str = PLACE) -> None:
        """Scroll to a Map and wait until it is drawn and the page stands still."""
        self.page.locator(place).scroll_into_view_if_needed()
        self.page.wait_for_selector(f"{place} .fern-map[data-ready]")
        wait_until_still(self.page)

    def choose_year(self, year: int, place: str = PLACE) -> None:
        """Pick a year in a Map's menu."""
        self.page.click(f"{place} .fern-map-years summary")
        self.page.click(f'{place} .fern-map-year:text-is("{year}")')
        self.page.wait_for_function(
            """([place, year]) => {
              const map = document.querySelector(place + " .fern-map");
              return map && map.hasAttribute("data-ready")
                && JSON.parse(map.dataset.map).dates.startsWith(String(year));
            }""",
            arg=[place, year],
        )
        wait_until_still(self.page)

    def shown_dates(self, place: str = PLACE) -> str:
        """Give the dates the Map's drawing was made for."""
        note = self.page.locator(f"{place} .fern-map").get_attribute("data-map")
        return json.loads(note)["dates"]

    def menu_words(self, place: str = PLACE) -> str:
        """Give what the year button says, without the words for screen readers."""
        return self.page.locator(f"{place} .fern-map-years summary").inner_text()

    def draws_of(self, place_key: str) -> int:
        """Count how often one place was asked to be drawn."""
        return sum(f'"place": "{place_key}"' in one for one in self.draws)


@pytest.fixture
def new_tab(site: tuple[str, object]) -> Iterator[Callable[..., MapTab]]:
    """Give a function that opens fresh tabs, and close them afterwards."""
    address, browser = site
    contexts = []

    def make(width: int = 1440, **options: object) -> MapTab:
        context = browser.new_context(
            viewport={"width": width, "height": 900}, **options
        )
        contexts.append(context)
        context.route("**/*", screenshots._block_outside)
        context.add_init_script(COUNT_REQUESTS)
        page = context.new_page()
        page.set_default_timeout(15_000)
        return MapTab(page, address)

    yield make
    for context in contexts:
        context.close()


def test_a_year_draws_once_and_is_followed_and_remembered(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: a year draws once and is followed and remembered."""
    tab = new_tab()
    tab.open()
    assert tab.menu_words().endswith(str(THIS_YEAR))
    before = tab.draws_of("overview-map")

    tab.choose_year(LAST_YEAR)

    assert tab.draws_of("overview-map") == before + 1
    assert tab.menu_words().endswith(str(LAST_YEAR))
    assert tab.shown_dates() == f"{LAST_YEAR}-01-01/{LAST_YEAR}-12-31"

    # The link to the transactions takes the year's dates.
    # Bubbles that are close overlap; the last drawn one lies on top.
    tab.page.locator(f"{PLACE} .fern-map-bubble").last.click()
    link = tab.page.locator(".fern-selection-open a")
    link.wait_for()
    wait_until_still(tab.page)
    assert f"start={LAST_YEAR}-01-01" in link.get_attribute("href")

    # The refund switch draws the same year again.
    tab.page.locator("#visual-refunds-holder label").nth(1).click()
    wait_until_still(tab.page)
    tab.wait_for()
    assert tab.shown_dates() == f"{LAST_YEAR}-01-01/{LAST_YEAR}-12-31"

    # Another page and back: still that year. A new tab: this year.
    tab.page.goto(tab.address + "/transactions")
    tab.open()
    assert tab.menu_words().endswith(str(LAST_YEAR))
    fresh = new_tab()
    fresh.open()
    assert fresh.menu_words().endswith(str(THIS_YEAR))
    assert not tab.errors


def test_two_maps_on_a_page_keep_their_own_years(
    new_tab: Callable[..., MapTab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: two maps on a page keep their own years."""
    module = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    both = (
        PlacedVisual("overview-map", "map-places", anchor="map"),
        PlacedVisual("overview-map-two", "map-places"),
    )
    monkeypatch.setattr(module, "OVERVIEW_VISUALS", both)
    tab = new_tab()
    tab.open()
    tab.wait_for(SECOND)

    tab.choose_year(LAST_YEAR)

    assert tab.shown_dates(PLACE).startswith(str(LAST_YEAR))
    assert tab.shown_dates(SECOND).startswith(str(THIS_YEAR))
    assert tab.menu_words(SECOND).endswith(str(THIS_YEAR))
    assert not tab.errors


def centre_of(locator: object) -> tuple[float, float]:
    """Give the middle of an element on the screen."""
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def choose_countries(tab: MapTab) -> None:
    """Press "Countries" and wait until the Map is drawn with country bubbles."""
    tab.page.click(f'{PLACE} label:text-is("Countries")')
    tab.page.wait_for_function(
        """(place) => {
          const map = document.querySelector(place + " .fern-map");
          return map && map.hasAttribute("data-ready")
            && map.dataset.map.includes('"level": "country"');
        }""",
        arg=PLACE,
    )
    wait_until_still(tab.page)


def test_countries_keeps_the_zoom_and_the_year_and_opens_its_rows(
    new_tab: Callable[..., MapTab],
) -> None:
    """What only a browser can show about the Cities / Countries switch."""
    tab = new_tab(reduced_motion="reduce")
    tab.open()
    tab.choose_year(LAST_YEAR)
    tab.page.click(f'{PLACE} [data-map-action="in"]')
    wait_until_still(tab.page)
    line = tab.page.locator(f"{PLACE} .fern-map-flown .fern-map-line").first
    zoomed = line.get_attribute("d")

    choose_countries(tab)

    # The same flight line, drawn at the same spot: the view did not move.
    assert line.get_attribute("d") == zoomed

    # Another year, and it is still Countries.
    tab.choose_year(THIS_YEAR)
    note = tab.page.locator(f"{PLACE} .fern-map").get_attribute("data-map")
    assert '"level": "country"' in note
    pressed = tab.page.locator(f'{PLACE} [aria-label="Places"] input:checked + label')
    assert pressed.inner_text() == "Countries"

    # Bubbles that are close overlap; the last drawn one lies on top.
    tab.page.locator(f"{PLACE} .fern-map-bubble").last.dblclick()
    tab.page.wait_for_url("**/transactions?*level=country*")
    assert not tab.errors


def test_a_year_chosen_before_the_redraw_keeps_countries(
    new_tab: Callable[..., MapTab],
) -> None:
    """The old drawing stays clickable while the new one is on its way."""
    tab = new_tab()
    tab.open()
    held = []

    def hold_drawings(route: object) -> None:
        """Keep back every request to draw a chart, and let all others pass."""
        body = json.loads(route.request.post_data or "{}")
        if "visual-body" in body.get("output", ""):
            held.append(route)
        else:
            route.continue_()

    tab.page.route("**/_dash-update-component", hold_drawings)
    with tab.page.expect_request(
        lambda request: "visual-body" in (request.post_data or "")
    ):
        tab.page.click(f'{PLACE} label:text-is("Countries")')

    # The Map on screen was drawn for Cities.
    tab.page.click(f"{PLACE} .fern-map-years summary")
    tab.page.click(f'{PLACE} .fern-map-year:text-is("{LAST_YEAR}")')
    tab.page.wait_for_timeout(500)
    tab.page.unroute("**/_dash-update-component")
    for route in held:
        route.continue_()

    tab.page.wait_for_function(
        """([place, year]) => {
          const map = document.querySelector(place + " .fern-map");
          return map && JSON.parse(map.dataset.map).dates.startsWith(year);
        }""",
        arg=[PLACE, str(LAST_YEAR)],
    )
    wait_until_still(tab.page)
    note = tab.page.locator(f"{PLACE} .fern-map").get_attribute("data-map")
    assert '"level": "country"' in note
    assert not tab.errors


@pytest.mark.parametrize("width", [1200, 1440])
def test_the_switch_stands_beside_the_year_also_at_half_width(
    new_tab: Callable[..., MapTab], monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    """The year menu lies over the card's corner; nothing may collide."""
    module = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    half = (
        PlacedVisual("overview-top", "who-paid", own_row=True),
        PlacedVisual("overview-map", "map-places", anchor="map"),
        PlacedVisual("overview-neighbor", "income-by-month"),
    )
    monkeypatch.setattr(module, "OVERVIEW_VISUALS", half)
    tab = new_tab(width)
    tab.open()

    year = tab.page.locator(f"{PLACE} .fern-map-years summary").bounding_box()
    switch = tab.page.locator(f'{PLACE} .fern-visual-tools [aria-label="Places"]')
    box = switch.first.bounding_box()

    gap = year["x"] - (box["x"] + box["width"])
    assert 0 <= gap <= 24
    assert box["y"] < year["y"] + year["height"]
    assert year["y"] < box["y"] + box["height"]


def test_dragging_zooming_and_reset_happen_in_the_browser(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: all without a request."""
    tab = new_tab(reduced_motion="reduce")
    tab.open()
    page = tab.page
    bubble = page.locator(f'{PLACE} .fern-map-bubble[aria-label^="Lisbon"]')
    words = page.locator(f"{PLACE} .fern-map-place-words", has_text="Lisbon")
    bubble.scroll_into_view_if_needed()
    start = centre_of(bubble)
    word_start = centre_of(words)
    size = bubble.bounding_box()["width"]
    tab.requests.clear()

    # A drag that begins on a bubble moves everything and selects nothing.
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(start[0] - 100, start[1] + 30, steps=5)
    page.mouse.up()
    wait_until_still(page)
    moved = centre_of(bubble)
    assert moved[0] == pytest.approx(start[0] - 100, abs=6)
    assert centre_of(words)[0] - word_start[0] == pytest.approx(-100, abs=60)
    assert page.locator("#visual-label").is_hidden()

    # Scrolling zooms around the pointer; the bubble keeps its size.
    page.mouse.move(*moved)
    page.mouse.wheel(0, -300)
    wait_until_still(page, 400)
    assert centre_of(bubble) == pytest.approx(moved, abs=3)
    assert bubble.bounding_box()["width"] == size
    assert centre_of(words) != word_start

    # Reset shows everything again, and so does a double click on empty map.
    page.click(f'{PLACE} [data-map-action="reset"]')
    wait_until_still(page)
    assert centre_of(bubble) == pytest.approx(start, abs=2)
    page.click(f'{PLACE} [data-map-action="in"]')
    wait_until_still(page)
    assert centre_of(bubble) != pytest.approx(start, abs=2)
    # The pointer only reaches what is inside the window.
    drawing = page.locator(f"{PLACE} .fern-map")
    drawing.scroll_into_view_if_needed()
    box = drawing.bounding_box()
    page.mouse.dblclick(box["x"] + 30, box["y"] + 30)
    wait_until_still(page)
    drawing.scroll_into_view_if_needed()
    assert centre_of(bubble)[0] == pytest.approx(start[0], abs=2)

    assert tab.requests == []
    assert page.evaluate("() => document.getAnimations().length") == 0
    assert not tab.errors


@NEEDS_A_FLOWN_DAY
def test_the_keyboard_reaches_everything(new_tab: Callable[..., MapTab]) -> None:
    """Check: the arrows move the Map when it has the focus."""
    tab = new_tab()
    tab.open()
    page = tab.page
    reachable = page.evaluate(
        """(place) => Array.from(document.querySelectorAll(
          place + " summary, " + place + " button, " + place + " input, "
          + place + " .fern-map, " + place + ' .fern-map-bundle [tabindex="0"]'
        )).filter((one) => one.tabIndex >= 0).map((one) =>
          one.getAttribute("aria-label") || one.type || one.tagName)""",
        PLACE,
    )
    for name in ("Zoom in", "Zoom out", "Show everything", "checkbox", "SUMMARY"):
        assert name in reachable
    assert any(name.startswith("Lisbon") for name in reachable)
    assert any(name.startswith("5 flights") for name in reachable)

    bubble = page.locator(f'{PLACE} .fern-map-bubble[aria-label^="Lisbon"]')
    before = centre_of(bubble)
    # A place reached with the keyboard tells its figures.
    bubble.focus()
    card = page.locator(f"{PLACE} .fern-map-card")
    assert "a week on average" in card.inner_text()

    page.locator(f"{PLACE} .fern-map").focus()
    page.keyboard.press("ArrowLeft")
    wait_until_still(page)
    assert centre_of(bubble)[0] > before[0]


def test_without_the_outlines_the_places_still_show(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: the edge case of a file that cannot be loaded."""
    tab = new_tab()
    tab.page.context.route("**/map_outline.json", lambda route: route.abort())
    tab.open()

    assert tab.page.locator(f"{PLACE} .fern-map-bubble").count() > 0
    assert tab.page.locator(f"{PLACE} .fern-map-place-words").first.is_visible()
    assert not tab.errors


def test_a_redraw_of_the_same_year_keeps_the_view(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: the refund switch changes amounts, not where you were looking."""
    tab = new_tab()
    tab.open()
    tab.page.click(f'{PLACE} [data-map-action="in"]')
    wait_until_still(tab.page)
    look = (
        "() => document.querySelector('[data-place=\"overview-map\"] .fern-map')"
        ".fernMap.view"
    )
    before = tab.page.evaluate(look)
    drawn = tab.draws_of("overview-map")

    # Set the switch directly: early in a year, with no refund yet, it is hidden.
    tab.page.evaluate(
        "() => window.dash_clientside.set_props("
        "'visual-refunds', {value: 'on_arrival'})"
    )
    tab.page.wait_for_timeout(500)
    wait_until_still(tab.page)
    tab.wait_for()

    assert tab.draws_of("overview-map") > drawn
    assert tab.page.evaluate(look) == pytest.approx(before)


@NEEDS_A_FLOWN_DAY
def test_a_bundle_opens_and_closes_without_a_request_or_a_selection(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: by click and by keyboard, and the cards of both."""
    tab = new_tab()
    tab.open()
    page = tab.page
    words = page.locator(f"{PLACE} .fern-map-words.fern-map-bundle")
    flown = page.locator(f"{PLACE} g.fern-map-flown")
    hidden = sum(1 for one in flown.all() if not one.is_visible())
    tab.requests.clear()

    words.hover()
    card = page.locator(f"{PLACE} .fern-map-card")
    assert "Click to open" in card.inner_text()
    words.click()
    wait_until_still(page)
    assert not words.is_visible()
    assert sum(1 for one in flown.all() if not one.is_visible()) == hidden - 5

    # A click on any of the lines closes it again. The curve's middle is on it.
    line = page.locator(f"{PLACE} .fern-map-words.fern-map-flown").first
    line.click()
    wait_until_still(page)
    assert words.is_visible()

    # With the keyboard: Enter opens, the focus moves to a line, which shows its card.
    # A key first, so that Chrome knows the focus below comes from the keyboard.
    page.keyboard.press("Shift")
    page.locator(f"{PLACE} g.fern-map-bundle .fern-map-hit").focus()
    assert card.is_visible()
    page.keyboard.press("Enter")
    wait_until_still(page)
    assert "Airport" in card.inner_text()
    page.keyboard.press("Enter")
    wait_until_still(page)
    assert words.is_visible()

    assert tab.requests == []
    assert page.locator("#visual-label").is_hidden()
    assert not tab.errors


def test_the_tick_box_takes_the_upcoming_flights_off_and_moves_nothing(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: the choice is kept until the tab is closed."""
    tab = new_tab()
    tab.open()
    page = tab.page
    upcoming = page.locator(f"{PLACE} g.fern-map-upcoming").first
    bubble = page.locator(f"{PLACE} .fern-map-bubble").first
    box = page.locator(f"{PLACE} .fern-map-tick input")
    box.scroll_into_view_if_needed()
    assert upcoming.is_visible()
    before = bubble.bounding_box()
    tab.requests.clear()

    box.uncheck()
    wait_until_still(page)

    assert not upcoming.is_visible()
    assert page.locator(f"{PLACE} .fern-map-words.fern-map-upcoming").count() > 0
    assert not page.locator(
        f"{PLACE} .fern-map-words.fern-map-upcoming"
    ).first.is_visible()
    assert not page.locator(f"{PLACE} .fern-map-upcoming-only").is_visible()
    assert bubble.bounding_box() == before
    assert tab.requests == []

    tab.page.goto(tab.address + "/transactions")
    tab.open()
    assert not page.locator(f"{PLACE} .fern-map-tick input").is_checked()


# Gives every pair of shown words that overlap, and every one that leaves the Map.
WRONG_WORDS = """(place) => {
  const room = document.querySelector(place + " .fern-map").getBoundingClientRect();
  const shown = Array.from(document.querySelectorAll(place + " .fern-map-words"))
    .filter((one) => getComputedStyle(one).visibility === "visible"
      && one.offsetParent !== null)
    .map((one) => [one.textContent, one.getBoundingClientRect()]);
  const wrong = [];
  shown.forEach(([words, box], i) => {
    if (box.left < room.left - 1 || box.right > room.right + 1
        || box.top < room.top - 1 || box.bottom > room.bottom + 1) {
      wrong.push("cut: " + words);
    }
    shown.slice(i + 1).forEach(([other, next]) => {
      if (box.left < next.right - 1 && next.left < box.right - 1
          && box.top < next.bottom - 1 && next.top < box.bottom - 1) {
        wrong.push(words + " / " + other);
      }
    });
  });
  return {count: shown.length, wrong: wrong};
}"""


@pytest.fixture
def crowded(
    site: tuple[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Serve 40 invented places and 60 flights for one test."""
    today = datetime.date.today()
    path = screenshots.build_sample(tmp_path, today)
    measure_map.crowd(path, today)
    monkeypatch.setattr(database, "_database_path", path)
    monkeypatch.setattr(database, "_kept", None)


@pytest.mark.parametrize("width", ["full", "half"])
def test_words_never_overlap_or_leave_the_map(
    crowded: None,
    new_tab: Callable[..., MapTab],
    monkeypatch: pytest.MonkeyPatch,
    width: str,
) -> None:
    """Check: at three zooms."""
    if width == "half":
        module = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
        both = (
            PlacedVisual("overview-accounts", "account-totals"),
            PlacedVisual("overview-map", "map-places", anchor="map"),
        )
        monkeypatch.setattr(module, "OVERVIEW_VISUALS", both)
    tab = new_tab()
    tab.open()
    assert tab.page.locator(f"{PLACE} .fern-map-bubble").count() >= 40

    for zoom in range(3):
        if zoom:
            tab.page.click(f'{PLACE} [data-map-action="in"]')
            wait_until_still(tab.page, 400)
        found = tab.page.evaluate(WRONG_WORDS, PLACE)
        assert found["count"] > 0
        assert found["wrong"] == [], zoom
    assert not tab.errors


def test_upcoming_lines_lie_on_top_of_every_route(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: nothing flown is painted after anything upcoming."""
    tab = new_tab()
    tab.open()

    order = tab.page.eval_on_selector_all(
        f"{PLACE} .fern-map-lines g[class]",
        "(all) => all.map((g) => g.classList.contains('fern-map-upcoming'))",
    )

    assert any(order) and order == sorted(order)


@NEEDS_A_FLOWN_DAY
def test_pressing_a_line_whose_middle_is_off_screen_does_not_move_the_map(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: only the keyboard moves the view to what it reaches."""
    tab = new_tab()
    tab.open()
    page = tab.page
    for _ in range(4):
        page.click(f'{PLACE} [data-map-action="in"]')
    wait_until_still(page)
    hit = page.locator(f"{PLACE} g.fern-map-bundle .fern-map-hit")
    frame = page.locator(f"{PLACE} .fern-map")
    frame.scroll_into_view_if_needed()
    room = frame.bounding_box()
    # Drag until the line's middle is just off the left edge.
    line = hit.bounding_box()
    move = room["x"] - (line["x"] + line["width"] / 2) - 10
    middle_y = room["y"] + room["height"] / 2
    down = middle_y - (line["y"] + line["height"] / 2)
    start_x = room["x"] + room["width"] / 2
    page.mouse.move(start_x, middle_y)
    page.mouse.down()
    page.mouse.move(start_x + move, middle_y + down, steps=8)
    page.mouse.up()
    wait_until_still(page)
    spot = hit.evaluate(
        """(path) => {
          const room = path.closest(".fern-map").getBoundingClientRect();
          const whole = path.getTotalLength();
          for (let at = 0; at <= whole; at += 4) {
            const p = path.getPointAtLength(at).matrixTransform(path.getScreenCTM());
            if (p.x > room.left + 8 && p.x < room.right - 8
                && p.y > room.top + 8 && p.y < room.bottom - 8
                && document.elementFromPoint(p.x, p.y) === path) return [p.x, p.y];
          }
          return null;
        }"""
    )
    assert spot is not None
    look = (
        "() => document.querySelector('[data-place=\"overview-map\"] .fern-map')"
        ".fernMap.view"
    )
    before = page.evaluate(look)

    page.mouse.move(*spot)
    page.mouse.down()
    page.mouse.up()
    wait_until_still(page)

    assert page.evaluate(look) == pytest.approx(before)
    assert hit.get_attribute("aria-expanded") == "true"


def test_far_out_every_airport_dot_has_its_line(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: with two copies of the world in view, every dot has its line."""
    tab = new_tab()
    tab.open()
    page = tab.page
    for _ in range(8):
        page.click(f'{PLACE} [data-map-action="out"]')
    room = page.locator(f"{PLACE} .fern-map")
    room.focus()
    loose = []
    for _ in range(12):
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
        wait_until_still(page, 200)
        loose += room.evaluate(
            """(map) => {
              const ends = [];
              map.querySelectorAll(".fern-map-line").forEach((path) => {
                const numbers = path.getAttribute("d").match(/-?[\\d.]+(e-?\\d+)?/g);
                for (let i = 0; i < numbers.length; i += 6) {
                  ends.push([+numbers[i], +numbers[i + 1]]);
                  ends.push([+numbers[i + 4], +numbers[i + 5]]);
                }
              });
              const box = map.getBoundingClientRect();
              return Array.from(map.querySelectorAll(".fern-map-airport"))
                .map((dot) => dot.getBoundingClientRect())
                .map((r) => [r.x + r.width / 2 - box.x, r.y + r.height / 2 - box.y])
                .filter(([x, y]) => x > 0 && x < box.width)
                .filter(([x, y]) => !ends.some(
                  ([a, b]) => Math.hypot(a - x, b - y) < 2));
            }"""
        )

    assert loose == []


def test_the_browsers_own_zoom_keys_are_left_alone(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: Cmd or Ctrl with + or - is not the Map's."""
    tab = new_tab()
    tab.open()
    taken = tab.page.locator(f"{PLACE} .fern-map").evaluate(
        """(map) => ["+", "-", "0"].map((key) => {
          const event = new KeyboardEvent("keydown",
            {key: key, ctrlKey: true, bubbles: true, cancelable: true});
          map.dispatchEvent(event);
          return event.defaultPrevented;
        })"""
    )

    assert taken == [False, False, False]


def test_a_line_drawn_twice_is_brought_into_view_where_it_is(
    new_tab: Callable[..., MapTab],
) -> None:
    """Check: a line with a copy at each side of the world is still found."""
    tab = new_tab()
    tab.open()
    page = tab.page
    for _ in range(4):
        page.click(f'{PLACE} [data-map-action="in"]')
    wait_until_still(page)
    map_element = page.locator(f"{PLACE} .fern-map")
    # Look at the far side of the world from the Auckland to Portland flight.
    map_element.evaluate(
        """(map) => {
          const state = map.fernMap;
          state.view.x = 0.527 - state.width / state.view.k / 2;
          state.moved = true;
          map.dispatchEvent(new KeyboardEvent("keydown",
            {key: "ArrowLeft", bubbles: true}));
        }"""
    )
    wait_until_still(page)
    # That flight is now drawn twice: one "M" for each copy.
    copies = map_element.evaluate(
        """(map) => {
          const hit = Array.from(map.querySelectorAll(".fern-map-hit")).find(
            (path) => path.getAttribute("d").split("M").length > 2
              && path.getAttribute("aria-label").includes("Portland")
              && path.getAttribute("aria-label").includes("Auckland"));
          if (hit) hit.id = "far-line";
          return hit ? hit.getAttribute("d").split("M").length - 1 : 0;
        }"""
    )
    assert copies == 2

    page.keyboard.press("Shift")
    page.locator("#far-line").focus()
    wait_until_still(page)

    in_view = page.locator("#far-line").evaluate(
        """(path) => {
          const room = path.closest(".fern-map").getBoundingClientRect();
          const whole = path.getTotalLength();
          for (let at = 0; at <= whole; at += 4) {
            const p = path.getPointAtLength(at).matrixTransform(path.getScreenCTM());
            if (p.x > room.left && p.x < room.right
                && p.y > room.top && p.y < room.bottom) return true;
          }
          return false;
        }"""
    )
    assert in_view
