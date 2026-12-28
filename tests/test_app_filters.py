"""Tests for the filter bar's decision logic (no browser, no Dash app).

`apply_filter_change` is a plain function, so every change
somebody can make in the bar is tested directly.
"""

import datetime

import dash
import pytest
from household import THREE, TWO, of

from app import theme
from app.components import filter_bar
from app.components.filter_bar import (
    CUSTOM_RANGE_LABEL,
    START_DATE_AFTER_END_MESSAGE,
    YEAR_CUSTOM_VALUE,
    FilterUpdate,
    apply_filter_change,
    default_settings,
    filters_from_settings,
    year_options,
)
from finance import fx, queries
from finance.people import Household

TODAY = datetime.date(2026, 10, 31)

CURRENT = {"start_date": "2025-01-01", "end_date": "2025-12-31", "person": "p1"}


def change(
    triggered_id: str,
    year: str = "2025",
    start_date: object = "2025-01-01",
    end_date: object = "2025-12-31",
    person: str = "p1",
    settings: dict | None = None,
) -> FilterUpdate:
    """Call `apply_filter_change` with the CURRENT settings unless told otherwise."""
    return apply_filter_change(
        triggered_id,
        year,
        start_date,
        end_date,
        person,
        CURRENT if settings is None else settings,
    )


def test_default_settings_use_the_newest_year() -> None:
    """Check: default settings use the newest year."""
    assert default_settings([2026, 2025], TODAY) == {
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "person": "everyone",
        "currency": "USD",
    }


def test_default_settings_without_data_use_the_current_year() -> None:
    """Check: default settings without data use the current year."""
    assert default_settings([], datetime.date(2024, 3, 5)) == {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "person": "everyone",
        "currency": "USD",
    }


def test_year_options_newest_first_then_custom_range() -> None:
    """Check: year options newest first then custom range."""
    options = year_options([2026, 2025], TODAY)

    assert [option["value"] for option in options] == ["2026", "2025", ""]
    assert options[-1] == {"label": CUSTOM_RANGE_LABEL, "value": YEAR_CUSTOM_VALUE}
    assert YEAR_CUSTOM_VALUE == ""


def test_year_options_without_data_offer_this_year_and_custom() -> None:
    """Check: year options without data offer this year and custom."""
    options = year_options([], TODAY)

    assert [option["value"] for option in options] == ["2026", ""]


def test_year_chosen_sets_the_whole_year() -> None:
    """Check: year chosen sets the whole year."""
    result = change("filter-year", year="2024")

    assert result.start_date == "2024-01-01"
    assert result.end_date == "2024-12-31"
    assert result.year == "2024"
    assert result.settings == {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "person": "p1",
    }
    assert result.message == ""


def test_custom_dates_show_custom_range() -> None:
    """Check: custom dates show custom range."""
    result = change("filter-start-date", start_date="2025-03-01")

    assert result.year == YEAR_CUSTOM_VALUE
    assert result.settings["start_date"] == "2025-03-01"
    assert result.settings["end_date"] == "2025-12-31"
    assert result.message == ""


def test_typing_a_whole_leap_year_shows_that_year() -> None:
    """Check: typing a whole leap year shows that year."""
    result = change(
        "filter-end-date",
        year="",
        start_date="2024-01-01",
        end_date="2024-12-31",
    )

    assert result.year == "2024"


def test_start_equal_to_end_is_accepted() -> None:
    """Check: start equal to end is accepted."""
    result = change("filter-end-date", start_date="2025-05-05", end_date="2025-05-05")

    assert result.settings["start_date"] == "2025-05-05"
    assert result.settings["end_date"] == "2025-05-05"


def test_start_after_end_keeps_the_last_valid_settings() -> None:
    """Check: start after end keeps the last valid settings."""
    result = change("filter-start-date", start_date="2025-09-01", end_date="2025-02-01")

    assert result.settings == CURRENT
    assert result.message == START_DATE_AFTER_END_MESSAGE
    assert START_DATE_AFTER_END_MESSAGE == "Start date is after end date."


@pytest.mark.parametrize("bad_date", [None, "", "2025-02-30", "not a date"])
def test_unusable_date_changes_nothing_and_clears_the_message(bad_date: object) -> None:
    """Check: unusable date changes nothing and clears the message."""
    result = change("filter-start-date", start_date=bad_date)

    assert result.settings == CURRENT
    assert result.message == ""


def test_person_chosen_changes_only_the_person() -> None:
    """Check: person chosen changes only the person."""
    result = change("filter-person", person="p2")

    assert result.settings == {**CURRENT, "person": "p2"}
    assert result.message is None


def test_filters_from_settings_makes_real_dates() -> None:
    """Check: filters from settings makes real dates."""
    filters = filters_from_settings(CURRENT, TWO)

    assert isinstance(filters, queries.Filters)
    assert filters.start_date == datetime.date(2025, 1, 1)
    assert filters.end_date == datetime.date(2025, 12, 31)
    assert filters.person == "p1"
    assert filters.search is None


def test_filters_from_settings_adds_the_search_text() -> None:
    """Check: filters from settings adds the search text."""
    assert filters_from_settings(CURRENT, search="cafe", household=TWO).search == "cafe"


