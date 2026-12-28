"""The callbacks of "Change category" that every page with ticked rows shares.

How it fits the app: Transactions and Review both have the line "3 ticked · Change
category · Untick all" and its window (`app/components/bulk_category_window.py`).
Unticking, opening, choosing and cancelling work the same on both, so they are written
once here. Saving and Undo also read the page's list again, so each page has its own.

A word for a beginner: a *callback* is a function Dash runs when something on the page
changes. Usually it is announced with `@dash.callback(...)` above the function. Here
`register` announces the same functions once for each page, with that page's IDs.
"""

import dash
from dash.exceptions import PreventUpdate

from app.components import bulk_category_window as view
from app.database import open_connection
from finance import bulk_categories, categories


def register(page: str, grid_id: str) -> None:
    """Connect the shared callbacks to one page's line, window and list.

    Args:
        page: `bulk_category_window.TRANSACTIONS` or `REVIEW`.
        grid_id: The ID of that page's list.
    """

    def part(name: str) -> str:
        """Name one part on this page."""
        return view.part_id(page, name)

    dash.callback(
        dash.Output(grid_id, "selectedRows"),
        dash.Input(part(view.UNTICK), "n_clicks"),
        prevent_initial_call=True,
    )(untick_all)
    dash.callback(
        dash.Output(grid_id, "selectedRows", allow_duplicate=True),
        dash.Input(grid_id, "rowData"),
        dash.State(grid_id, "selectedRows"),
        prevent_initial_call=True,
    )(untick_rows_that_left)
    dash.callback(
        dash.Output(part(view.WINDOW), "is_open"),
        dash.Output(part(view.TITLE), "children"),
        dash.Output(part(view.NOTE), "children"),
        dash.Output(part(view.CHOICE), "options"),
        dash.Output(part(view.CHOICE), "value"),
        dash.Output(part(view.PROBLEM), "children"),
        dash.Input(part(view.CHANGE), "n_clicks"),
        dash.State(grid_id, "selectedRows"),
        prevent_initial_call=True,
    )(open_bulk_window)
    dash.callback(
        dash.Output(part(view.SAVE), "disabled"),
        dash.Input(part(view.CHOICE), "value"),
        dash.Input(part(view.TITLE), "children"),
        dash.State(grid_id, "selectedRows"),
    )(allow_bulk_save)
    dash.callback(
        dash.Output(part(view.WINDOW), "is_open", allow_duplicate=True),
        dash.Input(part(view.CANCEL), "n_clicks"),
        prevent_initial_call=True,
    )(cancel_bulk_window)


def untick_all(_clicks: int) -> list:
    """Untick every row."""
    return []


def untick_rows_that_left(rows: list[dict] | None, selected: list[dict] | None) -> list:
    """Untick rows that a search or filter took out of the list.

    The grid remembers its ticked rows and ticks them again whenever it can, so
    without this a row could be changed while it is not on the screen.

    Args:
        rows: The rows the list has now.
        selected: The ticked rows.

    Returns:
        The ticked rows that are still in the list, as they are now.
    """
    now = {row["row_key"]: row for row in rows or []}
    ticked = selected or []
    kept = [now[row["row_key"]] for row in ticked if row["row_key"] in now]
    if len(kept) == len(ticked):
        raise PreventUpdate
    return kept


def open_bulk_window(_clicks: int, selected: list[dict] | None) -> tuple:
    """Open the window on the ticked rows.

    Args:
        _clicks: The button's click count (only its change matters).
        selected: The ticked rows.

    Returns:
        Everything the window shows.
    """
    ticked = view.ticked_refs(selected)
    if not ticked:
        raise PreventUpdate
    with open_connection() as connection:
        check = bulk_categories.check_rows(connection, ticked)
        choices = categories.category_choices(connection)
    return (
        True,
        view.title_text(check),
        view.left_alone_text(len(ticked), check),
        [{"label": name, "value": name} for name in choices],
        None,
        None,
    )


def allow_bulk_save(
    choice: str | None, _title: str | None, selected: list[dict] | None
) -> bool:
    """Switch Save on once a category is chosen and some row can change.

    Args:
        choice: The chosen category.
        _title: The window's title (only its change matters: the window opened).
        selected: The ticked rows.

    Returns:
        True to keep Save off.
    """
    if not choice:
        return True
    with open_connection() as connection:
        ticked = view.ticked_refs(selected)
        return not bulk_categories.check_rows(connection, ticked).can_change


def cancel_bulk_window(_clicks: int) -> bool:
    """Close the window without changing anything."""
    return False
