"""The Review page: every row that waits for a decision, as a list.

Like every page file, this only arranges pieces and holds short callbacks. A *callback*
reads inputs, calls one function, and hands the result to a display piece. Which rows
are here is decided by `finance/review_queue.py`, saving is `finance/review_choices.py`,
and the drawing is in `app/components/review_view.py`.

How the page is drawn, step by step:

1. `layout` reads the address and gives an almost empty page.
2. The browser fills in this tab's own code (`review_list.js`), because "Delay" is
   remembered for each tab (`app/components/review_session.py`).
3. `draw_page` draws the list, or one card for Review Mode, for that tab.

After a choice only the parts that changed are sent again, so the list keeps its place,
its sorting and its filters. Dates and a person are ignored here, so no waiting row is
ever hidden.
"""

import sqlite3
from dataclasses import asdict, replace

import dash
from dash import ctx, dcc, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import (
    bulk_callbacks,
    bulk_category_window,
    category_window,
    job_warnings,
    refund_callbacks,
    refund_window,
    review_actions,
    review_card,
    review_card_callbacks,
    review_session,
    review_view,
    same_shop_callbacks,
)
from app.components.break_up_view import HIDDEN_CLASS
from app.components.grid import edited_value
from app.components.messages import error_alert, saving_window
from app.components.review_actions import Outcome
from app.components.review_view import (
    BULK_PAGE,
    CATEGORIES_PAGE,
    REFUND_PAGE,
    ReviewView,
)
from app.components.transactions_grid import row_from_key
from app.database import open_connection
from finance import (
    categories,
    category_jobs,
    extra_categories,
    queries,
    review_queue,
)
from finance.review_queue import ReviewRow

# menu_tab: the main tab this page sits under in the menu. The order puts it
# just after Transactions (order 3).
dash.register_page(
    __name__,
    path="/review",
    name="Review",
    order=3.5,
    menu_tab="/transactions",
    menu_label="Review",
    menu_icon="review",
)


# Review Mode's callbacks. Importing the files is enough for Dash to know them; the
# names are kept so that it is plain where they are.
CARD_CALLBACKS = (review_card_callbacks, same_shop_callbacks)


def bulk_id(part: str) -> str:
    """Name one part of this page's "Change category" line or window."""
    return bulk_category_window.part_id(BULK_PAGE, part)


def window_id(part: str) -> str:
    """Name one part of this page's Categories window."""
    return category_window.part_id(CATEGORIES_PAGE, part)


def refund_id(part: str) -> str:
    """Name one part of this page's refund window."""
    return refund_window.part_id(REFUND_PAGE, part)


def layout(
    show: str | None = None,
    own: str | None = None,
    view: str | None = None,
    order: str | None = None,
    **_other: object,
) -> html.Div:
    """Build the page (Dash calls this each time the address changes).

    Args:
        show: The address's `show` value: all, money-in or refunds.
        own: `1` ticks the box for Claude's own decisions.
        view: `cards` opens Review Mode.
        order: `oldest` starts Review Mode with the oldest row.

    Returns:
        The warnings and an empty body. `draw_page` fills it.
    """
    asked = review_view.view_from_address(show, own, view, order)
    with open_connection() as connection:
        warning_box = job_warnings.build(category_jobs.warnings(connection))
    return html.Div(
        [
            # Holds what the address asks for: filters only, never data.
            dcc.Store(id=review_view.VIEW_ID, data=asdict(asked)),
            html.Div(id=review_view.TAB_ID, hidden=True),
            # Sends the browser to another address when the box is ticked.
            dcc.Location(id=review_view.GO_ID, refresh="callback-nav"),
            html.Div(warning_box, id=review_view.WARNINGS_ID),
            html.Div(id=review_view.BODY_ID),
        ],
        className=theme.REVIEW_PAGE_CLASS,
    )


# This tab's code comes from the browser. See `review_session.py` for what it is.
dash.clientside_callback(
    dash.ClientsideFunction("reviewPage", "tabCode"),
    dash.Output(review_view.TAB_ID, "children"),
    dash.Input(review_view.TAB_ID, "id"),
)


def read_rows(
    connection: sqlite3.Connection, view: ReviewView, tab: str | None
) -> list[ReviewRow]:
    """Read the rows of the page, with this tab's delayed rows last.

    Args:
        connection: The callback's own connection.
        view: What the address asks for.
        tab: This tab's code.

    Returns:
        The rows in their order.
    """
    delayed = review_session.delayed_rows(tab)
    # Only the cards have an order to choose; the list sorts by its columns.
    oldest_first = view.is_cards and view.oldest_first
    return review_queue.read_queue(
        connection, view.show, view.with_own, delayed, oldest_first
    )