def test_filter_bar_layout_holds_a_memory_store_of_settings_only() -> None:
    """Check: filter bar layout holds a memory store of settings only."""
    bar = filter_bar.build_filter_bar(
        [2026], default_settings([2026], TODAY), ["NZD", "USD"], TWO
    )
    text = str(bar.to_plotly_json())

    assert "filter-settings" in text
    assert "storage_type='memory'" in text


# --- Reporting currency ---------------------------------------------------------


@pytest.mark.parametrize(
    "triggered_id", ["filter-year", "filter-start-date", "filter-person"]
)
def test_other_changes_keep_the_currency(triggered_id: str) -> None:
    """Check: changing the year, dates, or person leaves the currency alone."""
    settings = {**CURRENT, "currency": "NZD"}
    update = change(triggered_id, year="2024", person="p2", settings=settings)
    assert update.settings["currency"] == "NZD"


def test_filters_from_settings_passes_the_currency_on() -> None:
    """Check: the Store's currency reaches the query Filters."""
    filters = filters_from_settings({**CURRENT, "currency": "NZD"}, TWO)
    assert filters.currency == "NZD"
    assert filters_from_settings(CURRENT, TWO).currency == "USD"


def test_fx_message_wording() -> None:
    """Check: nothing failed gives no message; failures name the currencies."""
    assert filter_bar.fx_message(fx.FetchResult(3, [])) == ""
    assert filter_bar.fx_message(fx.FetchResult(0, ["NZD"])) == (
        "Exchange rates for NZD could not be fetched. "
        "Rows without a rate are left out of totals."
    )
    two = filter_bar.fx_message(fx.FetchResult(0, ["AUD", "NZD"]))
    assert two.startswith("Exchange rates for AUD and NZD could not be fetched.")
    three = filter_bar.fx_message(fx.FetchResult(0, ["AUD", "JPY", "NZD"]))
    assert "AUD, JPY, and NZD" in three


def test_filter_bar_offers_the_currencies_and_the_rates_button() -> None:
    """Check: the bar holds the currency box, rates button, and message area."""
    bar = filter_bar.build_filter_bar(
        [2026], default_settings([2026], TODAY), ["NZD", "USD"], TWO
    )
    text = str(bar.to_plotly_json())
    for expected in ("filter-currency", "filter-get-rates", "filter-fx-message"):
        assert expected in text
    assert "'NZD'" in text


def test_the_filter_bar_is_pinned_and_has_an_id() -> None:
    """Check: the bar carries the id the scroll code measures and the pinned look."""
    bar = filter_bar.build_filter_bar(
        [2026], default_settings([2026], TODAY), ["NZD", "USD"], TWO
    )

    assert bar.id == filter_bar.FILTER_BAR_ID
    assert bar.className == theme.PINNED_BAR_CLASS


def test_filters_from_settings_passes_show_through() -> None:
    """Check: the Show choice reaches the query's Filters; the default is All."""
    settings = {
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
        "person": "everyone",
        "currency": "USD",
    }
    narrowed = filters_from_settings(settings, TWO, None, show=queries.SHOW_MONEY_IN)
    assert narrowed.show == queries.SHOW_MONEY_IN
    assert filters_from_settings(settings, TWO, None).show == queries.SHOW_ALL


def test_filters_from_settings_passes_the_target_along() -> None:
    """Check: a target given to `filters_from_settings` reaches the `Filters`."""
    settings = {**CURRENT, "person": "everyone", "currency": "USD"}
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="rent")
    filters = filters_from_settings(settings, TWO, None, queries.SHOW_ALL, target)
    assert filters.target == target
    assert filters_from_settings(settings, TWO).target is None


# --- The people change while the browser is open ------------------------------------


@pytest.mark.parametrize(
    ("home", "chosen", "kept", "is_shown"),
    [
        (of("Kira"), "everyone", "everyone", False),
        (of("Kira"), "p1", "everyone", False),
        (of("Kira"), "p2", "everyone", False),
        (TWO, "everyone", "everyone", True),
        (TWO, "p2", "p2", True),
        (TWO, "p3", "everyone", True),
        (THREE, "p3", "p3", True),
    ],
)
def test_the_bar_follows_the_household(
    monkeypatch: pytest.MonkeyPatch,
    home: Household,
    chosen: str,
    kept: str,
    is_shown: bool,
) -> None:
    """Check: for every step from one to three people."""
    monkeypatch.setattr(filter_bar, "read_household", lambda: home)
    settings = {**CURRENT, "person": chosen, "currency": "EUR"}
    answer = filter_bar.follow_the_household("/savings", settings)
    options, look, person, stored = answer
    assert [one["value"] for one in options] == ["everyone", *home.person_ids]
    assert (look == "") == is_shown
    if chosen == kept:
        assert person is stored is dash.no_update
    else:
        # The dates and the currency stay as they are.
        assert person == "everyone"
        [change] = stored.to_plotly_json()["operations"]
        assert change["location"] == ["person"]
        assert change["params"] == {"value": "everyone"}
