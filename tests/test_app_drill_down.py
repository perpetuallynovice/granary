"""Tests for the drill-down helpers (no database, no browser, no Dash app).

`app/components/drill_down.py` holds only plain functions, so every kind of
link is tested directly. All values are invented.
"""

import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from dash import dcc
from household import TWO, of

from app.components import drill_down, transactions_grid
from app.components.drill_down import Narrowing
from finance import queries
from finance.queries import (
    ChartTarget,
    MoneyInSummary,
    NetSummary,
    SpendingSummary,
)

YEAR_2026 = {
    "start_date": "2026-01-01",
    "end_date": "2026-12-31",
    "person": "everyone",
    "currency": "USD",
}
RENT = ChartTarget(queries.TARGET_SPENDING, category="rent")
WHOLE_2026 = (datetime.date(2026, 1, 1), datetime.date(2026, 12, 31))

ONE = of("Kira")

NARROWINGS = [
    Narrowing(RENT, *WHOLE_2026),
    Narrowing(ChartTarget(queries.TARGET_SPENDING, month="2026-03"), *WHOLE_2026),
    Narrowing(ChartTarget(queries.TARGET_INCOME, month="2026-04"), *WHOLE_2026),
    Narrowing(
        ChartTarget(
            queries.TARGET_INCOME,
            month="2026-04",
            person="p1+p2",
            source="Resale proceeds",
        ),
        *WHOLE_2026,
    ),
    Narrowing(
        ChartTarget(queries.TARGET_SPENDING, category="food & drink"), *WHOLE_2026
    ),
]

# A People point (p1's March) and a Map bubble (net view, place 2, by city).
PEOPLE_POINT = ChartTarget(
    queries.TARGET_SPENDING, month="2026-03", counted_person="p1"
)
MAP_BUBBLE = ChartTarget(queries.TARGET_NET, place_id=2, level="city")


def _address_values(address: str) -> dict[str, object]:
    """Helper: read an address's query string the way Dash Pages does (text values)."""
    values = parse_qs(urlsplit(address).query)
    return {name: parts[0] for name, parts in values.items()}


def test_store_round_trip() -> None:
    """Check: `as_store` then `from_store` gives the same narrowing."""
    for narrowing in NARROWINGS:
        assert Narrowing.from_store(narrowing.as_store(), TWO) == narrowing


@pytest.mark.parametrize("junk", [None, 3, "x", {}, {"kind": "spending"}])
def test_from_store_refuses_junk(junk: object) -> None:
    """Check: anything that is not a narrowing gives None."""
    assert Narrowing.from_store(junk, TWO) is None


def test_narrowing_address_is_exact() -> None:
    """Check: parameter order is kind, target fields, start, end."""
    assert drill_down.narrowing_address(NARROWINGS[0]) == (
        "/transactions?kind=spending&category=rent&start=2026-01-01&end=2026-12-31"
    )


@pytest.mark.parametrize("narrowing", NARROWINGS)
def test_address_round_trip(narrowing: Narrowing) -> None:
    """Check: every target shape survives address and back (p1+p2, &, spaces)."""
    address = drill_down.narrowing_address(narrowing)
    assert drill_down.narrowing_from_address(_address_values(address), TWO) == narrowing


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"category": "rent", "start": "2026-01-01", "end": "2026-12-31"},
        {"kind": ["spending", "income"], "start": "2026-01-01", "end": "2026-12-31"},
        {"kind": "spending", "start": "2026-13-01", "end": "2026-12-31"},
        {"kind": "spending", "start": "2026-12-31", "end": "2026-01-01"},
        {"kind": "spending", "start": "2026-01-01"},
        {
            "kind": "spending",
            "source": "salary",
            "start": "2026-01-01",
            "end": "2026-12-31",
        },
    ],
)
def test_bad_addresses_give_no_narrowing(values: dict) -> None:
    """Check: a missing kind, a list, a bad date or target never breaks the page."""
    assert drill_down.narrowing_from_address(values, TWO) is None


