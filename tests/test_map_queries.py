"""Tests for `queries.get_map_data`: bubbles, left-out notices, and reconciliation.

The Map shows one bubble per place. Each bubble's weekly average is the money
spent there divided by the days someone was there. Every row gets exactly ONE
treatment (counted, or left out for one reason), so the bubbles plus the
notices always add up to the Dashboard's spending total.

All data here is invented. Places and stays are added with the `places`
module; flights, omit boxes, and category settings are added with plain
parameterized INSERTs because their write functions come in later steps.
"""

import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import store_rates

from finance import (
    map_corrections,
    places,
    queries,
    records,
    refund_links,
)
from finance.queries import EVERYONE, Filters
from finance.splits import SplitPiece, split_transaction

TODAY = datetime.date(2026, 10, 30)
MARCH = Filters(datetime.date(2026, 3, 1), datetime.date(2026, 3, 31))
BUBBLE_COLUMNS = [
    "place_id",
    "place_name",
    "latitude",
    "longitude",
    "days",
    "spend_cents",
    "gross_spend_cents",
    "income_cents",
    "net_cents",
    "weekly_average_cents",
]
LEFT_OUT_COLUMNS = ["reason", "rows", "spending_cents", "income_cents"]
LEFT_OUT_ORDER = ["no_rate", "flight", "omitted", "never", "no_place", "net_only"]


def day(month: int, number: int, year: int = 2026) -> datetime.date:
    """Shorten `datetime.date(...)` so the tests stay readable."""
    return datetime.date(year, month, number)


def build_world(connection: sqlite3.Connection) -> dict[str, int]:
    """Create accounts and places shared by most tests.

    Args:
        connection: The test's connection.

    Returns:
        Ids by name: accounts `j_check`, `j_credit`, `m_check`; places
        `aland` (a country), `alpha` and `beta` (its cities), and `solo`
        (a place with no parent).
    """
    ids = {}
    ids["k_check"] = records.add_account(
        connection, "K Check", "Test Bank", "p1", "USD", account_type="checking"
    )
    ids["k_credit"] = records.add_account(
        connection, "K Credit", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    ids["l_check"] = records.add_account(
        connection, "L Check", "Test Bank", "p2", "USD", account_type="checking"
    )
    ids["aland"] = places.add_place(connection, "Aland", 10.0, 10.0)
    ids["alpha"] = places.add_place(connection, "Alpha", 11.0, 11.0, ids["aland"])
    ids["beta"] = places.add_place(connection, "Beta", 12.0, 12.0, ids["aland"])
    ids["solo"] = places.add_place(connection, "Soloville", -20.0, 50.0)
    return ids


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    category: str | None = "misc",
    currency: str = "USD",
) -> int:
    """Add one invented row with a category correction and return its id."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "Invented shop"
    )
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    return transaction_id


def add_stay(
    connection: sqlite3.Connection,
    place_id: int,
    person: str,
    start: datetime.date,
    end: datetime.date | None,
) -> None:
    """Add a stay through the `places` module."""
    places.add_stay(connection, place_id, person, start, end)


def set_mode(connection: sqlite3.Connection, category: str, mode: str) -> None:
    """Store a category's map setting (`always`, `net_only`, or `never`)."""
    connection.execute(
        "INSERT INTO category_map_settings (category, map_mode) VALUES (?, ?)",
        (category, mode),
    )


