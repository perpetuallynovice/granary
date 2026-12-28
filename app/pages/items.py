"""The Items page: what each thing bought (and maybe resold) really cost.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* reads inputs, calls one `finance/` function, and hands the result
to a display piece. The sums are `queries.get_item_summary`; the grid rows and
sentences are `app/components/items_view.py`.
"""

import dash
import dash_bootstrap_components as dbc
from dash import ctx, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import items_view, page_heading, window_buttons
from app.components.filter_bar import SETTINGS_ID, filters_from_settings
from app.components.grid import (
    build_grid,
    edited_value,
    follow_rows,
    grid_height_for_rows,
    quiet_table,
)
from app.components.messages import error_alert, success_alert
from app.components.transactions_grid import clicked_row, left_out_message
from app.database import open_connection, read_household
from finance import items, queries

COUNT_MODE_ID = "items-count-mode"
ADD_NAME_ID = "items-add-name"
ADD_ID = "items-add"
TOTALS_ID = "items-totals"
DELETE_ID = "items-delete"
DELETE_CONFIRM_ID = "items-delete-confirm"
DELETE_YES_ID = "items-delete-yes"
DELETE_NO_ID = "items-delete-no"
MESSAGE_ID = "items-message"
SELECT_ITEM_MESSAGE = "Select an item first."

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/items",
    name="Items",
    order=5,
    menu_tab="/transactions",
    menu_label="Items",
    menu_icon="items",
)


def _delete_section() -> list:
    """Build "Delete item" and the question it asks first.

    Returns:
        The button and a hidden confirm section.
    """
    return [
        dbc.Button(
            "Delete item", id=DELETE_ID, color=theme.ERROR_COLOR, className="mt-2"
        ),
        dbc.Collapse(
            html.Div(
                [
                    html.Span(
                        "Delete this item? Its links go; the rows stay.",
                        className="me-2",
                    ),
                    dbc.Button(
                        "Yes, delete item", id=DELETE_YES_ID, color=theme.ERROR_COLOR
                    ),
                    window_buttons.quiet_button("No, keep it", DELETE_NO_ID),
                ],
                className="mt-2",
            ),
            id=DELETE_CONFIRM_ID,
            is_open=False,
        ),
    ]


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The count switch, the add form, the totals, the item grid, the delete
        button, and the grid of the selected item's linked rows.
    """
    return html.Div(
        [
            page_heading.heading("Items"),
            page_heading.card(
                dbc.RadioItems(
                    id=COUNT_MODE_ID,
                    options=items_view.COUNT_MODE_CHOICES,
                    value=items_view.COUNT_ALL_TIME,
                    inline=True,
                    className="mb-2",
                ),
                dbc.InputGroup(
                    [
                        dbc.Input(id=ADD_NAME_ID, placeholder="New item, such as Van"),
                        dbc.Button("Add item", id=ADD_ID),
                        dbc.Button(
                            "Add cash entry",
                            id="items-add-cash",
                            href="/cash-entry",
                            outline=True,
                            color=theme.SECONDARY_BUTTON_COLOR,
                        ),
                    ],
                    className="mb-2",
                ),
                html.Div(id=TOTALS_ID, className="mb-2"),
                html.Div(id=MESSAGE_ID),
                *quiet_table(
                    build_grid(
                        items_view.ITEMS_GRID_ID,
                        items_view.ITEM_GRID_COLUMNS,
                        items_view.NO_ITEMS_MESSAGE,
                        row_selection=True,
                        fixed_row_sizes=True,
                        height=_items_height(0),
                        row_height_px=theme.ITEMS_ROW_HEIGHT_PX,
                        fit_width=True,
                    ),
                    items_view.NO_ITEMS_MESSAGE,
                    *_delete_section(),
                ),
            ),
            page_heading.card(
                html.H5("Rows linked to the selected item"),
                *quiet_table(
                    build_grid(
                        items_view.ROWS_GRID_ID,
                        items_view.LINKED_ROW_COLUMNS,
                        items_view.NO_LINKED_ROWS_MESSAGE,
                        fit_width=True,
                        height=theme.PAGE_LIST_HEIGHT,
                    ),
                    items_view.NO_LINKED_ROWS_MESSAGE,
                ),
            ),
        ]
    )


def _items_height(row_count: int) -> str:
    """Work out the item list's height: a header and its two-line rows."""
    return grid_height_for_rows(
        row_count,
        theme.ITEMS_GRID_ROW_LIMIT,
        row_height_px=theme.ITEMS_ROW_HEIGHT_PX,
        heading_rows=1,
    )


