"""Browser tests of the visuals on Overview and Investments.

They open the page in Chrome on the invented household, because hovering, clicking and
loading happen in the browser. Each test opens the page fresh in a new tab, so none
depends on what another one selected.
"""

import datetime
import json
import logging
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import dash
import pytest
from werkzeug.serving import make_server

from app import database
from app.visuals.visual import PlacedVisual
from finance import credentials, queries
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

# These tests drive Chrome. Side by side, one worker runs them all with one browser:
# a Chrome for every worker would keep the whole computer busy.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("visuals")]

RING = '[data-place="overview-ring"]'
HELD = '[data-place="overview-accounts"]'
FLOW = '[data-place="overview-flow"]'
MONTHS = '[data-place="overview-income"]'
PURPOSE = '[data-place="investments-purpose"]'
VALUES = '[data-place="investments-values"]'
LABEL = "#visual-label"
# Which stretch of time a chart shows.
AXIS = (
    "(place) => document.querySelector(place + ' .js-plotly-plot')"
    "._fullLayout.xaxis.range"
)
# True once every chart whose turn has come is really drawn. Plotly needs a moment after
# Dash has put the chart's place on the page.
CHARTS_ARE_DRAWN = """() => Array.from(
  document.querySelectorAll('[data-place] .dash-graph')
).every((graph) => {
  const chart = graph.querySelector(".js-plotly-plot");
  return chart && chart.data && graph.querySelector(".main-svg");
})"""
# Resolves after the browser has painted twice, so waiting scripts have had their turn.
TWO_PAINTS = """() => new Promise((done) => requestAnimationFrame(
  () => requestAnimationFrame(() => setTimeout(done, 0))
))"""
# The page is quiet when nothing was asked for in this many looks in a row.
QUIET_LOOKS = 4
MOST_LOOKS = 300
ALL_YEARS = {"dates": "custom", "start": "2024-01-01", "end": "2027-12-31"}


@pytest.fixture(scope="module")
def site(
    dash_app: object, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, object, Path]]:
    """Serve the invented household and start Chrome, once for this file."""
    folder = tmp_path_factory.mktemp("browser")
    sample = screenshots.build_sample(folder, datetime.date.today())
    screenshots.check_database(sample)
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
                yield f"http://127.0.0.1:{server.server_port}", browser, sample
                browser.close()
        finally:
            server.shutdown()
            thread.join()


class Tab:
    """One browser tab on the sample app, with the few steps the tests share."""

    def __init__(self, page: object, address: str) -> None:
        """Remember every request, so a test can say that there was none."""
        self.page = page
        self.address = address
        self.requests: list[str] = []
        self.files: list[str] = []
        self.errors: list[str] = []
        self.waiting = 0
        page.on("request", self._note)
        page.on("requestfinished", self._answered)
        page.on("requestfailed", self._answered)
        page.on("pageerror", lambda error: self.errors.append(str(error)))

    def _note(self, request: object) -> None:
        """Keep what a drawing request asks for, and the name of any file."""
        if "_dash-update-component" in request.url:
            self.requests.append(request.post_data)
            self.waiting += 1
        else:
            self.files.append(request.url)

    def _answered(self, request: object) -> None:
        """Count one drawing request less on its way."""
        if "_dash-update-component" in request.url:
            self.waiting -= 1

    def open(self, path: str = "/", place: str = RING) -> None:
        """Open a page and wait until one of its visuals is there (the ring)."""
        self.page.goto(self.address + path)
        self.wait_for(place)

    def wait_for(self, place: str) -> None:
        """Scroll to a place and wait until it is drawn and nothing else loads."""
        self.page.locator(place).scroll_into_view_if_needed()
        self.page.wait_for_selector(f'{place} [data-state="drawn"]')
        self.settle()

    def set_dates(self, place_key: str, **settings: object) -> None:
        """Give a place other settings, as its menus would."""
        self.page.evaluate(
            "([place, data]) => window.dash_clientside.set_props("
            '{type: "visual-settings", place: place}, {data: data})',
            [place_key, settings],
        )
        self.settle()

    def group(self, name: str, place: str = RING) -> object:
        """Find a group's line in the ring's list."""
        return self.page.locator(f"{place} .fern-group-line", has_text=name).first

    def stream_label(self, name: str) -> object:
        """Find the words of one stream beside the wide drawing of the Sankey."""
        labels = self.page.locator(f"{FLOW} button.fern-flow-label:visible")
        return labels.filter(has_text=name).first

    def bright_streams(self) -> list | None:
        """Give the names of the Sankey's bright streams, or None when all are usual."""
        return self.page.evaluate(
            """(place) => {
              const chart = document.querySelector(place);
              if (!chart.querySelector(".fern-part-dim")) return null;
              const bright = chart.querySelectorAll(
                "button.fern-flow-label.fern-part-bright .fern-flow-name");
              return Array.from(bright).filter((name) => name.offsetParent)
                .map((name) => name.textContent);
            }""",
            FLOW,
        )

    def streams_of(self, group: str) -> list:
        """Give the names of the Sankey's streams that belong to a group."""
        return self.page.evaluate(
            """([place, group]) => {
              const labels = document.querySelectorAll(
                place + " button.fern-flow-label[data-part]");
              return Array.from(labels).filter((label) => label.offsetParent &&
                JSON.parse(label.dataset.part).category_group === group)
                .map((label) => label.querySelector(".fern-flow-name").textContent);
            }""",
            [FLOW, group],
        )

    def point_of_bar(self, place: str, number: int, trace: int = 0) -> tuple:
        """Give the middle of a bar on the screen."""
        chart = self.page.locator(f"{place} .js-plotly-plot")
        chart.scroll_into_view_if_needed()
        bars = chart.locator(".barlayer .trace").nth(trace)
        box = bars.locator(".point path").nth(number).bounding_box()
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def settle(self) -> None:
        """Wait until all requests are answered and all charts are drawn.

        A fixed wait would be too short on a busy computer, and slow on a quiet one.
        """
        quiet = 0
        for _ in range(MOST_LOOKS):
            self.page.evaluate(TWO_PAINTS)
            self.page.wait_for_timeout(50)
            quiet = 0 if self.waiting else quiet + 1
            if quiet == QUIET_LOOKS:
                break
        self.page.wait_for_function(CHARTS_ARE_DRAWN)
        self.page.evaluate(TWO_PAINTS)


