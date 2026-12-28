"""Tests for the Map's drawing in Python: every word, the year menu and the note.

The browser draws from a note that Python writes; these read that note. All data is
invented.
"""

import dataclasses
import datetime
import json
import logging

import pandas as pd
import pytest
from dash import dcc, html
from household import TWO, of

from app import theme
from app.components import map_view
from app.visuals import map_places, page
from app.visuals.visual import DrawContext, PlaceSettings
from finance import date_choices, queries
from finance.map_flights import FlightLine

TODAY = datetime.date.today()
YEAR = TODAY.year
AIRPORTS = {
    "HAM": queries.MapAirport("Hamburg Airport", 53.6, 10.0),
    "LIS": queries.MapAirport("Lisbon Airport", 38.8, -9.1),
}


def bubbles(*rows: tuple) -> pd.DataFrame:
    """Build the bubbles table from `(id, name, days, spend, weekly)` rows."""
    frame = pd.DataFrame(
        [
            {
                "place_id": place_id,
                "place_name": name,
                "latitude": 38.7,
                "longitude": -9.1,
                "days": days,
                "spend_cents": spend,
                "gross_spend_cents": spend,
                "income_cents": 0,
                "net_cents": spend,
                "weekly_average_cents": weekly,
            }
            for place_id, name, days, spend, weekly in rows
        ],
        columns=queries._MAP_BUBBLE_COLUMNS,
    )
    return frame.astype({"weekly_average_cents": "Int64"})


def left_out(*rows: tuple) -> pd.DataFrame:
    """Build the notices table from `(reason, rows, spending, income)` rows."""
    return pd.DataFrame(
        rows, columns=["reason", "rows", "spending_cents", "income_cents"]
    )


def map_data(**changes: object) -> queries.MapData:
    """Build one invented MapData, with `changes` in place of the usual parts."""
    usual = {
        "places_exist": True,
        "currency": "USD",
        "bubbles": bubbles((1, "Lisbon", 161, 948012, 41235)),
        "left_out": left_out(),
        "flights": pd.DataFrame(),
        "lines": (),
        "airports": {},
        "flight_rows_left_out": 0,
        "years": (YEAR, YEAR - 1),
    }
    usual.update(changes)
    return queries.MapData(**usual)


def context(
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    level: str = queries.LEVEL_CITY,
) -> DrawContext:
    """The context of a drawing: by default this whole year, a bubble per city."""
    filters = queries.Filters(
        start or datetime.date(YEAR, 1, 1), end or datetime.date(YEAR, 12, 31)
    )
    controls = {map_places.LEVEL_CONTROL: level}
    return DrawContext("one", "Map", "", filters, controls, {}, TWO)


def parts_of(component: object) -> list:
    """List a component and everything inside it."""
    found = [component]
    children = getattr(component, "children", None)
    for child in children if isinstance(children, list) else [children]:
        if child is not None and not isinstance(child, str):
            found += parts_of(child)
    return found


def text_of(component: object) -> str:
    """Give all the words inside a component."""
    words = []
    for part in parts_of(component):
        children = getattr(part, "children", None)
        for child in children if isinstance(children, list) else [children]:
            if isinstance(child, str):
                words.append(child)
    return " | ".join(words)


def note_of(drawn: html.Div) -> dict:
    """Give the note on the Map's element."""
    (element,) = [
        p for p in parts_of(drawn) if getattr(p, "className", "") == "fern-map"
    ]
    return json.loads(element.to_plotly_json()["props"]["data-map"])


def year_buttons(drawn: html.Div) -> list:
    """The buttons of the year menu."""
    return [
        p for p in parts_of(drawn) if getattr(p, "className", "") == "fern-map-year"
    ]


# --- Places ----------------------------------------------------------------------


def test_the_words_beside_a_place() -> None:
    """Check: whole dollars."""
    (place,) = note_of(map_places.draw(map_data(), context()))["places"]

    assert place["name"] == "Lisbon"
    assert place["amount"] == "$412 a week \u00b7 $9,480 in all"
    assert place["card"]["lines"] == [
        "$412.35 a week on average",
        "$9,480.12 in all",
        "161 days there",
    ]
    assert place["part"] == {"kind": "spending", "place_id": 1, "level": "city"}


def test_a_country_bubble_opens_as_a_country() -> None:
    """The list behind it has to group rows the way the bubble did."""
    drawn = map_places.draw(map_data(), context(level=queries.LEVEL_COUNTRY))

    (place,) = note_of(drawn)["places"]

    assert place["part"] == {"kind": "spending", "place_id": 1, "level": "country"}


