"""Tests for the `flights` frame of `queries.get_map_data` and `get_all_flights`.

A flight's cost is worked out from the bank rows linked to it, over ALL dates
and BOTH people, then a person's share is taken. All data is invented.
"""

import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import store_rates

from finance import (
    flights,
    places,
    queries,
    records,
    refund_links,
)
from finance.queries import EVERYONE, Filters
from finance.splits import SplitPiece, split_transaction

TODAY = datetime.date(2026, 10, 30)
MARCH = Filters(datetime.date(2026, 3, 1), datetime.date(2026, 3, 31))


def day(month: int, number: int, year: int = 2026) -> datetime.date:
    """Shorten `datetime.date(...)` so the tests stay readable."""
    return datetime.date(year, month, number)


@pytest.fixture
def world(connection: sqlite3.Connection) -> dict[str, int]:
    """Two people's cards, two airports, and a place (so the Map has bubbles)."""
    flights.save_airport(connection, "AAA", "Airport A", 10.0, 20.0)
    flights.save_airport(connection, "BBB", "Airport B", -30.0, 150.0)
    ids = {
        "k_card": records.add_account(
            connection, "K Card", "Test Bank", "p1", "USD", account_type="credit_card"
        ),
        "l_card": records.add_account(
            connection, "L Card", "Test Bank", "p2", "USD", account_type="credit_card"
        ),
    }
    ids["place"] = places.add_place(connection, "Alpha", 1.0, 1.0)
    places.add_stay(connection, ids["place"], "p1+p2", day(1, 1), day(12, 31))
    return ids


def add_ticket(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    when: datetime.date | None = None,
    currency: str = "USD",
) -> int:
    """Add one invented row to link as a ticket."""
    when = when or day(3, 1)
    return records.add_transaction(
        connection, account_id, when, cents, currency, "Invented airline"
    )


def add_flight(
    connection: sqlite3.Connection,
    depart: datetime.date | None = None,
    **fields: object,
) -> int:
    """Add a one-way flight with `fields` as extra `add_flight` arguments."""
    depart = depart or day(3, 14)
    return flights.add_flight(
        connection, "AAA", "BBB", flights.ONE_WAY, depart, **fields
    )


def flights_frame(
    connection: sqlite3.Connection, filters: Filters = MARCH
) -> pd.DataFrame:
    """Read the Map's flights frame."""
    return queries.get_map_data(connection, filters, today=TODAY).flights


def shown(frame: pd.DataFrame) -> list[int | None]:
    """The shown costs as plain Python values (None for missing)."""
    return [None if pd.isna(v) else int(v) for v in frame["shown_cost_cents"]]


# --- Cost from rows ---------------------------------------------------------


def test_two_linked_rows_sum_into_one_cost(connection, world) -> None:
    """The label cost is the sum of the linked rows."""
    flight_id = add_flight(connection)
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -50000)
    )
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -34000)
    )

    frame = flights_frame(connection)
    assert len(frame) == 1
    line = frame.iloc[0]
    assert (line["whole_cost_cents"], line["shown_cost_cents"]) == (84000, 84000)
    assert line["cost_source"] == "rows"
    assert line["rows_left_out"] == 0


def test_the_frame_carries_the_airports_and_dates(connection, world) -> None:
    """Each line has its airports' names, coordinates, kind, and dates."""
    add_flight(connection, travelers="p1")
    line = flights_frame(connection).iloc[0]
    assert (line["origin_code"], line["origin_name"]) == ("AAA", "Airport A")
    assert (line["origin_latitude"], line["origin_longitude"]) == (10.0, 20.0)
    assert (line["destination_code"], line["destination_name"]) == ("BBB", "Airport B")
    assert (line["kind"], line["depart_date"], line["travelers"]) == (
        "one_way",
        "2026-03-14",
        "p1",
    )
    assert pd.isna(line["return_date"]) or line["return_date"] is None