def test_extra_show_parameter_is_ignored() -> None:
    """Check: `show` in the address does not change the narrowing."""
    values = _address_values(drill_down.narrowing_address(NARROWINGS[0]))
    assert (
        drill_down.narrowing_from_address({**values, "show": "money-out"}, TWO)
        == (NARROWINGS[0])
    )


def test_show_for_follows_the_target_kind() -> None:
    """Check: income opens Money in, spending opens All, none follows the address."""
    assert drill_down.show_for(NARROWINGS[2], "all") == "money-in"
    assert drill_down.show_for(NARROWINGS[0], "money-in") == "all"
    assert drill_down.show_for(None, "money-in") == "money-in"
    assert drill_down.show_for(None, "nonsense") == "all"


def test_show_options_are_locked_or_not() -> None:
    """Check: locked disables all three options; unlocked disables none."""
    locked = drill_down.show_options(locked=True)
    assert [option["value"] for option in locked] == ["all", "money-out", "money-in"]
    assert all(option["disabled"] for option in locked)
    assert not any(option["disabled"] for option in drill_down.show_options(False))


def test_active_target_needs_the_same_dates() -> None:
    """Check: person and currency are ignored; other dates or an empty Store are not."""
    store = NARROWINGS[0].as_store()
    other_person = {**YEAR_2026, "person": "p2", "currency": "NZD"}
    assert drill_down.active_target(store, other_person, TWO) == RENT
    other_dates = {**YEAR_2026, "start_date": "2026-02-01"}
    assert drill_down.active_target(store, other_dates, TWO) is None
    assert drill_down.active_target(None, YEAR_2026, TWO) is None


def test_describe_narrowing_wording() -> None:
    """Check: the words for every kind of link."""
    describe = drill_down.describe_narrowing
    assert describe(NARROWINGS[0], TWO) == "Showing: rent, 2026"
    assert describe(NARROWINGS[1], TWO) == "Showing: spending, March 2026"
    assert describe(NARROWINGS[2], TWO) == "Showing: income, April 2026"
    salary = Narrowing(
        ChartTarget(
            queries.TARGET_INCOME, month="2026-04", person="p1", source="salary"
        ),
        *WHOLE_2026,
    )
    assert describe(salary, TWO) == "Showing: income, Kira, salary, April 2026"
    custom = Narrowing(RENT, datetime.date(2026, 3, 15), datetime.date(2026, 6, 30))
    assert describe(custom, TWO) == "Showing: rent, 2026-03-15 to 2026-06-30"


def test_go_to_rows_location() -> None:
    """Check: a Location that navigates only when a callback sets its address."""
    location = drill_down.go_to_rows_location()
    assert isinstance(location, dcc.Location)
    assert location.id == drill_down.GO_TO_ROWS_ID
    assert location.refresh == "callback-nav"


# --- The total lines ----------------------------------------------------------


def test_total_kind() -> None:
    """Check: which total line goes above the grid."""
    income = ChartTarget(queries.TARGET_INCOME)
    assert drill_down.total_kind("all", RENT) == drill_down.TOTAL_SPENDING
    assert drill_down.total_kind("all", None) == drill_down.TOTAL_NONE
    assert drill_down.total_kind("money-out", None) == drill_down.TOTAL_NONE
    assert drill_down.total_kind("money-in", None) == drill_down.TOTAL_INCOME
    assert drill_down.total_kind("money-in", income) == drill_down.TOTAL_INCOME


def test_spending_line() -> None:
    """Check: the total, the left-out sentence, the search note, the empty message."""
    summary = SpendingSummary("USD", 1_320_000, 6, 0)
    assert drill_down.spending_line(summary, False, TWO) == (
        "Spending: 13,200.00 USD. Refunds in this list lower it; "
        "transfers are never counted."
    )
    left_out = SpendingSummary("USD", 1_320_000, 6, 1)
    assert "no exchange rate" in drill_down.spending_line(left_out, False, TWO)
    assert drill_down.spending_line(summary, True, TWO).endswith(
        drill_down.SEARCH_NARROWS_NOTE
    )
    empty = SpendingSummary("USD", 0, 0, 0)
    assert (
        drill_down.spending_line(empty, True, TWO) == drill_down.NOTHING_MATCHES_MESSAGE
    )


