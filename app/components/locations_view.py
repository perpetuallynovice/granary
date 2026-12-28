"""The Places & flights page's Places and Stays sections.

A *place* is a named spot with coordinates (see `finance/places.py`); a *stay*
says who was at a place between two dates. This file holds
everything about those two sections that is not a callback, so tests can reach
it without a browser: the IDs the callbacks use, the forms, the grid columns,
and the small functions that turn query results into grid rows and typed text
into numbers and dates.

It also holds the "What the Map counts" section: a grid of categories with a
drop-down saying how the Map treats each one. A later step adds the Flights
section.
"""

import datetime
import json
from collections.abc import Mapping

import dash_bootstrap_components as dbc
import pandas as pd
from dash import html

from app import theme
from app.components import date_box, grid, people_choice, people_names
from finance.geocoding import PlaceMatch
from finance.people import Household, can_compare_people, can_tick_people
from finance.typed_dates import TypedDateError, read_typed_date

NO_PARENT_LABEL = "(none)"

# Ids used by the callbacks.
MESSAGE_ID = "locations-message"
PLACE_NAME_ID = "place-name"
PLACE_SEARCH_ID = "place-search"
PLACE_MATCHES_ID = "place-matches"
PLACE_LATITUDE_ID = "place-latitude"
PLACE_LONGITUDE_ID = "place-longitude"
PLACE_PARENT_ID = "place-parent"
PLACE_ADD_ID = "place-add"
PLACES_GRID_ID = "places-grid"
PLACE_DELETE_ID = "place-delete"
STAY_PLACE_ID = "stay-place"
STAY_PERSON_ID = "stay-person"
# The column of the Stays table that says who it was.
STAY_PEOPLE_FIELD = "person"
STAY_PEOPLE = people_choice.RowBoxes("stay-people", "Who was there")
STAY_START_ID = "stay-start"
STAY_END_ID = "stay-end"
STAY_ADD_ID = "stay-add"
STAYS_GRID_ID = "stays-grid"
STAY_DELETE_ID = "stay-delete"

for box_id in (STAY_START_ID, STAY_END_ID):
    date_box.connect(box_id)

NO_PLACES_GRID_MESSAGE = "No places yet. Add one above."
NO_STAYS_GRID_MESSAGE = "No stays yet. Add one above."
NO_MATCHES_MESSAGE = "No match found. Type the coordinates by hand."
TYPE_A_NAME_MESSAGE = "Type a place name to search for."
SELECT_A_PLACE_MESSAGE = "Select a place first."
SELECT_A_STAY_MESSAGE = "Select a stay first."
PLACE_ADDED_MESSAGE = "Place added."
PLACE_DELETED_MESSAGE = "Place deleted."
PEOPLE_SAVED_MESSAGE = "People saved."
STAY_ADDED_MESSAGE = "Stay added."
STAY_DELETED_MESSAGE = "Stay deleted."
MATCH_PROMPT = "Matches appear here"

# "What the Map counts": the grid, its message, and the words on screen. The
# database stores `always`, `net_only`, and `never`; the drop-down offers "always"
# and "never", and `map_mode_from_label` turns one back. The Map no longer counts
# "net only" categories, so a stored one reads as "never". Nothing
# stored is changed by that.
MAP_CATEGORIES_GRID_ID = "map-categories-grid"
NO_MAP_CATEGORIES_MESSAGE = "No categories yet. Upload some transactions first."
MAP_MODE_LABELS = {"always": "always", "never": "never"}
# How a stored mode that is no longer offered reads.
MAP_MODE_SHOWN_AS = {"net_only": "never"}
MAP_COUNTS_NOTE = "Choose whether the Map counts each category. Changes save at once."
MAP_MODE_SAVED_MESSAGE = "Saved."
# Wide enough, in pixels, to show the stays grid's longest column title.
END_DATE_COLUMN_MIN_WIDTH = 260
MAP_MODE_UNKNOWN_MESSAGE = "Choose always or never."


def _plain_dict(row: Mapping) -> dict:
    """Copy a database row into a plain dict the grid can show."""
    return {key: row[key] for key in row.keys()}


def top_level_names(places: list[Mapping]) -> list[str]:
    """List the places that have no parent, so they can be a parent.

    Args:
        places: Rows shaped like `places.list_places`.

    Returns:
        The names of places whose `parent_id` is missing.
    """
    return [str(place["name"]) for place in places if place["parent_id"] is None]


