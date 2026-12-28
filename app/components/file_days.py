"""The field "This file runs through", for one loaded Schwab investment file.

How it fits the app: a brokerage file's last row is not the end of what it covers, so
The user can say which day Schwab was asked for (`finance/schwab_files.py` explains
why). The field stands under the result of an upload and, for files loaded earlier, in
the opened account under Data Management > Accounts. Both places use the same field, and
one callback below serves every such field.

It is the app's date box (`date_box.py`). Its text is sent when the box is left or Enter
or Escape is pressed, not at every digit. The calendar offers only the allowed days, and
`finance/` checks the day once more before it stores anything.
"""

import datetime
from collections.abc import Sequence

import dash
from dash import MATCH, Input, Output, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import date_box
from app.components.messages import error_alert
from app.database import open_connection
from finance import date_choices, schwab_files
from finance.schwab_files import FileDays
from finance.typed_dates import TypedDateError, read_typed_date

# The "type" part of the pattern-matching ids; the other part is the file's number.
DATE_TYPE = "file-day"
MESSAGE_TYPE = "file-day-message"

FIELD_LABEL = "This file runs through"
UPLOAD_HINT = (
    "The last day you asked Schwab for. It can be changed later under Accounts."
)
SECTION_TITLE = "Schwab files"
SHOW_ALL_TEXT = "Show all files"
# How many files stand in an opened account before "Show all files".
FILES_SHOWN_FIRST = 4
UNCHANGED_TEXT = "The day was not changed."
EMPTY_BOX_MESSAGE = f"The box is empty. {UNCHANGED_TEXT}"

date_box.connect(date_box.matching(DATE_TYPE, "upload"))


def field(file: FileDays) -> html.Div:
    """Build the date field of one file, with the place for its message.

    Args:
        file: The file.

    Returns:
        The field, showing the stored day. Only the file's allowed days can be picked.
    """
    first, last = schwab_files.allowed_days(file.last_date, file.loaded_on)
    day_box = date_box.build(
        {"type": DATE_TYPE, "upload": file.upload_id},
        day=file.runs_through,
        first_allowed=first,
        last_allowed=last,
        debounce=True,
    )
    message = html.Div(
        id={"type": MESSAGE_TYPE, "upload": file.upload_id}, role="status"
    )
    row = html.Div(
        [html.Span(FIELD_LABEL), day_box],
        role="group",
        className=theme.FILE_DAY_CLASS,
        **{"aria-label": FIELD_LABEL},
    )
    return html.Div([row, message])


def upload_field(file: FileDays) -> html.Div:
    """Build the field as it stands under the result of an upload."""
    hint = html.P(UPLOAD_HINT, className=theme.MUTED_TEXT_CLASS)
    return html.Div([field(file), hint])


def _file_entry(file: FileDays) -> html.Div:
    """Build one file of an opened account: its name, its first day, its field."""
    since = f"from {date_choices.range_text(file.first_date, file.first_date)}"
    return html.Div(
        [
            html.Div(file.file_name, className=theme.FILE_NAME_CLASS),
            html.Div(since, className=theme.MUTED_TEXT_CLASS),
            field(file),
        ],
        className=theme.FILE_ENTRY_CLASS,
    )


def build_section(files: Sequence[FileDays]) -> html.Div | None:
    """Build the list of an opened account's Schwab files.

    Args:
        files: From `schwab_files.list_files`, newest first.

    Returns:
        The heading and the files, the older ones folded away; None when the account
        has no such file (every bank account, for example).
    """
    if not files:
        return None
    entries = [_file_entry(file) for file in files]
    pieces = [html.H3(SECTION_TITLE), *entries[:FILES_SHOWN_FIRST]]
    if len(entries) > FILES_SHOWN_FIRST:
        # `html.Details` is the browser's own fold: no callback is needed.
        older = [html.Summary(SHOW_ALL_TEXT), *entries[FILES_SHOWN_FIRST:]]
        pieces.append(html.Details(older, className=theme.MORE_MONTHS_CLASS))
    return html.Div(pieces, className=theme.FILE_LIST_CLASS)


def save_day(upload_id: int, date_text: object, today: datetime.date) -> object:
    """Store the day the box shows and say what happened.

    Args:
        upload_id: The file's number.
        date_text: What the box sent; it may be anything.
        today: Today's date, for the words.

    Returns:
        The message: saved, or why nothing was changed. An empty text when the day is
        the stored one already, which is also the case when the field is first drawn.

    Raises:
        PreventUpdate: If the box was never filled.
    """
    if not isinstance(date_text, str):
        raise PreventUpdate
    try:
        day = read_typed_date(date_text)
    except TypedDateError as refusal:
        return error_alert(f"{refusal} {UNCHANGED_TEXT}")
    if day is None:
        return error_alert(EMPTY_BOX_MESSAGE)
    with open_connection() as connection:
        file = schwab_files.read_file(connection, upload_id)
        if file is not None and file.runs_through == day:
            return ""
        try:
            schwab_files.set_runs_through(connection, upload_id, day, today)
        except schwab_files.FileDayError as refusal:
            return error_alert(str(refusal))
        known = schwab_files.known_up_to_of_file(connection, upload_id)
    if known is None:
        return "Saved."
    return f"Saved. Known up to {date_choices.short_day(known, today)}."


@dash.callback(
    Output({"type": MESSAGE_TYPE, "upload": MATCH}, "children"),
    Input({"type": DATE_TYPE, "upload": MATCH}, "value"),
    prevent_initial_call=True,
)
def keep_file_day(date_text: str | None) -> object:
    """Store the day when the box is left (Dash calls this for every such field).

    Args:
        date_text: What the box shows.

    Returns:
        The message under the field.
    """
    upload_id = dash.ctx.triggered_id["upload"]
    return save_day(upload_id, date_text, datetime.date.today())


def was_a_day_saved(messages: Sequence[object]) -> bool:
    """Say whether a field on the page has just saved a day.

    A page uses this to refresh its own words about how current an account is.

    Args:
        messages: What stands under each field of the page.
    """
    return any(isinstance(text, str) and text for text in messages)