follow_rows(items_view.ITEMS_GRID_ID)
follow_rows(items_view.ROWS_GRID_ID)


def _read_items(settings: dict, count_mode: str) -> tuple[list[dict], str]:
    """Read the item rows and totals line.

    Args:
        settings: The filter Store's data.
        count_mode: `all` for all time, `selected` for the chosen dates.

    Returns:
        The grid rows and the totals text (with the left-out note, if any).
    """
    filters = filters_from_settings(settings, read_household())
    if count_mode == items_view.COUNT_ALL_TIME:
        filters = queries.all_time(filters)
    with open_connection() as connection:
        summary = queries.get_item_summary(connection, filters)
    totals = queries.get_item_totals(summary, filters.currency)
    text = items_view.totals_text(totals)
    note = left_out_message(totals["rows_left_out"], totals["currency"])
    return items_view.item_rows(summary), f"{text}. {note}".strip()


@dash.callback(
    dash.Output(items_view.ITEMS_GRID_ID, "style"),
    dash.Input(items_view.ITEMS_GRID_ID, "rowData"),
)
def size_item_grid(rows: list[dict] | None) -> dict:
    """Make the item list only as tall as its rows, up to a limit.

    It listens to `rowData` because every callback that refills the list
    (show, edit, add, delete, unlink) already writes it, so the height
    follows all of them without touching them. No database is read.

    Args:
        rows: The item grid's rows (None before the first fill).

    Returns:
        The grid's new `style`, holding its height.
    """
    return {"height": _items_height(len(rows or []))}


@dash.callback(
    dash.Output(items_view.ITEMS_GRID_ID, "rowData"),
    dash.Output(TOTALS_ID, "children"),
    dash.Input(SETTINGS_ID, "data"),
    dash.Input(COUNT_MODE_ID, "value"),
)
def show_items(settings: dict, count_mode: str) -> tuple:
    """Fill the item grid and totals for the filters and count mode.

    Args:
        settings: The filter Store's data.
        count_mode: `all` or `selected`.

    Returns:
        The grid rows and the totals line.
    """
    return _read_items(settings, count_mode)