def test_a_place_without_days_shows_only_its_total() -> None:
    """Check: smallest bubble, and the card says why."""
    data = map_data(bubbles=bubbles((1, "Lisbon", 0, 31000, None)))

    (place,) = note_of(map_places.draw(data, context()))["places"]

    assert place["amount"] == "$310 in all"
    assert place["across"] == theme.MAP_ACROSS_SMALLEST
    assert place["card"]["lines"] == ["$310.00 in all", map_view.NO_DAYS_WORDS]


def test_more_refunds_than_spending_show_a_minus() -> None:
    """Check: the smallest bubble, the amount with a minus."""
    data = map_data(bubbles=bubbles((1, "Lisbon", 7, -2500, -2500)))

    (place,) = note_of(map_places.draw(data, context()))["places"]

    assert place["amount"] == "\u2212$25 a week \u00b7 \u2212$25 in all"
    assert place["across"] == theme.MAP_ACROSS_SMALLEST


def test_bubbles_grow_with_the_root_of_the_weekly_average() -> None:
    """Check: a quarter of the money, half of the growth."""
    data = map_data(
        bubbles=bubbles((1, "Big", 7, 40000, 40000), (2, "Small", 7, 10000, 10000))
    )

    big, small = note_of(map_places.draw(data, context()))["places"]

    spread = theme.MAP_ACROSS_LARGEST - theme.MAP_ACROSS_SMALLEST
    assert big["across"] == theme.MAP_ACROSS_LARGEST
    assert small["across"] == theme.MAP_ACROSS_SMALLEST + spread / 2
    # Both stand on one spot here, so the second is moved aside.
    assert [big["n"], small["n"]] == [0, 1]


def test_names_are_kept_as_typed() -> None:
    """Check: the note is JSON, and the browser writes names as plain text."""
    name = "<b>\"Caf\u00e9\" \U0001f334 'x'</b>"
    data = map_data(bubbles=bubbles((1, name, 7, 100, 100)))

    (place,) = note_of(map_places.draw(data, context()))["places"]

    assert place["name"] == name
    assert place["card"]["title"] == name


# --- The year menu ----------------------------------------------------------------


def test_the_year_menu_lists_the_years_and_names_the_shown_one() -> None:
    """Check: the year menu lists the years and names the shown one."""
    drawn = map_places.draw(map_data(), context())

    buttons = year_buttons(drawn)
    assert [b.children for b in buttons] == [str(YEAR), str(YEAR - 1)]
    assert [b.to_plotly_json()["props"]["aria-current"] for b in buttons] == [
        "true",
        "false",
    ]
    assert str(YEAR) in text_of(drawn)


def test_each_year_carries_the_settings_the_store_takes() -> None:
    """Check: this year stays 'this year'; a past one is January 1 to December 31."""
    controls = {map_places.LEVEL_CONTROL: queries.LEVEL_COUNTRY}
    current = map_places.year_settings(YEAR, TODAY, controls)
    past = map_places.year_settings(YEAR - 1, TODAY, controls)

    wanted = PlaceSettings(dates=date_choices.THIS_YEAR, controls=controls)
    assert current == wanted.as_store()
    # Choosing a year keeps Cities or Countries.
    assert past["controls"] == controls
    visual = map_places.VISUAL
    for settings, first, last in ((past, f"{YEAR - 1}-01-01", f"{YEAR - 1}-12-31"),):
        kept = PlaceSettings.from_store(visual, settings, TWO)
        assert kept.as_store() == settings
        assert (kept.start.isoformat(), kept.end.isoformat()) == (first, last)


def test_dates_that_are_no_whole_year_are_named() -> None:
    """Check: dates remembered from before."""
    drawn = map_places.draw(
        map_data(),
        context(datetime.date(2026, 11, 3), datetime.date(2026, 12, 12)),
    )

    assert "Nov 3 to Dec 12, 2026" in text_of(drawn)
    assert map_view.period_words(
        datetime.date(2025, 11, 3), datetime.date(2026, 1, 5)
    ) == ("Nov 3, 2025 to Jan 5, 2026")


def test_the_map_offers_the_year_and_cities_or_countries() -> None:
    """One switch, starting on Cities, beside the year."""
    visual = map_places.VISUAL

    (switch,) = visual.controls
    assert [words for _value, words in switch.options] == ["Cities", "Countries"]
    assert switch.usual == queries.LEVEL_CITY
    assert not visual.has_person
    assert visual.date_choices == (date_choices.THIS_YEAR, date_choices.CUSTOM)
    assert visual.title == "Map"