def test_narrowed_money_in_line() -> None:
    """Check: the usual Money in line, a search note, or the empty message."""
    from app.components.transactions_grid import money_in_line

    summary = MoneyInSummary("USD", 1_650_000, 4, 0)
    assert drill_down.narrowed_money_in_line(summary, False) == money_in_line(
        summary, False
    )
    assert drill_down.narrowed_money_in_line(summary, True).endswith(
        drill_down.SEARCH_NARROWS_NOTE
    )
    empty = MoneyInSummary("USD", 0, 0, 0)
    assert drill_down.narrowed_money_in_line(empty, False) == (
        drill_down.NOTHING_MATCHES_MESSAGE
    )


# --- Clearing and restoring ---------------------------------------------------


def test_narrowing_after_settings_change() -> None:
    """Check: only a change of dates clears a narrowing."""
    store = NARROWINGS[0].as_store()
    clear = drill_down.narrowing_after_settings_change
    assert clear(None, YEAR_2026, TWO) is False
    assert clear(store, YEAR_2026, TWO) is False
    assert clear(store, {**YEAR_2026, "person": "p1", "currency": "NZD"}, TWO) is False
    assert clear(store, {**YEAR_2026, "start_date": "2026-02-01"}, TWO) is True
    assert clear(store, {**YEAR_2026, "end_date": "2026-11-30"}, TWO) is True


# --- The person, currency and refund choice of a chart ---------------------------

FROM_CHART = Narrowing(RENT, *WHOLE_2026, "p1", "USD", "on_arrival")


def test_what_a_chart_was_drawn_with_survives_address_and_store() -> None:
    """Check: written after the dates, and read back the same."""
    address = drill_down.narrowing_address(FROM_CHART)
    assert address.endswith("&end=2026-12-31&who=p1&currency=USD&refunds=on_arrival")
    assert (
        drill_down.narrowing_from_address(_address_values(address), TWO) == FROM_CHART
    )
    assert Narrowing.from_store(FROM_CHART.as_store(), TWO) == FROM_CHART


def test_an_old_address_leaves_the_bar_alone() -> None:
    """Check: without the new names, person and currency stay as they are."""
    old = drill_down.narrowing_from_address(NARROWINGS[0].as_store(), TWO)
    assert (old.who, old.currency, old.refunds) == (None, None, "with_purchase")
    settings = {**YEAR_2026, "person": "p2", "currency": "NZD"}
    assert drill_down.bar_to_restore(old.as_store(), settings, TWO) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"who": "X"},
        {"who": "p1+p2"},
        {"who": ["p1", "p2"]},
        {"currency": "usd"},
        {"currency": ["USD", "EUR"]},
        {"refunds": "sometimes"},
        {"refunds": ["on_arrival"]},
    ],
)
def test_a_bad_choice_makes_the_whole_address_plain(bad: dict) -> None:
    """Check: never a list that is narrowed by half."""
    values = {**FROM_CHART.as_store(), **bad}
    assert drill_down.narrowing_from_address(values, TWO) is None


def test_the_bar_goes_back_to_what_the_chart_had() -> None:
    """Check: dates, person and currency; nothing when all are right."""
    store = FROM_CHART.as_store()
    elsewhere = {**YEAR_2026, "start_date": "2025-01-01", "currency": "NZD"}
    wanted = {**YEAR_2026, "person": "p1"}
    assert drill_down.bar_to_restore(store, elsewhere, TWO) == wanted
    assert drill_down.bar_to_restore(store, wanted, TWO) is None
    assert drill_down.bar_to_restore(None, elsewhere, TWO) is None


