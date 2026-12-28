"""The Map: what each place cost, and the flights flown and still to come.

How it fits the app: `read` asks `finance/queries.py` for the figures, and `draw`
turns them into a *note*: one small piece of text (JSON) on an empty element, holding
positions, curves, words and colors. The browser script `app/assets/map.js` reads the
note and draws the Map from it, so dragging and zooming never ask Python.

The Map has two choices. The first is a switch like any other chart's: a bubble for each
city or for each country (`finance/queries.py` adds the figures up either way). The
second is the year. It draws its own year menu, because the shared date menu offers
fixed choices and the years depend on your data. Choosing a year stores the
place's ordinary dates ("this year", or January 1 to December 31), so everything else
(the link to the transactions, the refund switch, the tab's memory) works as for any
other chart.
"""

import dataclasses
import datetime
import json
from collections.abc import Mapping

from dash import dcc, html

from app import theme
from app.components import map_view
from app.figures import map_geometry, map_scales
from app.visuals import frame
from app.visuals.visual import (
    HALF_OR_FULL,
    Control,
    DrawContext,
    PlaceSettings,
    Source,
    Visual,
)
from finance import date_choices, queries
from finance.people import Household

OUTLINE_URL = "/assets/map_outline.json"
# An airport this close to a place's bubble needs no dot of its own (part of a world).
AIRPORT_NEAR = 0.006
# The room the key, the Map and the lines under it need.
MAP_FRAME_HEIGHT = theme.MAP_HEIGHT + 90

# The switch's key, and its choices. The values are the two levels `finance/` knows.
LEVEL_CONTROL = "level"
LEVEL_CHOICES = (
    (queries.LEVEL_CITY, "Cities"),
    (queries.LEVEL_COUNTRY, "Countries"),
)


def read(
    source: Source, filters: queries.Filters, controls: Mapping[str, object]
) -> queries.MapData:
    """Read the bubbles, the flight lines, the years and what had to be left out."""
    return queries.get_map_data(
        source.connection,
        filters,
        level=controls[LEVEL_CONTROL],
        read_rows=source.read_rows,
    )


# --- The year menu -------------------------------------------------------------


def year_settings(
    year: int, today: datetime.date, controls: Mapping[str, object]
) -> dict:
    """Write the settings that stand for one year.

    Args:
        year: The year.
        today: Today's date.
        controls: The switches as they are now. Choosing a year replaces all of the
            place's settings, so they have to go along.

    Returns:
        What the place's Store holds for it: "this year", which stays right after
        New Year, or a range from January 1 to December 31.
    """
    if year == today.year:
        settings = PlaceSettings(dates=date_choices.THIS_YEAR)
    else:
        settings = PlaceSettings(
            dates=date_choices.CUSTOM,
            start=datetime.date(year, 1, 1),
            end=datetime.date(year, 12, 31),
        )
    return dataclasses.replace(settings, controls=controls).as_store()


def _year_menu(data: queries.MapData, context: DrawContext) -> html.Details:
    """Build the button that names the dates and opens the list of years."""
    today = datetime.date.today()
    start, end = context.filters.start_date, context.filters.end_date
    shown = map_view.period_words(start, end)

    choices = []
    for year in data.years:
        choices.append(
            html.Button(
                str(year),
                type="button",
                className="fern-map-year",
                **{
                    "data-settings": json.dumps(
                        year_settings(year, today, context.controls)
                    ),
                    "aria-current": "true" if shown == str(year) else "false",
                },
            )
        )
    summary = html.Summary(
        [html.Span("Year of the Map: ", className="visually-hidden"), shown],
        className=theme.DATE_BUTTON_CLASS,
    )
    # `map.js` reads this when a year is chosen: the levels in the switch's order, so
    # that it can tell which one is pressed at that moment.
    levels = json.dumps([level for level, _words in LEVEL_CHOICES])
    return html.Details(
        [summary, html.Div(choices, className=theme.DATE_LIST_CLASS)],
        className=f"{theme.DATE_MENU_CLASS} fern-map-years",
        **{"data-levels": levels},
    )


# --- The note the browser draws from -------------------------------------------