# --- Nothing to draw ----------------------------------------------------------------


def test_no_places_at_all_links_to_the_places_page() -> None:
    """Check: the year menu stays."""
    drawn = map_places.draw(map_data(places_exist=False, bubbles=bubbles()), context())

    assert "No places yet" in text_of(drawn)
    links = [p for p in parts_of(drawn) if isinstance(p, dcc.Link)]
    assert [link.href for link in links] == ["/locations"]
    assert year_buttons(drawn)


def test_a_year_without_anything_says_so() -> None:
    """Check: a year without anything says so."""
    drawn = map_places.draw(
        map_data(bubbles=bubbles()),
        context(datetime.date(2024, 1, 1), datetime.date(2024, 12, 31)),
    )

    assert "Nothing on the Map in 2024." in text_of(drawn)
    assert year_buttons(drawn)


# --- What is left out ---------------------------------------------------------


def test_missing_rates_are_named_without_opening_anything() -> None:
    """Check: missing rates are named without opening anything."""
    data = map_data(left_out=left_out(("no_rate", 3, 0, 0)), flight_rows_left_out=2)

    drawn = map_places.draw(data, context())

    closed = [p for p in parts_of(drawn) if isinstance(p, html.Details)]
    assert all("exchange rate" not in text_of(one) for one in closed)
    words = text_of(drawn)
    assert "3 rows have no exchange rate to USD and are not on the Map." in words
    assert "2 rows behind flight costs have no exchange rate to USD" in words


def test_the_other_reasons_stand_in_one_closed_list() -> None:
    """Check: "Net only" and "never" are told together."""
    data = map_data(
        left_out=left_out(
            ("flight", 1, 500, 0),
            ("never", 1, 100000, 0),
            ("net_only", 3, 20000, 0),
        )
    )

    words = map_view.quiet_notes(data.left_out, "USD", has_lines=True)

    assert words == [
        "1 row (spending 5.00 USD) is flight tickets, drawn as flight lines "
        "instead of bubbles.",
        "4 rows (spending 1,200.00 USD) are in categories the Map does not count.",
    ]
    assert map_view.NOT_ON_MAP_HEADING in text_of(map_places.draw(data, context()))


# --- Errors -------------------------------------------------------------------