def test_manual_cost_is_used_with_no_rows(connection, world) -> None:
    """Points or a gifted ticket show the typed cost."""
    add_flight(connection, manual_cost_cents=45000, manual_cost_currency="USD")
    line = flights_frame(connection).iloc[0]
    assert (line["whole_cost_cents"], line["cost_source"]) == (45000, "manual")


def test_rows_beat_a_manual_cost(connection, world) -> None:
    """Nothing is counted twice."""
    flight_id = add_flight(
        connection, manual_cost_cents=45000, manual_cost_currency="USD"
    )
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -30000)
    )
    line = flights_frame(connection).iloc[0]
    assert (line["whole_cost_cents"], line["cost_source"]) == (30000, "rows")


def test_no_cost_at_all_gives_a_missing_amount(connection, world) -> None:
    """A flight with neither rows nor a manual cost has source `none`."""
    add_flight(connection)
    line = flights_frame(connection).iloc[0]
    assert pd.isna(line["whole_cost_cents"])
    assert pd.isna(line["shown_cost_cents"])
    assert line["cost_source"] == "none"


def test_a_linked_refund_lowers_the_cost_and_can_go_negative(connection, world) -> None:
    """A refund row linked to the flight lowers the cost."""
    flight_id = add_flight(connection)
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -50000)
    )
    refund = add_ticket(connection, world["k_card"], 20000)
    flights.link_ticket(connection, flight_id, refund)
    assert flights_frame(connection).iloc[0]["whole_cost_cents"] == 30000

    only_refund = add_flight(connection, day(3, 20))
    flights.link_ticket(
        connection, only_refund, add_ticket(connection, world["k_card"], 7000)
    )
    costs = list(flights_frame(connection)["whole_cost_cents"])
    assert costs == [30000, -7000]


def test_each_row_converts_at_its_own_date(connection, world) -> None:
    """Rows in another currency convert on their own dates (1.80 vs 2.00 NZD)."""
    store_rates(
        connection,
        {
            ("2026-02-20", "USD"): 1_080_000,
            ("2026-02-20", "NZD"): 1_800_000,
            ("2026-03-02", "USD"): 1_000_000,
            ("2026-03-02", "NZD"): 2_000_000,
        },
    )
    flight_id = add_flight(connection)
    first = add_ticket(connection, world["k_card"], -10000, day(2, 20), "NZD")
    second = add_ticket(connection, world["k_card"], -10000, day(3, 2), "NZD")
    flights.link_ticket(connection, flight_id, first)
    flights.link_ticket(connection, flight_id, second)
    # 100.00 NZD = 60.00 USD on the first date, 50.00 USD on the second.
    assert flights_frame(connection).iloc[0]["whole_cost_cents"] == 11000


def test_tickets_from_another_year_or_person_still_count_in_full(
    connection, world
) -> None:
    """Filters pick which flights appear, not which tickets count."""
    flight_id = add_flight(connection, travelers="p1+p2")
    other_year = add_ticket(connection, world["l_card"], -40000, day(12, 20, 2025))
    flights.link_ticket(connection, flight_id, other_year)
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -44000)
    )

    for person in (EVERYONE, "p1", "p2"):
        filters = Filters(MARCH.start_date, MARCH.end_date, person=person)
        assert flights_frame(connection, filters).iloc[0]["whole_cost_cents"] == 84000


def test_a_pieces_share_is_right_when_its_sibling_is_not_on_the_flight(
    connection, world
) -> None:
    """A 100.01 NZD receipt split in two: only one piece is a ticket."""
    store_rates(
        connection,
        {("2026-03-01", "USD"): 1_000_000, ("2026-03-01", "NZD"): 2_000_000},
    )
    receipt = add_ticket(connection, world["k_card"], -10001, day(3, 1), "NZD")
    first, second = split_transaction(
        connection, receipt, [SplitPiece(-6001), SplitPiece(-4000)]
    )
    flight_id = add_flight(connection)
    flights.link_ticket(connection, flight_id, receipt, first)

    # 100.01 NZD at 2.0 NZD per USD is 50.005 -> 5001 (half rounds away), then
    # shared by weight 6001:4000, so each piece's cents add up exactly.
    rows = {
        r["split_id"]: r
        for r in queries.get_transactions(connection, MARCH).to_dict("records")
    }
    piece_cents = [
        int(rows[first]["reporting_amount_cents"]),
        int(rows[second]["reporting_amount_cents"]),
    ]
    assert sum(piece_cents) == -5001
    line = flights_frame(connection).iloc[0]
    assert line["whole_cost_cents"] == -piece_cents[0]


