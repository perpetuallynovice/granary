"""The callbacks of "File the rest the same way" in Review Mode.

How it fits the app: the question appears under a card (`review_card.py`), and the
window is built in `same_shop_window.py`. Which rows are offered is asked again when the
window opens, so it lists what waits now. "File" stores only rows that were listed and
are ticked, through the same function as every other choice.
"""

import dash
from dash.exceptions import PreventUpdate

from app.components import review_actions, review_card, review_session, review_view
from app.components import same_shop_window as window
from app.components.messages import error_alert, saving_window
from app.components.review_card_callbacks import (
    CARD_STATES,
    SAVING,
    card_again,
    pressed,
)
from app.components.transactions_grid import row_from_key
from app.database import open_connection
from finance import same_shop

NOTHING_WAITS_MESSAGE = "None of these rows waits any more."


@dash.callback(
    dash.Output(window.WINDOW_ID, "is_open"),
    dash.Output(window.TITLE_ID, "children"),
    dash.Output(window.ROWS_ID, "options"),
    dash.Output(window.ROWS_ID, "value"),
    dash.Output(window.CATEGORY_ID, "children"),
    dash.Output(window.SHOP_ID, "children"),
    dash.Output(window.STOP_ID, "children"),
    dash.Output(window.MESSAGE_ID, "children"),
    dash.Input({"type": window.ASK_TYPE, "row": dash.ALL}, "n_clicks"),
    dash.State(review_view.TAB_ID, "children"),
    running=SAVING,
    prevent_initial_call=True,
)
def open_window(_clicks: list, tab: str | None) -> tuple:
    """List the shop's other waiting rows, all ticked. Nothing is filed yet.

    Args:
        _clicks: The question's click count (only the trigger).
        tab: This tab's code.

    Returns:
        What the window shows.
    """
    filed = row_from_key(pressed()["row"])
    with open_connection() as connection:
        not_now = review_session.not_now_shops(tab)
        offer = same_shop.find_offer(connection, filed, not_now)
    if offer is None:
        message = error_alert(NOTHING_WAITS_MESSAGE)
        return True, "", [], [], None, None, "", message
    options = window.row_options(offer.rows)
    return (
        True,
        window.title_text(offer.category),
        options,
        [option["value"] for option in options],
        offer.category,
        offer.shop_key,
        window.stop_label(offer.shop_key),
        None,
    )


@dash.callback(
    dash.Output(window.FILE_ID, "children"),
    dash.Output(window.FILE_ID, "disabled"),
    dash.Input(window.ROWS_ID, "value"),
)
def show_ticked_count(ticked: list[str] | None) -> tuple[str, bool]:
    """Write how many rows "File" would file.

    Args:
        ticked: The keys of the ticked rows.

    Returns:
        The button's words, and whether it is off because nothing is ticked.
    """
    count = len(ticked or [])
    return window.file_label(count), count == 0


@dash.callback(
    dash.Output(window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(window.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(window.FILE_ID, "n_clicks"),
    dash.State(window.ROWS_ID, "value"),
    dash.State(window.CATEGORY_ID, "children"),
    *CARD_STATES,
    running=SAVING + saving_window([window.FILE_ID]),
    prevent_initial_call=True,
)
def file_ticked(
    clicks: int | None,
    ticked: list[str] | None,
    category: str | None,
    view_data: dict,
    tab: str | None,
    most_left: list[str],
) -> tuple:
    """File the ticked rows, as one choice with one Undo.

    Args:
        clicks: The button's click count.
        ticked: The keys of the ticked rows.
        category: The category the title names.
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        Whether the window stays open, its message (a refusal), and the next card.
    """
    if not clicks or not ticked or not category:
        raise PreventUpdate
    rows = [row_from_key(key) for key in ticked]
    with open_connection() as connection:
        outcome = review_actions.file_the_rest(connection, rows, category)
        if outcome.is_refused:
            return True, error_alert(outcome.text), dash.no_update
        again = card_again(connection, view_data, tab, most_left, outcome)
        return False, None, again


@dash.callback(
    dash.Output(window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output({"type": window.ASK_HOLDER_TYPE, "index": dash.ALL}, "children"),
    dash.Input(window.NOT_NOW_ID, "n_clicks"),
    dash.State(window.SHOP_ID, "children"),
    dash.State(review_view.TAB_ID, "children"),
    dash.State({"type": window.ASK_HOLDER_TYPE, "index": dash.ALL}, "id"),
    prevent_initial_call=True,
)
def not_now(
    clicks: int | None, shop_key: str | None, tab: str | None, holders: list[dict]
) -> tuple:
    """Close the window and do not ask about this shop again in this tab.

    Args:
        clicks: The button's click count.
        shop_key: The shop.
        tab: This tab's code.
        holders: The holder of the question, which is on the card at most once.

    Returns:
        False, and nothing in place of the question. The last choice keeps its Undo.
    """
    if not clicks:
        raise PreventUpdate
    if shop_key:
        review_session.say_not_now(tab, shop_key)
    return False, [None for _holder in holders]


@dash.callback(
    dash.Output(window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(window.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(review_card.CARD_ID, "children", allow_duplicate=True),
    dash.Input(window.STOP_ID, "n_clicks"),
    dash.State(window.SHOP_ID, "children"),
    *CARD_STATES,
    running=SAVING + saving_window([window.STOP_ID]),
    prevent_initial_call=True,
)
def dont_ask_again(
    clicks: int | None,
    shop_key: str | None,
    view_data: dict,
    tab: str | None,
    most_left: list[str],
) -> tuple:
    """Never ask about this shop again. Undo, or "Ask again" on Settings, takes it back.

    Args:
        clicks: The link's click count.
        shop_key: The shop.
        view_data: What the address asks for.
        tab: This tab's code.
        most_left: The bar's length.

    Returns:
        Whether the window stays open, its message (a refusal), and the card.
    """
    if not clicks or not shop_key:
        raise PreventUpdate
    with open_connection() as connection:
        outcome = review_actions.stop_offering(connection, shop_key)
        if outcome.is_refused:
            return True, error_alert(outcome.text), dash.no_update
        again = card_again(connection, view_data, tab, most_left, outcome)
        return False, None, again
