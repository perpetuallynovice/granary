"""Tests for `finance/map_flights.py`: which lines a flight gives the Map.

All flights are invented. "Today" is fixed, so nothing depends on the real date.
"""

import datetime

import pytest

from finance import map_flights
from finance.map_flights import FlightLine

TODAY = datetime.date(2026, 12, 25)
YEAR_2025 = (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31))
YEAR_2026 = (datetime.date(2026, 1, 1), datetime.date(2026, 12, 31))


def flight(
    depart: str,
    back: str | None = None,
    flight_id: int = 1,
    price: int | None = 84001,
) -> dict:
    """Build one invented flight as `queries` hands it over."""
    return {
        "flight_id": flight_id,
        "origin_code": "HAM",
        "destination_code": "LIS",
        "depart_date": depart,
        "return_date": back,
        "travelers": "p1+p2",
        "whole_cost_cents": price,
    }


def drawn(
    flights: list[dict],
    years: tuple[datetime.date, datetime.date] = YEAR_2026,
    today: datetime.date = TODAY,
) -> list[tuple[str, bool, bool, int | None]]:
    """Helper: `(day, is_return, is_upcoming, price)` of each line."""
    lines = map_flights.lines_to_draw(flights, *years, today)
    return [
        (line.day.isoformat(), line.is_return, line.is_upcoming, line.price_cents)
        for line in lines
    ]


def test_a_one_way_flight_is_one_line() -> None:
    """Check: every field of the line."""
    (line,) = map_flights.lines_to_draw([flight("2026-06-12")], *YEAR_2026, TODAY)

    assert line == FlightLine(
        flight_id=1,
        is_return=False,
        is_round_trip=False,
        from_code="HAM",
        to_code="LIS",
        day=datetime.date(2026, 6, 12),
        is_upcoming=False,
        travelers="p1+p2",
        price_cents=84001,
        whole_price_cents=84001,
    )


def test_a_trip_is_two_lines_and_the_price_stands_once_with_its_odd_cent() -> None:
    """Check: the way back runs the other way and carries no price."""
    lines = map_flights.lines_to_draw(
        [flight("2026-06-12", "2026-06-20")], *YEAR_2026, TODAY
    )

    out, back = lines
    assert (out.from_code, out.to_code, out.price_cents) == ("HAM", "LIS", 84001)
    assert (back.from_code, back.to_code, back.price_cents) == ("LIS", "HAM", None)
    assert out.is_round_trip and back.is_round_trip and back.is_return
    assert back.whole_price_cents == 84001


@pytest.mark.parametrize(
    ("day", "upcoming"),
    [("2026-12-24", False), ("2026-12-25", True), ("2026-12-26", True)],
)
def test_a_flight_is_upcoming_until_its_day_is_over(day: str, upcoming: bool) -> None:
    """Check: the day itself is still red."""
    (line,) = drawn([flight(day)])

    assert line[2] is upcoming


def test_twelve_months_to_the_day_and_one_day_more() -> None:
    """Check: twelve months to the day and one day more."""
    assert drawn([flight("2027-12-25")]) == [("2027-12-25", False, True, 84001)]
    assert drawn([flight("2027-12-26")]) == []


def test_a_year_after_february_29_ends_on_february_28() -> None:
    """Check: there is no February 29 in 2029."""
    leap_day = datetime.date(2028, 2, 29)

    assert map_flights.last_upcoming_day(leap_day) == datetime.date(2029, 2, 28)
    assert map_flights.last_upcoming_day(TODAY) == datetime.date(2027, 12, 25)


def test_a_trip_over_new_year_before_new_year() -> None:
    """Check: seen on December 25, both ways show in 2026 and neither in 2025."""
    trip = [flight("2026-12-20", "2027-01-05")]

    assert drawn(trip) == [
        ("2026-12-20", False, False, 84001),
        ("2027-01-05", True, True, None),
    ]
    assert drawn(trip, YEAR_2025) == []


def test_a_trip_over_new_year_after_new_year() -> None:
    """Check: 2027 shows only the return, 2026 only the way out."""
    trip = [flight("2026-12-20", "2027-01-05")]
    today = datetime.date(2027, 1, 2)
    year_2027 = (datetime.date(2027, 1, 1), datetime.date(2027, 12, 31))

    assert drawn(trip, year_2027, today) == [("2027-01-05", True, True, None)]
    assert drawn(trip, YEAR_2026, today) == [("2026-12-20", False, False, 84001)]


def test_a_past_year_shows_nothing_upcoming() -> None:
    """Check: a past year shows nothing upcoming."""
    flights = [flight("2025-03-01"), flight("2027-01-22", flight_id=2)]

    assert drawn(flights, YEAR_2025) == [("2025-03-01", False, False, 84001)]


def test_lines_come_by_day_then_flight() -> None:
    """Check: the order does not depend on the order given."""
    flights = [
        flight("2026-05-01", flight_id=3),
        flight("2026-02-01", flight_id=2),
        flight("2026-05-01", flight_id=1),
    ]

    lines = map_flights.lines_to_draw(flights, *YEAR_2026, TODAY)

    assert [line.flight_id for line in lines] == [2, 1, 3]


def test_no_price_stays_no_price() -> None:
    """Check: an unknown price is never turned into zero."""
    (line,) = drawn([flight("2026-06-12", price=None)])

    assert line[3] is None