@dash.callback(
    dash.Output(review_view.BODY_ID, "children"),
    dash.Input(review_view.TAB_ID, "children"),
    dash.State(review_view.VIEW_ID, "data"),
    prevent_initial_call=True,
)
def draw_page(tab: str | None, view_data: dict) -> html.Div:
    """Draw the page once the browser has said which tab this is.

    Args:
        tab: This tab's code.
        view_data: What the address asks for.

    Returns:
        The list, or the first card.
    """
    view = ReviewView(**view_data)
    with open_connection() as connection:
        rows = read_rows(connection, view, tab)
        if view.is_cards:
            return review_card.card_body(connection, view, rows)
        choices = categories.category_choices(connection)
        return review_view.list_body(connection, view, rows, choices)


# Once the list is drawn, the browser chooses the columns that fit.
dash.clientside_callback(
    dash.ClientsideFunction("reviewPage", "fitWhenDrawn"),
    dash.Input(review_view.BODY_ID, "children"),
    dash.State(review_view.VIEW_ID, "data"),
    prevent_initial_call=True,
)


@dash.callback(
    dash.Output(review_view.GO_ID, "href"),
    dash.Input(review_view.OWN_ID, "value"),
    dash.State(review_view.VIEW_ID, "data"),
    prevent_initial_call=True,
)
def show_own_decisions(is_ticked: bool, view_data: dict) -> str:
    """Add or leave out what Claude decided by itself.

    Args:
        is_ticked: Whether the box is ticked.
        view_data: What the address asks for now.

    Returns:
        The new address.
    """
    view = ReviewView(**view_data)
    # Drawing the page also fires this callback; then nothing was clicked.
    if bool(is_ticked) == view.with_own:
        raise PreventUpdate
    return replace(view, with_own=bool(is_ticked)).address


# --- after a change --------------------------------------------------------------