def omit_row(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Tick the omit box on a row's override (the row must have an override)."""
    connection.execute(
        "UPDATE overrides SET omit_from_map = 1 WHERE transaction_id = ?",
        (transaction_id,),
    )


def link_to_flight(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Link a whole row to a new invented flight."""
    connection.execute(
        "INSERT OR IGNORE INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'Airport A', 1, 1), ('BBB', 'Airport B', 2, 2)"
    )
    cursor = connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " travelers)"
        " VALUES ('AAA', 'BBB', 'one_way', '2026-03-10', 'p1+p2')"
    )
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id) VALUES (?, ?)",
        (cursor.lastrowid, transaction_id),
    )


def bubble(data: queries.MapData, name: str) -> pd.Series:
    """Pick one bubble row by place name."""
    frame = data.bubbles.set_index("place_name")
    return frame.loc[name]


def left_out(data: queries.MapData, reason: str) -> pd.Series:
    """Pick one left-out row by reason."""
    return data.left_out.set_index("reason").loc[reason]


def get(
    connection: sqlite3.Connection, filters: Filters = MARCH, level: str = "city"
) -> queries.MapData:
    """Call `get_map_data` with the fixed test date."""
    return queries.get_map_data(connection, filters, level, today=TODAY)


# --- The basic bubble -----------------------------------------------------


def test_weekly_average_total_and_days(connection) -> None:
    """Check: 1,000.00 over 14 days is 500.00 a week."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    add_row(connection, ids["k_check"], day(3, 5), -100000)

    row = bubble(get(connection), "Alpha")
    assert row["days"] == 14
    assert row["spend_cents"] == 100000
    assert row["weekly_average_cents"] == 50000
    assert row["latitude"] == 11.0
    assert row["longitude"] == 11.0


def test_two_visits_make_one_bubble(connection) -> None:
    """Check: two stays at one place add their days and share one bubble."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    add_stay(connection, ids["alpha"], "p1", day(3, 20), day(3, 26))
    add_row(connection, ids["k_check"], day(3, 2), -7000)
    add_row(connection, ids["k_check"], day(3, 21), -7000)

    data = get(connection)
    assert list(data.bubbles["place_name"]) == ["Alpha"]
    assert data.bubbles.iloc[0]["days"] == 14
    assert data.bubbles.iloc[0]["spend_cents"] == 14000


def test_person_filter_counts_that_persons_rows_and_days(connection) -> None:
    """Check: person p1 counts p1's rows and days only."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    add_stay(connection, ids["alpha"], "p2", day(3, 1), day(3, 14))
    add_row(connection, ids["k_check"], day(3, 2), -7000)
    add_row(connection, ids["l_check"], day(3, 3), -50000)

    p1_only = Filters(MARCH.start_date, MARCH.end_date, person="p1")
    row = bubble(get(connection, p1_only), "Alpha")
    assert row["days"] == 7
    assert row["spend_cents"] == 7000

    everyone = bubble(get(connection), "Alpha")
    assert everyone["days"] == 14
    assert everyone["spend_cents"] == 57000


# --- Levels -------------------------------------------------------------


def test_country_level_adds_cities_and_counts_shared_days_once(connection) -> None:
    """Check: city totals add exactly to the country; shared days count once."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 10))
    add_stay(connection, ids["beta"], "p1", day(3, 8), day(3, 12))
    # Odd cents on purpose: the sums must still be exact.
    add_row(connection, ids["k_check"], day(3, 2), -10001)
    add_row(connection, ids["k_check"], day(3, 9), -3333)

    cities = get(connection, level="city")
    country = get(connection, level="country")
    assert list(country.bubbles["place_name"]) == ["Aland"]
    assert country.bubbles["spend_cents"].sum() == cities.bubbles["spend_cents"].sum()
    assert country.bubbles.iloc[0]["spend_cents"] == 13334

    # Days 1-10 and 8-12 overlap on the 8th, 9th, and 10th: 12 days, not 15.
    assert country.bubbles.iloc[0]["days"] == 12
    assert bubble(cities, "Alpha")["days"] + bubble(cities, "Beta")["days"] == 15


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
@pytest.mark.parametrize("year", [2024, 2025, 2026])
def test_city_and_country_totals_are_equal(
    sample_connection, year: int, person: str
) -> None:
    """The switch only regroups; no money appears or goes missing."""
    filters = Filters.for_year(year, person)

    cities = get(sample_connection, filters, "city")
    countries = get(sample_connection, filters, "country")

    for column in ("spend_cents", "gross_spend_cents", "income_cents", "net_cents"):
        assert countries.bubbles[column].sum() == cities.bubbles[column].sum()
    pd.testing.assert_frame_equal(countries.left_out, cities.left_out)


def test_the_sample_does_put_cities_together(sample_connection) -> None:
    """The totals test above would prove little if no country had two cities."""
    filters = Filters.for_year(2025, EVERYONE)

    cities = get(sample_connection, filters, "city")
    countries = get(sample_connection, filters, "country")

    assert len(countries.bubbles) < len(cities.bubbles)


def test_a_place_with_no_parent_keeps_its_own_bubble_at_country_level(
    connection,
) -> None:
    """Check: a top-level place with no children is its own bubble."""
    ids = build_world(connection)
    add_stay(connection, ids["solo"], "p1", day(3, 1), day(3, 7))
    add_row(connection, ids["k_check"], day(3, 2), -2500)
    add_stay(connection, ids["alpha"], "p1", day(3, 8), day(3, 14))

    country = get(connection, level="country")
    assert set(country.bubbles["place_name"]) == {"Soloville", "Aland"}
    assert bubble(country, "Soloville")["spend_cents"] == 2500


def test_a_country_with_its_own_stay_joins_its_cities(connection) -> None:
    """Check: a stay recorded on the country itself joins the cities' bubble."""
    ids = build_world(connection)
    add_stay(connection, ids["aland"], "p1", day(3, 1), day(3, 3))
    add_stay(connection, ids["alpha"], "p1", day(3, 3), day(3, 5))
    country = get(connection, level="country")
    assert country.bubbles.iloc[0]["days"] == 5


# --- Refunds, transfers, income ------------------------------------------


def test_a_refund_lowers_spending_and_a_transfer_counts_nowhere(connection) -> None:
    """Check: refunds subtract; transfers appear in no bubble or notice."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    add_row(connection, ids["k_credit"], day(3, 2), -10000, "clothing")
    add_row(connection, ids["k_credit"], day(3, 4), 4000, "clothing")
    add_row(connection, ids["k_check"], day(3, 5), -90000, "transfer")

    data = get(connection)
    row = bubble(data, "Alpha")
    assert row["spend_cents"] == 6000
    assert row["income_cents"] == 0
    assert data.left_out.empty


def test_income_lands_by_deposit_date(connection) -> None:
    """Check: a deposit counts at the place where the payer was on that date."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    add_stay(connection, ids["beta"], "p1", day(3, 8), day(3, 14))
    add_row(connection, ids["k_check"], day(3, 9), 250000, "salary")

    data = get(connection)
    assert bubble(data, "Beta")["income_cents"] == 250000
    assert bubble(data, "Beta")["net_cents"] == -250000
    assert bubble(data, "Alpha")["income_cents"] == 0


# --- The treatments, in order --------------------------------------------


def test_each_treatment_in_order_with_one_reason_per_row(connection) -> None:
    """Check: a row qualifying for two reasons lands in the first only."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    set_mode(connection, "casino", "never")
    set_mode(connection, "insurance", "net_only")

    # No rate AND omitted AND never: only no_rate.
    nzd_row = add_row(connection, ids["k_check"], day(3, 2), -5000, "casino", "NZD")
    omit_row(connection, nzd_row)
    # Flight AND omitted AND never: only flight.
    flight_row = add_row(connection, ids["k_check"], day(3, 3), -40000, "casino")
    omit_row(connection, flight_row)
    link_to_flight(connection, flight_row)
    # Omitted AND never: only omitted.
    omitted_row = add_row(connection, ids["k_check"], day(3, 4), -3000, "casino")
    omit_row(connection, omitted_row)
    # Never.
    add_row(connection, ids["k_check"], day(3, 5), -2000, "casino")
    # No place (after the stay ends), even for a net_only category.
    add_row(connection, ids["k_check"], day(3, 20), -700, "misc")
    add_row(connection, ids["k_check"], day(3, 21), -300, "insurance")
    # Net only, with a place.
    add_row(connection, ids["k_check"], day(3, 6), -1200, "insurance")
    # Counted in both views.
    add_row(connection, ids["k_check"], day(3, 7), -900, "misc")

    data = get(connection)
    assert list(data.left_out["reason"]) == LEFT_OUT_ORDER
    assert list(data.left_out.columns) == LEFT_OUT_COLUMNS

    assert (left_out(data, "no_rate")[["rows", "spending_cents"]] == [1, 0]).all()
    assert (left_out(data, "flight")[["rows", "spending_cents"]] == [1, 40000]).all()
    assert (left_out(data, "omitted")[["rows", "spending_cents"]] == [1, 3000]).all()
    assert (left_out(data, "never")[["rows", "spending_cents"]] == [1, 2000]).all()
    assert (left_out(data, "no_place")[["rows", "spending_cents"]] == [2, 1000]).all()
    assert (left_out(data, "net_only")[["rows", "spending_cents"]] == [1, 1200]).all()

    row = bubble(data, "Alpha")
    assert row["spend_cents"] == 900


def test_net_only_rows_count_in_gross_income_and_net_but_not_spend(connection) -> None:
    """Check: net_only rows skip spend_cents and the weekly average."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    set_mode(connection, "insurance", "net_only")
    add_row(connection, ids["k_check"], day(3, 2), -7000, "misc")
    add_row(connection, ids["k_check"], day(3, 3), -3000, "insurance")
    add_row(connection, ids["k_check"], day(3, 4), 1500, "insurance")

    row = bubble(get(connection), "Alpha")
    assert row["spend_cents"] == 7000
    assert row["weekly_average_cents"] == 7000
    assert row["gross_spend_cents"] == 10000
    assert row["income_cents"] == 1500
    assert row["net_cents"] == 8500


def test_net_always_equals_gross_minus_income(connection) -> None:
    """Check: net_cents == gross_spend_cents - income_cents on every row."""
    build_busy_household(connection)
    for level in ("city", "country"):
        data = get(connection, Filters(day(3, 1), day(5, 31)), level)
        gross = data.bubbles["gross_spend_cents"]
        income = data.bubbles["income_cents"]
        assert (data.bubbles["net_cents"] == gross - income).all()


# --- Places with no rows or no days --------------------------------------


def test_a_place_with_rows_and_no_days(connection) -> None:
    """Check: no stay means days == 0 and a missing weekly average."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    # Soloville has no stay; a correction puts a row there.
    row_id = add_row(connection, ids["k_check"], day(3, 3), -4000)
    connection.execute(
        "UPDATE overrides SET place_id = ? WHERE transaction_id = ?",
        (ids["solo"], row_id),
    )

    row = bubble(get(connection), "Soloville")
    assert row["days"] == 0
    assert row["spend_cents"] == 4000
    assert pd.isna(row["weekly_average_cents"])


def test_a_place_with_days_and_no_rows_appears_with_zeros(connection) -> None:
    """Check: a visited place with no spending still gets a bubble."""
    ids = build_world(connection)
    add_stay(connection, ids["beta"], "p2", day(3, 1), day(3, 7))

    row = bubble(get(connection), "Beta")
    assert row["days"] == 7
    assert row["spend_cents"] == 0
    assert row["weekly_average_cents"] == 0


def test_a_place_the_chosen_person_never_visited_has_no_bubble(connection) -> None:
    """Check: a stay for someone else adds no zero-day bubble under person p2."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))

    p2_only = Filters(MARCH.start_date, MARCH.end_date, person="p2")
    assert get(connection, p2_only).bubbles.empty
    assert list(get(connection).bubbles["place_name"]) == ["Alpha"]


def test_bubbles_are_ordered_by_weekly_average_largest_first(connection) -> None:
    """Check: largest weekly average first; a missing average goes last."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    add_stay(connection, ids["beta"], "p1", day(3, 8), day(3, 14))
    add_row(connection, ids["k_check"], day(3, 2), -1000)
    add_row(connection, ids["k_check"], day(3, 9), -9000)
    row_id = add_row(connection, ids["k_check"], day(3, 15), -500)
    connection.execute(
        "UPDATE overrides SET place_id = ? WHERE transaction_id = ?",
        (ids["solo"], row_id),
    )

    data = get(connection)
    assert list(data.bubbles["place_name"]) == ["Beta", "Alpha", "Soloville"]


# --- Split receipts -------------------------------------------------------


def test_split_pieces_count_once_and_each_follows_its_own_place(connection) -> None:
    """Check: a split's pieces count once; a piece can sit in another place."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    receipt = add_row(connection, ids["k_check"], day(3, 3), -12001, None)
    piece_ids = split_transaction(
        connection,
        receipt,
        [SplitPiece(-10001, "groceries"), SplitPiece(-2000, "household")],
    )
    connection.execute(
        "UPDATE transaction_splits SET place_id = ? WHERE split_id = ?",
        (ids["solo"], piece_ids[1]),
    )

    data = get(connection)
    assert bubble(data, "Alpha")["spend_cents"] == 10001
    assert bubble(data, "Soloville")["spend_cents"] == 2000
    assert data.bubbles["spend_cents"].sum() == 12001


# --- Empty results and types ---------------------------------------------


def test_empty_frames_keep_their_columns(connection) -> None:
    """Check: with no places, the frames are empty but complete."""
    data = get(connection)
    assert data.places_exist is False
    assert data.currency == "USD"
    assert list(data.bubbles.columns) == BUBBLE_COLUMNS
    assert list(data.left_out.columns) == LEFT_OUT_COLUMNS
    assert list(data.flights.columns) == queries.MAP_FLIGHT_COLUMNS
    assert data.bubbles.empty and data.left_out.empty and data.flights.empty


def test_places_exist_is_true_once_a_place_exists(connection) -> None:
    """Check: places_exist tells 'no places yet' from 'nothing in range'."""
    build_world(connection)
    data = get(connection)
    assert data.places_exist is True
    assert data.bubbles.empty


def test_money_columns_are_int64_and_weekly_average_is_nullable(connection) -> None:
    """Check: money never becomes a float; the average can be missing."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 7))
    add_row(connection, ids["k_check"], day(3, 2), -1000)

    for data in (get(connection), get(connection, Filters(day(1, 1), day(1, 5)))):
        for column in (
            "days",
            "spend_cents",
            "gross_spend_cents",
            "income_cents",
            "net_cents",
        ):
            assert str(data.bubbles[column].dtype) == "int64"
        assert str(data.bubbles["weekly_average_cents"].dtype) == "Int64"
        assert str(data.left_out["spending_cents"].dtype) == "int64"
        assert str(data.left_out["income_cents"].dtype) == "int64"


# --- Reconciling with the Dashboard ---------------------------------------


def build_busy_household(connection: sqlite3.Connection) -> None:
    """Create a mixed household that exercises every treatment.

    Includes a second currency (NZD) with an odd-cent split receipt, a
    flight-linked row, an omitted row, a `never` and a `net_only` category,
    a row with no place, refunds, income, and a transfer.
    """
    ids = build_world(connection)
    nzd_account = records.add_account(
        connection, "L NZ", "Test Bank", "p2", "NZD", account_type="checking"
    )
    # Invented rates (millionths of a currency per euro) on several dates.
    rates = {}
    for rate_date in ("2026-03-01", "2026-03-15", "2026-04-01", "2026-05-01"):
        rates[(rate_date, "USD")] = 1_080_000
        rates[(rate_date, "NZD")] = 1_800_000
    store_rates(connection, rates)

    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 20))
    add_stay(connection, ids["beta"], "p2", day(3, 10), day(4, 10))
    add_stay(connection, ids["solo"], "p1+p2", day(4, 15), day(5, 20))
    set_mode(connection, "casino", "never")
    set_mode(connection, "insurance", "net_only")

    add_row(connection, ids["k_check"], day(3, 2), -10001, "groceries")
    add_row(connection, ids["l_check"], day(3, 12), -4503, "dining")
    add_row(connection, ids["l_check"], day(3, 25), -777, "groceries")
    add_row(connection, ids["k_credit"], day(3, 5), -2500, "clothing")
    add_row(connection, ids["k_credit"], day(3, 6), 999, "clothing")
    add_row(connection, ids["k_check"], day(3, 15), 300000, "salary")
    add_row(connection, ids["k_check"], day(3, 16), -50000, "transfer")
    add_row(connection, ids["k_check"], day(3, 7), -1999, "casino")
    add_row(connection, ids["k_check"], day(3, 8), -3001, "insurance")
    add_row(connection, ids["k_check"], day(6, 8), -4444, "misc")
    omitted = add_row(connection, ids["k_check"], day(3, 9), -888, "dining")
    omit_row(connection, omitted)
    flown = add_row(connection, ids["k_check"], day(3, 3), -45055, "travel")
    link_to_flight(connection, flown)
    add_row(connection, ids["l_check"], day(4, 20), -6006, "dining")

    # A 100.01 NZD receipt (odd cents) split in two, one piece per place.
    receipt = add_row(connection, nzd_account, day(4, 3), -10001, None, "NZD")
    piece_ids = split_transaction(
        connection,
        receipt,
        [SplitPiece(-3333, "groceries"), SplitPiece(-6668, "household")],
    )
    connection.execute(
        "UPDATE transaction_splits SET place_id = ? WHERE split_id = ?",
        (ids["alpha"], piece_ids[0]),
    )
    # A plain NZD row, converted at its own date.
    add_row(connection, nzd_account, day(4, 5), -2345, "dining", "NZD")


RECONCILIATION_RANGES = [
    Filters(day(3, 1), day(3, 31)),
    Filters(day(3, 10), day(4, 20)),
    Filters(day(1, 1), day(12, 31)),
    Filters(day(4, 1), day(5, 31)),
]
SPENDING_LEFT_OUT = ["flight", "omitted", "never", "no_place", "net_only"]


def map_spending_total(data: queries.MapData) -> int:
    """Add the bubbles' spend and the left-out spending (not no_rate)."""
    total = int(data.bubbles["spend_cents"].sum())
    for row in data.left_out.itertuples():
        if row.reason in SPENDING_LEFT_OUT:
            total += int(row.spending_cents)
    return total


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
@pytest.mark.parametrize("level", ["city", "country"])
@pytest.mark.parametrize("range_index", range(len(RECONCILIATION_RANGES)))
def test_bubbles_plus_notices_equal_the_dashboard(
    connection, person, level, range_index
) -> None:
    """Check: spend bubbles + left-out spending == the Dashboard total."""
    build_busy_household(connection)
    base = RECONCILIATION_RANGES[range_index]
    filters = Filters(base.start_date, base.end_date, person=person)

    dashboard = queries.get_spending_by_category(connection, filters)
    data = get(connection, filters, level)
    assert map_spending_total(data) == int(dashboard["spent_cents"].sum())


def test_the_reconciliation_scenario_is_not_trivial(connection) -> None:
    """Check: the busy household really has money in several notices."""
    build_busy_household(connection)
    data = get(connection, Filters(day(1, 1), day(12, 31)))
    assert set(data.left_out["reason"]) == set(LEFT_OUT_ORDER) - {"no_rate"}
    assert data.bubbles["spend_cents"].sum() > 0


def test_nothing_that_is_not_spending_counts_in_a_bubble(connection) -> None:
    """Check: no transfer, flight-linked row, or split parent is in a bubble."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    add_row(connection, ids["k_check"], day(3, 2), -111111, "transfer")
    flown = add_row(connection, ids["k_check"], day(3, 3), -222222, "travel")
    link_to_flight(connection, flown)
    receipt = add_row(connection, ids["k_check"], day(3, 4), -3000, None)
    split_transaction(
        connection,
        receipt,
        [SplitPiece(-1001, "groceries"), SplitPiece(-1999, "household")],
    )

    data = get(connection)
    # Only the two pieces count: 10.01 + 19.99. The parent's 30.00 is not
    # added again, and the transfer and the flight row are nowhere in it.
    assert bubble(data, "Alpha")["spend_cents"] == 3000
    assert bubble(data, "Alpha")["gross_spend_cents"] == 3000
    assert int(left_out(data, "flight")["spending_cents"]) == 222222
    assert list(data.left_out["reason"]) == ["flight"]


# --- Map settings and omit links, through the real write functions --------------


def test_a_place_correction_moves_the_row_to_that_places_bubble(connection) -> None:
    """Correcting a row's place moves its spending to the new bubble."""
    from finance import map_corrections

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    row = add_row(connection, ids["k_check"], day(3, 5), -10000)
    assert bubble(get(connection), "Alpha")["spend_cents"] == 10000

    map_corrections.set_place(connection, row, None, ids["beta"])

    data = get(connection)
    assert bubble(data, "Beta")["spend_cents"] == 10000
    assert bubble(data, "Alpha")["spend_cents"] == 0


def test_an_omit_box_leaves_the_row_out_and_names_it_in_the_notice(connection) -> None:
    """A ticked row leaves the bubble and appears under `omitted`."""
    from finance import map_corrections

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    row = add_row(connection, ids["k_check"], day(3, 5), -10000)
    add_row(connection, ids["k_check"], day(3, 6), -2500)

    map_corrections.set_no_location(connection, row, None)

    data = get(connection)
    assert bubble(data, "Alpha")["spend_cents"] == 2500
    assert left_out(data, "omitted")["spending_cents"] == 10000


def test_a_category_setting_changes_the_bubbles(connection) -> None:
    """`never` leaves a category out; `net_only` counts it only in net."""
    from finance import map_corrections

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    add_row(connection, ids["k_check"], day(3, 5), -10000, category="vehicle")
    add_row(connection, ids["k_check"], day(3, 6), -2500, category="food")

    map_corrections.set_category_map_mode(connection, "vehicle", "net_only")
    data = get(connection)
    assert bubble(data, "Alpha")["spend_cents"] == 2500
    assert bubble(data, "Alpha")["net_cents"] == 12500

    map_corrections.set_category_map_mode(connection, "vehicle", "never")
    data = get(connection)
    assert bubble(data, "Alpha")["net_cents"] == 2500
    assert left_out(data, "never")["spending_cents"] == 10000


def test_list_map_categories_defaults_to_always_and_keeps_orphan_settings(
    connection,
) -> None:
    """Categories in use are listed; `transfer` is not; settings outlive use."""
    from finance import map_corrections

    ids = build_world(connection)
    add_row(connection, ids["k_check"], day(3, 5), -100, category="food")
    add_row(connection, ids["k_check"], day(3, 6), -200, category=None)
    map_corrections.set_category_map_mode(connection, "food", "never")
    map_corrections.set_category_map_mode(connection, "retired", "net_only")

    listed = queries.list_map_categories(connection)

    assert list(listed.columns) == ["category", "map_mode"]
    assert dict(zip(listed["category"], listed["map_mode"], strict=True)) == {
        "food": "never",
        "uncategorized": "always",
    }
    # The setting for a category nobody uses is still saved...
    saved = connection.execute(
        "SELECT map_mode FROM category_map_settings WHERE category = 'retired'"
    ).fetchone()[0]
    assert saved == "net_only"


def test_list_map_categories_is_empty_with_no_rows(connection) -> None:
    """An empty database keeps both columns."""
    listed = queries.list_map_categories(connection)
    assert listed.empty
    assert list(listed.columns) == ["category", "map_mode"]


def test_undoing_a_break_up_returns_the_receipt_to_the_map_whole(connection) -> None:
    """Edge Case: undo removes the pieces' place and omit settings.

    The receipt uses odd cents (30.01) so a lost cent would show. While split,
    one piece sits at another place and the other is omitted. After the undo,
    the whole 30.01 is back at the stay's place and nothing is left out.
    """
    from finance import map_corrections
    from finance.splits import undo_split

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    receipt = add_row(connection, ids["k_check"], day(3, 5), -3001)
    pieces = split_transaction(
        connection,
        receipt,
        [SplitPiece(-1501, "groceries"), SplitPiece(-1500, "household")],
    )
    map_corrections.set_place(connection, receipt, pieces[0], ids["beta"])
    map_corrections.set_no_location(connection, receipt, pieces[1])

    # While split, the pieces' own settings are in force.
    during = get(connection)
    assert bubble(during, "Beta")["spend_cents"] == 1501
    assert bubble(during, "Alpha")["spend_cents"] == 0
    assert left_out(during, "omitted")["spending_cents"] == 1500

    undo_split(connection, receipt)

    after = get(connection)
    assert bubble(after, "Alpha")["spend_cents"] == 3001
    assert "Beta" not in set(after.bubbles["place_name"])
    assert list(after.left_out["reason"]) == []


def test_deleting_a_flight_returns_its_tickets_to_the_bubbles(connection) -> None:
    """Edge Case: a flight's ticket leaves every bubble, then comes back.

    Deleting a flight removes its links but never the transactions, so the
    ticket counts at its place again, to the cent.
    """
    from finance import flights

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 14))
    ticket = add_row(connection, ids["k_check"], day(3, 5), -84001, "travel")
    link_to_flight(connection, ticket)
    flight_id = connection.execute("SELECT flight_id FROM flights").fetchone()[0]

    # While linked, the ticket is a "flight" notice, not bubble spending.
    linked = get(connection)
    assert bubble(linked, "Alpha")["spend_cents"] == 0
    assert left_out(linked, "flight")["spending_cents"] == 84001

    flights.delete_flight(connection, flight_id)

    after = get(connection)
    assert bubble(after, "Alpha")["spend_cents"] == 84001
    assert "flight" not in set(after.left_out["reason"])


