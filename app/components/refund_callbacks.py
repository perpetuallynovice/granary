"""The callbacks inside the refund window, shared by the pages that have one.

How it fits the app: Transactions, the Review list and Review Mode each have a refund
window of their own (Dash allows each ID only one meaning in the whole app). What
happens inside it is the same everywhere, so it is written once here and `register`
connects it for each page. Opening it and saving are the page's own, because a click
comes from another place and other things change afterwards.

The window holds in two hidden fields which refund it is about and in which currency
its figures are shown. `open_on` fills them. So nothing here has to know the page.
"""

import sqlite3

import dash
from dash.exceptions import PreventUpdate

from app.components import link_picker_view
from app.components import refund_window as view
from app.components.messages import error_alert
from app.components.transactions_grid import row_from_key
from app.database import (
    open_connection,
    read_household,
)
from finance import (
    linking,
    records,
    refund_links,
    refund_suggestions,
    refund_windows,
    search,
)
from finance.refund_guards import RowRef


def purchase_rows(refund: RowRef, text: str | None) -> list[dict]:
    """Search the purchases a refund could belong to, as rows for the results grid.

    Args:
        refund: The refund, `(transaction_id, split_id)`.
        text: What is typed in the window's search box.

    Returns:
        The results, or nothing when the refund is gone meanwhile.
    """
    with open_connection() as connection:
        try:
            frame = search.search_purchases_for_refund(connection, refund, text or "")
        except ValueError:
            return []
    return link_picker_view.result_rows(frame)


def _choices_for(
    connection: sqlite3.Connection, refund: RowRef, purchase: RowRef
) -> tuple[list[dict], str | None, str]:
    """Fill "What came back?" for a purchase.

    Args:
        connection: An open connection.
        refund: The refund.
        purchase: What was suggested or picked.

    Returns:
        The options, the chosen one (None when a piece must be chosen first), and the
        class that shows or hides the question.
    """
    shown = refund_windows.describe_purchase(connection, refund, purchase)
    options = view.choice_options(shown)
    chosen = refund_windows.first_choice(connection, refund, purchase)
    value = None if chosen is None else records.format_row_id(*chosen)
    return options, value, view.choice_row_class(options)


def open_outputs(page: str) -> list[dash.Output]:
    """List what `open_on` fills, in the same order.

    Args:
        page: One of the pages of `refund_window.py`.

    Returns:
        The outputs of the page's own "open" callback.
    """
    return [
        dash.Output(view.part_id(page, part), field)
        for part, field in (
            (view.WINDOW_ID, "is_open"),
            (view.TITLE_ID, "children"),
            (view.CHOICE_ID, "options"),
            (view.CHOICE_ID, "value"),
            (view.CHOICE_ROW_ID, "className"),
            (view.PICKER_ID, "className"),
            (view.SEARCH_ID, "value"),
            (view.RESULTS_ID, "rowData"),
            (view.RESULTS_ID, "selectedRows"),
            (view.LINK_ID, "disabled"),
            (view.REFUND_ID, "children"),
            (view.CURRENCY_ID, "children"),
        )
    ]


def open_on(refund: RowRef, currency: str, instead: bool = False) -> tuple:
    """Open the window, on the likely purchase or on the list to pick from.

    Which window a row opens is asked again here, so an old list never decides it.

    Args:
        refund: The clicked row.
        currency: The currency for the figures.
        instead: True when it opens in place of the resale window.

    Returns:
        One answer for each of `open_outputs`. `show_purchase` then adds the purchase.

    Raises:
        PreventUpdate: If the row is gone, or another window belongs to it now.
    """
    options, chosen, choice_class = [], None, view.HIDDEN_CLASS
    with open_connection() as connection:
        row = refund_windows.read_row(connection, refund)
        window = refund_windows.window_of(connection, refund)
        if row is None or (window != refund_windows.REFUND_WINDOW and not instead):
            raise PreventUpdate
        likely = refund_suggestions.find_likely_purchase(connection, refund)
        if likely is not None:
            options, chosen, choice_class = _choices_for(
                connection, refund, likely.purchase
            )
    # With no likely purchase the window opens on the list.
    results = [] if options else purchase_rows(refund, "")
    return (
        True,
        view.row_title("Refund", row),
        options,
        chosen,
        choice_class,
        view.HIDDEN_CLASS if options else "mb-3",
        "",
        results,
        [],
        True,
        records.format_row_id(*refund),
        currency,
    )