def place_names(places: list[Mapping]) -> list[str]:
    """List every place name, in the order given.

    Args:
        places: Rows shaped like `places.list_places`.

    Returns:
        The names.
    """
    return [str(place["name"]) for place in places]


def parent_choices(places: list[Mapping]) -> list[str]:
    """List the Parent drop-down's choices.

    Args:
        places: Rows shaped like `places.list_places`.

    Returns:
        "(none)" first, then each place with no parent.
    """
    return [NO_PARENT_LABEL] + top_level_names(places)


def place_rows(places: list[Mapping]) -> list[dict]:
    """Turn the places into grid rows.

    Args:
        places: Rows shaped like `places.list_places`.

    Returns:
        One dict per place, plus a `parent_name` ("(none)" when there is no
        parent) and a `row_key`.
    """
    names = {place["place_id"]: place["name"] for place in places}
    rows = []
    for place in places:
        row = _plain_dict(place)
        parent_id = row["parent_id"]
        row["parent_name"] = NO_PARENT_LABEL if parent_id is None else names[parent_id]
        row["row_key"] = str(row["place_id"])
        rows.append(row)
    return rows


def stay_rows(stays: list[Mapping], household: Household) -> list[dict]:
    """Turn the stays into grid rows.

    Args:
        stays: Rows shaped like `places.list_stays`.
        household: The people, for the names in a cell that is not edited.

    Returns:
        One dict per stay, with an empty `end_date` text for a stay that is
        still going, and a `row_key`.
    """
    rows = []
    for stay in stays:
        row = _plain_dict(stay)
        row["end_date"] = row["end_date"] or ""
        row["row_key"] = str(row["stay_id"])
        if can_tick_people(household):
            row["person_names"] = household.name_of(row["person"])
        rows.append(row)
    return rows


def places_grid_columns(places: list[Mapping]) -> list[dict]:
    """List the Places grid's columns.

    Args:
        places: Rows shaped like `places.list_places`, used for the
            Parent drop-down.

    Returns:
        Column definitions: every column is edited in its cell.
    """
    return [
        grid.editable_text_column("name", "Name"),
        grid.editable_text_column("latitude", "Latitude"),
        grid.editable_text_column("longitude", "Longitude"),
        grid.select_column("parent_name", "Parent", parent_choices(places)),
    ]


def stays_grid_columns(places: list[Mapping], household: Household) -> list[dict]:
    """List the Stays grid's columns.

    Args:
        places: Rows shaped like `places.list_places`, used for the
            Place drop-down.
        household: The people who can have been there.

    Returns:
        Column definitions: every column is edited in its cell, except the people
        when they have tick boxes below the table. Dates are typed as `YYYY-MM-DD`;
        an empty end date means the stay is going on. One person has no column "Person".
    """
    who = grid.person_column(STAY_PEOPLE_FIELD, "Person", list(household.owner_ids))
    if can_tick_people(household):
        who = grid.text_column("person_names", "Person")
    columns = [
        grid.select_column("place_name", "Place", place_names(places)),
        who,
        grid.editable_text_column("start_date", "Start (YYYY-MM-DD)"),
        # Wider than the standard column so the long title is not cut off.
        {
            **grid.editable_text_column("end_date", "End (YYYY-MM-DD, or empty)"),
            "minWidth": END_DATE_COLUMN_MIN_WIDTH,
        },
    ]
    if can_compare_people(household):
        return columns
    # Without that column the others share its room ("flex" is each one's share).
    return [{**column, "flex": 1} for column in columns if column is not who]


def select_options(choices: list[str]) -> list[dict]:
    """Turn a list of names into a drop-down's option dicts.

    Args:
        choices: The names to offer.

    Returns:
        Option dicts whose label and value are both the name.
    """
    return [{"label": choice, "value": choice} for choice in choices]


def match_options(matches: list[PlaceMatch]) -> list[dict]:
    """Turn search matches into the matches drop-down's options.

    The drop-down's value is a small piece of JSON holding the match, so no
    data has to be kept between callbacks (the Store holds filters only).

    Args:
        matches: Results from `geocoding.search_places`.

    Returns:
        Option dicts: the label is the full place name found.
    """
    options = []
    for match in matches:
        value = json.dumps(
            {
                "name": match.name,
                "latitude": match.latitude,
                "longitude": match.longitude,
            }
        )
        options.append({"label": match.name, "value": value})
    return options