# --- Map corrections move no figure outside the Map ------------------------------


def _outside_map_figures(connection: sqlite3.Connection) -> list:
    """Collect every non-Map figure, as plain values, for before/after checks."""
    year = Filters.for_year(2026)
    pieces = [
        queries.get_spending_by_category(connection, year),
        queries.get_income_by_source(connection, year),
        queries.get_person_totals(connection, year),
        queries.get_item_summary(connection, today=TODAY),
    ]
    streams = str(queries.get_money_streams(connection, year))
    return [frame.to_dict("list") for frame in pieces] + [streams]


def test_map_corrections_move_no_figure_outside_the_map(connection) -> None:
    """Places, omit boxes, links, and modes touch only the Map."""
    from finance import map_corrections

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 31))
    spend = add_row(connection, ids["k_check"], day(3, 5), -10000, category="vehicle")
    deposit = add_row(connection, ids["k_check"], day(3, 6), -30000)
    refund = add_row(connection, ids["k_check"], day(3, 20), 30000)
    before = _outside_map_figures(connection)

    map_corrections.set_place(connection, spend, None, ids["beta"])
    map_corrections.set_no_location(connection, spend, None)
    map_corrections.set_no_location(connection, deposit, None)
    map_corrections.set_no_location(connection, refund, None)
    map_corrections.set_category_map_mode(connection, "vehicle", "never")

    assert _outside_map_figures(connection) == before


