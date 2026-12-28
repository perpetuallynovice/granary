"""The Deleted page: every transaction that is left out as deleted, with Restore.

It is reached from the quiet link on Transactions, which shows only while there is
something here. Like every page file, this only arranges pieces and holds short
callbacks: `finance/deleted.py` restores, `finance/deleted_list.py` lists, and
`app/components/deleted_view.py` draws.
"""

import datetime
import sqlite3

import dash
import dash_bootstrap_components as dbc
from dash import ctx, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import deleted_view as view
from app.components.messages import error_alert, success_alert
from app.database import open_connection
from finance import deleted, deleted_list

# menu_entry: it has no entry of its own, so "All" of Transactions is marked.
dash.register_page(
    __name__,
    path=view.PATH,
    name=view.TITLE,
    order=6.7,
    menu_tab="/transactions",
    menu_label=view.TITLE,
    menu_entry="/transactions",
)


def _read_body(connection: sqlite3.Connection) -> html.Div:
    """Read the list and draw it."""
    return view.build_body(deleted_list.list_deleted(connection), datetime.date.today())


def layout(**_parameters: object) -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The heading, its one sentence, and the list as it is now.
    """
    with open_connection() as connection:
        body = _read_body(connection)
    title = html.Div(
        [
            html.H1(view.TITLE),
            html.P(view.EXPLANATION, className=theme.MUTED_TEXT_CLASS),
        ]
    )
    return html.Div(
        [
            html.Div(title, className=theme.PAGE_HEADING_CLASS),
            html.Div(id=view.MESSAGE_ID),
            html.Div(body, id=view.BODY_ID),
        ],
        className=theme.DELETED_PAGE_CLASS,
    )


@dash.callback(
    dash.Output(view.BODY_ID, "children"),
    dash.Output(view.MESSAGE_ID, "children"),
    dash.Input({"type": view.RESTORE_TYPE, "row": dash.ALL}, "n_clicks"),
    dash.Input({"type": view.COUNT_TYPE, "row": dash.ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def press_button(
    _restore_clicks: list[int], _count_clicks: list[int]
) -> tuple[html.Div, dbc.Alert]:
    """Restore a row, or count a copy, and draw the list again.

    Args:
        _restore_clicks: The click counts of every "Restore".
        _count_clicks: The click counts of every "Count this one".

    Returns:
        The list as it is now, and what happened.

    Raises:
        PreventUpdate: If the buttons were only just drawn and nobody clicked.
    """
    if not ctx.triggered or not ctx.triggered[0]["value"]:
        raise PreventUpdate
    button = ctx.triggered_id
    with open_connection() as connection:
        message = _do(connection, button["type"], button["row"])
        return _read_body(connection), message


def _do(connection: sqlite3.Connection, kind: str, row_id: int) -> dbc.Alert:
    """Do what one button says, and say how it went.

    Args:
        connection: The callback's open connection.
        kind: The button's type.
        row_id: The row it stands for.

    Returns:
        The message. A refusal comes from `finance/` in plain words.
    """
    try:
        if kind == view.RESTORE_TYPE:
            deleted.restore(connection, [row_id])
            return success_alert(view.RESTORED_MESSAGE)
        deleted.count_copy(connection, row_id)
        return success_alert(view.COUNTED_MESSAGE)
    except deleted.DeleteError as error:
        return error_alert(str(error))
    except sqlite3.Error:
        return error_alert(view.NOT_SAVED_MESSAGE)