# Everything a change can alter, in the order `list_again` answers. `allow_duplicate`
# lets several callbacks fill the same place.
LIST_OUTPUTS = [
    dash.Output(review_view.HEADING_ID, "children", allow_duplicate=True),
    dash.Output(review_view.OWN_COUNT_ID, "children", allow_duplicate=True),
    dash.Output(review_view.GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(review_view.GRID_ID, "selectedRows", allow_duplicate=True),
    dash.Output(review_view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(
        bulk_id(bulk_category_window.DONE_TEXT), "children", allow_duplicate=True
    ),
    dash.Output(bulk_id(bulk_category_window.UNDO), "value", allow_duplicate=True),
    dash.Output(bulk_id(bulk_category_window.UNDO), "className", allow_duplicate=True),
]


def list_again(
    connection: sqlite3.Connection, view_data: dict, tab: str | None, outcome: Outcome
) -> tuple:
    """Read the list again after a change, and say what happened.

    Args:
        connection: The callback's own connection.
        view_data: What the address asks for.
        tab: This tab's code.
        outcome: What the button did.

    Returns:
        One answer for each of `LIST_OUTPUTS`.
    """
    outcome = review_actions.for_the_page(outcome)
    view = ReviewView(**view_data)
    rows = read_rows(connection, view, tab)
    refusal = error_alert(outcome.text) if outcome.is_refused else None
    return (
        review_view.heading(view, rows),
        review_queue.count_own_decisions(connection, view.show),
        review_view.grid_rows(rows),
        [],
        refusal,
        *_message_and_undo(outcome),
    )


def _message_and_undo(outcome: Outcome) -> tuple:
    """Decide what the line above the list says next, and whether it has Undo.

    Args:
        outcome: What the button did.

    Returns:
        The sentence, the Undo button's code, and its class. When nothing was stored
        the line stays as it is, so the choice before keeps its Undo, and an Undo that
        failed can be pressed again.
    """
    if outcome.is_refused or not outcome.text:
        return dash.no_update, dash.no_update, dash.no_update
    return (
        outcome.text,
        outcome.undo_code or "",
        "" if outcome.undo_code else HIDDEN_CLASS,
    )


@dash.callback(
    dash.Output(bulk_id(bulk_category_window.BAR), "hidden"),
    dash.Output(bulk_id(bulk_category_window.COUNT), "children"),
    dash.Output(bulk_id(bulk_category_window.DONE), "hidden"),
    dash.Output(review_view.ACCEPT_HOLDER_ID, "hidden"),
    dash.Input(review_view.GRID_ID, "selectedRows"),
    dash.Input(bulk_id(bulk_category_window.DONE_TEXT), "children"),
)
def show_line_above_the_list(selected: list[dict] | None, done: str | None) -> tuple:
    """Show the ticked rows, else the last message, and "Accept ticked suggestions".

    Args:
        selected: The ticked rows.
        done: The message of the last change or Undo, if any.

    Returns:
        Whether the ticked part is hidden, its count, whether the message is hidden,
        and whether the button below the list is hidden.
    """
    accept_hidden = not review_view.can_accept_all(selected)
    if selected:
        return False, f"{len(selected)} ticked", True, accept_hidden
    return True, "", not done, accept_hidden


@dash.callback(
    *LIST_OUTPUTS,
    dash.Input(review_view.ACCEPT_ID, "n_clicks"),
    dash.State(review_view.GRID_ID, "selectedRows"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    # Off while saving, so a double click cannot save (and report) twice.
    running=[(dash.Output(review_view.ACCEPT_ID, "disabled"), True, False)],
    prevent_initial_call=True,
)
def accept_ticked(
    clicks: int | None, ticked: list[dict] | None, view_data: dict, tab: str | None
) -> tuple:
    """Save the suggestion of every ticked row that has one.

    Args:
        clicks: The button's click count.
        ticked: The ticked rows, with the suggestions that were on the screen.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        One answer for each of `LIST_OUTPUTS`.
    """
    if not clicks or not ticked:
        raise PreventUpdate
    with open_connection() as connection:
        outcome = review_actions.accept_ticked(connection, ticked)
        return list_again(connection, view_data, tab, outcome)


@dash.callback(
    *LIST_OUTPUTS,
    dash.Input(review_view.GRID_ID, "cellValueChanged"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    prevent_initial_call=True,
)
def save_choice(changes: list[dict] | None, view_data: dict, tab: str | None) -> tuple:
    """Save the category chosen in an opened row.

    Args:
        changes: The grid's list of cell changes.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        One answer for each of `LIST_OUTPUTS`.
    """
    change = (changes or [None])[0]
    if change is None or change.get("colId") != review_view.CATEGORY_FIELD:
        raise PreventUpdate
    # "+ add another" is a command: `open_category_window` answers it.
    if category_window.is_add_another(change, review_view.CATEGORY_FIELD):
        raise PreventUpdate
    category = edited_value(change)
    if not category:
        raise PreventUpdate
    data = change["data"]
    with open_connection() as connection:
        outcome = review_actions.choose(
            connection, row_from_key(data["row_key"]), data["description"], category
        )
        return list_again(connection, view_data, tab, outcome)


@dash.callback(
    *LIST_OUTPUTS,
    dash.Input(bulk_id(bulk_category_window.UNDO), "n_clicks"),
    dash.State(bulk_id(bulk_category_window.UNDO), "value"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    # Off while undoing, so a second click cannot report on the first one's work.
    running=[
        (dash.Output(bulk_id(bulk_category_window.UNDO), "disabled"), True, False)
    ],
    prevent_initial_call=True,
)
def undo_in_the_list(
    clicks: int | None, code: str | None, view_data: dict, tab: str | None
) -> tuple:
    """Take the last change back.

    Args:
        clicks: The button's click count.
        code: What the button carries.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        One answer for each of `LIST_OUTPUTS`.
    """
    if not clicks:
        raise PreventUpdate
    with open_connection() as connection:
        outcome = review_actions.undo(connection, tab, code)
        again = list_again(connection, view_data, tab, outcome)
    if outcome.is_refused and outcome.undo_code is None:
        # It can never be undone any more, so its sentence and its button go.
        return *again[:-3], "", "", HIDDEN_CLASS
    return again


@dash.callback(
    *LIST_OUTPUTS,
    dash.Output(review_view.MEMORY_LINE_ID, "children"),
    dash.Output(review_view.WARNINGS_ID, "children"),
    dash.Input(review_view.RUN_AGAIN_ID, "n_clicks"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    prevent_initial_call=True,
)
def run_memory_again(clicks: int | None, view_data: dict, tab: str | None) -> tuple:
    """Run both category jobs now, then show the list again.

    An error inside a job does not reach this callback: `category_jobs` records it and
    keeps the job's old results, and the warning box then says which job failed.

    Args:
        clicks: The button's click count.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        One answer for each of `LIST_OUTPUTS`, the line about the last run, and the
        warning box (nothing when all is well).
    """
    if not clicks:
        raise PreventUpdate
    with open_connection() as connection:
        results = category_jobs.run_jobs(connection)
        has_failed = results.remembered_count is None or results.monthly_count is None
        text = review_view.RUN_FAILED_MESSAGE if has_failed else ""
        again = list_again(
            connection, view_data, tab, Outcome(text, is_refused=has_failed)
        )
        line = review_view.memory_line(connection)
        warning_box = job_warnings.build(category_jobs.warnings(connection))
    return *again, line, warning_box


# --- "Change category" for the ticked rows -----------------------------------------

bulk_callbacks.register(BULK_PAGE, review_view.GRID_ID)


@dash.callback(
    dash.Output(bulk_id(bulk_category_window.WINDOW), "is_open", allow_duplicate=True),
    dash.Output(
        bulk_id(bulk_category_window.PROBLEM), "children", allow_duplicate=True
    ),
    *LIST_OUTPUTS,
    dash.Input(bulk_id(bulk_category_window.SAVE), "n_clicks"),
    dash.State(bulk_id(bulk_category_window.CHOICE), "value"),
    dash.State(review_view.GRID_ID, "selectedRows"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    running=[
        (dash.Output(bulk_id(bulk_category_window.SAVE), "disabled"), True, False)
    ],
    prevent_initial_call=True,
)
def save_bulk_category(
    clicks: int | None,
    choice: str | None,
    ticked: list[dict] | None,
    view_data: dict,
    tab: str | None,
) -> tuple:
    """Give the ticked rows the chosen category, and offer Undo.

    Args:
        clicks: The button's click count.
        choice: The chosen category.
        ticked: The ticked rows.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        The closed window and the list again. A refusal keeps the window open and says
        why.
    """
    if not clicks:
        raise PreventUpdate
    refs = bulk_category_window.ticked_refs(ticked)
    with open_connection() as connection:
        outcome = review_actions.change_ticked(connection, refs, choice)
        if outcome.is_refused:
            unchanged = [dash.no_update] * len(LIST_OUTPUTS)
            return True, error_alert(outcome.text), *unchanged
        return False, None, *list_again(connection, view_data, tab, outcome)


# --- the Categories window (several categories for one row) --------------------------


@dash.callback(
    dash.Output(window_id(category_window.WINDOW), "is_open"),
    dash.Output(window_id(category_window.CONTENT), "children"),
    dash.Input(review_view.GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def open_category_window(changes: list[dict] | None) -> tuple:
    """Open the window when "+ add another" was chosen in an opened row.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        True, and the window's content for that row.

    Raises:
        PreventUpdate: If another cell was edited, or the row is gone.
    """
    data = category_window.asked_row(changes, review_view.CATEGORY_FIELD)
    if data is None:
        raise PreventUpdate
    row = row_from_key(data["row_key"])
    try:
        with open_connection() as connection:
            content = category_window.row_content(
                CATEGORIES_PAGE, connection, *row, data.get("suggested_category")
            )
    except extra_categories.ExtraCategoryError:
        raise PreventUpdate from None
    return True, content


@dash.callback(
    dash.Output(window_id(category_window.WINDOW), "is_open", allow_duplicate=True),
    dash.Output(window_id(category_window.MESSAGE), "children"),
    *LIST_OUTPUTS,
    dash.Input(window_id(category_window.SAVE), "n_clicks"),
    dash.Input(window_id(category_window.USE_RULE), "n_clicks"),
    dash.State(review_view.GRID_ID, "cellValueChanged"),
    dash.State(window_id(category_window.MAIN), "value"),
    dash.State(window_id(category_window.ALSO), "value"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    running=saving_window(
        [window_id(category_window.SAVE), window_id(category_window.USE_RULE)]
    ),
    prevent_initial_call=True,
)
def save_category_window(
    save_clicks: int | None,
    rule_clicks: int | None,
    changes: list[dict] | None,
    primary: str | None,
    extras: list[str] | None,
    view_data: dict,
    tab: str | None,
) -> tuple:
    """Save the window, then show the list again.

    Save stores the main category shown as a choice made by hand, so the row leaves the
    list. "Use the rule's again" decides nothing, so the row stays.

    Args:
        save_clicks: Click count of Save.
        rule_clicks: Click count of "Use the rule's again".
        changes: The cell change that opened the window; it names the row.
        primary: The chosen main category.
        extras: The chosen extras.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        Whether the window stays open, its message, and the list again.

    Raises:
        PreventUpdate: If the buttons were only just drawn and nobody clicked.
    """
    data = category_window.asked_row(changes, review_view.CATEGORY_FIELD)
    if data is None or not (save_clicks or rule_clicks):
        raise PreventUpdate
    row, name = row_from_key(data["row_key"]), data["description"]
    with open_connection() as connection:
        if ctx.triggered_id == window_id(category_window.USE_RULE):
            outcome = review_actions.follow_rule_again(connection, row, name)
        else:
            outcome = review_actions.choose(
                connection, row, name, primary, extras or []
            )
        if outcome.is_refused:
            unchanged = [dash.no_update] * len(LIST_OUTPUTS)
            return True, error_alert(outcome.text), *unchanged
        return False, None, *list_again(connection, view_data, tab, outcome)


@dash.callback(
    dash.Output(window_id(category_window.WINDOW), "is_open", allow_duplicate=True),
    dash.Input(window_id(category_window.CANCEL), "n_clicks"),
    prevent_initial_call=True,
)
def cancel_category_window(clicks: int | None) -> bool:
    """Close the Categories window; nothing is stored.

    Args:
        clicks: Click count of Cancel.

    Returns:
        False, which closes the window.

    Raises:
        PreventUpdate: If the button was only just drawn.
    """
    if not clicks:
        raise PreventUpdate
    return False


# --- Refunds: the window that links one to its purchase -------------------------------

refund_callbacks.register(REFUND_PAGE)


@dash.callback(
    *refund_callbacks.open_outputs(REFUND_PAGE),
    dash.Input(review_view.GRID_ID, "cellRendererData"),
    prevent_initial_call=True,
)
def open_refund_window(click: dict | None) -> tuple:
    """Open the refund window from a likely purchase in the list.

    Args:
        click: What the Suggestion cell sent; `rowId` is the refund.

    Returns:
        What the window shows (`refund_callbacks.open_on`).
    """
    if not click or click.get("colId") != review_view.SUGGESTION_COLUMN:
        raise PreventUpdate
    return refund_callbacks.open_on(
        row_from_key(click["rowId"]), queries.DEFAULT_REPORTING_CURRENCY
    )


@dash.callback(
    dash.Output(refund_id(refund_window.WINDOW_ID), "is_open", allow_duplicate=True),
    dash.Output(refund_id(refund_window.MESSAGE_ID), "children", allow_duplicate=True),
    *LIST_OUTPUTS,
    dash.Input(refund_id(refund_window.LINK_ID), "n_clicks"),
    dash.Input(refund_id(refund_window.NO_PURCHASE_ID), "n_clicks"),
    dash.State(refund_id(refund_window.LINK_ID), "value"),
    dash.State(refund_id(refund_window.REFUND_ID), "children"),
    dash.State(refund_id(refund_window.CURRENCY_ID), "children"),
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    running=saving_window(
        [refund_id(refund_window.LINK_ID), refund_id(refund_window.NO_PURCHASE_ID)]
    ),
    prevent_initial_call=True,
)
def save_refund_window(
    link_clicks: int | None,
    none_clicks: int | None,
    shown_link: str | None,
    row_key: str | None,
    currency: str | None,
    view_data: dict,
    tab: str | None,
) -> tuple:
    """Link the refund to the purchase shown, or remember that it has none.

    Args:
        link_clicks: Click count of Link.
        none_clicks: Click count of "No purchase".
        shown_link: What Link carries: the purchase and the changes on the screen.
        row_key: The refund the window is about.
        currency: The currency of its figures.
        view_data: What the address asks for.
        tab: This tab's code.

    Returns:
        Whether the window stays open, its message, and the list again.
    """
    if not (link_clicks or none_clicks) or not row_key:
        raise PreventUpdate
    with open_connection() as connection:
        if ctx.triggered_id == refund_id(refund_window.NO_PURCHASE_ID):
            outcome = review_actions.say_no_purchase(connection, row_key)
        elif shown_link:
            outcome = review_actions.link_refund(
                connection, row_key, shown_link, currency
            )
        else:
            raise PreventUpdate
        if outcome.is_refused:
            unchanged = [dash.no_update] * len(LIST_OUTPUTS)
            return True, error_alert(outcome.text), *unchanged
        return False, None, *list_again(connection, view_data, tab, outcome)