@pytest.fixture
def new_tab(site: tuple[str, object, Path]) -> Iterator[Callable[..., Tab]]:
    """Give a function that opens fresh tabs, and close them afterwards."""
    address, browser, _sample = site
    contexts = []

    def make(**options: object) -> Tab:
        context = browser.new_context(
            **{"viewport": {"width": 1440, "height": 900}, **options}
        )
        contexts.append(context)
        context.route("**/*", screenshots._block_outside)
        page = context.new_page()
        page.set_default_timeout(15_000)
        return Tab(page, address)

    yield make
    for context in contexts:
        context.close()


@pytest.fixture
def tab(new_tab: Callable[..., Tab]) -> Tab:
    """Open Overview in a fresh tab, scrolled so that the Sankey is drawn too."""
    fresh = new_tab()
    fresh.open()
    fresh.wait_for(FLOW)
    return fresh


def middle_of(tab: Tab) -> str:
    """Read the words in the middle of the ring."""
    return tab.page.locator(f"{RING} .fern-ring-middle:visible").inner_text()


# --- Selecting --------------------------------------------------------------------


def test_hovering_a_group_shows_it_everywhere_without_a_request(tab: Tab) -> None:
    """Ring, list and streams; and all is as before when the pointer leaves."""
    before = len(tab.requests)
    tab.group("Food").hover()
    tab.settle()
    slices = tab.page.locator(f"{RING} .fern-ring-slice")
    looks = [one.get_attribute("class") for one in slices.all()]
    assert sum("fern-part-bright" in look for look in looks) == 1
    assert sum("fern-part-dim" in look for look in looks) == len(looks) - 1
    assert tab.bright_streams() == tab.streams_of("Food")
    # The middle and the label belong to a selection only.
    assert middle_of(tab).startswith("Spent in ")

    tab.page.mouse.move(2, 400)
    tab.settle()
    assert tab.page.locator(".fern-part-dim").count() == 0
    assert tab.bright_streams() is None
    assert len(tab.requests) == before


def test_a_click_keeps_it_and_a_second_later_click_lets_go(tab: Tab) -> None:
    """The middle, the label, and clearing in two ways."""
    food = tab.group("Food")
    food.click()
    tab.settle()
    assert middle_of(tab).startswith("Food\n")
    assert food.get_attribute("aria-pressed") == "true"
    assert tab.bright_streams() == tab.streams_of("Food")
    words = tab.page.locator(LABEL).inner_text().split()
    assert words == ["Food", "·", "See", "transactions", "·", "×"]

    tab.page.wait_for_timeout(600)
    food.click()
    tab.settle()
    assert not tab.page.locator(LABEL).is_visible()
    tab.page.wait_for_timeout(600)
    food.click()
    tab.settle()
    tab.page.get_by_role("button", name="Clear the selection").click()
    tab.settle()
    tab.page.mouse.move(2, 400)
    tab.settle()
    assert not tab.page.locator(LABEL).is_visible()
    assert tab.page.locator(".fern-part-dim").count() == 0
    assert tab.bright_streams() is None
    assert middle_of(tab).startswith("Spent in ")
    assert tab.errors == []


def test_a_group_lights_up_all_its_categories_but_not_the_reverse(tab: Tab) -> None:
    """The streams know both fields, the ring only the group."""
    tab.group("Food").click()
    tab.settle()
    assert len(tab.bright_streams()) > 1
    assert tab.bright_streams() == tab.streams_of("Food")

    tab.page.get_by_role("button", name="Clear the selection").click()
    tab.settle()
    tab.stream_label("Groceries").click()
    tab.settle()
    assert tab.bright_streams() == ["Groceries"]
    assert tab.page.locator(f"{RING} .fern-part-dim").count() == 0
    assert middle_of(tab).startswith("Spent in ")


def test_a_chart_without_the_part_stays_as_it_is(tab: Tab) -> None:
    """Its dates hold no Food, so nothing in it turns pale."""
    controls = {"income": "person", "spending": "group"}
    # One day with rent, and nothing else.
    today = datetime.date.today()
    for number in range(1, 29):
        day = today.replace(day=number, month=1).isoformat()
        settings = {"dates": "custom", "start": day, "end": day, "controls": controls}
        tab.set_dates("overview-flow", **settings)
        labels = tab.page.locator(f"{FLOW} button.fern-flow-label:visible")
        names = " ".join(labels.all_inner_texts())
        if names and "Food" not in names:
            break
    assert names and "Food" not in names
    tab.group("Food").click()
    tab.settle()
    assert tab.bright_streams() is None