# --- Shares ----------------------------------------------------------------


def test_a_shared_flight_shows_halves_for_each_person(connection, world) -> None:
    """84000 shows whole for everyone and 42000 for each person."""
    flight_id = add_flight(connection, travelers="p1+p2")
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -84000)
    )
    for person, expected in ((EVERYONE, 84000), ("p1", 42000), ("p2", 42000)):
        filters = Filters(MARCH.start_date, MARCH.end_date, person=person)
        line = flights_frame(connection, filters).iloc[0]
        assert line["shown_cost_cents"] == expected
        assert line["whole_cost_cents"] == 84000


def test_odd_cent_halves_add_up_exactly_with_the_extra_cent_to_p1(
    connection, world
) -> None:
    """840.01 splits 420.01 and 420.00."""
    flight_id = add_flight(connection, travelers="p1+p2")
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -84001)
    )
    halves = []
    for person in ("p1", "p2"):
        filters = Filters(MARCH.start_date, MARCH.end_date, person=person)
        halves.append(
            int(flights_frame(connection, filters).iloc[0]["shown_cost_cents"])
        )
    assert halves == [42001, 42000]
    assert sum(halves) == 84001


def test_halves_are_taken_after_conversion(connection, world) -> None:
    """A 100.01 NZD flight is converted whole first, then halved."""
    store_rates(
        connection,
        {("2026-03-01", "USD"): 1_000_000, ("2026-03-01", "NZD"): 2_000_000},
    )
    flight_id = add_flight(connection, travelers="p1+p2")
    ticket = add_ticket(connection, world["k_card"], -10001, day(3, 1), "NZD")
    flights.link_ticket(connection, flight_id, ticket)
    # 100.01 NZD at 2 NZD per USD is 50.005, rounded away from zero to 50.01.
    assert flights_frame(connection).iloc[0]["whole_cost_cents"] == 5001
    p1_filters = Filters(MARCH.start_date, MARCH.end_date, person="p1")
    p2_filters = Filters(MARCH.start_date, MARCH.end_date, person="p2")
    assert flights_frame(connection, p1_filters).iloc[0]["shown_cost_cents"] == 2501
    assert flights_frame(connection, p2_filters).iloc[0]["shown_cost_cents"] == 2500


def test_just_lennox_shows_whole_and_is_absent_for_p1(connection, world) -> None:
    """A flight for p2 only."""
    flight_id = add_flight(connection, travelers="p2")
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["l_card"], -60000)
    )
    for person, expected in ((EVERYONE, 60000), ("p2", 60000)):
        filters = Filters(MARCH.start_date, MARCH.end_date, person=person)
        assert shown(flights_frame(connection, filters)) == [expected]
    p1_filters = Filters(MARCH.start_date, MARCH.end_date, person="p1")
    assert flights_frame(connection, p1_filters).empty


def test_a_shared_flight_on_p1s_card_shows_p2s_half_under_p2(connection, world) -> None:
    """Edge Cases: a flight's share follows who flew, not who paid."""
    flight_id = add_flight(connection, travelers="p1+p2")
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -84000)
    )
    p2_filters = Filters(MARCH.start_date, MARCH.end_date, person="p2")
    data = queries.get_map_data(connection, p2_filters, today=TODAY)
    assert shown(data.flights) == [42000]
    # The ticket row is p1's, so under p2 the notice lists no flight rows.
    assert "flight" not in set(data.left_out["reason"])


# --- Which flights appear ---------------------------------------------------