def read_match(value: str | None) -> tuple[str, str, str] | None:
    """Read back the match a drop-down value stands for.

    Args:
        value: A value made by `match_options`, or None.

    Returns:
        The name, latitude text, and longitude text to put in the boxes, or
        None when nothing is picked.
    """
    if not value:
        return None
    match = json.loads(value)
    return match["name"], str(match["latitude"]), str(match["longitude"])


def parse_coordinate(text: object, label: str) -> float:
    """Read a typed latitude or longitude.

    Coordinates are map positions, not money, so a float is fine here.

    Args:
        text: What was typed (or a number from a grid cell).
        label: "latitude" or "longitude", used in the message.

    Returns:
        The number.

    Raises:
        ValueError: With a plain message if it is empty or not a number.
    """
    cleaned = str(text if text is not None else "").strip()
    try:
        return float(cleaned)
    except ValueError:
        raise ValueError(f"Enter the {label} as a number.") from None


def parse_date(text: object, label: str) -> datetime.date:
    """Read a date that must be there.

    Args:
        text: What a date box or a grid cell holds.
        label: "start" or "end", used in the message.

    Returns:
        The date.

    Raises:
        ValueError: With a plain message if it is empty or not a date.
    """
    try:
        day = read_typed_date(str(text if text is not None else ""))
    except TypedDateError:
        day = None
    if day is None:
        raise ValueError(f"Enter the {label} date as YYYY-MM-DD.")
    return day


def parse_optional_date(text: object) -> datetime.date | None:
    """Read an end date that may be left empty.

    Args:
        text: What was typed or picked; empty means "still going".

    Returns:
        The date, or None when empty.

    Raises:
        ValueError: If something is typed that is not a date.
    """
    if text is None or str(text).strip() == "":
        return None
    return parse_date(text, "end")


def _labelled(label: str, control: object, width: int, look: str = "") -> dbc.Col:
    """Put a small label above a form control, in a column of a row."""
    parts = [dbc.Label(label, className="mb-0"), control]
    column = dbc.Col(parts, md=width)
    if look:
        column.className = look
    return column


def _place_search_row() -> dbc.Row:
    """Build the place-name box, its Search button, and the matches drop-down."""
    return dbc.Row(
        [
            _labelled("Name", dbc.Input(id=PLACE_NAME_ID, placeholder="Place name"), 4),
            dbc.Col(
                dbc.Button("Search", id=PLACE_SEARCH_ID),
                width="auto",
                className="align-self-end",
            ),
            _labelled(
                "Matches",
                dbc.Select(id=PLACE_MATCHES_ID, options=[], placeholder=MATCH_PROMPT),
                5,
            ),
        ],
        className="g-2 mb-2",
    )


def _place_add_row(places: list[Mapping]) -> dbc.Row:
    """Build the coordinates and parent boxes with the Add place button.

    Args:
        places: Rows shaped like `places.list_places`, for the parent choices.
    """
    return dbc.Row(
        [
            _labelled(
                "Latitude", dbc.Input(id=PLACE_LATITUDE_ID, placeholder="-36.85"), 3
            ),
            _labelled(
                "Longitude", dbc.Input(id=PLACE_LONGITUDE_ID, placeholder="174.76"), 3
            ),
            _labelled(
                "Parent",
                dbc.Select(
                    id=PLACE_PARENT_ID,
                    options=select_options(parent_choices(places)),
                    value=NO_PARENT_LABEL,
                ),
                3,
            ),
            dbc.Col(
                dbc.Button("Add place", id=PLACE_ADD_ID),
                width="auto",
                className="align-self-end",
            ),
        ],
        className="g-2 mb-3",
    )


