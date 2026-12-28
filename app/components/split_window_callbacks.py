"""The callbacks of the window that divides an account.

How it fits the app: `split_window.py` builds the window, this file makes it work: open,
follow the choices, Save and Cancel. Each callback only passes the choices on to
`finance/account_splits.py`, which checks them once more before anything is stored.

A *callback* is a function Dash runs when something on the page changes. `ALL` in an id
means "every such part on the page"; the callback then gets a list.
"""

import dash
from dash import ALL, MATCH, ClientsideFunction, Input, Output, State
from dash.exceptions import PreventUpdate

from app.components import split_window as view
from app.components.messages import error_alert
from app.database import open_connection
from app.visuals import frame
from finance import account_splits
from finance.account_splits import SplitError
from finance.money_purpose import METHOD_HOLDINGS, WHOLE, HoldingKey


def _read_account_id(text: object) -> int:
    """Read the account's number from the hidden field.

    Raises:
        SplitError: If it is no number, because the browser sent something else.
    """
    try:
        return int(str(text))
    except ValueError:
        raise SplitError(account_splits.NOT_POSSIBLE_TEXT) from None


def chosen_marks(inputs: list[dict]) -> dict[HoldingKey, str | None]:
    """Read what each holding is marked as.

    Args:
        inputs: The switches as Dash lists them: each with its id and its ticked boxes.

    Returns:
        Holding key -> its mark, or None without one.
    """
    marks = {}
    for item in inputs:
        ticked = item.get("value") or []
        key = (item["id"]["kind"], item["id"]["key"])
        marks[key] = ticked[-1] if ticked else None
    return marks


@dash.callback(
    Output(view.WINDOW_ID, "is_open"),
    Output(view.TITLE_ID, "children"),
    Output(view.CONTENT_ID, "children"),
    Output(view.MESSAGE_ID, "children"),
    Input(view.open_id(ALL, ALL, ALL), "n_clicks"),
    prevent_initial_call=True,
)
def open_window(_clicks: list[int | None]) -> tuple:
    """Open the window for the account whose button was clicked.

    Returns:
        Open, the heading, the contents, and an empty message.

    Raises:
        PreventUpdate: If buttons only appeared on the page and none was clicked.
    """
    if not dash.ctx.triggered or not dash.ctx.triggered[0]["value"]:
        raise PreventUpdate
    account_id = dash.ctx.triggered_id["account"]
    with open_connection() as connection:
        try:
            window = account_splits.read_window(connection, account_id)
        except SplitError as error:
            return True, "", [], error_alert(str(error))
    return True, view.title(window), view.content(window), None


@dash.callback(
    Output(view.WINDOW_ID, "is_open", allow_duplicate=True),
    Input(view.CANCEL_ID, "n_clicks"),
    prevent_initial_call=True,
)
def cancel(_clicks: int | None) -> bool:
    """Close the window. Nothing was stored, so nothing has to be undone."""
    return False


# This one runs in the browser, so the switch follows a click at once.
dash.clientside_callback(
    ClientsideFunction(namespace="splitWindow", function_name="keepNewest"),
    Output(view.mark_id(MATCH, MATCH), "value"),
    Input(view.mark_id(MATCH, MATCH), "value"),
    prevent_initial_call=True,
)


@dash.callback(
    Output(view.MARKS_ID, "hidden"),
    Output(view.PERCENT_ROW_ID, "hidden"),
    Output(view.REST_ID, "children"),
    Output(view.LIVE_ID, "children"),
    Input(view.METHOD_ID, "value"),
    Input(view.PERCENT_ID, "value"),
    Input(view.mark_id(ALL, ALL), "value"),
    State(view.ACCOUNT_ID, "value"),
)
def follow_choices(
    method: str, percent_text: str | None, _ticked: list, account_text: str
) -> tuple:
    """Show the chosen method, and the totals it would give. Nothing is stored.

    Args:
        method: The chosen method.
        percent_text: What stands in the percentage field.
        _ticked: The switches; they are read with their ids from `dash.ctx`.
        account_text: Which account the window is about.

    Returns:
        Which of the two methods is hidden, the rest of the percentage, and the totals.
    """
    chosen = chosen_marks(dash.ctx.inputs_list[2])
    marks = {key: purpose for key, purpose in chosen.items() if purpose}
    is_by_marks = method == METHOD_HOLDINGS
    try:
        percent = account_splits.read_percent(percent_text)
    except SplitError:
        # Half typed: no message yet, Save says it.
        percent = None
    with open_connection() as connection:
        try:
            window = account_splits.read_window(
                connection, _read_account_id(account_text)
            )
        except SplitError as error:
            return not is_by_marks, is_by_marks, "", error_alert(str(error))

    parts = None
    if is_by_marks or percent is not None:
        parts = account_splits.window_parts(window, method, percent or 0, marks)
    note = view.unmarked_note(window, marks) if is_by_marks else None
    rest = view.UNKNOWN if percent is None else str(WHOLE - percent)
    return not is_by_marks, is_by_marks, rest, [note, view.totals(window, parts)]


@dash.callback(
    Output(view.WINDOW_ID, "is_open", allow_duplicate=True),
    Output(view.MESSAGE_ID, "children", allow_duplicate=True),
    Output(frame.part_id(frame.TURN_TYPE, ALL), "data"),
    Input(view.SAVE_ID, "n_clicks"),
    State(view.METHOD_ID, "value"),
    State(view.PERCENT_ID, "value"),
    State(view.mark_id(ALL, ALL), "value"),
    State(view.ACCOUNT_ID, "value"),
    State(frame.part_id(frame.TURN_TYPE, ALL), "data"),
    State(frame.part_id(frame.PLACE_TYPE, ALL), "data-visual"),
    prevent_initial_call=True,
)
def save(
    clicks: int | None,
    method: str,
    percent_text: str | None,
    _ticked: list,
    account_text: str,
    turns: list[int | None],
    visual_keys: list[str],
) -> tuple:
    """Store the choices and draw every copy of the visual again.

    Args:
        clicks: How often Save was clicked.
        method: The chosen method.
        percent_text: The typed percentage.
        _ticked: The switches; they are read with their ids from `dash.ctx`.
        account_text: Which account the window is about.
        turns: The turn number of each place; None where it has not come yet.
        visual_keys: Which visual stands in each place, in the same order.

    Returns:
        Whether the window stays open, a message when it was refused, and the turn
        numbers: raised where this visual stands, which makes `draw_place` draw it.

    Raises:
        PreventUpdate: If Save was not clicked.
    """
    if not clicks:
        raise PreventUpdate
    same = [dash.no_update] * len(turns)
    marks = chosen_marks(dash.ctx.states_list[2])
    with open_connection() as connection:
        try:
            account_id = _read_account_id(account_text)
            account_splits.save_split(
                connection, account_id, method, percent_text, marks
            )
        except SplitError as error:
            return True, error_alert(str(error)), same
    raised = [
        turn + 1 if turn and key == view.VISUAL_KEY else dash.no_update
        for turn, key in zip(turns, visual_keys, strict=True)
    ]
    return False, None, raised
