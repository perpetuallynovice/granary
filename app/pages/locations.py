"""The Places & flights page: places, stays, flights, and Map settings.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* reads inputs, calls one `finance/` function, and hands the result
to a display piece. The logic lives in `finance/places.py`, and the lookup of
a place name lives in `finance/geocoding.py`.

The only callbacks that contact an outside service are the Search button's
and the two airport Look up buttons'. Each has `prevent_initial_call=True`, so
nothing is looked up when the page opens, and each sends only what was typed
(a place name, or an airport code with the word "airport").
"""

import sqlite3

import dash
from dash import html

from app.components import (
    flights_view as fview,
)
from app.components import locations_view as view
from app.components import (
    page_heading,
    people_choice,
    people_names,
)
from app.components.filter_bar import SETTINGS_ID, filters_from_settings
from app.components.grid import edited_value, follow_rows
from app.components.messages import error_alert, success_alert, warning_alert
from app.database import open_connection, read_household
from finance import (
    flights,
    geocoding,
    linking,
    map_corrections,
    people,
    places,
    queries,
    search,
)

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/locations",
    name="Places & flights",
    order=6,
    menu_tab="/transactions",
    menu_label="Places & flights",
    menu_icon="places",
)


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The message area and the Places and Stays sections. The
        grids start with every stored place and stay, whatever the dates.
    """
    with open_connection() as connection:
        places_list = places.list_places(connection)
        stays_list = places.list_stays(connection)
        categories = queries.list_map_categories(connection)
        household = people.read_household(connection)

    places_section = view.build_places_section(places_list)
    stays_section = view.build_stays_section(places_list, household)
    _fill_grid(places_section, view.PLACES_GRID_ID, view.place_rows(places_list))
    _fill_grid(stays_section, view.STAYS_GRID_ID, view.stay_rows(stays_list, household))
    return html.Div(
        [
            page_heading.heading("Places & flights"),
            page_heading.card(
                html.Div(id=view.MESSAGE_ID),
                places_section,
            ),
            page_heading.card(stays_section),
            page_heading.card(fview.build_flights_section(household)),
            page_heading.card(view.build_map_counts_section(categories)),
        ]
    )


follow_rows(fview.FLIGHTS_GRID_ID)


def _fill_grid(section: html.Div, grid_id: str, rows: list[dict]) -> None:
    """Put starting rows into the grid with this id inside a section.

    Args:
        section: A section built by `locations_view`.
        grid_id: The grid's component ID.
        rows: The rows to show.
    """
    for component in section.children:
        if getattr(component, "id", None) == grid_id:
            component.rowData = rows


def _refresh_outputs() -> list[dash.Output]:
    """List everything a change to places or stays must redraw.

    Returns:
        Outputs for both grids' rows and columns and the two place
        drop-downs. `allow_duplicate` lets several callbacks share them.
    """
    ids_and_properties = [
        (view.MESSAGE_ID, "children"),
        (view.PLACES_GRID_ID, "rowData"),
        (view.PLACES_GRID_ID, "columnDefs"),
        (view.STAYS_GRID_ID, "rowData"),
        (view.STAYS_GRID_ID, "columnDefs"),
        (view.PLACE_PARENT_ID, "options"),
        (view.STAY_PLACE_ID, "options"),
    ]
    return [
        dash.Output(component_id, prop, allow_duplicate=True)
        for component_id, prop in ids_and_properties
    ]


def _refreshed(connection: sqlite3.Connection, message: object) -> tuple:
    """Read places and stays again and package them for `_refresh_outputs`.

    Args:
        connection: The callback's open connection.
        message: The message component to show (or an empty string).

    Returns:
        The message, then the values for the other outputs, in order.
    """
    places_list = places.list_places(connection)
    stays_list = places.list_stays(connection)
    place_names = view.place_names(places_list)
    household = people.read_household(connection)
    return (
        message,
        view.place_rows(places_list),
        view.places_grid_columns(places_list),
        view.stay_rows(stays_list, household),
        view.stays_grid_columns(places_list, household),
        view.select_options(view.parent_choices(places_list)),
        view.select_options(place_names),
    )


def _parent_id(connection: sqlite3.Connection, parent_name: str | None) -> int | None:
    """Find the id of a parent drop-down choice.

    Args:
        connection: The callback's open connection.
        parent_name: A place name, "(none)", or empty.

    Returns:
        The place id, or None for no parent.
    """
    if not parent_name or parent_name == view.NO_PARENT_LABEL:
        return None
    return places.find_place_id(connection, parent_name)


def _place_id_or_refuse(connection: sqlite3.Connection, name: str | None) -> int:
    """Find the id of a chosen place name.

    Args:
        connection: The callback's open connection.
        name: The place name chosen in a drop-down.

    Returns:
        The place id.

    Raises:
        places.PlaceError: If nothing is chosen or the place is gone.
    """
    place_id = places.find_place_id(connection, name) if name else None
    if place_id is None:
        raise places.PlaceError("Choose a place.")
    return place_id


@dash.callback(
    dash.Output(view.PLACE_MATCHES_ID, "options"),
    dash.Output(view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(view.PLACE_SEARCH_ID, "n_clicks"),
    dash.State(view.PLACE_NAME_ID, "value"),
    prevent_initial_call=True,
)
def search_for_place(n_clicks: int | None, name: str | None) -> tuple:
    """Look the typed name up, only when Search is pressed.

    Args:
        n_clicks: How many times Search was clicked (unused).
        name: The text in the name box. It is the only thing sent out.

    Returns:
        The matches drop-down's options and a message.
    """
    if not name or not name.strip():
        return [], error_alert(view.TYPE_A_NAME_MESSAGE)
    try:
        matches = geocoding.search_places(name.strip())
    except geocoding.LookupUnavailable as error:
        return dash.no_update, error_alert(str(error))
    if not matches:
        return [], error_alert(view.NO_MATCHES_MESSAGE)
    return view.match_options(matches), ""


@dash.callback(
    dash.Output(view.PLACE_NAME_ID, "value"),
    dash.Output(view.PLACE_LATITUDE_ID, "value"),
    dash.Output(view.PLACE_LONGITUDE_ID, "value"),
    dash.Input(view.PLACE_MATCHES_ID, "value"),
    prevent_initial_call=True,
)
def fill_from_match(value: str | None) -> tuple:
    """Copy the picked match's name and coordinates into the boxes.

    Args:
        value: The matches drop-down's value.

    Returns:
        The name, latitude, and longitude (unchanged if nothing is picked).
    """
    match = view.read_match(value)
    if match is None:
        return dash.no_update, dash.no_update, dash.no_update
    return match


@dash.callback(
    *_refresh_outputs(),
    dash.Output(view.PLACE_NAME_ID, "value", allow_duplicate=True),
    dash.Input(view.PLACE_ADD_ID, "n_clicks"),
    dash.State(view.PLACE_NAME_ID, "value"),
    dash.State(view.PLACE_LATITUDE_ID, "value"),
    dash.State(view.PLACE_LONGITUDE_ID, "value"),
    dash.State(view.PLACE_PARENT_ID, "value"),
    prevent_initial_call=True,
)
def add_place_from_form(
    n_clicks: int | None,
    name: str | None,
    latitude: str | None,
    longitude: str | None,
    parent_name: str | None,
) -> tuple:
    """Add the place typed in the form.

    Args:
        n_clicks: How many times Add place was clicked (unused).
        name: The place name.
        latitude: The latitude text.
        longitude: The longitude text.
        parent_name: "(none)" or a top-level place's name.

    Returns:
        The refresh values, then the name box's new value (cleared after a
        good add).
    """
    nothing = (dash.no_update,) * 7
    with open_connection() as connection:
        try:
            places.add_place(
                connection,
                name or "",
                view.parse_coordinate(latitude, "latitude"),
                view.parse_coordinate(longitude, "longitude"),
                _parent_id(connection, parent_name),
            )
        except (places.PlaceError, ValueError) as error:
            return (error_alert(str(error)), *nothing[1:], dash.no_update)
        return (*_refreshed(connection, success_alert(view.PLACE_ADDED_MESSAGE)), "")


@dash.callback(
    *_refresh_outputs(),
    dash.Input(view.PLACES_GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def save_place_edit(changes: list[dict] | None) -> tuple:
    """Save each edited place cell, then show the stored places again.

    Reloading after a refusal puts the old value back in the cell.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        The refresh values.
    """
    if not changes:
        return (dash.no_update,) * 7
    message = ""
    with open_connection() as connection:
        try:
            for change in changes:
                data = change["data"]
                places.update_place(
                    connection,
                    data["place_id"],
                    data["name"],
                    view.parse_coordinate(data["latitude"], "latitude"),
                    view.parse_coordinate(data["longitude"], "longitude"),
                    _parent_id(connection, data["parent_name"]),
                )
        except (places.PlaceError, ValueError) as error:
            message = error_alert(str(error))
        return _refreshed(connection, message)


@dash.callback(
    *_refresh_outputs(),
    dash.Input(view.PLACE_DELETE_ID, "n_clicks"),
    dash.State(view.PLACES_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def delete_selected_place(
    n_clicks: int | None, selected_rows: list[dict] | None
) -> tuple:
    """Delete the selected place, unless something still uses it.

    Args:
        n_clicks: How many times Delete place was clicked (unused).
        selected_rows: The grid's selected rows (at most one).

    Returns:
        The refresh values. A refusal shows the message naming what uses it.
    """
    if not selected_rows:
        return (error_alert(view.SELECT_A_PLACE_MESSAGE), *(dash.no_update,) * 6)
    with open_connection() as connection:
        try:
            places.delete_place(connection, selected_rows[0]["place_id"])
        except places.PlaceError as error:
            return _refreshed(connection, error_alert(str(error)))
        return _refreshed(connection, success_alert(view.PLACE_DELETED_MESSAGE))


def _stay_message(result: places.SaveResult, good_text: str) -> object:
    """Pick the message for a saved stay: a warning when it overlaps.

    Args:
        result: What `add_stay` or `update_stay` returned.
        good_text: The text for a save with no warning.

    Returns:
        A warning alert (the stay is still saved) or a success alert.
    """
    if result.warning:
        return warning_alert(result.warning)
    return success_alert(good_text)


@dash.callback(
    *_refresh_outputs(),
    dash.Input(view.STAY_ADD_ID, "n_clicks"),
    dash.State(view.STAY_PLACE_ID, "value"),
    dash.State(view.STAY_PERSON_ID, "value"),
    dash.State(view.STAY_START_ID, "value"),
    dash.State(view.STAY_END_ID, "value"),
    prevent_initial_call=True,
)
def add_stay_from_form(
    n_clicks: int | None,
    place_name: str | None,
    person: str | list[str] | None,
    start_text: str | None,
    end_text: str | None,
) -> tuple:
    """Add the stay typed in the form.

    Args:
        n_clicks: How many times Add stay was clicked (unused).
        place_name: The chosen place's name.
        person: What was chosen in the menu, or the ticked people.
        start_text: The picked start date (`YYYY-MM-DD`).
        end_text: The picked end date, or empty.

    Returns:
        The refresh values.
    """
    with open_connection() as connection:
        try:
            result = places.add_stay(
                connection,
                _place_id_or_refuse(connection, place_name),
                None,
                view.parse_date(start_text, "start"),
                view.parse_optional_date(end_text),
                person_ids=people_choice.chosen_people(
                    people.read_household(connection), person
                ),
            )
        except (places.PlaceError, ValueError) as error:
            return (error_alert(str(error)), *(dash.no_update,) * 6)
        return _refreshed(connection, _stay_message(result, view.STAY_ADDED_MESSAGE))


@dash.callback(
    *_refresh_outputs(),
    dash.Input(view.STAYS_GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def save_stay_edit(changes: list[dict] | None) -> tuple:
    """Save each edited stay cell, then show the stored stays again.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        The refresh values.
    """
    if not changes:
        return (dash.no_update,) * 7
    message = ""
    with open_connection() as connection:
        try:
            for change in changes:
                is_who = change["colId"] == view.STAY_PEOPLE_FIELD
                message = _save_one_stay(connection, change["data"], is_who)
        except (places.PlaceError, ValueError) as error:
            message = error_alert(str(error))
        return _refreshed(connection, message)


def _save_one_stay(
    connection: sqlite3.Connection, data: dict, is_who_edited: bool
) -> object:
    """Save one edited stay row.

    Args:
        connection: The callback's open connection.
        data: The grid row after the edit.
        is_who_edited: True when the edited cell says who it was. For any other cell
            the stored people are kept, because another window may have changed them
            since this row was drawn.

    Returns:
        The message to show (a warning on overlap, else empty).

    Raises:
        places.PlaceError: If the stay is refused.
        ValueError: If a date is not typed as `YYYY-MM-DD`.
    """
    result = places.update_stay(
        connection,
        data["stay_id"],
        _place_id_or_refuse(connection, data["place_name"]),
        data["person"] if is_who_edited else None,
        view.parse_date(data["start_date"], "start"),
        view.parse_optional_date(data["end_date"]),
    )
    return warning_alert(result.warning) if result.warning else ""


@dash.callback(
    *_refresh_outputs(),
    dash.Input(view.STAY_DELETE_ID, "n_clicks"),
    dash.State(view.STAYS_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def delete_selected_stay(
    n_clicks: int | None, selected_rows: list[dict] | None
) -> tuple:
    """Delete the selected stay. Its rows go back to no place.

    Args:
        n_clicks: How many times Delete stay was clicked (unused).
        selected_rows: The grid's selected rows (at most one).

    Returns:
        The refresh values.
    """
    if not selected_rows:
        return (error_alert(view.SELECT_A_STAY_MESSAGE), *(dash.no_update,) * 6)
    with open_connection() as connection:
        places.delete_stay(connection, selected_rows[0]["stay_id"])
        return _refreshed(connection, success_alert(view.STAY_DELETED_MESSAGE))


@dash.callback(
    dash.Output(view.STAY_PEOPLE.area_id, "children"),
    dash.Input(view.STAYS_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def show_stay_people(
    selected_rows: list[dict] | None,
) -> list:
    """Show the tick boxes for the people of the selected stay.

    Args:
        selected_rows: The grid's selected rows (at most one).

    Returns:
        The boxes, or nothing when no row is selected.
    """
    wanted = selected_rows[0]["stay_id"] if selected_rows else None
    with open_connection() as connection:
        household = people.read_household(connection)
        for stay in places.list_stays(connection):
            if stay["stay_id"] == wanted:
                chosen = household.members[stay["person"]]
                return view.STAY_PEOPLE.build(household, wanted, chosen)
    return []


@dash.callback(
    dash.Output(view.STAY_PEOPLE.area_id, "children", allow_duplicate=True),
    dash.Input(view.STAYS_GRID_ID, "rowData"),
    dash.State(view.STAYS_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def drop_stay_people(
    rows: list[dict] | None, selected_rows: list[dict] | None
) -> object:
    """Take the tick boxes away when their stay is not in the table any more.

    The grid goes on naming a deleted row as the selected one. For a row that is still
    there the boxes stay as they are, because somebody may be ticking.

    Args:
        rows: The table's new rows.
        selected_rows: The grid's selected rows (at most one).

    Returns:
        Nothing to show, or no change.
    """
    there = {row["stay_id"] for row in rows or []}
    if selected_rows and selected_rows[0]["stay_id"] in there:
        return dash.no_update
    return []


@dash.callback(
    *_refresh_outputs(),
    dash.Input(view.STAY_PEOPLE.save_id, "n_clicks"),
    dash.State(view.STAY_PEOPLE.row_id, "value"),
    dash.State(view.STAY_PEOPLE.choice_id, "value"),
    prevent_initial_call=True,
)
def save_stay_people(
    clicks: int | None, stay_id: str | None, ticked: list[str] | None
) -> tuple:
    """Save who was there, for the stay whose boxes are shown.

    Args:
        clicks: The button's click count; empty when it was only just drawn.
        stay_id: The stay, from the hidden box.
        ticked: The ids of the ticked people.

    Returns:
        The refresh values.
    """
    if not clicks:
        return (dash.no_update,) * 7
    with open_connection() as connection:
        try:
            result = places.change_stay_people(connection, int(stay_id), ticked or [])
        except places.PlaceError as error:
            return (error_alert(str(error)), *(dash.no_update,) * 6)
        return _refreshed(connection, _stay_message(result, view.PEOPLE_SAVED_MESSAGE))


def _store_map_modes(connection: sqlite3.Connection, changes: list[dict]) -> None:
    """Store each changed category's Map treatment.

    Args:
        connection: The callback's open connection.
        changes: The grid's list of cell changes. Each has the new drop-down
            label and the row's data (with its `category`).

    Raises:
        MapCorrectionError: If a label is not one of the known treatments, or
            the save is refused. Changes before the bad one stay saved.
    """
    for change in changes:
        map_mode = view.map_mode_from_label(edited_value(change))
        if map_mode is None:
            raise map_corrections.MapCorrectionError(view.MAP_MODE_UNKNOWN_MESSAGE)
        map_corrections.set_category_map_mode(
            connection, change["data"]["category"], map_mode
        )


@dash.callback(
    dash.Output(view.MAP_CATEGORIES_GRID_ID, "rowData"),
    dash.Output(view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(view.MAP_CATEGORIES_GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def save_map_mode(changes: list[dict] | None) -> tuple:
    """Save a category's Map treatment as soon as its drop-down changes.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        The stored categories again (so a refusal puts the old value back)
        and a message.
    """
    if not changes:
        return dash.no_update, dash.no_update
    message = success_alert(view.MAP_MODE_SAVED_MESSAGE)
    with open_connection() as connection:
        try:
            _store_map_modes(connection, changes)
        except map_corrections.MapCorrectionError as error:
            message = error_alert(str(error))
        categories = queries.list_map_categories(connection)
    return view.map_category_rows(categories), message


# ---------------------------------------------------------------------------
# Flights
# ---------------------------------------------------------------------------


def _currency_of(settings: dict | None) -> str:
    """Read the reporting currency from the filter Store's data."""
    return filters_from_settings(settings, read_household()).currency