def test_the_refund_choice_applies_as_long_as_the_narrowing() -> None:
    """Check: other dates end the narrowing, and the usual choice is back."""
    store = FROM_CHART.as_store()
    assert drill_down.active_refunds(store, YEAR_2026, TWO) == "on_arrival"
    other = {**YEAR_2026, "end_date": "2026-11-30"}
    assert drill_down.active_refunds(store, other, TWO) == "with_purchase"
    assert drill_down.active_refunds(None, YEAR_2026, TWO) == "with_purchase"


def test_the_top_line_names_the_unusual_refund_choice() -> None:
    """Check: only then."""
    line = drill_down.describe_narrowing(FROM_CHART, TWO)
    assert line == "Showing: rent, 2026, refunds when they arrived"
    assert "refunds" not in drill_down.describe_narrowing(NARROWINGS[0], TWO)


# --- People points and Map bubbles in the address ------------------------------


def test_target_parameters_end_with_the_three_new_names() -> None:
    """Check: the address names come after `source`, in this order."""
    assert drill_down.TARGET_PARAMETERS[-4:] == (
        "source",
        "counted_person",
        "place_id",
        "level",
    )
    assert drill_down.COUNTED_PERSON_PARAMETER == "counted_person"
    assert drill_down.PLACE_PARAMETER == "place_id"
    assert drill_down.LEVEL_PARAMETER == "level"


def test_people_address_round_trip() -> None:
    """Check: a People point's address is exact and reads back the same."""
    narrowing = Narrowing(PEOPLE_POINT, *WHOLE_2026)
    address = drill_down.narrowing_address(narrowing)
    assert address == (
        "/transactions?kind=spending&month=2026-03&counted_person=p1"
        "&start=2026-01-01&end=2026-12-31"
    )
    assert drill_down.narrowing_from_address(_address_values(address), TWO) == narrowing


def test_map_address_round_trip_turns_the_place_id_into_a_number() -> None:
    """Check: a bubble's address reads back with `place_id` as the int 2."""
    narrowing = Narrowing(
        MAP_BUBBLE, datetime.date(2025, 1, 1), datetime.date(2025, 12, 31)
    )
    address = drill_down.narrowing_address(narrowing)
    assert address == (
        "/transactions?kind=net&place_id=2&level=city&start=2025-01-01&end=2025-12-31"
    )
    values = _address_values(address)
    assert values["place_id"] == "2"
    read_back = drill_down.narrowing_from_address(values, TWO)
    assert read_back == narrowing
    assert type(read_back.target.place_id) is int


def test_the_store_keeps_the_place_id_as_a_number() -> None:
    """Check: Store data already holds a number, and it is accepted as it is."""
    narrowing = Narrowing(MAP_BUBBLE, *WHOLE_2026)
    stored = narrowing.as_store()
    assert stored["place_id"] == 2
    assert Narrowing.from_store(stored, TWO) == narrowing


@pytest.mark.parametrize("bad_place_id", ["2a", "-1", "", "2.0", "\uff12", " 2", True])
def test_a_bad_place_id_gives_no_narrowing(bad_place_id: object) -> None:
    """Check: only ASCII digits (or an int) make a place id; the rest means none."""
    values = {
        "kind": "net",
        "place_id": bad_place_id,
        "level": "city",
        "start": "2025-01-01",
        "end": "2025-12-31",
    }
    assert drill_down.narrowing_from_address(values, TWO) is None


# --- Wording and "nothing matches" for a clicked People point ------------------


def test_a_people_point_is_described_as_paid_by() -> None:
    """Check: the top line names the person and the month, never the filter bar."""
    narrowing = Narrowing(PEOPLE_POINT, *WHOLE_2026)
    assert (
        drill_down.describe_narrowing(narrowing, TWO)
        == "Showing: paid by Kira, March 2026"
    )
    assert drill_down.PAID_BY_TEXT == "paid by {person}"


def test_clicked_part_says_what_was_clicked() -> None:
    """Check: a point, a bubble or (as in A1) a bar."""
    assert drill_down.clicked_part(PEOPLE_POINT) == drill_down.CLICKED_POINT
    assert drill_down.clicked_part(MAP_BUBBLE) == drill_down.CLICKED_BUBBLE
    assert drill_down.clicked_part(RENT) == drill_down.CLICKED_BAR


