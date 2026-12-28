"""Tests for the flat world of the Map: points, bows, routes and bundles.

A position is a point from 0 to 1 across the world and 0 to 1 down it. All flights
are invented.
"""

import datetime
import math

import pytest

from app.figures import map_geometry
from app.figures.map_geometry import WorldPoint
from finance.map_flights import FlightLine
from finance.queries import MapAirport

AIRPORTS = {
    "HAM": MapAirport("Hamburg Airport", 53.6, 10.0),
    "LIS": MapAirport("Lisbon Airport", 38.8, -9.1),
    "AKL": MapAirport("Auckland Airport", -37.0, 174.8),
    "PDX": MapAirport("Portland Airport", 45.6, -122.6),
}


def line(
    from_code: str = "HAM",
    to_code: str = "LIS",
    flight_id: int = 1,
    upcoming: bool = False,
) -> FlightLine:
    """Build one invented flight line."""
    return FlightLine(
        flight_id=flight_id,
        is_return=False,
        is_round_trip=False,
        from_code=from_code,
        to_code=to_code,
        day=datetime.date(2026, 6, 1),
        is_upcoming=upcoming,
        travelers="p1+p2",
        price_cents=100,
    )


def lines(count: int, upcoming: bool = False, start: int = 1) -> list[FlightLine]:
    """Several flights on the same route."""
    return [line(flight_id=start + n, upcoming=upcoming) for n in range(count)]


@pytest.mark.parametrize(
    ("latitude", "longitude", "x", "y"),
    [
        (0.0, 0.0, 0.5, 0.5),
        (0.0, -180.0, 0.0, 0.5),
        (0.0, 90.0, 0.75, 0.5),
        (map_geometry.EDGE_LATITUDE, 0.0, 0.5, 0.0),
        (-map_geometry.EDGE_LATITUDE, 0.0, 0.5, 1.0),
    ],
)
def test_known_points(latitude: float, longitude: float, x: float, y: float) -> None:
    """Check: the middle, the edges and a quarter."""
    point = map_geometry.world_point(latitude, longitude)

    assert point.x == pytest.approx(x, abs=1e-6)
    assert point.y == pytest.approx(y, abs=1e-6)


def test_the_poles_stop_at_the_edge() -> None:
    """Check: there is no endless strip toward a pole."""
    assert map_geometry.world_point(90.0, 0.0).y == pytest.approx(0.0, abs=1e-6)
    assert map_geometry.world_point(-90.0, 0.0).y == pytest.approx(1.0, abs=1e-6)


def test_a_bow_takes_the_short_way_across_the_date_line() -> None:
    """Check: Auckland to Portland goes east, past the edge of the world."""
    start = map_geometry.world_point(-37.0, 174.8)
    end = map_geometry.world_point(45.6, -122.6)

    curve = map_geometry.bow(start, end, 0.1)

    assert curve.start == start
    assert curve.end.x == pytest.approx(end.x + 1)
    assert abs(curve.end.x - curve.start.x) < 0.5


def test_a_bow_bends_upward_on_the_way_east() -> None:
    """Check: a positive share bends toward the top of the Map."""
    curve = map_geometry.bow(WorldPoint(0.2, 0.5), WorldPoint(0.4, 0.5), 0.1)

    assert curve.control.x == pytest.approx(0.3)
    assert curve.control.y == pytest.approx(0.48)


def _controls(route: map_geometry.Route) -> list[WorldPoint]:
    """The control points of every line of a route."""
    return [curve.control for _line, curve in [*route.flown, *route.upcoming]]


@pytest.mark.parametrize("count", [2, 3, 12])
def test_lines_of_a_route_meet_at_the_airports_and_bow_apart(count: int) -> None:
    """Check: lines of a route meet at the airports and bow apart."""
    (route,) = map_geometry.routes(lines(count), AIRPORTS)

    assert len({(c.start, c.end) for _line, c in route.flown}) == 1
    controls = _controls(route)
    gaps = [
        math.dist((a.x, a.y), (b.x, b.y))
        for index, a in enumerate(controls)
        for b in controls[index + 1 :]
    ]
    assert min(gaps) > 0


def test_both_directions_are_one_route_and_bow_apart() -> None:
    """Check: the way back is its own curve, not the same one."""
    out = line("HAM", "LIS")
    back = line("LIS", "HAM", flight_id=2)

    (route,) = map_geometry.routes([out, back], AIRPORTS)

    (first, first_bow), (second, second_bow) = route.flown
    assert (first_bow.start, first_bow.end) == (second_bow.end, second_bow.start)
    assert first_bow.control != second_bow.control
    assert (first, second) == (out, back)


@pytest.mark.parametrize(("count", "bundled"), [(3, False), (4, True)])
def test_four_flown_lines_make_a_bundle(count: int, bundled: bool) -> None:
    """Check: the lines stay, so that the bundle can fan out into them."""
    (route,) = map_geometry.routes(lines(count), AIRPORTS)

    assert (route.bundle is not None) is bundled
    assert len(route.flown) == count


def test_an_upcoming_line_is_never_bundled_and_lies_outermost() -> None:
    """Check: it is further out than any flown line of its route."""
    flights = [*lines(4), *lines(1, upcoming=True, start=9)]

    (route,) = map_geometry.routes(flights, AIRPORTS)

    assert len(route.flown) == 4
    (upcoming, upcoming_bow), *more = route.upcoming
    assert upcoming.is_upcoming and not more

    def reach(curve: map_geometry.Bow) -> float:
        middle = (curve.start.y + curve.end.y) / 2
        return math.dist(
            (curve.control.x, curve.control.y),
            ((curve.start.x + curve.end.x) / 2, middle),
        )

    assert reach(upcoming_bow) > max(reach(curve) for _line, curve in route.flown)


def test_each_pair_of_airports_is_its_own_route() -> None:
    """Check: two routes, each with its ends."""
    routes = map_geometry.routes([line(), line("AKL", "PDX", flight_id=2)], AIRPORTS)

    assert [(r.first_code, r.second_code) for r in routes] == [
        ("HAM", "LIS"),
        ("AKL", "PDX"),
    ]


def test_places_on_one_spot_are_numbered() -> None:
    """Check: the Map moves the second one aside, so both can be clicked."""
    spot = WorldPoint(0.3, 0.3)

    assert map_geometry.spot_numbers([spot, WorldPoint(0.5, 0.5), spot, spot]) == [
        0,
        0,
        1,
        2,
    ]