def _places(data: queries.MapData, level: str) -> list[dict]:
    """Say where each bubble is, how big, and what stands beside it.

    Args:
        data: From `read`.
        level: What one bubble stands for, a city or a country. It goes into the
            bubble's part, so that the list a double click opens groups rows the same
            way.
    """
    rows = data.bubbles.to_dict("records")
    weekly = [row["weekly_average_cents"] for row in rows]
    across = map_scales.bubble_sizes(weekly)
    points = [
        map_geometry.world_point(row["latitude"], row["longitude"]) for row in rows
    ]

    places = []
    for row, size, point, number in zip(
        rows, across, points, map_geometry.spot_numbers(points), strict=True
    ):
        days, spend = int(row["days"]), int(row["spend_cents"])
        average = None if days == 0 else int(row["weekly_average_cents"])
        target = queries.ChartTarget(
            queries.TARGET_SPENDING,
            place_id=int(row["place_id"]),
            level=level,
        )
        places.append(
            {
                "x": point.x,
                "y": point.y,
                "n": number,
                "across": round(size, 1),
                "name": row["place_name"],
                "amount": map_view.place_amount(days, spend, average),
                "card": map_view.place_card(
                    row["place_name"], days, spend, average, data.currency
                ),
                "part": target.as_point(),
            }
        )
    return places


def _curve(curve: map_geometry.Bow) -> list[float]:
    """Write a curve as six numbers: start, pulling point, end."""
    points = (curve.start, curve.control, curve.end)
    return [value for point in points for value in (point.x, point.y)]


def _routes(
    data: queries.MapData, shown_year: int | None, household: Household
) -> list[dict]:
    """Say what is drawn between each pair of airports."""

    def one(line: queries.FlightLine, curve: map_geometry.Bow) -> dict:
        """Write one flight line."""
        return {
            "curve": _curve(curve),
            "words": map_view.flight_words(line, shown_year),
            "card": map_view.flight_card(
                line,
                data.airports[line.from_code].name,
                data.airports[line.to_code].name,
                data.currency,
                household,
            ),
        }

    routes = []
    for route in map_geometry.routes(data.lines, data.airports):
        bundle = None
        if route.bundle is not None:
            flown = [line for line, _curve_of_line in route.flown]
            bundle = {
                "curve": _curve(route.bundle),
                "words": map_view.bundle_words(len(flown)),
                "card": map_view.bundle_card(
                    flown,
                    data.airports[route.first_code].name,
                    data.airports[route.second_code].name,
                    shown_year,
                ),
            }
        routes.append(
            {
                "key": f"{route.first_code}-{route.second_code}",
                "flown": [one(*pair) for pair in route.flown],
                "bundle": bundle,
                "upcoming": [one(*pair) for pair in route.upcoming],
            }
        )
    return routes


def _airport_dots(data: queries.MapData, places: list[dict]) -> list[dict]:
    """Mark the airports that no bubble stands near, with their codes."""
    used = sorted({code for x in data.lines for code in (x.from_code, x.to_code)})
    dots = []
    for code in used:
        airport = data.airports[code]
        point = map_geometry.world_point(airport.latitude, airport.longitude)
        is_near = any(
            abs(place["x"] - point.x) < AIRPORT_NEAR
            and abs(place["y"] - point.y) < AIRPORT_NEAR
            for place in places
        )
        if not is_near:
            dots.append({"x": point.x, "y": point.y, "code": code})
    return dots


def map_note(data: queries.MapData, context: DrawContext) -> dict:
    """Gather everything the browser needs to draw the Map, and nothing else.

    Args:
        data: From `read`.
        context: The dates, the switch and the people.

    Returns:
        A dict that can be written as JSON.
    """
    start, end = context.filters.start_date, context.filters.end_date
    shown_year = start.year if start.year == end.year else None
    places = _places(data, context.controls[LEVEL_CONTROL])
    return {
        # The browser keeps the view it was looking at while the dates stay the same.
        "dates": f"{start.isoformat()}/{end.isoformat()}",
        "outline": OUTLINE_URL,
        "places": places,
        "routes": _routes(data, shown_year, context.household),
        "airports": _airport_dots(data, places),
        "hasUpcoming": any(line.is_upcoming for line in data.lines),
    }


# --- What stands around the Map -------------------------------------------------


def _key_entry(words: str, mark: str, extra: str = "") -> html.Span:
    """Build one entry of the key: a small mark and its words."""
    return html.Span(
        [
            html.Span(className=f"fern-map-mark {mark}", **{"aria-hidden": "true"}),
            words,
        ],
        className=f"fern-map-key-entry {extra}".strip(),
    )


