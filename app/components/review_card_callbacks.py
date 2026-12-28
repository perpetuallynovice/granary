"""The callbacks of Review Mode, one card at a time.

How it fits the app: every callback here reads which button was pressed, calls one
function of `review_actions.py`, and draws the next card (`card_again`). They are in a
file of their own because `app/pages/review.py` is already long; that file imports this
one, which is what makes Dash know them.

A word for a beginner: `dash.ALL` in an ID means "every component whose ID has this
type". Dash also calls such a callback when a new card brings new buttons. Nobody
clicked then, so `pressed` answers None and the callback stops.
"""

import sqlite3
from dataclasses import asdict, replace

import dash
from dash import ctx
from dash.exceptions import PreventUpdate

from app.components import (
    category_window,
    refund_callbacks,
    refund_window,
    review_actions,
    review_card,
    review_session,
    review_view,
)
from app.components.messages import error_alert, saving_window
from app.components.review_actions import Outcome
from app.components.review_view import ReviewView
from app.components.transactions_grid import row_from_key
from app.database import open_connection
from finance import extra_categories, queries, refund_windows, review_queue

ACCEPT_BUTTONS = {
    "type": review_card.ACCEPT_TYPE,
    "row": dash.ALL,
    "category": dash.ALL,
}
PICK_BOXES = {"type": review_card.PICK_TYPE, "row": dash.ALL}
ADD_BUTTONS = {"type": review_card.ADD_TYPE, "row": dash.ALL}
DELAY_BUTTONS = {"type": review_card.DELAY_TYPE, "row": dash.ALL}
PURCHASE_BUTTONS = {"type": review_card.PURCHASE_TYPE, "row": dash.ALL}
NO_PURCHASE_BUTTONS = {"type": review_card.NO_PURCHASE_TYPE, "row": dash.ALL}
UNDO_BUTTONS = {"type": review_card.UNDO_TYPE, "code": dash.ALL}
ORDER_LINKS = {"type": review_card.ORDER_TYPE, "index": dash.ALL}

# What every callback needs to draw the next card.
CARD_STATES = [
    dash.State(review_view.VIEW_ID, "data"),
    dash.State(review_view.TAB_ID, "children"),
    dash.State({"type": review_card.PROGRESS_TYPE, "index": dash.ALL}, "max"),
]
# While a choice is being saved nothing on the card can be pressed, so a double click
# never decides the next card. The box around the card is a *fieldset*: switching it off
# switches off every button in it. Dash sets the first value at once and the second when
# the answer is there, also when the callback failed.
SAVING = [(dash.Output(review_card.CARD_ID, "disabled"), True, False)]


# After each choice the focus goes to the new card, not to a button on it.
dash.clientside_callback(
    dash.ClientsideFunction("shortcuts", "focusCard"),
    dash.Input(review_card.CARD_ID, "children"),
)


def window_id(part: str) -> str:
    """Name one part of the Categories window in Review Mode."""
    return category_window.part_id(review_card.CATEGORIES_PAGE, part)


def refund_id(part: str) -> str:
    """Name one part of the refund window in Review Mode."""
    return refund_window.part_id(review_card.REFUND_PAGE, part)


def card_again(
    connection: sqlite3.Connection,
    view_data: dict,
    tab: str | None,
    most_left: list[str],
    outcome: Outcome,
) -> list:
    """Draw the next card after a choice, or the same one after a refusal.

    Args:
        connection: The callback's own connection.
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length, as a list of one.
        outcome: What the button did.

    Returns:
        The new content of the box.
    """
    view = ReviewView(**view_data)
    delayed = review_session.delayed_rows(tab)
    rows = review_queue.read_queue(
        connection, view.show, view.with_own, delayed, view.oldest_first
    )
    most = int(most_left[0]) if most_left else 0
    outcome = review_actions.for_the_page(outcome)
    if not outcome.is_refused:
        review_session.keep_last(tab, outcome)
    elif outcome.undo_code is None:
        # A refusal stores nothing, so the choice before it keeps its Undo.
        last = review_session.last_outcome(tab)
        if last is not None and review_session.can_undo(last.undo_code):
            outcome = replace(outcome, last=replace(last, offer=None))
    return review_card.card_content(connection, view, rows, outcome, most)


def pressed() -> dict:
    """Give the ID of the button that was really pressed.

    Returns:
        The ID, with the row in it.

    Raises:
        PreventUpdate: If the buttons were only just drawn.
    """
    if not ctx.triggered or not ctx.triggered[0]["value"]:
        raise PreventUpdate
    return ctx.triggered_id


def _shop(connection: sqlite3.Connection, row_key: str) -> str:
    """Give the bank's text of a row, for the sentence under the card."""
    row = refund_windows.read_row(connection, row_from_key(row_key))
    return "" if row is None else row["description"]


