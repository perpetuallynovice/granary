"""The Places & flights page's Flights section.

A *flight* goes from one airport to another. It is paid for by bank rows that
you link to it ("tickets"); the Map works its cost out from those rows. This
file holds everything about the section that is not a callback, so tests can
reach it without a browser: the IDs the callbacks use, the forms, the grid
columns, the Tickets window, and the small functions that turn query results
into grid rows and typed text into values.

It lives apart from `locations_view.py` only to keep each file short.
"""

import datetime
from collections.abc import Callable

import dash_bootstrap_components as dbc
import pandas as pd
from dash import html

from app import theme
from app.components import (
    date_box,
    grid,
    link_picker_view,
    people_choice,
    people_names,
    window_buttons,
)
from app.components.locations_view import parse_coordinate, parse_date
from finance.flights import AIRPORT_CODE_LENGTH, ONE_WAY, ROUND_TRIP
from finance.geocoding import LookupUnavailable
from finance.money import (
    format_money,
    parse_typed_cents,
    typed_amount_advice,
)
from finance.people import Household, can_compare_people, can_tick_people

SIDES = ("origin", "destination")

# Plain-English words for the stored values. The grids and drop-downs show
# the labels; `kind_from_label` turns one back into the stored value. Who flew has its
# words in `people_names.py`, because they are made from the names.
KIND_LABELS = {ONE_WAY: "One way", ROUND_TRIP: "Round trip"}
COST_SOURCE_LABELS = {
    "rows": "Linked rows",
    "manual": "Manual cost",
    "none": "No cost yet",
}

# Ids used by the callbacks. Per-airport ids are built by `airport_id`.
FLIGHT_KIND_ID = "flight-kind"
FLIGHT_DEPART_ID = "flight-depart"
FLIGHT_RETURN_ID = "flight-return"
FLIGHT_RETURN_COLUMN_ID = "flight-return-column"
FLIGHT_TRAVELERS_ID = "flight-travelers"
# The column of the Flights table that says who flew.
FLIGHT_PEOPLE_FIELD = "travelers_label"
FLIGHT_PEOPLE = people_choice.RowBoxes("flight-people", "Who flew")
FLIGHT_COST_ID = "flight-cost"
FLIGHT_COST_CURRENCY_ID = "flight-cost-currency"
FLIGHT_ADD_ID = "flight-add"
FLIGHTS_GRID_ID = "flights-grid"
FLIGHT_DELETE_ID = "flight-delete"
FLIGHT_TICKETS_ID = "flight-tickets"
FLIGHT_MESSAGE_ID = "flight-message"

for box_id in (FLIGHT_DEPART_ID, FLIGHT_RETURN_ID):
    date_box.connect(box_id)

TICKETS_WINDOW_ID = "tickets-window"
TICKETS_TITLE_ID = "tickets-title"
TICKETS_GRID_ID = "tickets-grid"
TICKETS_REMOVE_ID = "tickets-remove"
TICKETS_SEARCH_ID = "tickets-search"
TICKETS_RESULTS_ID = "tickets-results"
TICKETS_LINK_ID = "tickets-link"
TICKETS_CLOSE_ID = "tickets-close"
TICKETS_MESSAGE_ID = "tickets-message"

NO_FLIGHTS_MESSAGE = "No flights yet. Add one above."
NO_TICKETS_MESSAGE = "No rows linked yet."
NO_RESULTS_MESSAGE = "Nothing matches. Try other words."
SELECT_A_FLIGHT_MESSAGE = "Select a flight first."
SELECT_A_RESULT_MESSAGE = "Select a result first."
SELECT_A_TICKET_MESSAGE = "Select a linked row first."
NOT_A_ROW_MESSAGE = "Pick a row or a piece of a receipt."
ALREADY_ON_A_FLIGHT_MESSAGE = "That row is already on a flight. Pick another."
FLIGHT_ADDED_MESSAGE = "Flight added."
FLIGHT_DELETED_MESSAGE = "Flight deleted."
LOOKUP_PROMPT = "Press Look up, or type the details by hand."
SEARCH_PLACEHOLDER = "Search descriptions, amounts, dates"
TICKETS_NOTE = (
    "A ticket is a bank row (or one piece of a split receipt) that paid for "
    "this flight. A linked row leaves the Map's bubbles; every other page "
    "still counts it as spending."
)
FLIGHTS_NOTE = (
    "Record a flight by its airport codes. A stored code shows its airport at "
    "once; a new code is looked up only when you press Look up. A round trip "
    "charged as one row is one round-trip flight with one linked row."
)