def _key_and_buttons(data: queries.MapData) -> html.Div:
    """Build the row above the Map: the key and the three buttons."""
    entries = []
    if any(not line.is_upcoming for line in data.lines):
        entries.append(_key_entry("Flown", "fern-map-mark-flown"))
    if any(line.is_upcoming for line in data.lines):
        entries.append(
            _key_entry("Upcoming", "fern-map-mark-upcoming", "fern-map-upcoming-only")
        )
    entries.append(_key_entry("Weekly spending", "fern-map-mark-bubble"))

    buttons = [
        html.Button(
            words,
            type="button",
            className="fern-map-button",
            **{"data-map-action": action, "aria-label": label},
        )
        for action, words, label in (
            ("in", "+", "Zoom in"),
            ("out", "\u2212", "Zoom out"),
            ("reset", "Reset", "Show everything"),
        )
    ]
    return html.Div(
        [
            html.Div(entries, className="fern-map-key"),
            html.Div(buttons, className="fern-map-buttons"),
        ],
        className="fern-map-bar",
    )


def _colors() -> dict[str, str]:
    """Hand the theme's colors and sizes to the stylesheet, as CSS variables."""
    return {
        "--fern-map-land": theme.MAP_LAND_COLOR,
        "--fern-map-water": theme.MAP_OCEAN_COLOR,
        "--fern-map-border": theme.MAP_BORDER_COLOR,
        "--fern-map-flown": theme.MAP_FLIGHT_COLOR,
        "--fern-map-upcoming": theme.MAP_UPCOMING_COLOR,
        "--fern-map-flown-width": f"{theme.MAP_FLOWN_WIDTH}px",
        "--fern-map-bundle-width": f"{theme.MAP_BUNDLE_WIDTH}px",
        "--fern-map-upcoming-width": f"{theme.MAP_UPCOMING_WIDTH}px",
        "--fern-map-bubble": theme.MAP_BUBBLE_FILL,
        "--fern-map-bubble-core": theme.MAP_BUBBLE_CORE,
        "--fern-map-height": f"{theme.MAP_HEIGHT}px",
    }


def _map_element(data: queries.MapData, context: DrawContext) -> html.Div:
    """Build the empty element the browser draws the Map into."""
    drawing = html.Div(
        className="fern-map",
        role="group",
        **{
            "aria-label": "Map of places and flights",
            "data-map": json.dumps(map_note(data, context)),
        },
    )
    # The wrapper knows how wide the card is, so that the Map can be lower when narrow.
    return html.Div(drawing, className="fern-map-frame")


def _under_the_map(data: queries.MapData) -> list:
    """Build the tick box's room, the notes in sight and the closed list of others."""
    parts: list = [html.Div(className="fern-map-tick")]
    parts += [
        frame.note(line)
        for line in map_view.missing_rate_notes(
            data.left_out, data.flight_rows_left_out, data.currency
        )
    ]
    quiet = map_view.quiet_notes(data.left_out, data.currency, bool(data.lines))
    if quiet:
        parts.append(
            html.Details(
                [html.Summary(map_view.NOT_ON_MAP_HEADING)]
                + [html.P(line) for line in quiet],
                className="fern-map-left-out",
            )
        )
    return parts


def draw(data: queries.MapData, context: DrawContext) -> html.Div:
    """Draw the Map with its year menu, key and notes.

    Args:
        data: From `read`.
        context: The dates and the switch.

    Returns:
        Always something: with nothing to show, a sentence with the year menu
        still there.
    """
    parts: list = [_year_menu(data, context)]
    if not data.places_exist:
        parts.append(
            frame.text_block(
                [
                    "No places yet. Add some on the ",
                    dcc.Link("Places & flights", href=map_view.LOCATIONS_PATH),
                    " page.",
                ]
            )
        )
        # A missing exchange rate is said whatever else there is to show. No Map is
        # drawn here, so no sentence may speak of its flight lines.
        parts += _under_the_map(dataclasses.replace(data, lines=()))
    elif data.bubbles.empty and not data.lines:
        period = map_view.period_words(
            context.filters.start_date, context.filters.end_date
        )
        parts.append(frame.text_block([map_view.nothing_words(period)]))
        parts += _under_the_map(data)
    else:
        parts += [_key_and_buttons(data), _map_element(data, context)]
        parts += _under_the_map(data)
    return html.Div(parts, className="fern-map-visual", style=_colors())


VISUAL = Visual(
    key="map-places",
    title="Map",
    widths=HALF_OR_FULL,
    height=MAP_FRAME_HEIGHT,
    read=read,
    draw=draw,
    hint=frame.CLICK_HINT,
    date_choices=(date_choices.THIS_YEAR, date_choices.CUSTOM),
    controls=(Control(LEVEL_CONTROL, "Places", LEVEL_CHOICES, queries.LEVEL_CITY),),
    can_follow=("place_id", "level"),
)