@dash.callback(
    dash.Output(review_card.CARD_ID, "children"),
    dash.Input(ACCEPT_BUTTONS, "n_clicks"),
    dash.Input(PICK_BOXES, "value"),
    *CARD_STATES,
    running=SAVING,
    prevent_initial_call=True,
)
def choose_on_card(
    _clicks: list, _picked: list, view_data: dict, tab: str | None, most_left: list[str]
) -> list:
    """Accept the suggestion, or save the category picked from the list.

    Args:
        _clicks: The green button's click count (only the trigger).
        _picked: The picked category (read from the trigger).
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        The next card.
    """
    button = pressed()
    # The green button's ID holds the category that is written on it.
    category = button.get("category") or ctx.triggered[0]["value"]
    with open_connection() as connection:
        shop = _shop(connection, button["row"])
        row = row_from_key(button["row"])
        outcome = review_actions.choose(connection, row, shop, category)
        outcome = review_actions.with_offer(connection, tab, row, outcome)
        return card_again(connection, view_data, tab, most_left, outcome)


@dash.callback(
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(DELAY_BUTTONS, "n_clicks"),
    *CARD_STATES,
    running=SAVING,
    prevent_initial_call=True,
)
def delay_card(
    _clicks: list, view_data: dict, tab: str | None, most_left: list[str]
) -> list:
    """Send the card to the end of the line and show the next one.

    Args:
        _clicks: The button's click count (only the trigger).
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        The next card.
    """
    row_key = pressed()["row"]
    with open_connection() as connection:
        outcome = review_actions.delay(tab, row_key, _shop(connection, row_key))
        return card_again(connection, view_data, tab, most_left, outcome)


@dash.callback(
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(UNDO_BUTTONS, "n_clicks"),
    *CARD_STATES,
    running=SAVING,
    prevent_initial_call=True,
)
def undo_on_card(
    _clicks: list, view_data: dict, tab: str | None, most_left: list[str]
) -> list:
    """Take the last choice back and show its card again.

    Args:
        _clicks: The button's click count (only the trigger).
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        The card of the row that came back.
    """
    button = pressed()
    with open_connection() as connection:
        outcome = review_actions.undo(connection, tab, button["code"])
        return card_again(connection, view_data, tab, most_left, outcome)


# --- The order of the cards ----------------------------------------------------------

# After the order changed, the browser writes it into the address.
dash.clientside_callback(
    dash.ClientsideFunction("reviewPage", "keepOrder"),
    dash.Input(review_view.VIEW_ID, "data"),
    prevent_initial_call=True,
)


@dash.callback(
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Output(review_view.VIEW_ID, "data"),
    dash.Input(ORDER_LINKS, "n_clicks"),
    *CARD_STATES,
    running=SAVING,
    prevent_initial_call=True,
)
def turn_order(
    _clicks: list, view_data: dict, tab: str | None, most_left: list[str]
) -> tuple:
    """Show the first card of the other order. Nothing is stored in the database.

    The page is not loaded again: a `Patch` sends only the parts that change, so the
    line under the card, with its Undo, stays as it is.

    Args:
        _clicks: The link's click count (only the trigger).
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        The changes to the box, and the new view.
    """
    pressed()
    view = ReviewView(**view_data)
    view = replace(view, oldest_first=not view.oldest_first)
    with open_connection() as connection:
        delayed = review_session.delayed_rows(tab)
        rows = review_queue.read_queue(
            connection, view.show, view.with_own, delayed, view.oldest_first
        )
        most = int(most_left[0]) if most_left else 0
        pieces = review_card.above_the_message(
            connection, view, rows, most, Outcome("")
        )
    changes = dash.Patch()
    for place, piece in enumerate(pieces):
        changes[place] = piece
    return changes, asdict(view)


# --- "+ add another" -----------------------------------------------------------------


# The buttons of the two windows that save. They are off while saving: a second click
# would find the work done, and its answer would replace the first one and its Undo.
CATEGORY_BUTTONS = [
    window_id(category_window.SAVE),
    window_id(category_window.USE_RULE),
]
REFUND_BUTTONS = [
    refund_id(refund_window.LINK_ID),
    refund_id(refund_window.NO_PURCHASE_ID),
]


@dash.callback(
    dash.Output(window_id(category_window.WINDOW), "is_open"),
    dash.Output(window_id(category_window.CONTENT), "children"),
    dash.Output(review_card.ASKED_ID, "children"),
    dash.Input(ADD_BUTTONS, "n_clicks"),
    dash.State(ACCEPT_BUTTONS, "id"),
    running=SAVING,
    prevent_initial_call=True,
)
def open_category_window(_clicks: list, accept_ids: list[dict]) -> tuple:
    """Open the Categories window, with the suggestion as the main category.

    Args:
        _clicks: The link's click count (only the trigger).
        accept_ids: The green button's ID, which holds the suggestion; an empty list
            when there is none.

    Returns:
        True, the window's content, and the row it is about.
    """
    row_key = pressed()["row"]
    suggested = accept_ids[0]["category"] if accept_ids else None
    try:
        with open_connection() as connection:
            content = category_window.row_content(
                review_card.CATEGORIES_PAGE,
                connection,
                *row_from_key(row_key),
                suggested,
            )
    except extra_categories.ExtraCategoryError:
        raise PreventUpdate from None
    return True, content, row_key


