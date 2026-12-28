"""The filter bar: year, custom dates, person, and currency, shared by every page.

Key ideas for a beginner:

- A *callback* is a Python function Dash runs when an on-screen value changes.
- A `dcc.Store` is a box of settings kept in the browser's memory. Ours holds
  filter settings ONLY (dates, person, and reporting currency), never rows or
  totals.
  Each page reads the Store and asks the database for its own data.
- The decision logic (`apply_filter_change`) is a plain function with no Dash
  objects in it, so tests call it directly. The callback `sync_filters` just
  passes values in and the answer back out.

The year box is a shortcut: choosing a year fills in the two dates. When the
dates are not exactly one calendar year it shows "Custom range".

The currency box picks the *reporting currency*: every amount on every page is
shown converted to it. Choosing one (or pressing "Get exchange rates") first
fetches any exchange rates the household's rows still need, and only then
updates the Store, so pages redraw with the rates in place.
"""

import dataclasses
import datetime

import dash
import dash_bootstrap_components as dbc
from dash import dcc, html
from dash.exceptions import PreventUpdate

from app import theme
from app.database import open_connection, read_household
from finance import fx, queries, refund_choice
from finance.people import Household, can_compare_people

YEAR_CUSTOM_VALUE = ""
CUSTOM_RANGE_LABEL = "Custom range"
START_DATE_AFTER_END_MESSAGE = "Start date is after end date."

YEAR_ID = "filter-year"
START_DATE_ID = "filter-start-date"
END_DATE_ID = "filter-end-date"
PERSON_ID = "filter-person"
MESSAGE_ID = "filter-message"
SETTINGS_ID = "filter-settings"
# The bar itself.
FILTER_BAR_ID = "filter-bar"
CURRENCY_ID = "filter-currency"
GET_RATES_ID = "filter-get-rates"
FX_MESSAGE_ID = "filter-fx-message"
# The part of the page that knows the address. The menu (`navbar.py`) puts it there.
ADDRESS_ID = "menu-location"
# Bootstrap's class for "not shown at all".
HIDDEN_CLASS = "d-none"

GET_RATES_LABEL = "Get exchange rates"
FX_FAILED_MESSAGE = (
    "Exchange rates for {currencies} could not be fetched. "
    "Rows without a rate are left out of totals."
)


@dataclasses.dataclass(frozen=True)
class FilterUpdate:
    """What the filter controls should show after one change.

    Attributes:
        year: Value for the year box ("" means Custom range).
        start_date: Value for the start date box (ISO text).
        end_date: Value for the end date box (ISO text).
        settings: The settings to keep in the Store.
        message: Text for the message area; "" clears it, and None means
            leave the message as it is.
    """

    year: str
    start_date: str | None
    end_date: str | None
    settings: dict
    message: str | None


def _whole_year_dates(year: int) -> tuple[str, str]:
    """Return the first and last day of a calendar year as ISO text.

    Args:
        year: The year, such as 2025.

    Returns:
        A pair like `("2025-01-01", "2025-12-31")`.
    """
    # `finance/` already knows what "one calendar year" means; reuse it.
    whole_year = queries.Filters.for_year(year)
    return whole_year.start_date.isoformat(), whole_year.end_date.isoformat()


def default_settings(years: list[int], today: datetime.date) -> dict:
    """Work out the settings a freshly loaded page starts with.

    Args:
        years: Years that have data, newest first (may be empty).
        today: Today's date; its year is used when there is no data.

    Returns:
        Settings for the newest year (or today's year), everyone, and the
        default reporting currency.
    """
    year = years[0] if years else today.year
    start_date, end_date = _whole_year_dates(year)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "person": queries.EVERYONE,
        "currency": queries.DEFAULT_REPORTING_CURRENCY,
    }


def year_options(years: list[int], today: datetime.date) -> list[dict]:
    """List the choices for the year box: each year, then "Custom range".

    Args:
        years: Years that have data, newest first (may be empty).
        today: Today's date; its year is offered when there is no data.

    Returns:
        Options for `dbc.Select`, with year values as text.
    """
    shown_years = years if years else [today.year]

    options = []
    for year in shown_years:
        options.append({"label": str(year), "value": str(year)})
    options.append({"label": CUSTOM_RANGE_LABEL, "value": YEAR_CUSTOM_VALUE})
    return options