# Results already on a flight are greyed out and cannot be picked.
RESULT_ROW_CLASS_RULES = {theme.LINKED_RESULT_CLASS: "params.data.unavailable"}


def airport_id(side: str, part: str) -> str:
    """Build the id of one box in an airport block.

    Args:
        side: `origin` or `destination`.
        part: `code`, `lookup`, `name`, `latitude`, `longitude`, `info`, or
            `filled` (hidden: what the app last wrote into the three boxes).

    Returns:
        An id such as `flight-origin-code`.
    """
    return f"flight-{side}-{part}"


def kind_from_label(label: str | None) -> str | None:
    """Turn "One way" or "Round trip" back into the stored kind."""
    for kind, kind_label in KIND_LABELS.items():
        if kind_label == label:
            return kind
    return None


def parse_manual_cost(
    cost_text: object, currency_text: object
) -> tuple[int | None, str | None]:
    """Read the optional manual cost and its currency from typed text.

    Money is read exactly with `parse_typed_cents`, never with `float`.

    Args:
        cost_text: What was typed for the cost, such as `840.00` (or empty).
        currency_text: What was typed for the currency, such as `usd`.

    Returns:
        `(cents, currency)`, or `(None, None)` when both are empty.

    Raises:
        ValueError: With a plain message if only one is given or the cost
            cannot be read as an amount.
    """
    cost = str(cost_text if cost_text is not None else "").strip()
    currency = str(currency_text if currency_text is not None else "").strip().upper()
    if cost == "" and currency == "":
        return None, None
    if cost == "" or currency == "":
        raise ValueError("Give both a cost and its currency, or neither.")
    # A decimal comma or a huge number gets its own message.
    advice = typed_amount_advice(cost)
    if advice:
        raise ValueError(advice)
    try:
        return parse_typed_cents(cost), currency
    except ValueError:
        raise ValueError("Enter the cost as an amount such as 840.00.") from None


def parse_optional_return_date(text: object) -> datetime.date | None:
    """Read a return date that may be empty (one-way flights have none).

    Args:
        text: What was typed or picked.

    Returns:
        The date, or None when empty.

    Raises:
        ValueError: If something is typed that is not a date.
    """
    if text is None or str(text).strip() == "":
        return None
    return parse_date(text, "return")


def stored_airport_values(airport: dict | None) -> tuple[str, str, str, str]:
    """Write a stored airport into the three boxes and the info line.

    Args:
        airport: From `flights.get_airport`, or None when not stored.

    Returns:
        Name, latitude text, longitude text, and the info line. For a code that
        is not stored, empty boxes and the prompt. Whether the boxes may be
        emptied is for the caller to decide.
    """
    if airport is None:
        return "", "", "", LOOKUP_PROMPT
    return (
        airport["name"],
        str(airport["latitude"]),
        str(airport["longitude"]),
        f"Stored airport: {airport['name']}",
    )


def look_up_airport(
    code: str | None, search_function: Callable[[str], list]
) -> tuple[tuple[str, str, str] | None, str]:
    """Look a typed code up and describe the answer.

    Args:
        code: The code box's text.
        search_function: `geocoding.search_airport`, or a fake in tests.

    Returns:
        `(values, info)`. `values` is `(name, latitude, longitude)` of the
        best match, or None when the boxes should stay as they are (a bad
        code, no match, or the service is unavailable).
    """
    clean_code = (code or "").strip()
    if len(clean_code) != AIRPORT_CODE_LENGTH:
        return None, "Type a three-letter code first."
    try:
        matches = search_function(clean_code)
    except LookupUnavailable as error:
        return None, str(error)
    if not matches:
        return None, "No airport found. Type the details by hand."
    best = matches[0]
    return (
        (best.name, str(best.latitude), str(best.longitude)),
        f"Matched: {best.name}",
    )