# --- Guard for the rule that says which rows the Map counts ------------------
#
# The Map's rule is made of small functions so a clicked bubble can
# list exactly the rows it counts. These two tests record what the invented
# sample household gave BEFORE the split. They must keep passing unchanged: if
# one fails, the split changed a figure on the Map, which is not allowed.

# Rows per treatment for each whole year (person: everyone).
EXPECTED_TREATMENT_COUNTS = {
    2024: {"flight": 4, "omitted": 2},
    2025: {
        "counted": 91,
        "net_only": 1,
        "no_place": 15,
        "no_rate": 2,
        "not_on_map": 74,
    },
    2026: {"counted": 34, "net_only": 1, "no_place": 19, "not_on_map": 36},
}

# Per (year, level, person): bubble count, then the sums of spend, gross
# spend, income and net cents, then the notices as [reason, rows] pairs.
EXPECTED_MAP_FINGERPRINTS = {
    (2024, "city", EVERYONE): (1, 0, 0, 0, 0, [["flight", 4], ["omitted", 2]]),
    (2024, "city", "p1"): (1, 0, 0, 0, 0, [["flight", 2], ["omitted", 2]]),
    (2024, "city", "p2"): (0, 0, 0, 0, 0, [["flight", 2]]),
    (2024, "country", EVERYONE): (1, 0, 0, 0, 0, [["flight", 4], ["omitted", 2]]),
    (2024, "country", "p1"): (1, 0, 0, 0, 0, [["flight", 2], ["omitted", 2]]),
    (2024, "country", "p2"): (0, 0, 0, 0, 0, [["flight", 2]]),
    (2025, "city", EVERYONE): (
        5,
        4055000,
        4955000,
        9007500,
        -4052500,
        [["no_rate", 2], ["no_place", 15], ["net_only", 1]],
    ),
    (2025, "city", "p1"): (
        5,
        3223000,
        4123000,
        4800000,
        -677000,
        [["no_place", 9], ["net_only", 1]],
    ),
    (2025, "city", "p2"): (
        4,
        832000,
        832000,
        4207500,
        -3375500,
        [["no_rate", 2], ["no_place", 6]],
    ),
    (2025, "country", EVERYONE): (
        3,
        4055000,
        4955000,
        9007500,
        -4052500,
        [["no_rate", 2], ["no_place", 15], ["net_only", 1]],
    ),
    (2025, "country", "p1"): (
        3,
        3223000,
        4123000,
        4800000,
        -677000,
        [["no_place", 9], ["net_only", 1]],
    ),
    (2025, "country", "p2"): (
        2,
        832000,
        832000,
        4207500,
        -3375500,
        [["no_rate", 2], ["no_place", 6]],
    ),
    (2026, "city", EVERYONE): (
        1,
        1692000,
        1704000,
        3630000,
        -1926000,
        [["no_place", 19], ["net_only", 1]],
    ),
    (2026, "city", "p1"): (1, 1692000, 1704000, 3630000, -1926000, [["net_only", 1]]),
    (2026, "city", "p2"): (0, 0, 0, 0, 0, [["no_place", 19]]),
    (2026, "country", EVERYONE): (
        1,
        1692000,
        1704000,
        3630000,
        -1926000,
        [["no_place", 19], ["net_only", 1]],
    ),
    (2026, "country", "p1"): (
        1,
        1692000,
        1704000,
        3630000,
        -1926000,
        [["net_only", 1]],
    ),
    (2026, "country", "p2"): (0, 0, 0, 0, 0, [["no_place", 19]]),
}


