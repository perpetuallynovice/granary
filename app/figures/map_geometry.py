"""Where things sit on the Map: the flat world, the bows of flight lines and routes.

A *projection* lays the globe out on a page. The Map uses the Mercator one: a place
is a point from 0 to 1 across the world and 0 to 1 down it, and shapes keep their
form at every zoom. East of the date line the world simply repeats, so a point may
lie below 0 or above 1 across.

These are floats because they are positions on a drawing, never money.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from finance.map_flights import FlightLine
from finance.queries import MapAirport

FULL_CIRCLE_DEGREES = 360.0
HALF_CIRCLE_DEGREES = 180.0

# Where the world is cut off at the top and bottom: there the map is as tall as wide.
EDGE_LATITUDE = 85.05112878
# From this many flown lines on one route, they are drawn as one thick line.
BUNDLE_FROM = 4
# A line bows by this share of its length (the pull of the curve's middle point),
# and each further line on the route by so much more.
BASE_BOW = 0.14
BOW_STEP = 0.12
# However many lines a route has, the outermost bows stay within this of each other.
MAX_BOW_SPREAD = 0.8
# Two places closer than this (of a world) count as one spot.
SPOT_DECIMALS = 5


@dataclass(frozen=True)
class WorldPoint:
    """A spot on the flat world.

    Attributes:
        x: 0 to 1 from the date line eastward; outside that across the date line.
        y: 0 at the top to 1 at the bottom.
    """

    x: float
    y: float


@dataclass(frozen=True)
class Bow:
    """A gently curved line: a quadratic curve with one point that pulls it sideways.

    Attributes:
        start: Where it begins.
        control: The point that pulls it.
        end: Where it ends.
    """

    start: WorldPoint
    control: WorldPoint
    end: WorldPoint


@dataclass(frozen=True)
class Route:
    """Everything drawn between one pair of airports.

    Attributes:
        first_code: The airport first in the alphabet.
        second_code: The other one.
        flown: Each flown line with its curve.
        bundle: The one curve that stands for all of them, from `BUNDLE_FROM`
            flown lines; else None.
        upcoming: Each line to come with its curve, outside the flown ones.
    """

    first_code: str
    second_code: str
    flown: tuple[tuple[FlightLine, Bow], ...]
    bundle: Bow | None
    upcoming: tuple[tuple[FlightLine, Bow], ...]


def world_point(latitude: float, longitude: float) -> WorldPoint:
    """Put a latitude and longitude on the flat world.

    Args:
        latitude: Degrees north. Beyond the edge it counts as the edge.
        longitude: Degrees east, from -180 to 180.

    Returns:
        The point.
    """
    cut = max(-EDGE_LATITUDE, min(EDGE_LATITUDE, latitude))
    angle = math.radians(cut)
    stretched = math.log(math.tan(angle) + 1 / math.cos(angle))
    return WorldPoint(
        (longitude + HALF_CIRCLE_DEGREES) / FULL_CIRCLE_DEGREES,
        (1 - stretched / math.pi) / 2,
    )


def bow(start: WorldPoint, end: WorldPoint, share: float) -> Bow:
    """Curve a line from one point to another, the short way round the world.

    Args:
        start: Where it begins.
        end: Where it ends; moved one world over when that way is shorter.
        share: How far the pulling point stands off the straight line, as a share of
            its length. Positive bends toward the top when the line runs east.

    Returns:
        The curve.
    """
    end_x = end.x
    if end_x - start.x > 0.5:
        end_x -= 1
    elif end_x - start.x < -0.5:
        end_x += 1

    across, down = end_x - start.x, end.y - start.y
    control = WorldPoint(
        (start.x + end_x) / 2 + down * share,
        (start.y + end.y) / 2 - across * share,
    )
    return Bow(start, control, WorldPoint(end_x, end.y))


def _bow_shares(flown: int, upcoming: int) -> tuple[list[float], list[float]]:
    """Choose how far each line of one route bows.

    Flown lines go alternately to both sides of the usual bow, from the middle out.
    Upcoming ones come after, further out than any flown one.

    Args:
        flown: How many flown lines.
        upcoming: How many lines to come.

    Returns:
        The shares of the flown lines and of the upcoming ones.
    """
    step = min(BOW_STEP, MAX_BOW_SPREAD / max(flown + upcoming - 1, 1))
    # 0, +1, -1, +2, -2, ... steps away from the middle.
    places = [(n + 1) // 2 * (1 if n % 2 else -1) for n in range(flown)]
    flown_shares = [BASE_BOW + place * step for place in places]
    outermost = max((abs(place) for place in places), default=-1)
    upcoming_shares = [BASE_BOW + (outermost + 1 + n) * step for n in range(upcoming)]
    return flown_shares, upcoming_shares


def routes(
    lines: Sequence[FlightLine], airports: Mapping[str, MapAirport]
) -> list[Route]:
    """Gather the lines by pair of airports and give each its curve.

    Both directions of a pair are one route. Every curve is worked out from the same
    end, so that a way out and its way back bow to different sides.

    Args:
        lines: The lines to draw.
        airports: Every airport they name, by code.

    Returns:
        One route per pair, in the order their first line appears.
    """
    by_pair: dict[tuple[str, str], list[FlightLine]] = {}
    for one in lines:
        pair = tuple(sorted((one.from_code, one.to_code)))
        by_pair.setdefault(pair, []).append(one)
    return [_route(pair, found, airports) for pair, found in by_pair.items()]


def _route(
    pair: tuple[str, str],
    lines: list[FlightLine],
    airports: Mapping[str, MapAirport],
) -> Route:
    """Curve the lines of one pair of airports."""
    first, second = (
        world_point(airports[code].latitude, airports[code].longitude) for code in pair
    )
    flown = [line for line in lines if not line.is_upcoming]
    upcoming = [line for line in lines if line.is_upcoming]
    flown_shares, upcoming_shares = _bow_shares(len(flown), len(upcoming))

    def curve(line: FlightLine, share: float) -> Bow:
        """Curve one line, turned round when it flies from the second airport."""
        base = bow(first, second, share)
        if line.from_code == pair[0]:
            return base
        return Bow(base.end, base.control, base.start)

    return Route(
        pair[0],
        pair[1],
        tuple(
            (line, curve(line, s)) for line, s in zip(flown, flown_shares, strict=True)
        ),
        bow(first, second, BASE_BOW) if len(flown) >= BUNDLE_FROM else None,
        tuple(
            (line, curve(line, s))
            for line, s in zip(upcoming, upcoming_shares, strict=True)
        ),
    )


def spot_numbers(points: Sequence[WorldPoint]) -> list[int]:
    """Say for each point how many earlier ones sit on the same spot.

    Places on one spot would hide one another. The Map moves each later one aside by
    a few pixels, so every one can be pointed at and clicked at any zoom.

    Args:
        points: The places, in drawing order.

    Returns:
        0 for the first at a spot, 1 for the next, and so on.
    """
    seen: dict[tuple[float, float], int] = {}
    numbers = []
    for point in points:
        spot = (round(point.x, SPOT_DECIMALS), round(point.y, SPOT_DECIMALS))
        numbers.append(seen.get(spot, 0))
        seen[spot] = seen.get(spot, 0) + 1
    return numbers