def _flight_grid_rows(connection: sqlite3.Connection, currency: str) -> list[dict]:
    """Read every flight, with its worked-out cost, as grid rows.

    Args:
        connection: The callback's open connection.
        currency: The reporting currency.

    Returns:
        Rows for the Flights grid (all flights, whatever the filters).
    """
    return fview.flight_rows(
        flights.list_flights(connection),
        queries.get_all_flights(connection, currency),
        currency,
        people.read_household(connection),
    )


@dash.callback(
    dash.Output(fview.FLIGHTS_GRID_ID, "rowData"),
    dash.Input(SETTINGS_ID, "data"),
)
def fill_flights_grid(settings: dict | None) -> list[dict]:
    """Show every stored flight when the page opens or the currency changes.

    Args:
        settings: The filter Store's data (only its currency is used).

    Returns:
        The Flights grid's rows.
    """
    with open_connection() as connection:
        return _flight_grid_rows(connection, _currency_of(settings))


@dash.callback(
    dash.Output(fview.FLIGHT_RETURN_COLUMN_ID, "style"),
    dash.Input(fview.FLIGHT_KIND_ID, "value"),
    prevent_initial_call=True,
)
def show_return_date(kind: str | None) -> dict:
    """Show the return-date box only for a round trip.

    Args:
        kind: `one_way` or `round_trip`.

    Returns:
        The column's style.
    """
    return {"display": "block" if kind == flights.ROUND_TRIP else "none"}