def test_the_link_and_two_clicks_open_the_same_list(tab: Tab) -> None:
    """With the chart's dates and person, and the exact total."""
    amount = tab.group("Food").locator(".fern-group-amount").get_attribute("title")
    tab.group("Food").click()
    tab.settle()
    address = tab.page.locator("#visual-label-link").get_attribute("href")
    tab.page.get_by_role("link", name="See transactions").click()
    tab.page.wait_for_function(
        "(amount) => document.body.innerText.includes('Spending: ' + amount)",
        arg=amount.removeprefix("$") + " USD",
    )
    tab.page.go_back()
    tab.wait_for(RING)
    # The selection is forgotten when the page is left.
    assert not tab.page.locator(LABEL).is_visible()
    tab.group("Food").dblclick()
    tab.page.wait_for_url("**/transactions?**")
    assert tab.page.url.endswith(address)


def test_two_clicks_on_a_bar_open_its_month(tab: Tab) -> None:
    """Plotly's bars behave like the ring's buttons."""
    tab.wait_for(MONTHS)
    tab.page.mouse.dblclick(*tab.point_of_bar(MONTHS, 2))
    tab.page.wait_for_url("**/transactions?**")
    assert "kind=income" in tab.page.url
    assert "month=" in tab.page.url


def axis_of(tab: Tab) -> list:
    """Read which months the monthly chart shows."""
    return tab.page.evaluate(
        "(place) => document.querySelector(place + ' .js-plotly-plot')"
        "._fullLayout.xaxis.range",
        MONTHS,
    )


def test_a_drag_zooms_and_never_selects(tab: Tab) -> None:
    """And two clicks on empty space show everything again."""
    tab.wait_for(MONTHS)
    whole = axis_of(tab)
    start = tab.point_of_bar(MONTHS, 3)
    end = tab.point_of_bar(MONTHS, 7)
    tab.page.mouse.move(*start)
    tab.page.mouse.down()
    tab.page.mouse.move(*end, steps=8)
    tab.page.mouse.up()
    tab.page.wait_for_timeout(700)
    assert axis_of(tab) != whole
    assert not tab.page.locator(LABEL).is_visible()

    # Two clicks on a bar of the zoomed chart leave the zoom alone.
    zoomed = axis_of(tab)
    tab.page.mouse.click(*tab.point_of_bar(MONTHS, 5))
    tab.settle()
    assert axis_of(tab) == zoomed
    assert tab.page.locator(LABEL).is_visible()
    # A real second click would open the transactions, so only Plotly's own message
    # about it is sent, right after a click on a bar.
    tab.page.wait_for_timeout(700)
    tab.page.mouse.click(*tab.point_of_bar(MONTHS, 5))
    tab.page.evaluate(
        "(place) => document.querySelector(place + ' .js-plotly-plot')"
        ".emit('plotly_doubleclick')",
        MONTHS,
    )
    tab.page.wait_for_timeout(700)
    assert axis_of(tab) == zoomed

    plot = tab.page.locator(f"{MONTHS} .nsewdrag").first.bounding_box()
    tab.page.wait_for_timeout(700)
    tab.page.mouse.dblclick(plot["x"] + 6, plot["y"] + 4)
    tab.page.wait_for_timeout(700)
    # Plotly leaves room for the bars' width, which differs by a hair between drawings.
    assert axis_of(tab) == pytest.approx(whole, abs=0.01)


def test_everything_works_with_the_keyboard(tab: Tab) -> None:
    """Enter selects, Tab reaches the link and the x."""
    food = tab.group("Food")
    food.focus()
    tab.page.keyboard.press("Enter")
    tab.settle()
    assert tab.page.locator(LABEL).is_visible()
    tab.page.keyboard.press("Enter")
    tab.page.keyboard.press("Enter")
    tab.settle()
    assert tab.page.url.rstrip("/") == tab.address
    assert tab.page.locator(LABEL).is_visible()

    reached = []
    for _ in range(150):
        tab.page.keyboard.press("Tab")
        reached.append(
            tab.page.evaluate(
                "document.activeElement.getAttribute('aria-label')"
                " || document.activeElement.innerText"
            )
        )
        if reached[-1] == "Clear the selection":
            break
    assert reached[-2:] == ["See transactions", "Clear the selection"]
    tab.page.keyboard.press("Enter")
    tab.settle()
    assert not tab.page.locator(LABEL).is_visible()


def test_a_part_that_is_gone_is_let_go(tab: Tab) -> None:
    """Other dates without Food in the ring: nothing is selected any more."""
    tab.group("Food").click()
    tab.settle()
    tab.set_dates("overview-ring", dates="custom", start="2001-01-01", end="2001-01-02")
    tab.settle()
    assert not tab.page.locator(LABEL).is_visible()
    assert tab.page.locator(".fern-part-dim").count() == 0