def airport_from_boxes(
    code: object, name: object, latitude: object, longitude: object
) -> tuple[str, str, float, float] | None:
    """Read an airport block's boxes.

    Args:
        code: The airport code box.
        name: The name box.
        latitude: The latitude box.
        longitude: The longitude box.

    Returns:
        `(code, name, latitude, longitude)` when the name and both
        coordinates are filled in, or None when they are all empty (the
        airport must then already be stored).

    Raises:
        ValueError: If only some are filled in, or a coordinate is not a number.
    """
    text = {
        "name": str(name or "").strip(),
        "latitude": str(latitude if latitude is not None else "").strip(),
        "longitude": str(longitude if longitude is not None else "").strip(),
    }
    if not any(text.values()):
        return None
    if not all(text.values()):
        raise ValueError("Fill in the airport's name, latitude, and longitude.")
    return (
        str(code or "").strip().upper(),
        text["name"],
        parse_coordinate(text["latitude"], "latitude"),
        parse_coordinate(text["longitude"], "longitude"),
    )


def _none_if_missing(value: object) -> object:
    """Turn a pandas missing value into None, and numpy numbers into Python ones."""
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return value


def _cents_text(cents: int) -> str:
    """Write whole cents as plain amount text, such as 84000 -> "840.00".

    Integer maths only (`divmod`), because money is never a float.

    Args:
        cents: A non-negative amount in whole cents.

    Returns:
        The amount with two decimal places.
    """
    units, remainder = divmod(cents, 100)
    return f"{units}.{remainder:02d}"


def flight_rows(
    listed: pd.DataFrame,
    worked_out: pd.DataFrame,
    currency: str,
    household: Household,
) -> list[dict]:
    """Turn the flights into grid rows.

    Args:
        listed: From `flights.list_flights` (the stored fields).
        worked_out: From `queries.get_all_flights` (the worked-out costs).
        currency: The reporting currency, for the cost text.
        household: The people, for the words about who flew.

    Returns:
        One dict per flight, with plain-English labels, the manual cost as
        typed text, the worked-out cost as text, and a `row_key`.
    """
    costs = {int(row["flight_id"]): row for row in worked_out.to_dict("records")}
    rows = []
    for record in listed.to_dict("records"):
        row = {name: _none_if_missing(value) for name, value in record.items()}
        cost = costs[int(row["flight_id"])]
        whole = _none_if_missing(cost["whole_cost_cents"])
        manual = row["manual_cost_cents"]
        rows.append(
            {
                "flight_id": row["flight_id"],
                "origin_code": row["origin_code"],
                "destination_code": row["destination_code"],
                "kind_label": KIND_LABELS[row["kind"]],
                "depart_date": row["depart_date"],
                "return_date": row["return_date"] or "",
                "travelers_label": people_names.traveler_label(
                    household, row["travelers"]
                ),
                "manual_cost_text": "" if manual is None else _cents_text(manual),
                "manual_cost_currency": row["manual_cost_currency"] or "",
                "cost_text": "" if whole is None else format_money(whole, currency),
                "cost_source_text": COST_SOURCE_LABELS[cost["cost_source"]],
                "row_key": str(row["flight_id"]),
            }
        )
    return rows


def flights_grid_columns(household: Household) -> list[dict]:
    """List the Flights grid's columns.

    Args:
        household: The people who can have flown.

    Returns:
        Column definitions. Everything but the worked-out cost and its source
        is edited in its cell. So is who flew, unless there are tick boxes for it
        below the table. Dates are typed as `YYYY-MM-DD`. One person has no column
        "Who flew".
    """
    # The table fits its width, so each number is the column's SHARE of the space,
    # and also its narrowest: a narrow window scrolls instead of cutting words off.
    traveler_choices = [
        option["label"] for option in people_names.traveler_options(household)
    ]
    who = grid.select_column(FLIGHT_PEOPLE_FIELD, "Who flew", traveler_choices)
    if can_tick_people(household):
        who = grid.text_column(FLIGHT_PEOPLE_FIELD, "Who flew")
    shares = (
        (grid.editable_text_column("origin_code", "From"), 70),
        (grid.editable_text_column("destination_code", "To"), 70),
        (grid.select_column("kind_label", "Kind", list(KIND_LABELS.values())), 100),
        (grid.editable_text_column("depart_date", "Departs (YYYY-MM-DD)"), 140),
        (grid.editable_text_column("return_date", "Returns (round trip)"), 115),
        (who, 110),
        (grid.editable_text_column("manual_cost_text", "Manual cost"), 110),
        (grid.editable_text_column("manual_cost_currency", "Currency"), 100),
        (grid.text_column("cost_text", "Worked-out cost"), 130),
        (grid.text_column("cost_source_text", "Cost from"), 120),
    )
    if not can_compare_people(household):
        shares = [share for share in shares if share[0] is not who]
    return [{**column, "width": width, "minWidth": width} for column, width in shares]