def test_nothing_matches_messages_are_named_in_one_place() -> None:
    """Check: A1's bar text is unchanged; the point and bubble texts are new."""
    messages = drill_down.NOTHING_MATCHES_MESSAGES
    assert messages[drill_down.CLICKED_BAR] == drill_down.NOTHING_MATCHES_MESSAGE
    assert messages[drill_down.CLICKED_POINT] == (
        "Nothing matches the point you clicked for these dates."
    )
    assert messages[drill_down.CLICKED_BUBBLE] == (
        "Nothing matches the bubble you clicked for these dates and person."
    )


def test_an_empty_spending_list_names_what_was_clicked() -> None:
    """Check: a point gets the point message; no target keeps A1's text."""
    empty = SpendingSummary("USD", 0, 0, 0)
    assert (
        drill_down.spending_line(empty, False, TWO, PEOPLE_POINT)
        == (drill_down.NOTHING_MATCHES_MESSAGES[drill_down.CLICKED_POINT])
    )
    assert (
        drill_down.spending_line(empty, False, TWO)
        == drill_down.NOTHING_MATCHES_MESSAGE
    )
    assert drill_down.spending_line(empty, False, TWO, RENT) == (
        drill_down.NOTHING_MATCHES_MESSAGE
    )


# --- Map bubbles: wording, totals and the net line -----------------------------

YEAR_2025 = (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31))
PORTLAND_SPEND = ChartTarget(queries.TARGET_SPENDING, place_id=2, level="city")
NEW_ZEALAND_NET = ChartTarget(queries.TARGET_NET, place_id=4, level="country")


def test_place_texts_and_wording_constants() -> None:
    """Check: these words are part of links people may have saved or learned."""
    assert drill_down.PLACE_TEXTS == {
        queries.TARGET_SPENDING: "spending in {place}",
        queries.TARGET_NET: "net spend in {place}",
    }
    assert drill_down.COUNTRY_SUFFIX == " (country)"
    assert drill_down.PLACE_GONE_TEXT == "a place that no longer exists"
    assert drill_down.TOTAL_NET == "net"


def test_describe_narrowing_for_a_bubble() -> None:
    """Check: every place row of the wording table."""
    describe = drill_down.describe_narrowing
    portland = Narrowing(PORTLAND_SPEND, *YEAR_2025)
    assert describe(portland, TWO, "Portland") == "Showing: spending in Portland, 2025"

    new_zealand = Narrowing(NEW_ZEALAND_NET, *YEAR_2025)
    assert describe(new_zealand, TWO, "New Zealand") == (
        "Showing: net spend in New Zealand (country), 2025"
    )
    assert describe(portland, TWO) == (
        "Showing: spending in a place that no longer exists, 2025"
    )
    custom = Narrowing(
        PORTLAND_SPEND, datetime.date(2025, 3, 15), datetime.date(2025, 6, 30)
    )
    assert describe(custom, TWO, "Portland") == (
        "Showing: spending in Portland, 2025-03-15 to 2025-06-30"
    )


def test_total_kind_for_a_net_target() -> None:
    """Check: a net bubble gets the net total; A1's answers are unchanged."""
    assert drill_down.total_kind("all", NEW_ZEALAND_NET) == drill_down.TOTAL_NET
    assert drill_down.total_kind("all", PORTLAND_SPEND) == drill_down.TOTAL_SPENDING
    assert drill_down.total_kind("all", PEOPLE_POINT) == drill_down.TOTAL_SPENDING
    assert drill_down.total_kind("all", None) == drill_down.TOTAL_NONE


def test_show_for_a_net_target_is_all() -> None:
    """Check: a net target opens Show on All, like a spending target."""
    assert drill_down.show_for(Narrowing(NEW_ZEALAND_NET, *YEAR_2025), None) == "all"