def test_only_the_departure_date_decides_whether_a_round_trip_appears(
    connection, world
) -> None:
    """Shown once, with the whole price, by departure date."""
    flight_id = flights.add_flight(
        connection,
        "AAA",
        "BBB",
        flights.ROUND_TRIP,
        day(3, 28),
        return_date=day(4, 10),
        manual_cost_cents=84000,
        manual_cost_currency="USD",
    )
    assert flight_id
    assert shown(flights_frame(connection)) == [84000]

    april = Filters(day(4, 1), day(4, 30))
    assert flights_frame(connection, april).empty


def test_flights_come_oldest_departure_first(connection, world) -> None:
    """The frame is ordered by departure date."""
    late = add_flight(connection, day(3, 25))
    early = add_flight(connection, day(3, 5))
    assert list(flights_frame(connection)["flight_id"]) == [early, late]


def test_get_all_flights_ignores_dates_and_person(connection, world) -> None:
    """The page's grid lists every flight with its worked-out cost."""
    flights.add_flight(
        connection,
        "AAA",
        "BBB",
        flights.ONE_WAY,
        day(1, 5),
        travelers="p2",
        manual_cost_cents=1000,
        manual_cost_currency="USD",
    )
    add_flight(connection, day(9, 5), travelers="p1")
    everything = queries.get_all_flights(connection, "USD")
    assert list(everything["depart_date"]) == ["2026-01-05", "2026-09-05"]
    assert int(everything.iloc[0]["whole_cost_cents"]) == 1000
    assert list(everything.columns) == queries.MAP_FLIGHT_COLUMNS


# --- Rates ------------------------------------------------------------------


def test_a_manual_cost_converts_at_the_departure_date(connection, world) -> None:
    """A manual NZD cost uses the rates of the departure date."""
    store_rates(
        connection,
        {("2026-03-14", "USD"): 1_080_000, ("2026-03-14", "NZD"): 1_800_000},
    )
    add_flight(connection, manual_cost_cents=10000, manual_cost_currency="NZD")
    assert flights_frame(connection).iloc[0]["whole_cost_cents"] == 6000


def test_a_manual_cost_with_no_rate_has_no_amount_and_is_counted(
    connection, world
) -> None:
    """No rate: drawn with no amount; `rows_left_out` says so."""
    add_flight(connection, manual_cost_cents=10000, manual_cost_currency="NZD")
    line = flights_frame(connection).iloc[0]
    assert pd.isna(line["whole_cost_cents"])
    assert line["rows_left_out"] == 1
    assert line["cost_source"] == "manual"


def test_a_row_with_no_rate_gives_a_partial_sum_and_a_count(connection, world) -> None:
    """One rated row and one unrated row: the sum is partial, one row is left out."""
    flight_id = add_flight(connection)
    flights.link_ticket(
        connection, flight_id, add_ticket(connection, world["k_card"], -30000)
    )
    foreign = add_ticket(connection, world["k_card"], -9000, day(3, 1), "NZD")
    flights.link_ticket(connection, flight_id, foreign)
    line = flights_frame(connection).iloc[0]
    assert (line["whole_cost_cents"], line["rows_left_out"]) == (30000, 1)


def test_only_unrated_rows_give_a_missing_amount(connection, world) -> None:
    """Every linked row lacks a rate: no amount, and the rows are counted."""
    flight_id = add_flight(connection)
    foreign = add_ticket(connection, world["k_card"], -9000, day(3, 1), "NZD")
    flights.link_ticket(connection, flight_id, foreign)
    line = flights_frame(connection).iloc[0]
    assert pd.isna(line["whole_cost_cents"])
    assert (line["rows_left_out"], line["cost_source"]) == (1, "rows")