def _airport_outputs(side: str, allow_duplicate: bool = False) -> list[dash.Output]:
    """List the outputs an airport callback fills.

    Args:
        side: `origin` or `destination`.
        allow_duplicate: True for the second callback that writes these parts.
            Dash names a callback after its outputs, so without this the second
            one silently takes the place of the first.

    Returns:
        Outputs for name, latitude, longitude, the info line, and the hidden
        record of what the app wrote.
    """
    parts = [
        ("name", "value"),
        ("latitude", "value"),
        ("longitude", "value"),
        ("info", "children"),
        ("filled", "children"),
    ]
    return [
        dash.Output(fview.airport_id(side, part), prop, allow_duplicate=allow_duplicate)
        for part, prop in parts
    ]


def _airport_box_states(side: str) -> list[dash.State]:
    """List what a typed code needs to know: the boxes and what the app wrote.

    Args:
        side: `origin` or `destination`.

    Returns:
        States for name, latitude, longitude, and the hidden record.
    """
    boxes = [
        dash.State(fview.airport_id(side, part), "value")
        for part in ("name", "latitude", "longitude")
    ]
    return [*boxes, dash.State(fview.airport_id(side, "filled"), "children")]


def _lock_while_looking_up(side: str) -> list[tuple]:
    """Keep the code box and its Look up button locked until the answer is in.

    Without this, a slow answer can arrive after the code was changed, and one
    airport's position would be saved under another airport's code. The button is
    locked too, because a second click would unlock the box when the first
    request ended, with the second still on its way.

    Args:
        side: `origin` or `destination`.

    Returns:
        Dash's `running` list: for each part, what to set, its value while the
        callback runs, and its value afterwards.
    """
    return [
        (dash.Output(fview.airport_id(side, part), "disabled"), True, False)
        for part in ("code", "lookup")
    ]