def _parse_iso_date(text: object) -> datetime.date | None:
    """Read `YYYY-MM-DD` text as a date.

    Args:
        text: What the date box holds (may be None, empty, or nonsense).

    Returns:
        The date, or None when the text is not a real date.
    """
    if not isinstance(text, str):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def year_for_dates(start: datetime.date, end: datetime.date) -> str:
    """Name the year box value that matches a pair of dates.

    Args:
        start: First day of the range.
        end: Last day of the range.

    Returns:
        The year as text when the range is exactly one calendar year,
        otherwise `YEAR_CUSTOM_VALUE`.
    """
    start_text, end_text = _whole_year_dates(start.year)
    if start.isoformat() == start_text and end.isoformat() == end_text:
        return str(start.year)
    return YEAR_CUSTOM_VALUE


def _year_chosen(year: str, current_settings: dict) -> FilterUpdate:
    """Handle a pick in the year box: both dates become that whole year."""
    start_text, end_text = _whole_year_dates(int(year))
    settings = {**current_settings, "start_date": start_text, "end_date": end_text}
    return FilterUpdate(year, start_text, end_text, settings, "")


def _dates_typed(
    year: str,
    start_text: object,
    end_text: object,
    current_settings: dict,
) -> FilterUpdate:
    """Handle a typed date; keep the last valid range if the new one is bad."""
    start = _parse_iso_date(start_text)
    end = _parse_iso_date(end_text)

    # A cleared or half-typed date is not an error; wait for a full one.
    if start is None or end is None:
        return FilterUpdate(year, start_text, end_text, current_settings, "")

    # A backwards range is refused with a message; pages keep the old range.
    if start > end:
        return FilterUpdate(
            year, start_text, end_text, current_settings, START_DATE_AFTER_END_MESSAGE
        )

    settings = {
        **current_settings,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }
    return FilterUpdate(year_for_dates(start, end), start_text, end_text, settings, "")


def _person_chosen(
    year: str,
    start_text: object,
    end_text: object,
    person: str,
    current_settings: dict,
) -> FilterUpdate:
    """Handle a pick of person: only the person changes, the message stays."""
    settings = {**current_settings, "person": person}
    return FilterUpdate(year, start_text, end_text, settings, None)


def apply_filter_change(
    triggered_id: str | None,
    year: str,
    start_date: object,
    end_date: object,
    person: str,
    current_settings: dict,
) -> FilterUpdate:
    """Decide what the filter controls and the Store become after a change.

    Args:
        triggered_id: ID of the control the user changed.
        year: The year box value now.
        start_date: The start date box value now.
        end_date: The end date box value now.
        person: The person choice now.
        current_settings: The settings in the Store before this change (the
            last valid ones).

    Returns:
        A `FilterUpdate` describing every control's new value.
    """
    if triggered_id == YEAR_ID and year != YEAR_CUSTOM_VALUE:
        return _year_chosen(year, current_settings)
    if triggered_id in (START_DATE_ID, END_DATE_ID):
        return _dates_typed(year, start_date, end_date, current_settings)
    if triggered_id == PERSON_ID:
        return _person_chosen(year, start_date, end_date, person, current_settings)

    # Choosing "Custom range" itself (or no known trigger) changes nothing.
    return FilterUpdate(year, start_date, end_date, current_settings, None)


def person_from_settings(settings: dict, household: Household) -> str:
    """Give the person chosen in the filter bar, once checked.

    Args:
        settings: The Store's data.
        household: The people who can be chosen.

    Returns:
        A person's id, or `queries.EVERYONE`.

    Raises:
        ValueError: If the settings name somebody who is not in the household. They
            come from the browser, so they are never trusted.
    """
    person = settings["person"]
    if person != queries.EVERYONE and not household.is_person(person):
        raise ValueError(f"nobody has the id {person!r}")
    return person


def filters_from_settings(
    settings: dict,
    household: Household,
    search: str | None = None,
    show: str = queries.SHOW_ALL,
    target: queries.ChartTarget | None = None,
    category_group: str | None = None,
    refunds: str = refund_choice.WITH_PURCHASE,
) -> queries.Filters:
    """Turn the Store's settings into the query functions' `Filters`.

    Args:
        settings: The Store's data (`start_date`, `end_date`, `person`,
            `currency`).
        household: The people who can be chosen.
        search: Text from a page's search box, if it has one.
        show: The Transactions page's Show choice (`queries.SHOW_ALL`,
            `SHOW_MONEY_OUT` or `SHOW_MONEY_IN`). Other pages leave it alone.
        target: What a clicked chart part stands for (the Transactions page
            passes it when a view is narrowed), or None.
        category_group: The Transactions page's Group drop-down choice, or
            None for all groups.
        refunds: How linked refunds count, when the view was opened from a chart that
            counts them the other way.

    Returns:
        A `queries.Filters` with real dates, the reporting currency, the
        Show choice, the target, and the group.

    Raises:
        ValueError: If the settings name somebody who is not in the household. They
            come from the browser, so they are never trusted.
    """
    person = person_from_settings(settings, household)
    return queries.Filters(
        start_date=datetime.date.fromisoformat(settings["start_date"]),
        end_date=datetime.date.fromisoformat(settings["end_date"]),
        person=person,
        search=search,
        currency=settings.get("currency", queries.DEFAULT_REPORTING_CURRENCY),
        show=show,
        target=target,
        category_group=category_group,
        refunds=refunds,
    )