def test_a_linked_row_that_became_a_transfer_is_left_out(connection, world) -> None:
    """A row whose category is now `transfer` no longer counts toward the cost."""
    flight_id = add_flight(
        connection, manual_cost_cents=5000, manual_cost_currency="USD"
    )
    ticket = add_ticket(connection, world["k_card"], -30000)
    flights.link_ticket(connection, flight_id, ticket)
    records.set_override(connection, ticket, category="transfer")
    line = flights_frame(connection).iloc[0]
    # With its only row gone, the flight falls back to the manual cost.
    assert (line["whole_cost_cents"], line["cost_source"]) == (5000, "manual")


# --- Bubbles ----------------------------------------------------------------


def test_ticket_rows_leave_every_bubble_but_stay_in_the_dashboard(
    connection, world
) -> None:
    """A ticket is in no bubble in either view, but on the Dashboard."""
    flight_id = add_flight(connection)
    ticket = add_ticket(connection, world["k_card"], -84000)
    flights.link_ticket(connection, flight_id, ticket)
    add_ticket(connection, world["k_card"], -1000)

    data = queries.get_map_data(connection, MARCH, today=TODAY)
    bubble = data.bubbles.iloc[0]
    assert (bubble["spend_cents"], bubble["gross_spend_cents"]) == (1000, 1000)
    flight_notice = data.left_out[data.left_out["reason"] == "flight"].iloc[0]
    assert (flight_notice["rows"], flight_notice["spending_cents"]) == (1, 84000)

    spending = queries.get_spending_by_category(connection, MARCH)
    assert int(spending["spent_cents"].sum()) == 85000


def test_a_linked_refund_lowers_the_flights_cost(connection, world) -> None:
    """Check: also when the money came back outside the Map's dates."""
    flight_id = add_flight(connection)
    ticket = add_ticket(connection, world["k_card"], -50000)
    flights.link_ticket(connection, flight_id, ticket)
    refund = add_ticket(connection, world["k_card"], 12000, day(9, 1))
    refund_links.link(connection, (refund, None), (ticket, None))

    line = flights_frame(connection).iloc[0]
    assert (line["whole_cost_cents"], line["shown_cost_cents"]) == (38000, 38000)
    with pytest.raises(flights.FlightError, match="follows its purchase"):
        flights.unlink_ticket(connection, refund)
    with pytest.raises(flights.FlightError, match="follows its purchase"):
        flights.link_ticket(connection, flight_id, refund)


# --- Lines --------------------------------------------------------------------


def test_lines_show_a_return_to_come_in_the_current_year(connection, world) -> None:
    """A trip from last December still shows its way back, in red."""
    flights.add_flight(
        connection,
        "AAA",
        "BBB",
        flights.ROUND_TRIP,
        day(12, 20, 2025),
        day(12, 15, 2026),
    )

    data = queries.get_map_data(connection, Filters.for_year(2026), today=TODAY)

    (line,) = data.lines
    assert line.is_return and line.is_upcoming
    assert data.flights.empty


def test_flight_rows_without_a_rate_count_only_for_a_drawn_price(
    connection, world
) -> None:
    """A price drawn on the way out says how many rows it is missing."""
    flight_id = add_flight(connection)
    ticket = add_ticket(connection, world["k_card"], -100, currency="EUR")
    flights.link_ticket(connection, flight_id, ticket)

    march = queries.get_map_data(connection, MARCH, today=TODAY)
    next_month = queries.get_map_data(
        connection, Filters(day(4, 1), day(4, 30)), today=TODAY
    )

    assert march.flight_rows_left_out == 1
    assert next_month.flight_rows_left_out == 0


def test_a_return_drawn_alone_still_says_which_rows_its_price_misses(
    connection, world
) -> None:
    """Check: the return's card shows the whole price."""
    flight_id = flights.add_flight(
        connection,
        "AAA",
        "BBB",
        flights.ROUND_TRIP,
        day(12, 20, 2025),
        day(12, 15, 2026),
    )
    ticket = add_ticket(connection, world["k_card"], -100, currency="EUR")
    flights.link_ticket(connection, flight_id, ticket)

    data = queries.get_map_data(connection, Filters.for_year(2026), today=TODAY)

    assert [line.is_return for line in data.lines] == [True]
    assert data.flight_rows_left_out == 1