def _stored_airport_values(
    code: str | None, boxes: list[str | None], filled: list[str] | None
) -> tuple:
    """Show a stored airport with no lookup (the database only).

    For a code that is not stored, typed details stay. A box that still holds
    what the app wrote is emptied, or Add flight would store one airport's
    position under another airport's code.

    Args:
        code: The code box's text.
        boxes: What the name, latitude and longitude boxes hold now.
        filled: What the app last wrote into those three boxes, if anything.

    Returns:
        Name, latitude, longitude, the info line, and what was written.
    """
    with open_connection() as connection:
        airport = flights.get_airport(connection, code or "")
    name, latitude, longitude, info = fview.stored_airport_values(airport)
    if airport is not None:
        return name, latitude, longitude, info, [name, latitude, longitude]
    written = filled or [None, None, None]
    emptied = [
        "" if box == was_written else dash.no_update
        for box, was_written in zip(boxes, written, strict=True)
    ]
    return (*emptied, info, ["", "", ""])


@dash.callback(
    *_airport_outputs("origin"),
    dash.Input(fview.airport_id("origin", "code"), "value"),
    *_airport_box_states("origin"),
    prevent_initial_call=True,
)
def show_stored_origin(
    code: str | None,
    name: str | None,
    latitude: str | None,
    longitude: str | None,
    filled: list[str] | None,
) -> tuple:
    """Show the departure airport as soon as a stored code is typed.

    Args:
        code: The code box's text.
        name: The name box.
        latitude: The latitude box.
        longitude: The longitude box.
        filled: What the app last wrote into those three boxes.

    Returns:
        Name, latitude, longitude, the info line, and what was written.
    """
    return _stored_airport_values(code, [name, latitude, longitude], filled)