def show_purchase(
    chosen: str | None,
    options: list[dict] | None,
    is_open: bool,
    refund_key: str | None,
    currency: str | None,
) -> tuple:
    """Show the picked purchase and what linking it would change. Nothing is stored.

    Args:
        chosen: The answer to "What came back?" (`12` or `12-3`), or None.
        options: Its possible answers; empty while no purchase is picked.
        is_open: Whether the window is open (opening it shows the lines again).
        refund_key: The refund the window is about.
        currency: The currency for the figures.

    Returns:
        The purchase, the changes, whether Link is off, what Link would link, and the
        reason when these two cannot be linked.
    """
    if not is_open or not options or not refund_key:
        return None, None, True, None, None
    refund = row_from_key(refund_key)
    purchase = row_from_key(chosen or options[0]["value"])
    with open_connection() as connection:
        shown = refund_windows.describe_purchase(connection, refund, purchase)
        likely = refund_suggestions.find_likely_purchase(connection, refund)
        is_likely = likely is not None and likely.purchase[0] == purchase[0]
        reason = likely.reason if is_likely else None
        if shown is None:
            return None, None, True, None, error_alert(view.ROW_GONE_MESSAGE)
        if chosen is None:
            section = view.purchase_section(shown, reason, "")
            return section, None, True, None, None
        try:
            preview = refund_links.preview_link(connection, refund, purchase, currency)
        except refund_links.RefundLinkError as error:
            section = view.purchase_section(shown, reason, "")
            return section, None, True, None, error_alert(str(error))
    cost_cents = sum(
        abs(choice.amount_cents) for choice in shown.choices if choice.row == purchase
    )
    left = view.left_text(preview, cost_cents)
    section = view.purchase_section(shown, reason, left)
    shown_link = view.link_value(chosen, preview)
    return (
        section,
        view.changes_section(preview, read_household()),
        False,
        shown_link,
        None,
    )


def pick_another(_clicks: int, text: str | None, refund_key: str | None) -> tuple:
    """Show the search box and the list, and forget the purchase shown so far.

    Args:
        _clicks: The button's click count (only its change matters).
        text: What is typed in the window's search box.
        refund_key: The refund the window is about.

    Returns:
        The visible list with its rows, and "What came back?" emptied and hidden.
    """
    rows = purchase_rows(row_from_key(refund_key), text)
    return "mb-3", rows, [], None, view.HIDDEN_CLASS


def search_purchases(
    text: str | None, picker_class: str | None, refund_key: str | None
) -> list[dict]:
    """Fill the window's list for what was typed.

    Args:
        text: The search box's text.
        picker_class: The class of the list; while it is hidden nothing is searched.
        refund_key: The refund the window is about.

    Returns:
        The results grid's rows.
    """
    if picker_class == view.HIDDEN_CLASS:
        raise PreventUpdate
    return purchase_rows(row_from_key(refund_key), text)


def pick_purchase(selected: list[dict] | None, refund_key: str | None) -> tuple:
    """Take the purchase that was clicked in the list.

    Args:
        selected: The results grid's selected row.
        refund_key: The refund the window is about.

    Returns:
        "What came back?" with the picked row or piece chosen.
    """
    if not selected:
        raise PreventUpdate
    picked = linking.LinkTarget.from_key(selected[0]["row_key"])
    purchase = (picked.transaction_id, picked.split_id)
    with open_connection() as connection:
        return _choices_for(connection, row_from_key(refund_key), purchase)


def cancel(clicks: int | None) -> bool:
    """Close the window without changing anything.

    Args:
        clicks: Click count of Cancel.

    Returns:
        False, which closes it.
    """
    if not clicks:
        raise PreventUpdate
    return False


def register(page: str) -> None:
    """Connect everything above to one page's refund window.

    Args:
        page: One of the pages of `refund_window.py`.
    """

    def again(part: str, field: str) -> dash.Output:
        """Name a place that several callbacks fill."""
        return dash.Output(view.part_id(page, part), field, allow_duplicate=True)

    def when(part: str, field: str) -> dash.Input:
        """Name what starts a callback."""
        return dash.Input(view.part_id(page, part), field)

    def given(part: str, field: str) -> dash.State:
        """Name what a callback only reads."""
        return dash.State(view.part_id(page, part), field)

    refund = given(view.REFUND_ID, "children")
    question = [
        again(view.CHOICE_ID, "options"),
        again(view.CHOICE_ID, "value"),
        again(view.CHOICE_ROW_ID, "className"),
    ]
    dash.callback(
        dash.Output(view.part_id(page, view.PURCHASE_ID), "children"),
        dash.Output(view.part_id(page, view.CHANGES_ID), "children"),
        again(view.LINK_ID, "disabled"),
        dash.Output(view.part_id(page, view.LINK_ID), "value"),
        dash.Output(view.part_id(page, view.MESSAGE_ID), "children"),
        when(view.CHOICE_ID, "value"),
        when(view.CHOICE_ID, "options"),
        when(view.WINDOW_ID, "is_open"),
        refund,
        given(view.CURRENCY_ID, "children"),
        prevent_initial_call=True,
    )(show_purchase)
    dash.callback(
        again(view.PICKER_ID, "className"),
        again(view.RESULTS_ID, "rowData"),
        *question,
        when(view.PICK_ID, "n_clicks"),
        given(view.SEARCH_ID, "value"),
        refund,
        prevent_initial_call=True,
    )(pick_another)
    dash.callback(
        again(view.RESULTS_ID, "rowData"),
        when(view.SEARCH_ID, "value"),
        given(view.PICKER_ID, "className"),
        refund,
        prevent_initial_call=True,
    )(search_purchases)
    dash.callback(
        *question,
        when(view.RESULTS_ID, "selectedRows"),
        refund,
        prevent_initial_call=True,
    )(pick_purchase)
    dash.callback(
        again(view.WINDOW_ID, "is_open"),
        when(view.CANCEL_ID, "n_clicks"),
        prevent_initial_call=True,
    )(cancel)