def test_net_line_reads_like_the_maps_own_net_wording() -> None:
    """Check: a net gain is marked, and spent and income are written out."""
    summary = NetSummary("USD", 3_232_000, 5_827_500, -2_595_500, 40, 0)
    line = drill_down.net_line(summary, False)
    assert line == (
        "Net spend: -25,955.00 USD (net gain). That is spending 32,320.00 USD "
        "minus income 58,275.00 USD; transfers are never counted."
    )
    assert "(net gain)" in line


def test_net_line_without_a_gain_has_no_marker() -> None:
    """Check: positive net spend is written plainly."""
    summary = NetSummary("USD", 50_000, 20_000, 30_000, 3, 0)
    assert "(net gain)" not in drill_down.net_line(summary, False)
    assert drill_down.net_line(summary, False).startswith("Net spend: 300.00 USD.")


def test_net_line_adds_the_left_out_sentence_and_the_search_note() -> None:
    """Check: both extras come after the total, in this order."""
    summary = NetSummary("USD", 50_000, 20_000, 30_000, 3, 2)
    line = drill_down.net_line(summary, True)
    assert "no exchange rate" in line
    assert line.endswith(drill_down.SEARCH_NARROWS_NOTE)
    assert line.index("no exchange rate") < line.index(drill_down.SEARCH_NARROWS_NOTE)


def test_an_empty_net_list_gives_the_bubble_message() -> None:
    """Check: nothing matches the bubble, with or without a search."""
    empty = NetSummary("USD", 0, 0, 0, 0, 0)
    expected = drill_down.NOTHING_MATCHES_MESSAGES[drill_down.CLICKED_BUBBLE]
    assert drill_down.net_line(empty, False) == expected
    assert drill_down.net_line(empty, True) == expected


def test_an_empty_spend_bubble_list_gives_the_bubble_message() -> None:
    """Check: a spend-view bubble names the bubble, not the bar."""
    empty = SpendingSummary("USD", 0, 0, 0)
    assert (
        drill_down.spending_line(empty, False, TWO, PORTLAND_SPEND)
        == (drill_down.NOTHING_MATCHES_MESSAGES[drill_down.CLICKED_BUBBLE])
    )


# --- A group bar -----------------------------------------------------------------

FOOD_GROUP = ChartTarget(queries.TARGET_SPENDING, category_group="Food")


def test_a_group_target_round_trips_through_the_address() -> None:
    """Check: category_group travels in the address and comes back the same."""
    narrowing = Narrowing(FOOD_GROUP, *WHOLE_2026)
    address = drill_down.narrowing_address(narrowing)
    values = _address_values(address)
    assert values["category_group"] == "Food"
    assert "category" not in values
    assert drill_down.narrowing_from_address(values, TWO) == narrowing


def test_a_group_target_round_trips_through_a_point() -> None:
    """Check: a bar's customdata keeps the group."""
    assert FOOD_GROUP.as_point() == {"kind": "spending", "category_group": "Food"}
    assert ChartTarget.from_point(FOOD_GROUP.as_point()) == FOOD_GROUP


def test_a_group_target_is_for_spending_only() -> None:
    """Check: an income target cannot name a group."""
    with pytest.raises(ValueError, match="category_group"):
        ChartTarget(queries.TARGET_INCOME, category_group="Food")


def test_the_banner_names_a_group_as_spending_then_the_group() -> None:
    """Check: the top line reads `Spending · Food`."""
    text = drill_down.describe_narrowing(Narrowing(FOOD_GROUP, *WHOLE_2026), TWO)
    assert text == "Showing: Spending · Food, 2026"


def test_matches_target_keeps_only_that_groups_rows() -> None:
    """Check: a group target keeps rows of that group and drops other spending."""
    base = {
        "category": "groceries",
        "amount_cents": -500,
        "money_in_kind": None,
        "txn_date": "2026-03-01",
        "paid_by": "p1",
    }
    food_row = {**base, "category_group": "Food"}
    other_row = {**base, "category": "gifts", "category_group": "Gifts"}
    assert queries._matches_target(food_row, FOOD_GROUP) is True
    assert queries._matches_target(other_row, FOOD_GROUP) is False