@pytest.mark.parametrize("year", [2024, 2025, 2026])
def test_map_treatments_unchanged_by_split(sample_connection, year: int) -> None:
    """Every row of the sample keeps the treatment it had before the split."""
    modes = queries._read_map_modes(sample_connection)

    counts: dict[str, int] = {}
    for row in queries._converted_rows(sample_connection, Filters.for_year(year)):
        treatment = queries._map_treatment(row, modes)
        counts[treatment] = counts.get(treatment, 0) + 1

    assert counts == EXPECTED_TREATMENT_COUNTS[year]


@pytest.mark.parametrize(("year", "level", "person"), list(EXPECTED_MAP_FINGERPRINTS))
def test_map_data_unchanged_by_split(
    sample_connection, year: int, level: str, person: str
) -> None:
    """Bubbles and notices of the sample are the same as before the split."""
    data = queries.get_map_data(
        sample_connection, Filters.for_year(year, person), level, today=TODAY
    )

    bubbles = data.bubbles
    fingerprint = (
        len(bubbles),
        int(bubbles["spend_cents"].sum()),
        int(bubbles["gross_spend_cents"].sum()),
        int(bubbles["income_cents"].sum()),
        int(bubbles["net_cents"].sum()),
        data.left_out[["reason", "rows"]].values.tolist(),
    )
    assert fingerprint == EXPECTED_MAP_FINGERPRINTS[(year, level, person)]


