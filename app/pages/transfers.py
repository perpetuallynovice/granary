"""The Transfers page: transfers between our own accounts.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* reads inputs, calls one `finance/` function, and hands the result
to a display piece. The logic lives in `finance/transfers.py` and
`app/components/transfers_view.py`. There are no pop-up dialogs: every result
is a message on the page.
"""

import sqlite3
from collections.abc import Callable

import dash
import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import page_heading
from app.components import transfers_view as view
from app.components.filter_bar import SETTINGS_ID, filters_from_settings
from app.components.grid import build_grid, follow_rows, quiet_table
from app.components.messages import error_alert, success_alert
from app.database import open_connection, read_household
from finance import transfers

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/transfers",
    name="Transfers",
    order=4.5,
    menu_tab="/transactions",
    menu_label="Transfers",
    menu_icon="transfers",
)


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The Find transfers button, the pairs grid, and the choices grid.
    """
    return html.Div(
        [
            page_heading.heading("Transfers"),
            page_heading.card(
                html.P(
                    "A transfer is money moving between two of your own accounts. "
                    "It is left out of spending and income."
                ),
                dbc.Button("Find transfers now", id=view.DETECT_ID),
                html.Div(id=view.MESSAGE_ID, className="mt-2"),
                *quiet_table(
                    build_grid(
                        view.PAIRS_GRID_ID,
                        view.PAIRS_GRID_COLUMNS,
                        view.NO_PAIRS_MESSAGE,
                        row_selection=True,
                        fit_width=True,
                        height=theme.PAGE_LIST_HEIGHT,
                    ),
                    view.NO_PAIRS_MESSAGE,
                    dbc.Button("Not a transfer", id=view.REJECT_ID, className="mt-2"),
                ),
            ),
            page_heading.card(
                html.H5("Needs your choice"),
                html.Div(id=view.NOTE_ID, className="small"),
                *quiet_table(
                    build_grid(
                        view.CHOICES_GRID_ID,
                        view.CHOICES_GRID_COLUMNS,
                        view.NO_CHOICES_MESSAGE,
                        row_selection=True,
                        fit_width=True,
                        height=theme.PAGE_LIST_HEIGHT,
                    ),
                    view.NO_CHOICES_MESSAGE,
                    html.Div(
                        [
                            dbc.Button(
                                "Pair these", id=view.CHOOSE_ID, className="me-2"
                            ),
                            dbc.Button("Not a pair", id=view.NOT_A_PAIR_ID),
                        ],
                        className="mt-2",
                    ),
                ),
            ),
        ]
    )


follow_rows(view.PAIRS_GRID_ID)
follow_rows(view.CHOICES_GRID_ID)


def _current_grids(
    connection: sqlite3.Connection, settings: dict
) -> tuple[list[dict], list[dict], str]:
    """Read both grids' rows and the note under "Needs your choice".

    Args:
        connection: The callback's open connection.
        settings: The filter Store's data.

    Returns:
        The pairs rows, the choices rows, and the text saying how many rows
        could not be checked for lack of an exchange rate (empty if none).
    """
    filters = filters_from_settings(settings, read_household())
    pairs = transfers.list_pairs(connection, filters)
    waiting = transfers.get_waiting_choices(connection)
    note = view.rows_without_rate_text(waiting.rows_without_rate)
    return view.pair_rows(pairs), view.choice_rows(waiting.choices), note


def _act_on_selected_row(
    selected_rows: list[dict] | None,
    action: Callable[[sqlite3.Connection, dict], None],
    success_message: str,
    settings: dict,
) -> tuple:
    """Run one button's action on the selected row, then refresh both grids.

    The three row buttons ("Not a transfer", "Pair these", "Not a pair") all
    follow these same steps, so they live here once. Each button passes the
    `finance/transfers.py` call it makes as `action`: a function that is
    given the open connection and the selected row.

    Args:
        selected_rows: The grid's selected rows (at most one).
        action: What to do with the selected row.
        success_message: What to say when it worked.
        settings: The filter Store's data.

    Returns:
        The message, both grids' rows, and the note (the last three are
        left alone when nothing changed).
    """
    nothing = (dash.no_update, dash.no_update, dash.no_update)
    if not selected_rows:
        return (error_alert(view.SELECT_A_ROW_MESSAGE), *nothing)
    with open_connection() as connection:
        try:
            action(connection, selected_rows[0])
        except transfers.TransferError as error:
            return (error_alert(str(error)), *nothing)
        pairs, choices, note = _current_grids(connection, settings)
    return success_alert(success_message), pairs, choices, note


@dash.callback(
    dash.Output(view.PAIRS_GRID_ID, "rowData"),
    dash.Output(view.CHOICES_GRID_ID, "rowData"),
    dash.Output(view.NOTE_ID, "children"),
    dash.Input(SETTINGS_ID, "data"),
)
def show_transfers(settings: dict) -> tuple[list[dict], list[dict], str]:
    """Fill both grids when the page opens or the filters change.

    Args:
        settings: The filter Store's data.

    Returns:
        The pairs rows, the choices rows, and the no-rate note.
    """
    with open_connection() as connection:
        return _current_grids(connection, settings)


@dash.callback(
    dash.Output(view.MESSAGE_ID, "children"),
    dash.Output(view.PAIRS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.CHOICES_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.NOTE_ID, "children", allow_duplicate=True),
    dash.Input(view.DETECT_ID, "n_clicks"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def find_transfers(n_clicks: int | None, settings: dict) -> tuple:
    """Look for new transfers now.

    Args:
        n_clicks: How many times the button was clicked (unused).
        settings: The filter Store's data.

    Returns:
        The message, both grids' rows, and the no-rate note.
    """
    with open_connection() as connection:
        result = transfers.detect_transfers(connection)
        pairs, choices, note = _current_grids(connection, settings)
    return success_alert(view.detection_message(result)), pairs, choices, note


@dash.callback(
    dash.Output(view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(view.PAIRS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.CHOICES_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.NOTE_ID, "children", allow_duplicate=True),
    dash.Input(view.REJECT_ID, "n_clicks"),
    dash.State(view.PAIRS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def reject_selected_pair(
    n_clicks: int | None, selected_rows: list[dict] | None, settings: dict
) -> tuple:
    """Undo the selected transfer ("Not a transfer").

    Args:
        n_clicks: How many times the button was clicked (unused).
        selected_rows: The pairs grid's selected rows (at most one).
        settings: The filter Store's data.

    Returns:
        The message, both grids' rows, and the no-rate note.
    """

    def undo(connection: sqlite3.Connection, row: dict) -> None:
        transfers.reject_pair(connection, row["pair_id"])

    return _act_on_selected_row(
        selected_rows, undo, view.TRANSFER_UNDONE_MESSAGE, settings
    )


@dash.callback(
    dash.Output(view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(view.PAIRS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.CHOICES_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.NOTE_ID, "children", allow_duplicate=True),
    dash.Input(view.CHOOSE_ID, "n_clicks"),
    dash.State(view.CHOICES_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def choose_selected(
    n_clicks: int | None, selected_rows: list[dict] | None, settings: dict
) -> tuple:
    """Apply the selected possible pair ("Pair these").

    Args:
        n_clicks: How many times the button was clicked (unused).
        selected_rows: The choices grid's selected rows (at most one).
        settings: The filter Store's data.

    Returns:
        The message, both grids' rows, and the no-rate note.
    """

    def pair(connection: sqlite3.Connection, row: dict) -> None:
        transfers.choose_pair(connection, view.candidate_from_row(row))

    return _act_on_selected_row(selected_rows, pair, view.PAIR_CHOSEN_MESSAGE, settings)


@dash.callback(
    dash.Output(view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(view.PAIRS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.CHOICES_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(view.NOTE_ID, "children", allow_duplicate=True),
    dash.Input(view.NOT_A_PAIR_ID, "n_clicks"),
    dash.State(view.CHOICES_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def reject_selected_candidate(
    n_clicks: int | None, selected_rows: list[dict] | None, settings: dict
) -> tuple:
    """Say the selected possible pair is not a transfer ("Not a pair").

    Args:
        n_clicks: How many times the button was clicked (unused).
        selected_rows: The choices grid's selected rows (at most one).
        settings: The filter Store's data.

    Returns:
        The message, both grids' rows, and the no-rate note.
    """

    def not_a_pair(connection: sqlite3.Connection, row: dict) -> None:
        transfers.reject_candidate(connection, view.candidate_from_row(row))

    return _act_on_selected_row(
        selected_rows, not_a_pair, view.NOT_A_PAIR_MESSAGE, settings
    )