# --- The list behind a "Who paid" dot ----------------------------------------------


def paid_by(person: str) -> ChartTarget:
    """A click on one person's dot for March."""
    return ChartTarget(queries.TARGET_SPENDING, month="2026-03", counted_person=person)


def test_the_total_above_a_dots_list_says_how_transfers_moved_it() -> None:
    """Received money is taken off, sent money is added, and the figure is the dot's."""
    received = SpendingSummary(
        "USD", 60_000, 3, 0, received_cents=150_000, received_from=("p1",)
    )
    assert drill_down.spending_line(received, False, TWO, paid_by("p2")) == (
        "Paid by Lennox: -900.00 USD. Spending 600.00 USD, "
        "minus 1,500.00 USD received from Kira."
    )
    sent = SpendingSummary("USD", 80_000, 3, 0, sent_cents=150_000, sent_to=("p2",))
    assert drill_down.spending_line(sent, False, TWO, paid_by("p1")) == (
        "Paid by Kira: 2,300.00 USD. Spending 800.00 USD, "
        "plus 1,500.00 USD sent to Lennox."
    )


def test_a_dots_list_without_a_transfer_keeps_the_usual_total() -> None:
    """Nothing was moved, so the total is only spending."""
    summary = SpendingSummary("USD", 80_000, 3, 1)
    line = drill_down.spending_line(summary, True, TWO, paid_by("p1"))
    assert line.startswith("Spending: 800.00 USD.")
    assert "no exchange rate" in line


def test_a_transfer_in_the_list_is_named_beside_its_description() -> None:
    """The codes are turned into the people's names."""
    assert transactions_grid.paid_words("sent:p2", TWO) == "Sent to Lennox"
    assert transactions_grid.paid_words("received:p1", TWO) == "Received from Kira"
    assert transactions_grid.paid_words("", TWO) == ""
    assert transactions_grid.paid_words(None, TWO) == ""


def test_unsorted_rows_are_written_one_way() -> None:
    """The stored name is lower case; the charts write it like its group."""
    assert drill_down.shown_category("uncategorized") == "Uncategorized"
    assert drill_down.shown_category("Groceries") == "Groceries"


# --- One person -------------------------------------------------------------------


def test_one_person_is_not_named_above_the_list() -> None:
    """Check: also for an address from the time when there were two."""
    empty = SpendingSummary("USD", 0, 0, 0)
    assert drill_down.spending_line(empty, False, ONE, RENT) == (
        "Nothing matches the bar you clicked for these dates."
    )
    net = NetSummary("USD", 0, 0, 0, 0, 0)
    assert drill_down.net_line(net, False, ONE) == (
        "Nothing matches the bubble you clicked for these dates."
    )
    money_in = MoneyInSummary("USD", 0, 0, 0)
    assert drill_down.narrowed_money_in_line(money_in, False, ONE) == (
        "Nothing matches the bar you clicked for these dates."
    )
    income = ChartTarget(queries.TARGET_INCOME, month="2026-04", person="p1")
    for target in (PEOPLE_POINT, income):
        shown = drill_down.describe_narrowing(Narrowing(target, *WHOLE_2026), ONE)
        assert "Kira" not in shown
        assert "Kira" in drill_down.describe_narrowing(
            Narrowing(target, *WHOLE_2026), TWO
        )


def test_an_address_never_filters_one_person_out_of_sight() -> None:
    """Check: there is no box with which to undo it."""
    settings = {**YEAR_2026, "currency": "USD"}
    narrowing = Narrowing(RENT, datetime.date(2026, 2, 1), WHOLE_2026[1], who="p1")
    stored = narrowing.as_store()
    assert drill_down.bar_to_restore(stored, settings, ONE)["person"] == "everyone"
    assert drill_down.bar_to_restore(stored, settings, TWO)["person"] == "p1"