# --- The shared "counts in a bubble" test and the split treatment ------------

SPENDING_ROW = {"category": "misc", "amount_cents": -500, "money_in_kind": None}
INCOME_ROW = {"category": "salary", "amount_cents": 900, "money_in_kind": "income"}

# `net_only` is listed in MAP_LEFT_OUT_REASONS (it is left out of Total Spend)
# but it DOES reach a net bubble, so the "never in a bubble" cases skip it.
LEFT_OUT_TREATMENTS = [
    reason
    for reason in queries.MAP_LEFT_OUT_REASONS
    if reason != queries.REASON_NET_ONLY
] + [queries.TREATMENT_NOT_ON_MAP]


@pytest.mark.parametrize(
    ("row", "treatment", "kind", "expected"),
    [
        (SPENDING_ROW, queries.TREATMENT_COUNTED, queries.TARGET_SPENDING, True),
        (INCOME_ROW, queries.TREATMENT_COUNTED, queries.TARGET_SPENDING, False),
        (SPENDING_ROW, queries.REASON_NET_ONLY, queries.TARGET_SPENDING, False),
        (SPENDING_ROW, queries.TREATMENT_COUNTED, queries.TARGET_NET, True),
        (INCOME_ROW, queries.TREATMENT_COUNTED, queries.TARGET_NET, True),
        (SPENDING_ROW, queries.REASON_NET_ONLY, queries.TARGET_NET, True),
        (INCOME_ROW, queries.REASON_NET_ONLY, queries.TARGET_NET, True),
    ],
)
def test_counts_in_bubble_for_counted_and_net_only_rows(
    row: dict, treatment: str, kind: str, expected: bool
) -> None:
    """A spend bubble takes counted spending; a net bubble also takes net-only."""
    assert queries._counts_in_bubble(row, treatment, kind) is expected


