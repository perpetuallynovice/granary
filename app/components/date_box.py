"""The one date box of the app: a text box with a calendar button.

What the box shows is what is sent: a callback reads the text box's `value` and
gives it to `finance/typed_dates.py`, which either reads a day or refuses. (Dash's
own date picker kept the typed text and the picked date apart, so it could show one
day and save another.)

The calendar is that same picker with its own text box hidden (`fern.css`). It
opens from its button or the down-arrow key, never by typing, so it does not cover
a field while you type. A picked day
is written into the text box by a *clientside callback*, a small function that runs
in the browser (`app/assets/date_boxes.js`).

Every place with a date box calls `build` for the layout and, once, `connect` for the
callback.
"""

import datetime

import dash
import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, dcc, html

from app import theme

PLACEHOLDER = "YYYY-MM-DD"
CALENDAR_LABEL = "Choose from a calendar"
# Added to the box's id to name its calendar.
CALENDAR_SUFFIX = "-calendar"


def calendar_id(box_id: str | dict) -> str | dict:
    """Give the id of the calendar that belongs to a date box.

    Args:
        box_id: The box's id: a text, or a pattern-matching id whose "type" part
            names the kind of box.

    Returns:
        The calendar's id, of the same shape.
    """
    if isinstance(box_id, dict):
        return {**box_id, "type": box_id["type"] + CALENDAR_SUFFIX}
    return box_id + CALENDAR_SUFFIX


def build(
    box_id: str | dict,
    *,
    day: datetime.date | None = None,
    first_allowed: datetime.date | None = None,
    last_allowed: datetime.date | None = None,
    debounce: bool = False,
) -> html.Div:
    """Build a date box.

    Args:
        box_id: The text box's id. A callback reads its `value`.
        day: The day it starts with, or None for an empty box.
        first_allowed: The calendar offers nothing earlier.
        last_allowed: The calendar offers nothing later. Typed days outside these
            limits are refused by `finance/`, not here.
        debounce: True to send the text only when the box is left or Enter is
            pressed, for a box that saves by itself.

    Returns:
        The text box and its calendar button.
    """
    text_box = dbc.Input(
        id=box_id,
        type="text",
        value=None if day is None else day.isoformat(),
        placeholder=PLACEHOLDER,
        autocomplete="off",
        debounce=debounce,
    )
    calendar = dcc.DatePickerSingle(
        id=calendar_id(box_id),
        date=day,
        min_date_allowed=first_allowed,
        max_date_allowed=last_allowed,
        initial_visible_month=day or last_allowed or datetime.date.today(),
    )
    return html.Div(
        [text_box, html.Div(calendar, title=CALENDAR_LABEL)],
        className=theme.TYPED_DATE_CLASS,
    )


def connect(box_id: str | dict) -> None:
    """Tie a box and its calendar together. Call once for each id, at import time.

    Args:
        box_id: The box's id, as given to `build`. In a pattern-matching id the parts
            other than "type" are `dash.MATCH`.
    """
    other = calendar_id(box_id)
    dash.clientside_callback(
        dash.ClientsideFunction("dateBoxes", "keepTogether"),
        Output(box_id, "value", allow_duplicate=True),
        Output(other, "date"),
        Output(other, "initial_visible_month"),
        Input(box_id, "value"),
        Input(other, "date"),
        prevent_initial_call=True,
    )


def matching(box_type: str, part: str) -> dict:
    """Give the pattern-matching id that stands for every box of one type.

    Args:
        box_type: The "type" part of the ids.
        part: The other part's name, such as "upload".
    """
    return {"type": box_type, part: MATCH}
