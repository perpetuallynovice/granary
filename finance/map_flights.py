"""Which lines the Map draws for flights: one for each direction, flown or upcoming.

How it fits the app: `queries.get_map_data` reads the flights and their prices, and
hands them to `lines_to_draw` here. The Map then draws each line. Nothing here reads the
database or the clock: "today" is always passed in, so the tests can fix it.

The rules, for one direction of a flight (a *leg*):

* Before today it is **flown**. It shows when its trip leaves in the chosen dates.
* From today through the same date next year it is **upcoming**. It shows when the
  chosen dates include today, also when the trip began before them.
* Later than that it is not shown.

A round trip gives two lines. Its price is written once, on the way out.
"""

import dataclasses
import datetime
from collections.abc import Iterable, Mapping


@dataclasses.dataclass(frozen=True)
class FlightLine:
    """One direction of one flight.

    Attributes:
        flight_id: The flight it belongs to.
        is_return: True for the way back of a round trip.
        is_round_trip: True when the flight has a way back.
        from_code: The airport this direction leaves from.
        to_code: The airport it goes to.
        day: The day of this direction.
        is_upcoming: True from today on, False once the day is over.
        travelers: The id of the set of people who flew.
        price_cents: The price written beside this line, in whole cents. None on a
            way back (the price stands on the way out) and when none is known.
        whole_price_cents: The flight's whole price, on both directions, for the card
            shown when the line is pointed at. None when unknown.
    """

    flight_id: int
    is_return: bool
    is_round_trip: bool
    from_code: str
    to_code: str
    day: datetime.date
    is_upcoming: bool
    travelers: str
    price_cents: int | None
    whole_price_cents: int | None = None


def last_upcoming_day(today: datetime.date) -> datetime.date:
    """Give the same date next year, the last day that counts as upcoming.

    Args:
        today: Today's date.

    Returns:
        The date a year on. From February 29 that is February 28.
    """
    try:
        return today.replace(year=today.year + 1)
    except ValueError:
        return today.replace(year=today.year + 1, day=28)


def lines_of(flight: Mapping, price_cents: int | None) -> list[FlightLine]:
    """Split one flight into its directions.

    Args:
        flight: A mapping with `flight_id`, `origin_code`, `destination_code`,
            `depart_date`, `return_date` (None for one way; dates as ISO text) and
            `travelers`.
        price_cents: The whole price in whole cents, or None when unknown.

    Returns:
        One line, or two for a round trip. None of them is marked upcoming:
        `lines_to_draw` decides that.
    """
    back = flight["return_date"]
    # Only text is a date; a table of flights may hold pandas' "missing" here.
    is_round_trip = isinstance(back, str)
    out = FlightLine(
        flight_id=int(flight["flight_id"]),
        is_return=False,
        is_round_trip=is_round_trip,
        from_code=flight["origin_code"],
        to_code=flight["destination_code"],
        day=datetime.date.fromisoformat(flight["depart_date"]),
        is_upcoming=False,
        travelers=flight["travelers"],
        price_cents=price_cents,
        whole_price_cents=price_cents,
    )
    if not is_round_trip:
        return [out]
    way_back = dataclasses.replace(
        out,
        is_return=True,
        from_code=out.to_code,
        to_code=out.from_code,
        day=datetime.date.fromisoformat(back),
        price_cents=None,
    )
    return [out, way_back]


def lines_to_draw(
    flights: Iterable[Mapping],
    first_day: datetime.date,
    last_day: datetime.date,
    today: datetime.date,
) -> list[FlightLine]:
    """Pick the lines that show for the chosen dates.

    Args:
        flights: Mappings as `lines_of` takes them, each also with
            `whole_cost_cents`.
        first_day: The first chosen day.
        last_day: The last chosen day.
        today: Today's date.

    Returns:
        The lines, by day and then by flight.
    """
    shows_upcoming = first_day <= today <= last_day
    last_upcoming = last_upcoming_day(today)

    drawn = []
    for flight in flights:
        price = flight["whole_cost_cents"]
        legs = lines_of(flight, price)
        leaves_in_dates = first_day <= legs[0].day <= last_day
        for leg in legs:
            if leg.day < today:
                if leaves_in_dates:
                    drawn.append(leg)
            elif shows_upcoming and leg.day <= last_upcoming:
                drawn.append(dataclasses.replace(leg, is_upcoming=True))
    return sorted(drawn, key=lambda line: (line.day, line.flight_id, line.is_return))
