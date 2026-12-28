"""The Duplicates page: rows left out because they look like repeats.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* reads inputs, calls one function, and hands the result to a display
piece. The logic lives in `finance/duplicates.py`, and the drawing and button
actions in `app/components/duplicates_view.py`. There are no pop-up dialogs:
every result is a message on the page.

The buttons have *pattern-matching* ids (dictionaries), and `dash.ALL` means
"every component whose id has this type", because which buttons exist depends
on the pairs.
"""

import dash
from dash import dcc, html

from app import theme
from app.components import duplicates_view as parts
from app.components.navbar import MENU_LOCATION_ID
from app.database import open_connection

# menu_tab: the main tab this page sits under in the menu. order=4 puts it
# right after Review (order 3.5) and before Transfers.
dash.register_page(
    __name__,
    path=parts.PATH,
    name="Duplicates",
    order=4,
    menu_tab="/transactions",
    menu_label="Duplicates",
    menu_icon="duplicates",
)


def layout(view: str | None = None, pair: str | None = None, **_: str) -> html.Div:
    """Build the page (Dash calls this each time the address changes).

    Args:
        view: The address's `view` value: waiting, decided or review.
        pair: The address's `pair` value, the card to show in Review Mode.

    Returns:
        The page body and, under it, the place for messages.
    """
    with open_connection() as connection:
        body = parts.page_body(
            connection, parts.chosen_view(view), parts.chosen_pair(pair)
        )
    return html.Div(
        [
            html.Div(body, id=parts.BODY_ID),
            # "Not a duplicate" runs follow-up steps that take a few seconds,
            # so a spinner shows where the message will appear.
            dcc.Loading(html.Div(id=parts.MESSAGE_ID), type="dot"),
        ],
        className=theme.DUPLICATES_PAGE_CLASS,
    )


def _clicked_button() -> dict | None:
    """Return the id of the button that was really clicked, or None.

    A callback with `dash.ALL` also fires when new buttons are drawn; their
    click count is 0, and those are ignored.
    """
    if not dash.ctx.triggered or not dash.ctx.triggered[0]["value"]:
        return None
    return dash.ctx.triggered_id


def _done_so_far(values: list[str]) -> int:
    """Read how many pairs were decided from the progress bar, if it is shown."""
    return int(values[0]) if values else 0


@dash.callback(
    dash.Output(parts.BODY_ID, "children"),
    dash.Output(parts.MESSAGE_ID, "children"),
    dash.Input({"type": parts.CONFIRM_TYPE, "mark": dash.ALL}, "n_clicks"),
    dash.Input({"type": parts.KEEP_TYPE, "mark": dash.ALL}, "n_clicks"),
    dash.State(MENU_LOCATION_ID, "search"),
    dash.State({"type": parts.PROGRESS_TYPE, "index": dash.ALL}, "value"),
    prevent_initial_call=True,
)
def choose(
    _confirm: list, _keep: list, search: str | None, progress: list[str]
) -> tuple:
    """Press "Confirm duplicate" or "Not a duplicate" on the card.

    Args:
        _confirm: The confirm button's click count (only the trigger).
        _keep: The other button's click count (only the trigger).
        search: The address's query text.
        progress: The progress bar's value, as a list of none or one.

    Returns:
        The next card and the message.
    """
    button = _clicked_button()
    if button is None:
        raise dash.exceptions.PreventUpdate
    action = parts.confirm if button["type"] == parts.CONFIRM_TYPE else parts.keep
    with open_connection() as connection:
        outcome = action(connection, button["mark"])
        done = _done_so_far(progress) + int(outcome.changed)
        body = parts.page_body(connection, parts.view_from_search(search), done=done)
    return body, outcome.message


@dash.callback(
    dash.Output(parts.BODY_ID, "children", allow_duplicate=True),
    dash.Output(parts.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input({"type": parts.UNDO_TYPE, "mark": dash.ALL}, "n_clicks"),
    dash.State(MENU_LOCATION_ID, "search"),
    dash.State({"type": parts.PROGRESS_TYPE, "index": dash.ALL}, "value"),
    prevent_initial_call=True,
)
def take_back(_clicks: list, search: str | None, progress: list[str]) -> tuple:
    """Press "Undo", under the card or on a decided row.

    Args:
        _clicks: The Undo buttons' click counts (only the trigger).
        search: The address's query text.
        progress: The progress bar's value, as a list of none or one.

    Returns:
        The page body (in Review Mode, the undone pair's card) and the message.
    """
    button = _clicked_button()
    if button is None:
        raise dash.exceptions.PreventUpdate
    with open_connection() as connection:
        outcome = parts.undo(connection, button["mark"])
        done = max(_done_so_far(progress) - int(outcome.changed), 0)
        body = parts.page_body(
            connection, parts.view_from_search(search), button["mark"], done
        )
    return body, outcome.message


@dash.callback(
    dash.Output(parts.BODY_ID, "children", allow_duplicate=True),
    dash.Output(parts.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input({"type": parts.CONFIRM_ALL_TYPE, "index": dash.ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def confirm_all(_clicks: list) -> tuple:
    """Press "Confirm N without a warning" under the waiting list.

    Args:
        _clicks: The button's click count (only the trigger).

    Returns:
        The redrawn list and the message.
    """
    button = _clicked_button()
    if button is None:
        raise dash.exceptions.PreventUpdate
    with open_connection() as connection:
        outcome = parts.confirm_without_warning(connection, button["index"])
        body = parts.page_body(connection, parts.WAITING_VIEW)
    return body, outcome.message