@dash.callback(
    *_airport_outputs("destination"),
    dash.Input(fview.airport_id("destination", "code"), "value"),
    *_airport_box_states("destination"),
    prevent_initial_call=True,
)
def show_stored_destination(
    code: str | None,
    name: str | None,
    latitude: str | None,
    longitude: str | None,
    filled: list[str] | None,
) -> tuple:
    """Show the arrival airport as soon as a stored code is typed.

    Args:
        code: The code box's text.
        name: The name box.
        latitude: The latitude box.
        longitude: The longitude box.
        filled: What the app last wrote into those three boxes.

    Returns:
        Name, latitude, longitude, the info line, and what was written.
    """
    return _stored_airport_values(code, [name, latitude, longitude], filled)


@dash.callback(
    *_airport_outputs("origin", allow_duplicate=True),
    dash.Input(fview.airport_id("origin", "lookup"), "n_clicks"),
    dash.State(fview.airport_id("origin", "code"), "value"),
    running=_lock_while_looking_up("origin"),
    prevent_initial_call=True,
)
def look_up_origin(n_clicks: int | None, code: str | None) -> tuple:
    """Look the departure code up, only when its Look up button is pressed.

    Args:
        n_clicks: How many times Look up was clicked (unused).
        code: The code box's text. With the word "airport" it is the only
            thing sent out.

    Returns:
        Name, latitude, longitude, the info line, and what was written.
    """
    return _airport_lookup_values(code, geocoding.search_airport)


@dash.callback(
    *_airport_outputs("destination", allow_duplicate=True),
    dash.Input(fview.airport_id("destination", "lookup"), "n_clicks"),
    dash.State(fview.airport_id("destination", "code"), "value"),
    running=_lock_while_looking_up("destination"),
    prevent_initial_call=True,
)
def look_up_destination(n_clicks: int | None, code: str | None) -> tuple:
    """Look the arrival code up, only when its Look up button is pressed.

    Args:
        n_clicks: How many times Look up was clicked (unused).
        code: The code box's text. With the word "airport" it is the only
            thing sent out.

    Returns:
        Name, latitude, longitude, the info line, and what was written.
    """
    return _airport_lookup_values(code, geocoding.search_airport)


def _airport_lookup_values(code: str | None, search_function: object) -> tuple:
    """Run an airport lookup and package the answer for the boxes.

    Args:
        code: The code box's text.
        search_function: `geocoding.search_airport` (passed in by the Look up
            callbacks, so only a button press ever reaches it).

    Returns:
        Name, latitude, longitude, the info line, and what was written. The
        boxes are left as they are when there is no match or the service is
        unavailable.
    """
    values, info = fview.look_up_airport(code, search_function)
    if values is None:
        keep = dash.no_update
        return keep, keep, keep, info, keep
    return (*values, info, list(values))


def _save_typed_airports(connection: sqlite3.Connection, *blocks: tuple) -> None:
    """Store any airport whose name and coordinates were typed or looked up.

    Args:
        connection: The callback's open connection.
        *blocks: `(code, name, latitude, longitude)` box values per airport.

    Raises:
        ValueError: If a block is half filled in or has a bad coordinate.
    """
    for code, name, latitude, longitude in blocks:
        typed = fview.airport_from_boxes(code, name, latitude, longitude)
        if typed is not None:
            flights.save_airport(connection, *typed)