def build_places_section(places: list[Mapping]) -> html.Div:
    """Build the Places section: search, add form, grid, and Delete button.

    Args:
        places: Rows shaped like `places.list_places`.

    Returns:
        The section. The callbacks fill the grid and the drop-downs.
    """
    places_grid = grid.build_grid(
        PLACES_GRID_ID,
        places_grid_columns(places),
        NO_PLACES_GRID_MESSAGE,
        row_selection=True,
    )
    return html.Div(
        [
            html.H5("Places", className="mt-4"),
            _place_search_row(),
            _place_add_row(places),
            places_grid,
            dbc.Button(
                "Delete place",
                id=PLACE_DELETE_ID,
                color=theme.ERROR_COLOR,
                className="mt-2",
            ),
        ]
    )


def _stay_add_row(places: list[Mapping], household: Household) -> dbc.Row:
    """Build the place, person, and date boxes with the Add stay button.

    Args:
        places: Rows shaped like `places.list_places`, for the place choices.
        household: The people; whoever has not moved out is the starting choice.
    """
    return dbc.Row(
        [
            _labelled(
                "Place",
                dbc.Select(
                    id=STAY_PLACE_ID, options=select_options(place_names(places))
                ),
                3,
            ),
            _labelled(
                "Person",
                people_choice.build(
                    STAY_PERSON_ID,
                    household,
                    people_names.owner_options(household),
                    household.starting_ids,
                ),
                2,
                people_choice.look_for(household),
            ),
            _labelled(
                "Start",
                date_box.build(STAY_START_ID),
                2,
            ),
            _labelled(
                "End (optional)",
                date_box.build(STAY_END_ID),
                2,
            ),
            dbc.Col(
                dbc.Button("Add stay", id=STAY_ADD_ID),
                width="auto",
                className="align-self-end",
            ),
        ],
        className="g-2 mb-3",
    )


def build_stays_section(places: list[Mapping], household: Household) -> html.Div:
    """Build the Stays section: add form, grid, and Delete button.

    Args:
        places: Rows shaped like `places.list_places`.
        household: The people.

    Returns:
        The section. The callbacks fill the grid and the drop-downs.
    """
    stays_grid = grid.build_grid(
        STAYS_GRID_ID,
        stays_grid_columns(places, household),
        NO_STAYS_GRID_MESSAGE,
        row_selection=True,
        context=people_names.grid_context(household),
    )
    return html.Div(
        [
            html.H5("Stays", className="mt-4"),
            _stay_add_row(places, household),
            stays_grid,
            *STAY_PEOPLE.area(household),
            dbc.Button(
                "Delete stay",
                id=STAY_DELETE_ID,
                color=theme.ERROR_COLOR,
                className="mt-2",
            ),
        ]
    )


def map_mode_from_label(label: str | None) -> str | None:
    """Turn a drop-down label back into the stored map mode.

    Args:
        label: `always` or `never`.

    Returns:
        `always` or `never`; None for anything else.
    """
    for mode, mode_label in MAP_MODE_LABELS.items():
        if mode_label == label:
            return mode
    return None


def map_category_rows(categories: pd.DataFrame) -> list[dict]:
    """Turn the categories into grid rows.

    Args:
        categories: From `queries.list_map_categories`.

    Returns:
        One dict per category with its `map_mode_label` and a `row_key`.
    """
    rows = []
    for record in categories.to_dict("records"):
        rows.append(
            {
                "category": record["category"],
                "map_mode_label": MAP_MODE_LABELS[
                    MAP_MODE_SHOWN_AS.get(record["map_mode"], record["map_mode"])
                ],
                "row_key": record["category"],
            }
        )
    return rows


def map_category_columns() -> list[dict]:
    """List the "What the Map counts" grid's columns.

    Returns:
        Category (read-only) and the mode drop-down.
    """
    return [
        grid.text_column("category", "Category"),
        grid.select_column(
            "map_mode_label", "Map treatment", list(MAP_MODE_LABELS.values())
        ),
    ]


def build_map_counts_section(categories: pd.DataFrame) -> html.Div:
    """Build the "What the Map counts" section.

    Args:
        categories: From `queries.list_map_categories`.

    Returns:
        The heading, the note, and the grid with its starting rows.
    """
    counts_grid = grid.build_grid(
        MAP_CATEGORIES_GRID_ID, map_category_columns(), NO_MAP_CATEGORIES_MESSAGE
    )
    counts_grid.rowData = map_category_rows(categories)
    return html.Div(
        [
            html.H5("What the Map counts", className="mt-4"),
            html.P(MAP_COUNTS_NOTE),
            counts_grid,
        ]
    )
