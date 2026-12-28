"""The Overview page: a list of visuals, from top to bottom.

Which visuals stand here, and in which order, says `app/components/overview_visuals.py`
(read that one first). How they are framed, loaded and drawn is the same for every
visual and lives in `app/visuals/`.

So this file only puts the page together: a warning when an automatic category job has
failed (this is the page the app opens on), and the visuals. The first visual gives the
page its heading; the name "Overview" stands in the menu and the browser's title. No
figure is read here. The page opens with outlines, and the charts follow one by one.

The page has no date bar: every visual has its own dates.

A new app has nothing to draw. Then the three steps of `app/components/start_page.py`
stand here instead, and the callbacks right below the layout save the name typed there.

The callbacks below belong to the window "Estimated spending", which "Who paid" and "Who
carried what" open (`app/components/estimate_window.py` builds it). A callback is a
function Dash runs when something on the page changes. After an estimate is saved or
removed, only these two charts are drawn again.
"""

import datetime
import sqlite3

import dash
from dash import ALL, Input, Output, State, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import (
    date_box,
    estimate_window,
    job_warnings,
    people_choice,
    start_page,
)
from app.components.messages import error_alert, warning_alert
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.database import open_connection
from app.visuals import frame, page, who_carried_what, who_paid
from finance import (
    category_jobs,
    money,
    outside_estimates,
    people,
    queries,
    settings,
    typed_dates,
)

# The charts that an estimate changes: its figures in one, the warning in both.
CHANGED_VISUALS = (who_paid.VISUAL.key, who_carried_what.VISUAL.key)

PAGE_TITLE = "Overview"