@dash.callback(
    dash.Output(fview.FLIGHT_MESSAGE_ID, "children"),
    dash.Output(fview.FLIGHTS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(fview.FLIGHT_ADD_ID, "n_clicks"),
    dash.State(fview.airport_id("origin", "code"), "value"),
    dash.State(fview.airport_id("origin", "name"), "value"),
    dash.State(fview.airport_id("origin", "latitude"), "value"),
    dash.State(fview.airport_id("origin", "longitude"), "value"),
    dash.State(fview.airport_id("destination", "code"), "value"),
    dash.State(fview.airport_id("destination", "name"), "value"),
    dash.State(fview.airport_id("destination", "latitude"), "value"),
    dash.State(fview.airport_id("destination", "longitude"), "value"),
    dash.State(fview.FLIGHT_KIND_ID, "value"),
    dash.State(fview.FLIGHT_DEPART_ID, "value"),
    dash.State(fview.FLIGHT_RETURN_ID, "value"),
    dash.State(fview.FLIGHT_TRAVELERS_ID, "value"),
    dash.State(fview.FLIGHT_COST_ID, "value"),
    dash.State(fview.FLIGHT_COST_CURRENCY_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def add_flight_from_form(
    n_clicks: int | None,
    origin_code: str | None,
    origin_name: str | None,
    origin_lat: str | None,
    origin_lon: str | None,
    destination_code: str | None,
    destination_name: str | None,
    destination_lat: str | None,
    destination_lon: str | None,
    kind: str | None,
    depart_text: str | None,
    return_text: str | None,
    travelers: str | list[str] | None,
    cost_text: str | None,
    cost_currency: str | None,
    settings: dict | None,
) -> tuple:
    """Add the flight typed in the form (and store its airports first).

    Args:
        n_clicks: How many times Add flight was clicked (unused).
        origin_code: The departure airport code.
        origin_name: Its name.
        origin_lat: Its latitude text.
        origin_lon: Its longitude text.
        destination_code: The arrival airport code.
        destination_name: Its name.
        destination_lat: Its latitude text.
        destination_lon: Its longitude text.
        kind: `one_way` or `round_trip`.
        depart_text: The picked departure date.
        return_text: The picked return date (round trips only).
        travelers: What was chosen in the menu, or the ticked people.
        cost_text: The optional manual cost, such as `840.00`.
        cost_currency: The manual cost's currency.
        settings: The filter Store's data (for the reporting currency).

    Returns:
        A message and the Flights grid's rows.
    """
    with open_connection() as connection:
        try:
            _save_typed_airports(
                connection,
                (origin_code, origin_name, origin_lat, origin_lon),
                (destination_code, destination_name, destination_lat, destination_lon),
            )
            cost_cents, currency = fview.parse_manual_cost(cost_text, cost_currency)
            flights.add_flight(
                connection,
                origin_code or "",
                destination_code or "",
                kind or "",
                view.parse_date(depart_text, "departure"),
                fview.parse_optional_return_date(return_text),
                manual_cost_cents=cost_cents,
                manual_cost_currency=currency,
                person_ids=people_choice.chosen_people(
                    people.read_household(connection), travelers
                ),
            )
        except ValueError as error:
            return error_alert(str(error)), dash.no_update
        rows = _flight_grid_rows(connection, _currency_of(settings))
    return success_alert(fview.FLIGHT_ADDED_MESSAGE), rows


def _save_one_flight(
    connection: sqlite3.Connection, data: dict, is_who_edited: bool
) -> None:
    """Save one edited flight row.

    Args:
        connection: The callback's open connection.
        data: The grid row after the edit.
        is_who_edited: True when the edited cell says who flew. For any other cell the
            stored people are kept.

    Raises:
        ValueError: If a field is refused (`FlightError` is a `ValueError`).
    """
    cost_cents, currency = fview.parse_manual_cost(
        data["manual_cost_text"], data["manual_cost_currency"]
    )
    travelers = None
    if is_who_edited:
        household = people.read_household(connection)
        label = data["travelers_label"]
        travelers = people_names.traveler_from_label(household, label) or ""
    flights.update_flight(
        connection,
        data["flight_id"],
        data["origin_code"],
        data["destination_code"],
        fview.kind_from_label(data["kind_label"]) or "",
        view.parse_date(data["depart_date"], "departure"),
        fview.parse_optional_return_date(data["return_date"]),
        travelers,
        cost_cents,
        currency,
    )


@dash.callback(
    dash.Output(fview.FLIGHT_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(fview.FLIGHTS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(fview.FLIGHTS_GRID_ID, "cellValueChanged"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def save_flight_edit(changes: list[dict] | None, settings: dict | None) -> tuple:
    """Save each edited flight cell, then show the stored flights again.

    Reloading after a refusal puts the old value back in the cell.

    Args:
        changes: The grid's list of cell changes.
        settings: The filter Store's data.

    Returns:
        A message and the Flights grid's rows.
    """
    if not changes:
        return dash.no_update, dash.no_update
    message = ""
    with open_connection() as connection:
        try:
            for change in changes:
                is_who = change["colId"] == fview.FLIGHT_PEOPLE_FIELD
                _save_one_flight(connection, change["data"], is_who)
        except ValueError as error:
            message = error_alert(str(error))
        rows = _flight_grid_rows(connection, _currency_of(settings))
    return message, rows


@dash.callback(
    dash.Output(fview.FLIGHT_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(fview.FLIGHTS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(fview.FLIGHT_DELETE_ID, "n_clicks"),
    dash.State(fview.FLIGHTS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def delete_selected_flight(
    n_clicks: int | None, selected_rows: list[dict] | None, settings: dict | None
) -> tuple:
    """Delete the selected flight. Its ticket rows return to the bubbles.

    Args:
        n_clicks: How many times Delete flight was clicked (unused).
        selected_rows: The Flights grid's selected rows (at most one).
        settings: The filter Store's data.

    Returns:
        A message and the Flights grid's rows.
    """
    if not selected_rows:
        return error_alert(fview.SELECT_A_FLIGHT_MESSAGE), dash.no_update
    with open_connection() as connection:
        try:
            flights.delete_flight(connection, selected_rows[0]["flight_id"])
        except flights.FlightError as error:
            return error_alert(str(error)), dash.no_update
        rows = _flight_grid_rows(connection, _currency_of(settings))
    return success_alert(fview.FLIGHT_DELETED_MESSAGE), rows


# --- The Tickets window ------------------------------------------------------


@dash.callback(
    dash.Output(fview.FLIGHT_PEOPLE.area_id, "children"),
    dash.Input(fview.FLIGHTS_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def show_flight_people(
    selected_rows: list[dict] | None,
) -> list:
    """Show the tick boxes for the people of the selected flight.

    Args:
        selected_rows: The grid's selected rows (at most one).

    Returns:
        The boxes, or nothing when no row is selected.
    """
    wanted = selected_rows[0]["flight_id"] if selected_rows else None
    with open_connection() as connection:
        household = people.read_household(connection)
        for flight in flights.list_flights(connection).to_dict("records"):
            if flight["flight_id"] == wanted:
                chosen = household.members[flight["travelers"]]
                return fview.FLIGHT_PEOPLE.build(household, wanted, chosen)
    return []


@dash.callback(
    dash.Output(fview.FLIGHT_PEOPLE.area_id, "children", allow_duplicate=True),
    dash.Input(fview.FLIGHTS_GRID_ID, "rowData"),
    dash.State(fview.FLIGHTS_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def drop_flight_people(
    rows: list[dict] | None, selected_rows: list[dict] | None
) -> object:
    """Take the tick boxes away when their flight is not in the table any more.

    The grid goes on naming a deleted row as the selected one. For a row that is still
    there the boxes stay as they are, because somebody may be ticking.

    Args:
        rows: The table's new rows.
        selected_rows: The grid's selected rows (at most one).

    Returns:
        Nothing to show, or no change.
    """
    there = {row["flight_id"] for row in rows or []}
    if selected_rows and selected_rows[0]["flight_id"] in there:
        return dash.no_update
    return []


@dash.callback(
    dash.Output(fview.FLIGHT_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(fview.FLIGHTS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(fview.FLIGHT_PEOPLE.save_id, "n_clicks"),
    dash.State(fview.FLIGHT_PEOPLE.row_id, "value"),
    dash.State(fview.FLIGHT_PEOPLE.choice_id, "value"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def save_flight_people(
    clicks: int | None,
    flight_id: str | None,
    ticked: list[str] | None,
    settings: dict | None,
) -> tuple:
    """Save who flew, for the flight whose boxes are shown.

    Args:
        clicks: The button's click count; empty when it was only just drawn.
        flight_id: The flight, from the hidden box.
        ticked: The ids of the ticked people.
        settings: The filter Store's data.

    Returns:
        A message and the Flights grid's rows.
    """
    if not clicks:
        return dash.no_update, dash.no_update
    with open_connection() as connection:
        try:
            flights.change_travelers(connection, int(flight_id), ticked or [])
        except flights.FlightError as error:
            return error_alert(str(error)), dash.no_update
        rows = _flight_grid_rows(connection, _currency_of(settings))
    return success_alert(view.PEOPLE_SAVED_MESSAGE), rows


def _tickets_state(
    flight_id: int, settings: dict | None, query: str | None
) -> tuple[list[dict], list[dict]]:
    """Read the linked rows and the search results for one flight.

    Args:
        flight_id: The flight.
        settings: The filter Store's data (for the reporting currency).
        query: What was typed in the window's search box.

    Returns:
        Rows for the linked-rows grid and for the results grid.
    """
    with open_connection() as connection:
        linked = flights.list_flight_rows(connection, flight_id, _currency_of(settings))
        found = search.search_flight_candidates(connection, flight_id, query or "")
    return fview.ticket_rows(linked), fview.result_rows(found)


@dash.callback(
    dash.Output(fview.TICKETS_WINDOW_ID, "is_open"),
    dash.Output(fview.TICKETS_TITLE_ID, "children"),
    dash.Output(fview.TICKETS_GRID_ID, "rowData"),
    dash.Output(fview.TICKETS_RESULTS_ID, "rowData"),
    dash.Output(fview.TICKETS_SEARCH_ID, "value"),
    dash.Output(fview.TICKETS_MESSAGE_ID, "children"),
    dash.Output(fview.FLIGHT_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(fview.FLIGHT_TICKETS_ID, "n_clicks"),
    dash.State(fview.FLIGHTS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def open_tickets_window(
    n_clicks: int | None, selected_rows: list[dict] | None, settings: dict | None
) -> tuple:
    """Open the Tickets window for the selected flight.

    Args:
        n_clicks: How many times Tickets was clicked (unused).
        selected_rows: The Flights grid's selected rows (at most one).
        settings: The filter Store's data.

    Returns:
        Whether the window is open, its title, both grids' rows, the cleared
        search box and message, and a page message for "no flight selected".
    """
    if not selected_rows:
        no_change = (dash.no_update,) * 6
        return (False, *no_change[1:], error_alert(fview.SELECT_A_FLIGHT_MESSAGE))
    flight = selected_rows[0]
    linked, results = _tickets_state(flight["flight_id"], settings, "")
    title = f"Tickets: {flight['origin_code']} to {flight['destination_code']}"
    return True, title, linked, results, "", "", ""


@dash.callback(
    dash.Output(fview.TICKETS_RESULTS_ID, "rowData", allow_duplicate=True),
    dash.Input(fview.TICKETS_SEARCH_ID, "value"),
    dash.State(fview.FLIGHTS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def search_tickets(
    text: str | None, selected_rows: list[dict] | None, settings: dict | None
) -> list:
    """Fill the results grid for what was typed.

    Args:
        text: The search box's text.
        selected_rows: The Flights grid's selected rows (names the flight).
        settings: The filter Store's data.

    Returns:
        The results grid's rows.
    """
    if not selected_rows:
        return dash.no_update
    return _tickets_state(selected_rows[0]["flight_id"], settings, text)[1]


def _after_ticket_change(
    flight_id: int, settings: dict | None, query: str | None, message: object
) -> tuple:
    """Package the refreshed Tickets window for the callbacks below.

    Args:
        flight_id: The flight.
        settings: The filter Store's data.
        query: The search box's text.
        message: The message to show.

    Returns:
        The linked rows, the results, and the message.
    """
    linked, results = _tickets_state(flight_id, settings, query)
    return linked, results, message


@dash.callback(
    dash.Output(fview.TICKETS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(fview.TICKETS_RESULTS_ID, "rowData", allow_duplicate=True),
    dash.Output(fview.TICKETS_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(fview.TICKETS_LINK_ID, "n_clicks"),
    dash.State(fview.TICKETS_RESULTS_ID, "selectedRows"),
    dash.State(fview.FLIGHTS_GRID_ID, "selectedRows"),
    dash.State(fview.TICKETS_SEARCH_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def link_selected_ticket(
    n_clicks: int | None,
    picked: list[dict] | None,
    selected_flights: list[dict] | None,
    query: str | None,
    settings: dict | None,
) -> tuple:
    """Link the picked row (or piece) to the flight.

    Args:
        n_clicks: How many times Link was clicked (unused).
        picked: The results grid's selected row.
        selected_flights: The Flights grid's selected rows (names the flight).
        query: The search box's text.
        settings: The filter Store's data.

    Returns:
        The linked rows, the results, and a message.
    """
    keep = (dash.no_update, dash.no_update)
    if not picked:
        return (*keep, error_alert(fview.SELECT_A_RESULT_MESSAGE))
    if picked[0].get("unavailable"):
        return (*keep, error_alert(fview.ALREADY_ON_A_FLIGHT_MESSAGE))
    flight_id = selected_flights[0]["flight_id"]
    target = linking.LinkTarget.from_key(picked[0]["row_key"])
    if target.kind not in (linking.KIND_ROW, linking.KIND_PIECE):
        return (*keep, error_alert(fview.NOT_A_ROW_MESSAGE))
    with open_connection() as connection:
        try:
            flights.link_ticket(
                connection, flight_id, target.transaction_id, target.split_id
            )
        except flights.FlightError as error:
            return (*keep, error_alert(str(error)))
    return _after_ticket_change(flight_id, settings, query, "")


@dash.callback(
    dash.Output(fview.TICKETS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(fview.TICKETS_RESULTS_ID, "rowData", allow_duplicate=True),
    dash.Output(fview.TICKETS_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(fview.TICKETS_REMOVE_ID, "n_clicks"),
    dash.State(fview.TICKETS_GRID_ID, "selectedRows"),
    dash.State(fview.FLIGHTS_GRID_ID, "selectedRows"),
    dash.State(fview.TICKETS_SEARCH_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def remove_selected_ticket(
    n_clicks: int | None,
    selected_tickets: list[dict] | None,
    selected_flights: list[dict] | None,
    query: str | None,
    settings: dict | None,
) -> tuple:
    """Take the selected linked row off the flight.

    Args:
        n_clicks: How many times Remove link was clicked (unused).
        selected_tickets: The linked-rows grid's selected row.
        selected_flights: The Flights grid's selected rows (names the flight).
        query: The search box's text.
        settings: The filter Store's data.

    Returns:
        The linked rows, the results, and a message.
    """
    keep = (dash.no_update, dash.no_update)
    if not selected_tickets:
        return (*keep, error_alert(fview.SELECT_A_TICKET_MESSAGE))
    ticket = selected_tickets[0]
    with open_connection() as connection:
        try:
            flights.unlink_ticket(
                connection, ticket["transaction_id"], ticket["split_id"]
            )
        except flights.FlightError as error:
            return (*keep, error_alert(str(error)))
    flight_id = selected_flights[0]["flight_id"]
    return _after_ticket_change(flight_id, settings, query, "")


@dash.callback(
    dash.Output(fview.TICKETS_WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(fview.FLIGHTS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(fview.TICKETS_CLOSE_ID, "n_clicks"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def close_tickets_window(n_clicks: int | None, settings: dict | None) -> tuple:
    """Close the Tickets window and refresh the flights' worked-out costs.

    Args:
        n_clicks: How many times Close was clicked (unused).
        settings: The filter Store's data.

    Returns:
        Whether the window is open (False) and the Flights grid's rows.
    """
    with open_connection() as connection:
        return False, _flight_grid_rows(connection, _currency_of(settings))