def _join_names(names: list[str]) -> str:
    """Join names in plain English: `NZD`, `NZD and AUD`, `NZD, AUD, and JPY`.

    Args:
        names: One or more names.

    Returns:
        The names as one phrase.
    """
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def fx_message(result: fx.FetchResult) -> str:
    """Say which exchange rates could not be fetched, if any.

    Args:
        result: What `fx.fetch_missing_rates` returned.

    Returns:
        A plain message, or an empty string when nothing failed.
    """
    if not result.failed_currencies:
        return ""
    names = _join_names(result.failed_currencies)
    return FX_FAILED_MESSAGE.format(currencies=names)


def _control_column(control: object) -> dbc.Col:
    """Wrap one control in a column that is only as wide as it needs."""
    return dbc.Col(control, width="auto")


def _person_options(household: Household) -> list[dict]:
    """List the person choices as options for the radio buttons."""
    options = [{"label": "Everyone", "value": queries.EVERYONE}]
    for person in household.people:
        options.append({"label": person.name, "value": person.person_id})
    return options


def _person_look(household: Household) -> str:
    """Hide the choice of a person while there is only one.

    It stays on the page, because callbacks read it.
    """
    return "" if can_compare_people(household) else HIDDEN_CLASS


def settings_without_the_gone(settings: dict, household: Household) -> dict:
    """Put "Everyone" where the chosen person is no longer to be chosen.

    Args:
        settings: The Store's data.
        household: The people who are there now.

    Returns:
        The settings with the same dates and currency. They are the same object while
        nothing had to change. One person alone is never filtered by: there is no box
        with which to take that back.
    """
    person = settings["person"]
    if person == queries.EVERYONE:
        return settings
    if can_compare_people(household) and household.is_person(person):
        return settings
    return {**settings, "person": queries.EVERYONE}


def build_filter_bar(
    years: list[int], settings: dict, currencies: list[str], household: Household
) -> html.Div:
    """Build the filter bar, including the Store that holds its settings.

    Args:
        years: Years that have data, newest first (may be empty).
        settings: The starting settings (see `default_settings`).
        currencies: The reporting currencies to offer.
        household: The people who can be chosen.

    Returns:
        The bar as a Dash component.
    """
    start = datetime.date.fromisoformat(settings["start_date"])
    end = datetime.date.fromisoformat(settings["end_date"])
    year_box = dbc.Select(
        id=YEAR_ID,
        options=year_options(years, datetime.date.today()),
        value=year_for_dates(start, end),
    )
    start_box = dbc.Input(id=START_DATE_ID, type="date", value=settings["start_date"])
    end_box = dbc.Input(id=END_DATE_ID, type="date", value=settings["end_date"])
    person_box = dbc.RadioItems(
        id=PERSON_ID,
        options=_person_options(household),
        value=settings["person"],
        inline=True,
    )
    if not can_compare_people(household):
        person_box.className = HIDDEN_CLASS
    currency_box = dbc.Select(
        id=CURRENCY_ID,
        options=[{"label": code, "value": code} for code in currencies],
        value=settings.get("currency", queries.DEFAULT_REPORTING_CURRENCY),
    )
    rates_button = dbc.Button(
        GET_RATES_LABEL,
        id=GET_RATES_ID,
        size="sm",
        outline=True,
        color=theme.SECONDARY_BUTTON_COLOR,
    )
    controls = [
        year_box,
        start_box,
        end_box,
        person_box,
        currency_box,
        rates_button,
    ]

    return html.Div(
        [
            dbc.Row(
                [_control_column(control) for control in controls],
                className="g-2 align-items-center",
            ),
            html.Div(id=MESSAGE_ID, className="mt-1"),
            html.Div(id=FX_MESSAGE_ID, className="mt-1"),
            # memory storage: kept while moving between pages, reset by a
            # full browser reload (which starts from the defaults again).
            dcc.Store(id=SETTINGS_ID, storage_type="memory", data=settings),
        ],
        id=FILTER_BAR_ID,
        # Pinned to the top of the window on every page, because the bar is
        # part of the shared page layout.
        className=theme.PINNED_BAR_CLASS,
    )