def test_no_name_reaches_the_log_after_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Check: no name reaches the log after an error."""

    def broken(_source: object, _filters: object, _controls: object) -> None:
        raise ValueError("Lisbon spent 9480.12")

    visual = dataclasses.replace(map_places.VISUAL, read=broken)
    with caplog.at_level(logging.ERROR):
        body = page.draw_visual(
            visual, "one", PlaceSettings.usual(visual), "with_purchase"
        )

    assert body.to_plotly_json()["props"]["data-state"] == "failed"
    assert "Lisbon" not in caplog.text
    assert "9480" not in caplog.text


# --- Flights -----------------------------------------------------------------------


def flight_line(
    day: datetime.date,
    from_code: str = "HAM",
    to_code: str = "LIS",
    flight_id: int = 1,
    upcoming: bool = False,
    back: bool = False,
    trip: bool = False,
    price: int | None = 84000,
    travelers: str = "p1+p2",
) -> FlightLine:
    """Build one invented line."""
    return FlightLine(
        flight_id=flight_id,
        is_return=back,
        is_round_trip=trip or back,
        from_code=from_code,
        to_code=to_code,
        day=day,
        is_upcoming=upcoming,
        travelers=travelers,
        price_cents=None if back else price,
        whole_price_cents=price,
    )


def test_the_words_beside_each_kind_of_flight() -> None:
    """Check: the words beside each kind of flight."""
    day = datetime.date(2026, 6, 12)
    words = [
        map_view.flight_words(line, 2026)
        for line in (
            flight_line(day, price=21000),
            flight_line(day, trip=True),
            flight_line(day, back=True),
            flight_line(day, upcoming=True, price=16500),
            flight_line(day, price=None),
        )
    ]

    assert words == [
        "Jun 12 \u00b7 $210",
        "Jun 12 \u00b7 $840 round trip",
        "Jun 12 \u00b7 return",
        "Upcoming \u00b7 Jun 12 \u00b7 $165",
        "Jun 12",
    ]


def test_a_date_of_another_year_says_its_year() -> None:
    """Check: a date of another year says its year."""
    line = flight_line(datetime.date(2027, 1, 22), upcoming=True, price=16500)

    assert map_view.flight_words(line, 2026) == (
        "Upcoming \u00b7 Jan 22, 2027 \u00b7 $165"
    )


def test_the_card_of_a_flight_names_route_price_and_who_flew() -> None:
    """Check: names and colors come from their one place."""
    line = flight_line(datetime.date(2027, 1, 22), trip=True)

    card = map_view.flight_card(line, "Hamburg Airport", "Lisbon Airport", "USD", TWO)

    assert card["title"] == "Hamburg Airport (HAM) to Lisbon Airport (LIS)"
    assert card["lines"] == ["Jan 22, 2027", "$840.00 for both ways"]
    assert card["who"] == "Kira and Lennox"
    assert card["dots"] == [
        theme.family_of(TWO, "p1").main,
        theme.family_of(TWO, "p2").main,
    ]
    alone = flight_line(datetime.date(2027, 1, 22), price=None, travelers="p2")
    card = map_view.flight_card(alone, "A", "B", "USD", TWO)
    assert (card["who"], card["lines"][1]) == ("Lennox", map_view.NO_PRICE_WORDS)


def test_the_card_of_a_flight_does_not_name_somebody_alone() -> None:
    """Check: the window has a title and lines, and no field for a person."""
    line = flight_line(datetime.date(2027, 1, 22), price=None, travelers="p1")
    card = map_view.flight_card(line, "A", "B", "USD", of("Kira"))
    assert set(card) == {"title", "lines"}


def test_a_bundle_lists_eight_dates_and_counts_the_rest() -> None:
    """Check: a bundle lists eight dates and counts the rest."""
    lines = [flight_line(datetime.date(2026, 1, n + 1), flight_id=n) for n in range(12)]

    card = map_view.bundle_card(lines, "Hamburg Airport", "Lisbon", 2026)

    assert card["title"] == "12 flights, Hamburg Airport and Lisbon"
    assert len(card["lines"]) == 9
    assert card["lines"][-1] == "and 4 more"
    assert card["foot"] == "Click to open"


def test_the_note_of_a_route_with_four_flown_and_one_to_come() -> None:
    """Check: the airports without a bubble get their codes."""
    day = datetime.date(YEAR, 1, 1)
    lines = tuple(flight_line(day, flight_id=n) for n in range(4)) + (
        flight_line(day, flight_id=9, upcoming=True),
    )
    data = map_data(bubbles=bubbles(), lines=lines, airports=AIRPORTS)

    note = note_of(map_places.draw(data, context()))

    (route,) = note["routes"]
    assert route["key"] == "HAM-LIS"
    assert route["bundle"]["words"] == "4 flights"
    assert len(route["flown"]) == 4
    assert len(route["upcoming"]) == 1
    assert [a["code"] for a in note["airports"]] == ["HAM", "LIS"]
    assert note["hasUpcoming"]


def test_an_airport_beside_a_bubble_needs_no_dot() -> None:
    """Check: the bubble already marks the spot."""
    day = datetime.date(YEAR, 1, 1)
    data = map_data(
        bubbles=bubbles((1, "Lisbon", 7, 100, 100)),
        lines=(flight_line(day),),
        airports=AIRPORTS,
    )

    note = note_of(map_places.draw(data, context()))

    assert [a["code"] for a in note["airports"]] == ["HAM"]
    assert not note["hasUpcoming"]


def test_the_key_names_only_what_is_drawn() -> None:
    """Check: 'Upcoming' and its red only with an upcoming flight."""
    day = datetime.date(YEAR, 1, 1)
    flown = map_data(lines=(flight_line(day),), airports=AIRPORTS)
    ahead = map_data(lines=(flight_line(day, upcoming=True),), airports=AIRPORTS)

    assert "Upcoming" not in text_of(map_places.draw(flown, context()))
    assert "Flown" in text_of(map_places.draw(flown, context()))
    assert "Upcoming" in text_of(map_places.draw(ahead, context()))
    assert "Flown" not in text_of(map_places.draw(ahead, context()))


def test_a_missing_rate_is_said_even_with_no_places() -> None:
    """Check: a missing rate is said even with no places."""
    data = map_data(places_exist=False, flight_rows_left_out=3)

    words = text_of(map_places.draw(data, context()))

    assert "3 " in words and "exchange rate" in words


def test_with_no_places_no_flight_line_is_promised() -> None:
    """Check: nothing is drawn, so no sentence may say 'drawn as flight lines'."""
    tickets = left_out(("flight", 2, 5000, 0))
    line = flight_line(datetime.date(YEAR, 1, 1))
    data = map_data(places_exist=False, left_out=tickets, lines=(line,))

    words = text_of(map_places.draw(data, context()))

    assert "flight tickets" in words
    assert "drawn as flight lines" not in words