@dash.callback(
    dash.Output(items_view.ITEMS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(TOTALS_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children"),
    dash.Input(items_view.ITEMS_GRID_ID, "cellValueChanged"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(COUNT_MODE_ID, "value"),
    prevent_initial_call=True,
)
def save_item_edit(
    changes: list[dict] | None, settings: dict, count_mode: str
) -> tuple:
    """Save an edited cell, then show the stored rows again.

    A refused edit leaves the stored value in place (the grid is refilled).

    Args:
        changes: The grid's list of cell changes.
        settings: The filter Store's data.
        count_mode: `all` or `selected`.

    Returns:
        The grid rows, the totals line, and an error message (or nothing).
    """
    if not changes:
        raise PreventUpdate
    message = None
    try:
        with open_connection() as connection:
            for change in changes:
                field = items_view.EDIT_FIELDS[change["colId"]]
                items.update_item(
                    connection,
                    int(change["data"]["item_id"]),
                    field,
                    edited_value(change),
                    settings["currency"],
                )
    except items.ItemError as error:
        message = error_alert(str(error))
    rows, totals = _read_items(settings, count_mode)
    return rows, totals, message


@dash.callback(
    dash.Output(items_view.ITEMS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(TOTALS_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(ADD_NAME_ID, "value"),
    dash.Input(ADD_ID, "n_clicks"),
    dash.State(ADD_NAME_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(COUNT_MODE_ID, "value"),
    prevent_initial_call=True,
)
def add_item(_clicks: int, name: str | None, settings: dict, count_mode: str) -> tuple:
    """Add an item with the typed name.

    Args:
        _clicks: The button's click count (only its change matters).
        name: The typed name.
        settings: The filter Store's data.
        count_mode: `all` or `selected`.

    Returns:
        The grid rows, the totals line, a message, and the cleared name box.
    """
    try:
        with open_connection() as connection:
            items.add_item(connection, name or "")
    except items.ItemError as error:
        return dash.no_update, dash.no_update, error_alert(str(error)), dash.no_update
    rows, totals = _read_items(settings, count_mode)
    return rows, totals, success_alert("Item added."), ""


@dash.callback(
    dash.Output(DELETE_CONFIRM_ID, "is_open"),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(DELETE_ID, "n_clicks"),
    dash.Input(DELETE_NO_ID, "n_clicks"),
    dash.State(items_view.ITEMS_GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def toggle_delete_question(
    _delete: int | None, _keep: int | None, selected: list[dict] | None
) -> tuple:
    """Ask "Delete this item?" before anything is deleted.

    Args:
        _delete: Click count of "Delete item".
        _keep: Click count of "No, keep it".
        selected: The selected item row.

    Returns:
        Whether to show the question, and a message when nothing is selected.
    """
    if ctx.triggered_id == DELETE_NO_ID:
        return False, None
    if not selected:
        return False, error_alert(SELECT_ITEM_MESSAGE)
    return True, None


@dash.callback(
    dash.Output(items_view.ITEMS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(TOTALS_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(DELETE_CONFIRM_ID, "is_open", allow_duplicate=True),
    dash.Input(DELETE_YES_ID, "n_clicks"),
    dash.State(items_view.ITEMS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(COUNT_MODE_ID, "value"),
    prevent_initial_call=True,
)
def delete_item(
    _clicks: int, selected: list[dict] | None, settings: dict, count_mode: str
) -> tuple:
    """Delete the selected item after the question was answered "Yes".

    Args:
        _clicks: The button's click count (only its change matters).
        selected: The selected item row.
        settings: The filter Store's data.
        count_mode: `all` or `selected`.

    Returns:
        The grid rows, the totals line, a message, and the question closed.
    """
    if not selected:
        raise PreventUpdate
    with open_connection() as connection:
        removed = items.delete_item(connection, int(selected[0]["item_id"]))
    rows, totals = _read_items(settings, count_mode)
    return (
        rows,
        totals,
        success_alert(f"Item deleted ({removed} links removed)."),
        False,
    )


@dash.callback(
    dash.Output(items_view.ROWS_GRID_ID, "rowData"),
    dash.Input(items_view.ITEMS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
)
def show_item_rows(selected: list[dict] | None, settings: dict) -> list[dict]:
    """Show the rows linked to the selected item.

    Args:
        selected: The selected item row.
        settings: The filter Store's data (for the reporting currency).

    Returns:
        The linked-rows grid's rows (none when nothing is selected).
    """
    if not selected:
        return []
    with open_connection() as connection:
        frame = queries.get_item_rows(
            connection, int(selected[0]["item_id"]), settings["currency"]
        )
    return items_view.item_row_rows(frame)


@dash.callback(
    dash.Output(items_view.ROWS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(items_view.ITEMS_GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(TOTALS_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(items_view.ROWS_GRID_ID, "cellClicked"),
    dash.State(items_view.ITEMS_GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(COUNT_MODE_ID, "value"),
    prevent_initial_call=True,
)
def unlink_item_row(
    click: dict | None,
    selected: list[dict] | None,
    settings: dict,
    count_mode: str,
) -> tuple:
    """Unlink the clicked row from the selected item.

    Args:
        click: The linked-rows grid's last cell click.
        selected: The selected item row.
        settings: The filter Store's data.
        count_mode: `all` or `selected`.

    Returns:
        The linked rows left, the refreshed items and totals, and an empty message;
        or only the reason, when the row is a refund that follows its purchase.
    """
    row = clicked_row(click, (items_view.UNLINK_COLUMN,))
    if row is None or not selected:
        raise PreventUpdate
    item_id = int(selected[0]["item_id"])
    with open_connection() as connection:
        try:
            items.unlink_transaction(connection, row[0], row[1])
        except items.ItemError as error:
            return (*[dash.no_update] * 3, error_alert(str(error)))
        frame = queries.get_item_rows(connection, item_id, settings["currency"])
    item_rows, totals = _read_items(settings, count_mode)
    return items_view.item_row_rows(frame), item_rows, totals, None