@pytest.mark.parametrize("kind", [queries.TARGET_SPENDING, queries.TARGET_NET])
@pytest.mark.parametrize("row", [SPENDING_ROW, INCOME_ROW])
@pytest.mark.parametrize("treatment", LEFT_OUT_TREATMENTS)
def test_counts_in_bubble_is_false_for_every_left_out_treatment(
    row: dict, treatment: str, kind: str
) -> None:
    """Only `counted` and `net_only` rows ever reach a bubble."""
    assert queries._counts_in_bubble(row, treatment, kind) is False


def test_place_treatment_agrees_with_map_treatment(sample_connection) -> None:
    """`_place_treatment` is `_map_treatment` minus the not-on-map and no-rate tests."""
    modes = queries._read_map_modes(sample_connection)
    skipped = (queries.TREATMENT_NOT_ON_MAP, queries.REASON_NO_RATE)

    checked = 0
    for year in (2024, 2025, 2026):
        for row in queries._converted_rows(sample_connection, Filters.for_year(year)):
            map_answer = queries._map_treatment(row, modes)
            if map_answer in skipped:
                continue
            assert queries._place_treatment(row, modes) == map_answer
            checked += 1
    assert checked > 0


def test_a_linked_refund_counts_at_its_purchases_place(connection) -> None:
    """Check: the place's spending goes down in the purchase's month."""
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 31))
    add_stay(connection, ids["beta"], "p1", day(4, 1), day(4, 30))
    bought = add_row(connection, ids["k_credit"], day(3, 10), -9000)
    refund = add_row(connection, ids["k_credit"], day(4, 10), 4000)
    refund_links.link(connection, (refund, None), (bought, None))
    assert bubble(get(connection), "Alpha")["spend_cents"] == 5000

    # The refund follows its purchase off the Map.
    map_corrections.set_no_location(connection, bought, None)
    assert left_out(get(connection), "omitted")["spending_cents"] == 5000
    april = Filters(day(4, 1), day(4, 30))
    assert get(connection, april).bubbles["spend_cents"].sum() == 0