def test_two_copies_of_one_visual(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each has its own dates; a selection shows in both."""
    dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    twice = (
        PlacedVisual("overview-ring", "where-money-went"),
        PlacedVisual("second-ring", "where-money-went"),
    )
    monkeypatch.setattr(dashboard, "OVERVIEW_VISUALS", twice)
    tab = new_tab()
    tab.open()
    second = '[data-place="second-ring"]'
    tab.wait_for(second)
    tab.set_dates("second-ring", **ALL_YEARS)
    totals = [
        tab.page.locator(f"{place} .fern-ring-total:visible").inner_text()
        for place in (RING, second)
    ]
    assert totals[0] != totals[1]
    tab.group("Food", second).click()
    tab.settle()
    for place in (RING, second):
        assert (
            tab.page.locator(f"{place} .fern-group-line.fern-part-bright").count() == 1
        )
    link = tab.page.locator("#visual-label-link").get_attribute("href")
    assert "start=2024-01-01" in link


def test_which_parts_match(tab: Tab) -> None:
    """The rule itself, as a plain function without the page."""
    food = {"kind": "spending", "category_group": "Food"}
    groceries = {**food, "category": "Groceries"}
    march = {"kind": "spending", "month": "2026-03"}
    cases = [
        (food, food, ["category_group"], True),
        (groceries, food, ["category_group", "category"], True),
        (food, groceries, ["category_group", "category"], False),
        (food, groceries, ["category_group"], False),
        (groceries, groceries, None, True),
        (march, march, [], False),
        ({**march, "kind": "income"}, march, None, False),
        ({**food, "category_group": "Fun"}, food, ["category_group"], False),
    ]
    for part, selection, can_follow, expected in cases:
        found = tab.page.evaluate(
            "([a, b, c]) => window.dash_clientside.visuals.matches(a, b, c)",
            [part, selection, can_follow],
        )
        assert found is expected, json.dumps([part, selection, can_follow])


# --- The refund switch -------------------------------------------------------------

SWITCH = "#visual-refunds-holder"


def choose_refunds(tab: Tab, words: str) -> None:
    """Choose one side of the refund switch and wait for the charts."""
    tab.page.locator(f"{SWITCH} label", has_text=words).click()
    tab.settle()


def test_the_refund_switch_redraws_and_is_kept(tab: Tab) -> None:
    """Other figures, a link that says so, kept in this tab."""
    total = tab.page.locator(f"{RING} .fern-ring-total").first
    before = total.inner_text()
    choose_refunds(tab, "when they arrived")
    assert total.inner_text() != before
    tab.group("Food").click()
    tab.settle()
    link = tab.page.get_by_role("link", name="See transactions")
    assert "refunds=on_arrival" in link.get_attribute("href")
    link.click()
    tab.page.wait_for_function(
        "document.body.innerText.includes('refunds when they arrived')"
    )
    tab.page.go_back()
    tab.wait_for(RING)
    assert total.inner_text() != before
    choose_refunds(tab, "with their purchase")
    assert total.inner_text() == before


def test_a_selection_stays_when_its_part_stays(tab: Tab) -> None:
    """The switch redraws the ring; Food is still there, so it stays selected."""
    tab.group("Food").click()
    tab.settle()
    choose_refunds(tab, "when they arrived")
    assert tab.page.locator(LABEL).is_visible()
    assert middle_of(tab).startswith("Food\n")
    assert tab.bright_streams() == tab.streams_of("Food")


def test_the_switch_leaves_other_visuals_alone(tab: Tab) -> None:
    """Transfers are no spending: the table is not even drawn again."""
    place = '[data-place="overview-transfers"]'
    tab.wait_for(place)
    tab.page.evaluate(
        "(place) => { document.querySelector(place + ' [data-state]').marked = true; }",
        place,
    )
    choose_refunds(tab, "when they arrived")
    assert tab.page.evaluate(
        "(place) => document.querySelector(place + ' [data-state]').marked === true",
        place,
    )


def test_the_switch_hides_without_linked_refunds(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the ring alone on the page, its dates decide."""
    dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    only_ring = (PlacedVisual("overview-ring", "where-money-went"),)
    monkeypatch.setattr(dashboard, "OVERVIEW_VISUALS", only_ring)
    tab = new_tab()
    tab.open()
    assert tab.page.locator(SWITCH).is_visible()
    tab.set_dates("overview-ring", dates="custom", start="2001-01-01", end="2001-01-02")
    assert not tab.page.locator(SWITCH).is_visible()


# --- Loading -----------------------------------------------------------------------


def turns(tab: Tab) -> list[str]:
    """List the places that were asked for, in order."""
    places = []
    for text in tab.requests:
        request = json.loads(text)
        changed = request.get("changedPropIds", [])
        if any("visual-turn" in name for name in changed):
            places.append(request["outputs"]["id"]["place"])
    return places


def test_charts_load_from_the_top_and_only_near_the_window(
    new_tab: Callable[..., Tab],
) -> None:
    """The first chart first; what is far below waits until it comes near.

    The window is low, so that only Account Totals is near it. Plotly's large file must
    not be fetched before the first chart that needs it.
    """
    tab = new_tab(viewport={"width": 1440, "height": 300})
    tab.open(place=HELD)
    tab.settle()
    assert turns(tab) == ["overview-accounts"]
    assert not [name for name in tab.files if "plotly" in name.lower()]
    tab.wait_for('[data-place="overview-income"]')
    asked = turns(tab)
    assert "overview-income" in asked
    assert len(asked) == len(set(asked))
    assert [name for name in tab.files if "plotly" in name.lower()]


def test_one_chart_after_the_other(new_tab: Callable[..., Tab]) -> None:
    """In a very tall window all come, one at a time, and nothing jumps."""
    tab = new_tab(viewport={"width": 1440, "height": 6000})
    running = [0, 0]

    def started(request: object) -> None:
        if "visual-turn" in (request.post_data or "") and "_dash-update" in request.url:
            changed = json.loads(request.post_data).get("changedPropIds", [])
            if any("visual-turn" in name for name in changed):
                running[0] += 1
                running[1] = max(running)

    def ended(request: object) -> None:
        if "visual-turn" in (request.post_data or "") and "_dash-update" in request.url:
            changed = json.loads(request.post_data).get("changedPropIds", [])
            if any("visual-turn" in name for name in changed):
                running[0] -= 1

    tab.page.on("request", started)
    tab.page.on("requestfinished", ended)
    tab.page.goto(tab.address + "/")
    tab.page.wait_for_selector("[data-place]")
    tab.page.wait_for_function(
        "document.querySelectorAll('[data-state=\"outline\"]').length === 0"
    )
    order = tab.page.evaluate(
        "Array.from(document.querySelectorAll('[data-place]'))"
        ".map((place) => place.dataset.place)"
    )
    assert turns(tab) == order
    assert running == [0, 1]
    assert tab.errors == []


def test_no_plotly_for_a_page_without_plotly(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ring is there without the large drawing file."""
    dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    places = (
        PlacedVisual("overview-ring", "where-money-went"),
        PlacedVisual("overview-transfers", "person-transfers"),
    )
    monkeypatch.setattr(dashboard, "OVERVIEW_VISUALS", places)
    tab = new_tab()
    tab.open()
    tab.settle()
    assert not [name for name in tab.files if "plotly" in name.lower()]


def test_the_outline_holds_the_room(new_tab: Callable[..., Tab]) -> None:
    """Nothing below a chart moves by more than a little when the chart arrives."""
    tab = new_tab(viewport={"width": 1440, "height": 700})
    tops = """() => Array.from(document.querySelectorAll('[data-place]')).map(
      (place) => place.getBoundingClientRect().top + window.scrollY)"""
    tab.page.goto(tab.address + "/")
    tab.page.wait_for_selector("[data-place]")
    before = tab.page.evaluate(tops)
    for place in tab.page.locator("[data-place]").all():
        place.scroll_into_view_if_needed()
        tab.settle()
    after = tab.page.evaluate(tops)
    moves = [abs(a - b) for a, b in zip(before, after, strict=True)]
    steps = [abs(b - a) for a, b in zip(moves, moves[1:], strict=False)]
    assert max(steps) < 60, moves


def test_one_failing_chart_leaves_the_others(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Sankey cannot be read; the page says so there, and goes on."""

    def fail(*_arguments: object, **_keywords: object) -> None:
        raise RuntimeError("invented")

    monkeypatch.setattr(queries, "get_money_streams", fail)
    # An answer kept by another test would be shown without reading anything.
    monkeypatch.setattr(database, "_kept", None)
    tab = new_tab()
    tab.open()
    tab.page.locator(FLOW).scroll_into_view_if_needed()
    tab.page.wait_for_selector(f'{FLOW} [data-state="failed"]')
    assert "could not be shown" in tab.page.locator(FLOW).inner_text()
    tab.wait_for('[data-place="overview-income"]')


# True once the window has been at one height for half a second (five looks in a row).
SCROLL_STANDS_STILL = """() => {
  const same = window.fernLastScroll === window.scrollY;
  window.fernSameLooks = same ? window.fernSameLooks + 1 : 0;
  window.fernLastScroll = window.scrollY;
  return window.fernSameLooks >= 5;
}"""


@pytest.mark.parametrize(("path", "width"), [("/#map", 1440), ("/map", 900)])
def test_an_address_leads_to_its_chart_first(
    new_tab: Callable[..., Tab], path: str, width: int
) -> None:
    """The Map is asked for before the ring, and stands at the top of the window."""
    tab = new_tab(viewport={"width": width, "height": 900})
    tab.page.goto(tab.address + path)
    place = '[data-place="overview-map"]'
    tab.page.wait_for_selector(f'{place} [data-state="drawn"]')
    assert turns(tab)[0] == "overview-map"
    tab.settle()
    # The page scrolls there smoothly, which can outlast the drawing.
    tab.page.wait_for_function(SCROLL_STANDS_STILL, polling=100)
    top = tab.page.locator(place).bounding_box()["y"]
    assert 0 <= top < 20

    # From now on the person decides: a click ends the holding on.
    tab.page.mouse.click(2, 400)
    tab.page.evaluate("window.scrollTo(0, 0)")
    tab.settle()
    assert tab.page.evaluate("window.scrollY") == 0


def test_an_address_of_the_first_chart_shows_its_title(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the Map on top, its title is the page's heading, and it is in the window."""
    dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    map_first = sorted(
        dashboard.OVERVIEW_VISUALS, key=lambda placed: placed.anchor != "map"
    )
    monkeypatch.setattr(dashboard, "OVERVIEW_VISUALS", tuple(map_first))
    tab = new_tab()
    tab.page.goto(tab.address + "/#map")
    tab.page.wait_for_selector('[data-place="overview-map"] [data-state="drawn"]')
    tab.settle()
    heading = tab.page.locator("h1")
    assert heading.inner_text() == "Map"
    assert heading.bounding_box()["y"] >= 0


@pytest.mark.parametrize("width", [1440, 900])
def test_the_charts_are_one_even_list(new_tab: Callable[..., Tab], width: int) -> None:
    """One large title above the first card, one size for the others, equal spaces."""
    tab = new_tab(viewport={"width": width, "height": 900})
    tab.open()
    sizes = """(name) => Array.from(document.querySelectorAll(name)).map(
      (title) => getComputedStyle(title).fontSize)"""
    assert tab.page.evaluate(sizes, "h1") == ["34.7px"]
    assert set(tab.page.evaluate(sizes, "[data-place] h2")) == {"24.5px"}
    assert tab.page.title() == "Overview"

    # Two charts side by side have one top, so they count as one row.
    boxes = tab.page.evaluate(
        """() => Array.from(document.querySelectorAll("[data-place]")).map((place) => {
          const box = place.getBoundingClientRect();
          return [Math.round(box.top), Math.round(box.bottom)];
        })"""
    )
    rows: dict[int, int] = {}
    for top, bottom in boxes:
        rows[top] = max(bottom, rows.get(top, bottom))
    tops, bottoms = list(rows)[1:], list(rows.values())[:-1]
    spaces = [top - bottom for top, bottom in zip(tops, bottoms, strict=True)]
    assert len(spaces) >= 6
    # Rounding to whole pixels may give or take one.
    assert max(spaces) - min(spaces) <= 1, spaces


def test_nothing_moves_for_people_who_asked_for_that(
    new_tab: Callable[..., Tab],
) -> None:
    """With "reduce motion" set on the computer, nothing is animated."""
    tab = new_tab(reduced_motion="reduce")
    tab.open()
    moving = tab.page.evaluate(
        """() => Array.from(document.querySelectorAll(".fern-visuals, .fern-visuals *"))
          .filter((one) => {
            const style = getComputedStyle(one);
            return style.animationName !== "none" || style.transitionDuration
              .split(", ").some((time) => parseFloat(time) > 0);
          })
          .map((one) => one.className)"""
    )
    assert moving == []


def test_the_menus_remember_in_this_tab_only(new_tab: Callable[..., Tab]) -> None:
    """Dates and switches survive another page; a new tab starts afresh."""
    tab = new_tab()
    tab.open()
    tab.page.locator(f"{RING} summary").click()
    tab.page.get_by_label("Last month").first.click()
    tab.settle()
    assert tab.page.locator(f"{RING} summary").inner_text().endswith("Last month")
    tab.page.get_by_role("link", name="Investments").click()
    tab.page.wait_for_url("**/investments")
    # The address changes before the other page has arrived. Wait until the old ring
    # is gone, or the next steps could take hold of the page that is being replaced.
    tab.page.wait_for_selector(RING, state="detached")
    tab.page.get_by_role("link", name="Overview").click()
    tab.wait_for(RING)
    # The button's words come back in a second step: the menu is set from what the tab
    # remembers, and only then does Python write them. On a busy computer the page can
    # look quiet between the two, so wait for the words themselves.
    tab.page.wait_for_function(
        "(place) => document.querySelector(place + ' summary')"
        ".innerText.endsWith('Last month')",
        arg=RING,
    )
    fresh = new_tab()
    fresh.open()
    assert fresh.page.locator(f"{RING} summary").inner_text().endswith("This year")


def test_a_quick_return_keeps_the_dates(tab: Tab) -> None:
    """Going back before the other page has arrived still builds a fresh page."""
    held = []

    def hold_investments(route: object) -> None:
        """Never answer the request for the Investments page; pass on the rest."""
        asked = route.request.post_data or ""
        if '"_pages_location"' in asked and '"/investments"' in asked:
            held.append(asked)
            return
        route.fallback()

    tab.page.locator(f"{RING} summary").click()
    tab.page.get_by_label("Last month").first.click()
    tab.settle()
    # Mark the ring that is on the screen, to tell it from a new one.
    tab.page.locator(RING).evaluate("ring => ring.dataset.before = 'yes'")
    # Dash adds "?endId=..." to the address, hence the star at the end.
    tab.page.route("**/_dash-update-component*", hold_investments)
    tab.page.get_by_role("link", name="Investments").click()
    tab.page.wait_for_url("**/investments")
    tab.page.get_by_role("link", name="Overview").click()

    tab.page.wait_for_function(
        "(place) => document.querySelector(place + ':not([data-before]) summary')"
        "?.innerText.endsWith('Last month')",
        arg=RING,
    )
    # Without this the test would pass even if nothing had been held back.
    assert held


# --- Account Totals -----------------------------------------------------------------


def held_line(tab: Tab, name: str, place: str = HELD) -> object:
    """Find an account's or a person's line in the key."""
    return tab.page.locator(f"{place} .fern-held-key button", has_text=name)


def bar_boxes(tab: Tab) -> list:
    """Give where every bar stands, to see that nothing moves."""
    return [
        one.bounding_box() for one in tab.page.locator(f"{HELD} .fern-held-bar").all()
    ]


def amounts_shown(tab: Tab, place: str = HELD) -> list[str]:
    """Read the amounts that stand beside the totals."""
    beside = tab.page.locator(f"{place} .fern-held-beside:visible")
    return [one.inner_text() for one in beside.all()]


def test_one_account_is_followed_by_hover_click_and_keyboard(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On two copies: one on Accounts and one on People."""
    dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    twice = (
        PlacedVisual("overview-accounts", "account-totals"),
        PlacedVisual("second-accounts", "account-totals"),
    )
    monkeypatch.setattr(dashboard, "OVERVIEW_VISUALS", twice)
    tab = new_tab()
    tab.open(place=HELD)
    second = '[data-place="second-accounts"]'
    tab.wait_for(second)
    tab.page.locator(f"{second} label", has_text="People").click()
    tab.settle()
    tab.page.locator(HELD).scroll_into_view_if_needed()

    # Hovering asks Python nothing, moves no bar, and shows the amount in every row.
    before, where = len(tab.requests), bar_boxes(tab)
    held_line(tab, "K Brokerage").hover()
    tab.settle()
    assert len(tab.requests) == before
    assert bar_boxes(tab) == where
    assert len(amounts_shown(tab)) == tab.page.locator(f"{HELD} .fern-held-row").count()
    assert all("K Brokerage" in words for words in amounts_shown(tab))

    # A click keeps it, with a label that has no link; a double-click opens nothing.
    held_line(tab, "K Brokerage").click()
    tab.page.mouse.move(2, 400)
    tab.settle()
    words = tab.page.locator(LABEL).inner_text().split()
    assert words == ["K", "Brokerage", "·", "×"]
    piece = tab.page.locator(f"{HELD} .fern-held-piece.fern-part-bright").first
    # Longer than two clicks may be apart, so the click above is not counted with these.
    tab.page.wait_for_timeout(600)
    piece.dblclick()
    tab.settle()
    assert urlsplit(tab.page.url).path == "/"
    assert tab.page.locator(LABEL).is_visible()
    tab.page.locator(".fern-selection-clear").click()
    tab.settle()
    assert amounts_shown(tab) == []

    # A person selected on People lights up that person's accounts on the other copy.
    held_line(tab, "Lennox", second).focus()
    tab.page.keyboard.press("Enter")
    tab.settle()
    assert tab.page.locator(LABEL).inner_text().split() == ["Lennox", "·", "×"]
    assert held_line(tab, "L Checking").get_attribute("class").count("bright") == 1
    assert amounts_shown(tab)
    assert all("Lennox" in words for words in amounts_shown(tab))

    # Switching the view makes the account disappear, so nothing stays selected.
    tab.page.locator(".fern-selection-clear").click()
    held_line(tab, "K Brokerage").click()
    tab.settle()
    tab.page.locator(f"{HELD} label", has_text="People").click()
    tab.settle()
    assert not tab.page.locator(LABEL).is_visible()
    assert tab.page.locator(".fern-part-dim").count() == 0
    assert tab.errors == []


# --- Focus, "Everything else" and the dots of Who paid ------------------------------


def click_again(tab: Tab, spot: tuple) -> None:
    """Click somewhere, late enough that it does not count as a double click."""
    tab.page.wait_for_timeout(700)
    tab.page.mouse.click(*spot)
    tab.settle()


def test_the_sankey_stays_when_spending_changes_while_open(tab: Tab) -> None:
    """Groups has no "open" drawing, so the "closed" one has to come back."""
    shown = tab.page.locator(f"{FLOW} [data-flow-state]:visible")
    tab.stream_label("Everything else").click()
    for choice in ("Groups", "Categories"):
        tab.page.locator(FLOW).get_by_text(choice, exact=True).click()
        tab.settle()
        assert shown.count() == 1, choice


def test_focus_everything_else_and_the_dots_of_who_paid(
    new_tab: Callable[..., Tab], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a page with two copies of Income by month."""
    dashboard = sys.modules[dash.page_registry["pages.dashboard"]["module"]]
    places = (
        PlacedVisual("overview-ring", "where-money-went"),
        PlacedVisual("overview-flow", "money-flow", own_row=True),
        PlacedVisual("overview-income", "income-by-month"),
        PlacedVisual("second-income", "income-by-month"),
        PlacedVisual("overview-who-paid", "who-paid"),
    )
    monkeypatch.setattr(dashboard, "OVERVIEW_VISUALS", places)
    tab = new_tab()
    tab.open()
    second = '[data-place="second-income"]'
    paid = '[data-place="overview-who-paid"]'
    for place in (FLOW, MONTHS, second, paid):
        tab.wait_for(place)

    # Hovering neither focuses nor asks the server.
    before = len(tab.requests)
    tab.group("Food").hover()
    tab.settle()
    assert len(tab.requests) == before
    assert tab.page.get_by_text("Food, by month").count() == 0

    # A click focuses both copies; a bar picks its month, and once more lets it go.
    tab.group("Food").click()
    tab.settle()
    assert tab.page.get_by_text("Food, by month").count() == 2
    tab.wait_for(MONTHS)
    click_again(tab, tab.point_of_bar(MONTHS, 2))
    assert "Food, " in tab.page.locator(LABEL).inner_text()
    assert tab.page.get_by_text("Food, by month").count() == 2
    click_again(tab, tab.point_of_bar(MONTHS, 2))
    assert tab.page.locator(LABEL).inner_text().split()[:2] == ["Food", "·"]
    # New dates without the picked month: back to all of Food, still focused.
    click_again(tab, tab.point_of_bar(MONTHS, 2))
    # Last month and this one: the picked bar lies further back, whatever today is.
    today = datetime.date.today()
    last_month = (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
    tab.set_dates(
        "overview-income",
        dates="custom",
        start=last_month.isoformat(),
        end=today.isoformat(),
    )
    tab.settle()
    assert tab.page.locator(LABEL).inner_text().split()[:2] == ["Food", "·"]
    assert tab.page.get_by_text("Food, by month").count() == 2
    tab.page.get_by_role("button", name="Clear the selection").click()
    tab.settle()
    assert tab.page.get_by_text("Food, by month").count() == 0

    # The keyboard selects a stream by its words, and that focuses too.
    tab.stream_label("Groceries").focus()
    tab.page.keyboard.press("Enter")
    tab.settle()
    assert tab.page.get_by_text("Groceries, by month").count() == 2
    tab.page.get_by_role("button", name="Clear the selection").click()
    tab.settle()

    # "Everything else" opens in place, and closes again.
    tab.page.locator(FLOW).scroll_into_view_if_needed()
    tab.stream_label("Everything else").click()
    fewer = tab.page.get_by_role("button", name="Show fewer")
    fewer.click()
    assert tab.stream_label("Everything else").is_visible()

    # Who paid: beside the dots nothing is selected; a dot is.
    tab.wait_for(paid)
    plot = tab.page.locator(f"{paid} .nsewdrag").first.bounding_box()
    beside = (plot["x"] + 8, plot["y"] + 8)
    click_again(tab, beside)
    assert not tab.page.locator(LABEL).is_visible()
    whole = tab.page.evaluate(AXIS, paid)
    tab.page.mouse.move(plot["x"] + plot["width"] * 0.2, plot["y"] + 40)
    tab.page.mouse.down()
    tab.page.mouse.move(plot["x"] + plot["width"] * 0.7, plot["y"] + 40, steps=8)
    tab.page.mouse.up()
    tab.page.wait_for_timeout(700)
    assert tab.page.evaluate(AXIS, paid) != whole
    plot = tab.page.locator(f"{paid} .nsewdrag").first.bounding_box()
    tab.page.mouse.dblclick(plot["x"] + 8, plot["y"] + 8)
    tab.page.wait_for_timeout(700)
    assert tab.page.evaluate(AXIS, paid) == pytest.approx(whole, abs=0.01)
    assert tab.page.url.rstrip("/") == tab.address

    dot = tab.page.locator(f"{paid} .scatterlayer .point").nth(3).bounding_box()
    click_again(tab, (dot["x"] + dot["width"] / 2, dot["y"] + dot["height"] / 2))
    assert tab.page.locator(LABEL).inner_text().startswith("Paid by ")
    assert tab.errors == []


# --- Investments --------------------------------------------------------------------


def test_pointing_at_a_line_says_what_is_known(new_tab: Callable[..., Tab]) -> None:
    """An amount at a value, none on the dotted line. The library loads once."""
    tab = new_tab()
    tab.open("/investments", PURPOSE)
    tab.wait_for(VALUES)
    drawing = tab.page.locator(f"{VALUES} .nsewdrag").bounding_box()
    said = set()
    for part in range(2, 100, 2):
        x = drawing["x"] + drawing["width"] * part / 100
        # The sample's values lie in the upper part of the chart.
        for height in (0.05, 0.15, 0.25):
            tab.page.mouse.move(x, drawing["y"] + drawing["height"] * height)
            said |= set(tab.page.locator(f"{VALUES} .hovertext").all_text_contents())
    assert any("Not known between" in words and "$" not in words for words in said)
    assert any("(typed)" in words for words in said)
    assert any(words.endswith("0") and "typed" not in words for words in said)
    assert tab.page.locator('script[src*="plotly.min.js"]').count() == 1
    assert tab.errors == []


def how_visible_lines_are(tab: Tab) -> list[float]:
    """Give the opacity of each account's lines in Value over time."""
    return tab.page.evaluate(
        """(place) => {
          const chart = document.querySelector(place + " .js-plotly-plot");
          const byAccount = {};
          chart._fullData.forEach((trace) => {
            byAccount[trace.meta.account_id] = trace.opacity;
          });
          return Object.values(byAccount);
        }""",
        VALUES,
    )


def test_dividing_an_account_and_following_it(new_tab: Callable[..., Tab]) -> None:
    """Mark, live totals, Save, and the chart follows. A click fades."""
    tab = new_tab()
    tab.open("/investments", PURPOSE)
    page = tab.page

    # A second click takes a mark away; the other box takes the first one's place.
    page.locator(f"{PURPOSE} button", has_text="Mark it").click()
    line = page.locator(".fern-split-line", has_text="INVENTED BOND FUND")
    totals = page.locator(".fern-split-totals")
    line.locator("label", has_text="Current use").click()
    tab.settle()
    assert "Not marked yet" not in totals.inner_text()
    line.locator("label", has_text="Short-term savings").click()
    tab.settle()
    assert line.locator("input:checked").count() == 1
    line.locator("label", has_text="Short-term savings").click()
    tab.settle()
    assert "Not marked yet" in totals.inner_text()

    # Save closes the window, and the chart follows.
    line.locator("label", has_text="Current use").click()
    tab.settle()
    page.locator("#split-save").click()
    page.locator(".modal").wait_for(state="hidden")
    tab.settle()
    assert "Not marked yet" not in page.locator(PURPOSE).inner_text()

    # A click on an account fades the whole lines of the other one.
    tab.wait_for(VALUES)
    assert how_visible_lines_are(tab) == [1, 1]
    page.locator(f"{VALUES} button[data-part]", has_text="K Roth").click()
    tab.settle()
    assert sorted(how_visible_lines_are(tab)) == [0.35, 1]
    assert page.locator(LABEL).inner_text().split() == ["K", "Roth", "·", "×"]
    assert tab.errors == []


def test_a_file_cannot_run_through_a_day_outside_its_limits(
    new_tab: Callable[..., Tab],
) -> None:
    """The calendar offers no day after the day before the file was loaded."""
    tab = new_tab()
    page = tab.page
    page.goto(f"{tab.address}/data/accounts")
    page.locator('a[href*="open="]', has_text="K Brokerage").first.click()
    field = page.locator(".dash-datepicker").first
    field.scroll_into_view_if_needed()
    page.wait_for_load_state("networkidle")
    field.click()
    days = page.locator(".dash-datepicker-calendar td")
    days.first.wait_for()
    disabled = page.locator(
        ".dash-datepicker-calendar td[class*=disabled],"
        " .dash-datepicker-calendar td[aria-disabled=true]"
    )
    assert 0 < disabled.count() < days.count()
    assert tab.errors == []
