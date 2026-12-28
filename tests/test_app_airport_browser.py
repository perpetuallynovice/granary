"""Tests for the airport boxes of the flight form, in a real browser.

Typing a code and pressing Look up are two callbacks (functions Dash calls when
something changes on the page) that fill the same boxes. Calling either function
directly in a test works even when Dash has lost one of them, so only a browser shows
what really happens. The airports and places here are invented, and the lookup is a
stand-in: nothing leaves this computer.
"""

import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import dash
import pytest
from household import start_people
from page_waits import COUNT_REQUESTS, wait_until_still
from test_app_transactions_browser import serving

from app import database
from finance import credentials, db, flights, geocoding
from tools import screenshots

playwright_api = pytest.importorskip("playwright.sync_api")

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("airports")]

BOXES = ("name", "latitude", "longitude")
STORED = {
    "AKL": ("Auckland", "-37.0", "174.8"),
    "LIS": ("Lisbon", "38.8", "-9.1"),
}


@dataclass
class OpenForm:
    """The Places & flights page, and every server error it met."""

    page: object
    errors: list[str]


def _stand_in_search(code: str) -> list:
    """Answer a Look up without the internet."""
    return [geocoding.PlaceMatch("Invented Field", 12.5, -45.25)]


@pytest.fixture
def form(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[OpenForm]:
    """Serve a database with two stored airports and open the page in Chrome."""
    path = tmp_path / "airports.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    for code, (name, latitude, longitude) in STORED.items():
        flights.save_airport(connection, code, name, float(latitude), float(longitude))
    connection.commit()
    connection.close()
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    monkeypatch.setattr(database, "_database_path", path)
    monkeypatch.setattr(geocoding, "search_airport", _stand_in_search)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with serving(dash_app) as address, playwright_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch(channel="chrome")
        except playwright_api.Error:
            pytest.skip("Google Chrome is not installed on this computer")
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.route("**/*", screenshots._block_outside)
        context.add_init_script(COUNT_REQUESTS)
        page = context.new_page()
        page.set_default_timeout(15_000)
        errors: list[str] = []
        page.on(
            "response",
            lambda answer: (
                errors.append(f"{answer.status} {answer.url}")
                if answer.status >= 500
                else None
            ),
        )
        page.goto(f"{address}/locations")
        page.wait_for_function(screenshots.PAGE_IS_DRAWN)
        wait_until_still(page)
        yield OpenForm(page, errors)
        browser.close()


def _type_code(form: OpenForm, side: str, code: str) -> None:
    """Type a code over whatever the box holds, key by key, as a person does."""
    box = form.page.locator(f"#flight-{side}-code")
    box.click()
    box.press("ControlOrMeta+a")
    box.press_sequentially(code, delay=60)
    wait_until_still(form.page)


def _shown(form: OpenForm, side: str) -> tuple[str, ...]:
    """Give what the three boxes of one airport hold."""
    return tuple(
        form.page.locator(f"#flight-{side}-{part}").input_value() for part in BOXES
    )


def test_a_stored_code_fills_the_boxes(form: OpenForm) -> None:
    """Check: From and To both, with no server error on the way."""
    _type_code(form, "origin", "AKL")
    _type_code(form, "destination", "LIS")

    assert form.errors == []
    assert _shown(form, "origin") == STORED["AKL"]
    assert _shown(form, "destination") == STORED["LIS"]


def test_look_up_still_fills_the_boxes(form: OpenForm) -> None:
    """Check: the button, on both sides, after the code has been typed."""
    for side in ("origin", "destination"):
        _type_code(form, side, "XQZ")
        form.page.locator(f"#flight-{side}-lookup").click()
        wait_until_still(form.page)
        assert _shown(form, side) == ("Invented Field", "12.5", "-45.25")
    assert form.errors == []


def test_an_unknown_code_leaves_typed_details_alone(form: OpenForm) -> None:
    """Check: details typed by hand stay when the code is typed or changed."""
    typed = ("My Strip", "1.5", "2.5")
    for part, text in zip(BOXES, typed, strict=True):
        form.page.locator(f"#flight-origin-{part}").fill(text)
    _type_code(form, "origin", "XQZ")
    _type_code(form, "origin", "XQY")

    assert form.errors == []
    assert _shown(form, "origin") == typed


@pytest.mark.parametrize("filled_by", ["stored code", "Look up"])
def test_another_airports_details_do_not_stay(form: OpenForm, filled_by: str) -> None:
    """Check: what the app filled in goes away when the code becomes an unknown one.

    Left there, Add flight would store one airport's position under another's code.
    """
    if filled_by == "stored code":
        _type_code(form, "origin", "AKL")
    else:
        _type_code(form, "origin", "XQZ")
        form.page.locator("#flight-origin-lookup").click()
        wait_until_still(form.page)
    assert _shown(form, "origin") != ("", "", "")

    _type_code(form, "origin", "QQQ")

    assert _shown(form, "origin") == ("", "", "")


def test_only_the_boxes_the_app_filled_are_cleared(form: OpenForm) -> None:
    """Check: an edited name stays, the other airport's coordinates do not."""
    _type_code(form, "origin", "AKL")
    form.page.locator("#flight-origin-name").fill("My Strip")
    wait_until_still(form.page)

    _type_code(form, "origin", "QQQ")

    assert _shown(form, "origin") == ("My Strip", "", "")


def test_the_code_cannot_change_while_look_up_runs(
    form: OpenForm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a late answer cannot land under another code."""
    answer = threading.Event()

    def slow_search(code: str) -> list:
        """Answer only once the test says so."""
        answer.wait(timeout=10)
        return _stand_in_search(code)

    monkeypatch.setattr(geocoding, "search_airport", slow_search)
    _type_code(form, "origin", "XQZ")
    box = form.page.locator("#flight-origin-code")
    form.page.locator("#flight-origin-lookup").click()
    try:
        playwright_api.expect(box).to_be_disabled()
        # A second click would unlock the box before its own answer is in.
        button = form.page.locator("#flight-origin-lookup")
        playwright_api.expect(button).to_be_disabled()
    finally:
        answer.set()

    playwright_api.expect(box).to_be_enabled()
    wait_until_still(form.page)
    assert _shown(form, "origin") == ("Invented Field", "12.5", "-45.25")