# --- The years the Map's menu offers -----------------------------------------


def test_years_run_from_the_earliest_stay_without_gaps(connection) -> None:
    """Check: a year with nothing in it still stands in the list."""
    world = build_world(connection)
    add_stay(connection, world["alpha"], "p1", day(5, 1, 2023), day(5, 3, 2023))

    assert queries.get_map_years(connection, TODAY) == [2026, 2025, 2024, 2023]


def test_years_may_start_with_a_flight_or_a_row_with_a_place(connection) -> None:
    """Check: whichever is earliest."""
    world = build_world(connection)
    link_to_flight(connection, add_row(connection, world["k_check"], day(3, 1), -100))
    add_stay(connection, world["alpha"], "p1", day(5, 1), day(5, 3))
    connection.execute("UPDATE flights SET depart_date = '2025-03-10'")
    assert queries.get_map_years(connection, TODAY) == [2026, 2025]

    row = add_row(connection, world["k_check"], day(3, 1, 2024), -100)
    map_corrections.set_place(connection, row, None, world["beta"])
    assert queries.get_map_years(connection, TODAY) == [2026, 2025, 2024]


def test_a_row_with_no_place_adds_no_year(connection) -> None:
    """Check: nothing to show there."""
    world = build_world(connection)
    add_row(connection, world["k_check"], day(3, 1, 2020), -100)

    assert queries.get_map_years(connection, TODAY) == [2026]


def test_a_first_year_after_this_one_gives_this_year(connection) -> None:
    """Check: a trip entered for next year opens no menu entry for it."""
    world = build_world(connection)
    add_stay(connection, world["alpha"], "p1", day(5, 1, 2028), day(5, 3, 2028))

    assert queries.get_map_years(connection, TODAY) == [2026]


# --- Lines and years with the rest of the Map's data -------------------------


def test_the_map_data_carries_years_lines_and_airports(connection) -> None:
    """Check: one read gives all the Map draws."""
    world = build_world(connection)
    link_to_flight(connection, add_row(connection, world["k_check"], day(3, 1), -500))

    data = get(connection)

    assert data.years == (2026,)
    (line,) = data.lines
    assert (line.from_code, line.to_code, line.price_cents) == ("AAA", "BBB", 500)
    assert not line.is_upcoming
    assert data.airports["AAA"] == queries.MapAirport("Airport A", 1.0, 1.0)


@pytest.mark.parametrize("what", ["net_only", "income"])
def test_a_place_with_no_days_and_no_spending_is_not_on_the_map(
    connection, what: str
) -> None:
    """Check: such a place had an empty bubble before."""
    world = build_world(connection)
    cents = -100 if what == "net_only" else 100
    category = "Van" if what == "net_only" else "Salary"
    set_mode(connection, "Van", "net_only")
    row = add_row(connection, world["k_check"], day(3, 1), cents, category)
    map_corrections.set_place(connection, row, None, world["solo"])

    assert list(get(connection).bubbles["place_name"]) == []


def test_net_only_rows_are_reported_as_left_out(connection) -> None:
    """Check: they are counted in "What is not on the Map"."""
    world = build_world(connection)
    set_mode(connection, "Van", "net_only")
    row = add_row(connection, world["k_check"], day(3, 1), -100, "Van")
    map_corrections.set_place(connection, row, None, world["solo"])

    assert left_out(get(connection), "net_only")["rows"] == 1