@dash.callback(
    dash.Output(YEAR_ID, "value"),
    dash.Output(START_DATE_ID, "value"),
    dash.Output(END_DATE_ID, "value"),
    dash.Output(SETTINGS_ID, "data"),
    dash.Output(MESSAGE_ID, "children"),
    dash.Input(YEAR_ID, "value"),
    dash.Input(START_DATE_ID, "value"),
    dash.Input(END_DATE_ID, "value"),
    dash.Input(PERSON_ID, "value"),
    # State is read but does not trigger the callback. We need the last valid
    # settings so a bad range can leave them alone.
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def sync_filters(
    year: str,
    start_date: str | None,
    end_date: str | None,
    person: str,
    current_settings: dict,
) -> tuple:
    """Keep the year, dates, person, Store, and message in step.

    One callback updates its own inputs because two callbacks (year to dates
    and dates to year) would form a loop, which Dash refuses.

    Args:
        year: The year box value.
        start_date: The start date box value.
        end_date: The end date box value.
        person: The person choice.
        current_settings: The Store's data before this change.

    Returns:
        New values for the year, both dates, the Store, and the message.
    """
    update = apply_filter_change(
        dash.ctx.triggered_id, year, start_date, end_date, person, current_settings
    )
    message = dash.no_update if update.message is None else update.message
    return (
        update.year,
        update.start_date,
        update.end_date,
        update.settings,
        message,
    )


@dash.callback(
    # allow_duplicate=True lets this callback update the Store, which
    # `sync_filters` also updates.
    dash.Output(SETTINGS_ID, "data", allow_duplicate=True),
    dash.Output(FX_MESSAGE_ID, "children"),
    dash.Input(CURRENCY_ID, "value"),
    dash.Input(GET_RATES_ID, "n_clicks"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def choose_currency(
    currency: str, n_clicks: int | None, current_settings: dict
) -> tuple:
    """Fetch any missing exchange rates, then switch the reporting currency.

    The rates are stored BEFORE the Store changes. Pages redraw only when the
    Store changes, so they never show "no rate" for rates that were just
    being fetched.

    Args:
        currency: The currency chosen in the box.
        n_clicks: How often "Get exchange rates" was pressed (unused).
        current_settings: The Store's data before this change.

    Returns:
        The Store with the new currency, and the rates message (empty when
        all went well).

    Raises:
        PreventUpdate: If the Store already has this currency and nobody asked for
            rates. A link from a chart sets the box and the Store together, and
            opening a page must never fetch anything.
    """
    pressed = dash.ctx.triggered_id == GET_RATES_ID
    if not pressed and currency == current_settings["currency"]:
        raise PreventUpdate
    with open_connection() as connection:
        result = fx.fetch_missing_rates(connection, currency)
    settings = {**current_settings, "currency": currency}
    return settings, fx_message(result)


@dash.callback(
    dash.Output(PERSON_ID, "options"),
    dash.Output(PERSON_ID, "className"),
    dash.Output(PERSON_ID, "value", allow_duplicate=True),
    dash.Output(SETTINGS_ID, "data", allow_duplicate=True),
    dash.Input(ADDRESS_ID, "pathname"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call="initial_duplicate",
)
def follow_the_household(_address: str | None, settings: dict) -> tuple:
    """Offer the people who are there now, each time a page is opened.

    The bar is built once, when the browser loads the app. Somebody who was added on
    Settings after that would be missing, and somebody who was removed would still be
    chosen, without this.

    Args:
        _address: The path of the page that was opened (only a trigger).
        settings: The Store's data.

    Returns:
        The choices, how the box looks, and the person and the settings, which only
        change when the chosen person is gone.
    """
    household = read_household()
    options, look = _person_options(household), _person_look(household)
    kept = settings_without_the_gone(settings, household)
    if kept is settings:
        return options, look, dash.no_update, dash.no_update
    # A "patch" changes one thing in the Store. Writing all of it could put back dates
    # that another callback has just taken from the address.
    only_person = dash.Patch()
    only_person["person"] = kept["person"]
    return options, look, kept["person"], only_person