def ticket_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn the rows linked to a flight into grid rows.

    Args:
        frame: From `flights.list_flight_rows`.

    Returns:
        One dict per linked row or piece, with its amount as text in its own
        currency, and a `row_key` made from its transaction and piece ids.
    """
    rows = []
    for record in frame.to_dict("records"):
        split_id = _none_if_missing(record["split_id"])
        rows.append(
            {
                "transaction_id": int(record["transaction_id"]),
                "split_id": split_id,
                "txn_date": record["txn_date"],
                "description": record["description"],
                "amount_text": format_money(
                    int(record["amount_cents"]), record["currency"]
                ),
                "row_key": f"{record['transaction_id']}-{split_id or 0}",
            }
        )
    return rows


TICKET_COLUMNS = [
    grid.text_column("txn_date", "Date"),
    {**grid.text_column("description", "Description"), "flex": 1, "minWidth": 200},
    grid.text_column("amount_text", "Amount"),
]


def result_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn flight search results into rows for the results grid.

    Args:
        frame: From `search.search_flight_candidates`.

    Returns:
        The rows of `link_picker_view.result_rows`, each with an extra
        `unavailable` flag (True when the row is already on a flight).
    """
    rows = link_picker_view.result_rows(frame)
    for row, flag in zip(rows, frame["unavailable"], strict=True):
        row["unavailable"] = bool(flag)
    return rows


def _labelled(label: str, control: object, width: int, look: str = "") -> dbc.Col:
    """Put a small label above a form control, in a column of a row."""
    parts = [dbc.Label(label, className="mb-0"), control]
    column = dbc.Col(parts, md=width)
    if look:
        column.className = look
    return column


def _airport_block(side: str, title: str) -> dbc.Row:
    """Build the boxes for one airport: code, Look up, name, coordinates.

    Args:
        side: `origin` or `destination`.
        title: The label above the code box.

    Returns:
        A row of controls plus a line for the matched airport.
    """
    return dbc.Row(
        [
            _labelled(
                title,
                dbc.Input(id=airport_id(side, "code"), placeholder="AKL", maxLength=3),
                2,
            ),
            dbc.Col(
                dbc.Button("Look up", id=airport_id(side, "lookup")),
                width="auto",
                className="align-self-end",
            ),
            _labelled("Airport name", dbc.Input(id=airport_id(side, "name")), 3),
            _labelled("Latitude", dbc.Input(id=airport_id(side, "latitude")), 2),
            _labelled("Longitude", dbc.Input(id=airport_id(side, "longitude")), 2),
            dbc.Col(
                html.Div(
                    LOOKUP_PROMPT,
                    id=airport_id(side, "info"),
                    className=theme.MUTED_TEXT_CLASS,
                ),
                md=12,
            ),
            # What the app last wrote into the three boxes, so that it can tell its
            # own details from typed ones. Never shown.
            html.Div(id=airport_id(side, "filled"), hidden=True),
        ],
        className="g-2 mb-2",
    )


def _kind_select() -> dbc.Col:
    """Build the one-way or round-trip drop-down."""
    options = [{"label": label, "value": kind} for kind, label in KIND_LABELS.items()]
    return _labelled(
        "Kind", dbc.Select(id=FLIGHT_KIND_ID, options=options, value=ONE_WAY), 2
    )


def _return_date_column() -> dbc.Col:
    """Build the return-date box.

    It starts hidden, because only a round trip has a return date. A callback
    shows it when the kind changes.
    """
    return dbc.Col(
        [
            dbc.Label("Returns", className="mb-0"),
            date_box.build(FLIGHT_RETURN_ID),
        ],
        id=FLIGHT_RETURN_COLUMN_ID,
        md=2,
        style={"display": "none"},
    )


def _travelers_select(household: Household) -> dbc.Col:
    """Build the choice "Who flew". It starts with whoever has not moved out."""
    choice = people_choice.build(
        FLIGHT_TRAVELERS_ID,
        household,
        people_names.traveler_options(household),
        household.starting_ids,
    )
    return _labelled("Who flew", choice, 2, people_choice.look_for(household))