@dash.callback(
    dash.Output(window_id(category_window.WINDOW), "is_open", allow_duplicate=True),
    dash.Output(window_id(category_window.MESSAGE), "children"),
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(window_id(category_window.SAVE), "n_clicks"),
    dash.Input(window_id(category_window.USE_RULE), "n_clicks"),
    dash.State(review_card.ASKED_ID, "children"),
    dash.State(window_id(category_window.MAIN), "value"),
    dash.State(window_id(category_window.ALSO), "value"),
    *CARD_STATES,
    running=SAVING + saving_window(CATEGORY_BUTTONS),
    prevent_initial_call=True,
)
def save_category_window(
    save_clicks: int | None,
    rule_clicks: int | None,
    row_key: str | None,
    primary: str | None,
    extras: list[str] | None,
    view_data: dict,
    tab: str | None,
    most_left: list[str],
) -> tuple:
    """Save the window and go on to the next card.

    Args:
        save_clicks: Click count of Save.
        rule_clicks: Click count of "Use the rule's again".
        row_key: The row the window is about.
        primary: The chosen main category.
        extras: The chosen extras.
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        Whether the window stays open, its message, and the card.
    """
    if not row_key or not (save_clicks or rule_clicks):
        raise PreventUpdate
    row = row_from_key(row_key)
    with open_connection() as connection:
        shop = _shop(connection, row_key)
        if ctx.triggered_id == window_id(category_window.USE_RULE):
            outcome = review_actions.follow_rule_again(connection, row, shop)
        else:
            outcome = review_actions.choose(
                connection, row, shop, primary, extras or []
            )
        if outcome.is_refused:
            return True, error_alert(outcome.text), dash.no_update
        outcome = review_actions.with_offer(connection, tab, row, outcome)
        again = card_again(connection, view_data, tab, most_left, outcome)
        return False, None, again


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
    """
    if not clicks:
        raise PreventUpdate
    return False


# --- Refunds -------------------------------------------------------------------------

refund_callbacks.register(review_card.REFUND_PAGE)


@dash.callback(
    *refund_callbacks.open_outputs(review_card.REFUND_PAGE),
    dash.Input(PURCHASE_BUTTONS, "n_clicks"),
    running=SAVING,
    prevent_initial_call=True,
)
def open_refund_window(_clicks: list) -> tuple:
    """Open the refund window on the card's row. Nothing is linked yet.

    Args:
        _clicks: The green button's click count (only the trigger).

    Returns:
        What the window shows.
    """
    row = row_from_key(pressed()["row"])
    return refund_callbacks.open_on(row, queries.DEFAULT_REPORTING_CURRENCY)


@dash.callback(
    dash.Output(refund_id(refund_window.WINDOW_ID), "is_open", allow_duplicate=True),
    dash.Output(refund_id(refund_window.MESSAGE_ID), "children", allow_duplicate=True),
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(refund_id(refund_window.LINK_ID), "n_clicks"),
    dash.Input(refund_id(refund_window.NO_PURCHASE_ID), "n_clicks"),
    dash.State(refund_id(refund_window.LINK_ID), "value"),
    dash.State(refund_id(refund_window.REFUND_ID), "children"),
    dash.State(refund_id(refund_window.CURRENCY_ID), "children"),
    *CARD_STATES,
    running=SAVING + saving_window(REFUND_BUTTONS),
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
    most_left: list[str],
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
        most_left: The bar's length.

    Returns:
        Whether the window stays open, its message, and the card.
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
            return True, error_alert(outcome.text), dash.no_update
        again = card_again(connection, view_data, tab, most_left, outcome)
        return False, None, again


@dash.callback(
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(NO_PURCHASE_BUTTONS, "n_clicks"),
    *CARD_STATES,
    running=SAVING,
    prevent_initial_call=True,
)
def no_purchase_on_card(
    _clicks: list, view_data: dict, tab: str | None, most_left: list[str]
) -> list:
    """Remember that this money in has no purchase, and show the next card.

    Args:
        _clicks: The button's click count (only the trigger).
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        The next card.
    """
    row_key = pressed()["row"]
    with open_connection() as connection:
        outcome = review_actions.say_no_purchase(connection, row_key)
        return card_again(connection, view_data, tab, most_left, outcome)