# menu_tab: a main tab names itself. With no subpages it has no side bar.
dash.register_page(
    __name__,
    path="/",
    name=PAGE_TITLE,
    # What the browser shows on its own tab.
    title=PAGE_TITLE,
    order=0,
    menu_tab="/",
    menu_label=PAGE_TITLE,
)


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The warning box (only when a category job needs attention), the heading with the
        refund switch, and the outlines of the visuals. In an empty app the first steps
        instead of the charts.
    """
    with open_connection() as connection:
        warning_box = job_warnings.build(category_jobs.warnings(connection))
        if queries.can_show_start(connection):
            steps = html.Div(_steps(connection), id=start_page.HOLDER_ID)
            return html.Div([warning_box, steps], className=theme.START_CLASS)
    return page.build(OVERVIEW_VISUALS, PAGE_TITLE, warning_box)


# --- The first steps of an empty app --------------------------------------------


def _steps(connection: sqlite3.Connection, is_changing: bool = False) -> list:
    """Read what is done already and build the steps."""
    accounts = queries.list_accounts(connection).sort_values("account_id")
    first_account = None if accounts.empty else accounts.iloc[0]["name"]
    takes_files = bool(accounts["export_format"].notna().any())
    household = people.read_household(connection)
    return start_page.steps(household, first_account, takes_files, is_changing)


@dash.callback(
    Output(start_page.HOLDER_ID, "children"),
    Output(start_page.PROBLEM_ID, "children"),
    Input(start_page.NAME_SAVE_ID, "n_clicks"),
    Input(start_page.NAME_ID, "n_submit"),
    State(start_page.NAME_ID, "value"),
    prevent_initial_call=True,
)
def save_name(clicks: int | None, enters: int | None, name: str | None) -> tuple:
    """Save the name of the first person, by the same rules as on Settings.

    Args:
        clicks: Save's click count.
        enters: How often Enter was pressed in the box.
        name: What was typed.

    Returns:
        The steps drawn again, or the reason it was refused. Then the box stays as it
        is, with what was typed.
    """
    if not (clicks or enters):
        raise PreventUpdate
    try:
        with open_connection() as connection:
            first_person = people.read_household(connection).people[0]
            people.rename_person(connection, first_person.person_id, name or "")
            if people.has_starting_name(people.read_household(connection)):
                note = warning_alert(start_page.STARTING_NAME_KEPT)
                return dash.no_update, note
            return _steps(connection), None
    except people.PeopleError as refusal:
        return dash.no_update, error_alert(str(refusal))
    except sqlite3.OperationalError:
        return dash.no_update, error_alert(estimate_window.NOT_SAVED_MESSAGE)


@dash.callback(
    Output(start_page.HOLDER_ID, "children", allow_duplicate=True),
    Input(start_page.NAME_CHANGE_ID, "n_clicks"),
    prevent_initial_call=True,
)
def change_name(clicks: int | None) -> list:
    """Show the box with the name in it again, after "Change"."""
    if not clicks:
        raise PreventUpdate
    with open_connection() as connection:
        return _steps(connection, is_changing=True)


# --- The window "Estimated spending" -------------------------------------------

date_box.connect(estimate_window.FIRST_DAY_ID)
date_box.connect(estimate_window.LAST_DAY_ID)


def _pressed() -> dict:
    """Give the id of the button that was really pressed.

    Buttons that only just appeared also run their callback, without a click.

    Raises:
        PreventUpdate: If nobody pressed anything.
    """
    if not dash.ctx.triggered or not dash.ctx.triggered[0]["value"]:
        raise PreventUpdate
    return dash.ctx.triggered_id


def _list(connection: sqlite3.Connection) -> html.Div:
    """Build the list of all estimates as it is now."""
    return estimate_window.build_list(
        outside_estimates.list_estimates(connection),
        people.read_household(connection),
        settings.read_starting_day(connection),
    )


def _form(
    connection: sqlite3.Connection, number: int = 0, person_id: str | None = None
) -> html.Div:
    """Build the form for one estimate; without its number, for a new one."""
    stored = {
        one.estimate_id: one for one in outside_estimates.list_estimates(connection)
    }
    return estimate_window.build_form(
        people.read_household(connection),
        datetime.date.today(),
        stored.get(number),
        person_id,
        queries.DEFAULT_REPORTING_CURRENCY,
    )


@dash.callback(
    Output(estimate_window.WINDOW_ID, "is_open"),
    Output(estimate_window.CONTENT_ID, "children"),
    Output(estimate_window.PROBLEM_ID, "children"),
    Input({"type": estimate_window.OPEN_TYPE, "show": ALL, "where": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def open_estimates(_clicks: list[int | None]) -> tuple:
    """Open the window: with all estimates, or with a new one for somebody.

    Args:
        _clicks: The clicks of every button that opens it.

    Returns:
        That it is open, what it shows, and no problem.
    """
    person_id = _pressed()["show"]
    with open_connection() as connection:
        if person_id == estimate_window.SHOW_LIST:
            return True, _list(connection), None
        return True, _form(connection, person_id=person_id), None


@dash.callback(
    Output(estimate_window.CONTENT_ID, "children", allow_duplicate=True),
    Input({"type": estimate_window.FORM_TYPE, "estimate": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def show_estimate_form(_clicks: list[int | None]) -> html.Div:
    """Show the form, after "Change" or "Enter another" in the list."""
    number = _pressed()["estimate"]
    with open_connection() as connection:
        return _form(connection, number)


@dash.callback(
    Output(estimate_window.WINDOW_ID, "is_open", allow_duplicate=True),
    Input(estimate_window.CANCEL_ID, "n_clicks"),
    prevent_initial_call=True,
)
def cancel_estimate(clicks: int | None) -> bool:
    """Close the window without saving."""
    if not clicks:
        raise PreventUpdate
    return False


def _next_turns(turns: list[int | None], visual_keys: list[str]) -> list:
    """Draw the charts with estimates again; the others are left alone.

    Args:
        turns: The turn of each place; None for a chart that is not drawn yet.
        visual_keys: Which visual stands in each place.

    Returns:
        The new turns. A chart that comes later reads the new figures anyway.
    """
    return [
        turn + 1 if turn and key in CHANGED_VISUALS else dash.no_update
        for turn, key in zip(turns, visual_keys, strict=True)
    ]


@dash.callback(
    Output(estimate_window.WINDOW_ID, "is_open", allow_duplicate=True),
    Output(estimate_window.PROBLEM_ID, "children", allow_duplicate=True),
    Output(frame.part_id(frame.TURN_TYPE, ALL), "data", allow_duplicate=True),
    Input(estimate_window.SAVE_ID, "n_clicks"),
    State(estimate_window.NUMBER_ID, "data"),
    State(estimate_window.PERSON_ID, "value"),
    State(estimate_window.ACCOUNT_ID, "value"),
    State(estimate_window.FIRST_DAY_ID, "value"),
    State(estimate_window.LAST_DAY_ID, "value"),
    State(estimate_window.AMOUNT_ID, "value"),
    State(estimate_window.CURRENCY_ID, "value"),
    State(estimate_window.FOR_ID, "value"),
    State(frame.part_id(frame.TURN_TYPE, ALL), "data"),
    State(frame.part_id(frame.PLACE_TYPE, ALL), "data-visual"),
    prevent_initial_call=True,
)
def save_estimate(
    clicks: int | None,
    number: int | None,
    person_id: str | None,
    account_name: str | None,
    first_day: str | None,
    last_day: str | None,
    amount: str | None,
    currency: str | None,
    whom: str | list[str] | None,
    turns: list[int | None],
    visual_keys: list[str],
) -> tuple:
    """Store what was typed, close the window and draw the charts again.

    Args:
        clicks: The clicks of Save.
        number: The estimate to change, or None for a new one.
        person_id: Who paid.
        account_name: What they call the account.
        first_day: The text of the box "From".
        last_day: The text of the box "Until".
        amount: The text of the amount.
        currency: The text of the currency.
        whom: The answer of the menu or the tick boxes.
        turns: The turn of each chart on the page.
        visual_keys: Which chart stands in each place.

    Returns:
        Whether the window stays open, the problem if there is one, and the new turns.
    """
    if not clicks:
        raise PreventUpdate
    unchanged = [dash.no_update] * len(turns)
    with open_connection() as connection:
        household = people.read_household(connection)
        try:
            typed = outside_estimates.Typed(
                person_id=person_id,
                account_name=account_name or "",
                first_day=typed_dates.read_typed_date(first_day),
                last_day=typed_dates.read_typed_date(last_day),
                amount_cents=_typed_cents(amount),
                currency=(currency or "").strip().upper(),
                for_people=people_choice.chosen_people(household, whom),
            )
            outside_estimates.save(connection, typed, datetime.date.today(), number)
        except ValueError as refusal:
            return True, error_alert(str(refusal)), unchanged
        except sqlite3.Error:
            return True, error_alert(estimate_window.NOT_SAVED_MESSAGE), unchanged
    return False, None, _next_turns(turns, visual_keys)


def _typed_cents(text: str | None) -> int:
    """Read the amount box.

    Raises:
        ValueError: With a sentence for the screen, if it holds no amount.
    """
    try:
        return money.parse_typed_cents(text or "")
    except money.MisplacedCommaError, money.AmountTooLargeError:
        # These two say themselves what to do.
        raise
    except ValueError:
        raise ValueError(outside_estimates.AMOUNT_MESSAGE) from None


@dash.callback(
    Output(estimate_window.CONTENT_ID, "children", allow_duplicate=True),
    Output(estimate_window.PROBLEM_ID, "children", allow_duplicate=True),
    Output(frame.part_id(frame.TURN_TYPE, ALL), "data", allow_duplicate=True),
    Input({"type": estimate_window.REMOVE_TYPE, "estimate": ALL}, "n_clicks"),
    State(frame.part_id(frame.TURN_TYPE, ALL), "data"),
    State(frame.part_id(frame.PLACE_TYPE, ALL), "data-visual"),
    prevent_initial_call=True,
)
def remove_estimate(
    _clicks: list[int | None], turns: list[int | None], visual_keys: list[str]
) -> tuple:
    """Remove an estimate and show the ones that are left.

    Args:
        _clicks: The clicks of every "Remove".
        turns: The turn of each chart on the page.
        visual_keys: Which chart stands in each place.

    Returns:
        The list, the problem if there is one, and the new turns.
    """
    number = _pressed()["estimate"]
    with open_connection() as connection:
        try:
            outside_estimates.remove(connection, number)
        except sqlite3.Error:
            problem = error_alert(estimate_window.NOT_SAVED_MESSAGE)
            return dash.no_update, problem, [dash.no_update] * len(turns)
        return _list(connection), None, _next_turns(turns, visual_keys)