def _flight_details_row(household: Household) -> dbc.Row:
    """Build the kind, dates, travelers, and manual cost boxes with Add flight."""
    depart_box = date_box.build(FLIGHT_DEPART_ID)
    return dbc.Row(
        [
            _kind_select(),
            _labelled("Departs", depart_box, 2),
            _return_date_column(),
            _travelers_select(household),
            _labelled(
                "Manual cost (optional)",
                dbc.Input(id=FLIGHT_COST_ID, placeholder="840.00"),
                2,
            ),
            _labelled(
                "Currency",
                dbc.Input(id=FLIGHT_COST_CURRENCY_ID, placeholder="USD", maxLength=3),
                1,
            ),
            dbc.Col(
                dbc.Button("Add flight", id=FLIGHT_ADD_ID),
                width="auto",
                className="align-self-end",
            ),
        ],
        className="g-2 mb-3",
    )


def build_flights_section(household: Household) -> html.Div:
    """Build the Flights section: add form, grid, and its buttons.

    Args:
        household: The people who can have flown.

    Returns:
        The section. The callbacks fill the grid.
    """
    flights_grid = grid.build_grid(
        FLIGHTS_GRID_ID,
        flights_grid_columns(household),
        NO_FLIGHTS_MESSAGE,
        row_selection=True,
        fit_width=True,
    )
    row_buttons = html.Div(
        [
            dbc.Button("Tickets", id=FLIGHT_TICKETS_ID),
            dbc.Button("Delete flight", id=FLIGHT_DELETE_ID, color=theme.ERROR_COLOR),
        ],
        className="d-flex gap-2 mt-2",
    )
    return html.Div(
        [
            html.H5("Flights", className="mt-4"),
            html.P(FLIGHTS_NOTE),
            _airport_block("origin", "From"),
            _airport_block("destination", "To"),
            _flight_details_row(household),
            html.Div(id=FLIGHT_MESSAGE_ID),
            *grid.quiet_table(
                flights_grid,
                NO_FLIGHTS_MESSAGE,
                *FLIGHT_PEOPLE.area(household),
                row_buttons,
            ),
            build_tickets_window(),
        ]
    )


def _tickets_body() -> dbc.ModalBody:
    """Build the window's body: the linked rows, then a search for more."""
    return dbc.ModalBody(
        [
            html.P(TICKETS_NOTE),
            html.H6("Linked rows"),
            grid.build_grid(
                TICKETS_GRID_ID,
                TICKET_COLUMNS,
                NO_TICKETS_MESSAGE,
                row_selection=True,
                plain=True,
                height="180px",
            ),
            dbc.Button(
                "Remove link",
                id=TICKETS_REMOVE_ID,
                color=theme.ERROR_COLOR,
                className="mt-2 mb-3",
            ),
            html.H6("Find a row to link"),
            dbc.Input(
                id=TICKETS_SEARCH_ID,
                debounce=True,
                placeholder=SEARCH_PLACEHOLDER,
                className="mb-2",
            ),
            grid.build_grid(
                TICKETS_RESULTS_ID,
                link_picker_view.RESULT_COLUMNS,
                NO_RESULTS_MESSAGE,
                row_selection=True,
                plain=True,
                height=theme.WINDOW_LIST_HEIGHT,
                row_class_rules=RESULT_ROW_CLASS_RULES,
            ),
            html.Div(id=TICKETS_MESSAGE_ID, className="mt-3"),
        ]
    )


def _tickets_footer() -> dbc.ModalFooter:
    """Build the window's Link and Close buttons."""
    return dbc.ModalFooter(
        [
            dbc.Button("Link", id=TICKETS_LINK_ID, color=theme.SUCCESS_COLOR),
            window_buttons.quiet_button("Close", TICKETS_CLOSE_ID),
        ]
    )


def build_tickets_window() -> dbc.Modal:
    """Build the (closed) Tickets window.

    Returns:
        A `dbc.Modal` with the linked rows (each removable) and a search box
        for rows to link.
    """
    header = dbc.ModalHeader(dbc.ModalTitle(id=TICKETS_TITLE_ID))
    return dbc.Modal(
        [header, _tickets_body(), _tickets_footer()],
        id=TICKETS_WINDOW_ID,
        size=theme.WINDOW_SIZE,
        scrollable=True,
        is_open=False,
        backdrop="static",
    )
