"""The question "File the other 4 the same way?" and the window behind it.

How it fits the app: after a choice in Review Mode, `finance/same_shop.py` says whether
to ask. The question is a link beside Undo. Pressing it only opens this window, which
lists every row with its date and amount, all ticked. Nothing is filed before "File" is
pressed, and then only what is listed and still ticked. The callbacks are in
`same_shop_callbacks.py`.
"""

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import window_buttons
from app.components.messages import count_text
from finance.money import format_money
from finance.records import format_row_id
from finance.same_shop import OfferedRow, SameShopOffer

# The question on the card. Its ID holds the row that was just filed.
ASK_TYPE = "same-shop-ask"
ASK_HOLDER_TYPE = "same-shop-holder"

WINDOW_ID = "same-shop-window"
TITLE_ID = "same-shop-title"
ROWS_ID = "same-shop-rows"
MESSAGE_ID = "same-shop-message"
FILE_ID = "same-shop-file"
NOT_NOW_ID = "same-shop-not-now"
STOP_ID = "same-shop-stop"
# Two hidden fields: what the title says, for saving.
CATEGORY_ID = "same-shop-category"
SHOP_ID = "same-shop-shop"


def can_offer_the_rest(offer: SameShopOffer | None) -> bool:
    """Say whether the question shows. The conditions are in `same_shop.find_offer`."""
    return offer is not None


def ask_text(count: int) -> str:
    """Write the question for this many other rows."""
    others = "one" if count == 1 else str(count)
    return f"File the other {others} the same way?"


def title_text(category: str) -> str:
    """Write the window's title."""
    return f"File these as {category}"


def file_label(count: int) -> str:
    """Write the button, such as `File 4 rows`."""
    return f"File {count_text(count, 'row', 'rows')}"


def stop_label(shop_key: str) -> str:
    """Write the link that ends the question for one shop."""
    return f"Don't ask again for {shop_key}"


def ask_button(offer: SameShopOffer, filed_key: str) -> html.Span:
    """Build the question.

    Args:
        offer: What `find_offer` answered.
        filed_key: The row that was just filed, such as `7` or `9-3`.

    Returns:
        The link, in a holder that "Not now" empties.
    """
    button = dbc.Button(
        ask_text(len(offer.rows)),
        id={"type": ASK_TYPE, "row": filed_key},
        color=theme.LINK_BUTTON_COLOR,
        n_clicks=0,
    )
    return html.Span(button, id={"type": ASK_HOLDER_TYPE, "index": 0})


def row_options(rows: tuple[OfferedRow, ...]) -> list[dict]:
    """Build the tick boxes of the window.

    Args:
        rows: The offered rows.

    Returns:
        One option per row: name, date and amount. Its value is the row's key.
    """
    return [
        {
            "label": html.Span(
                [
                    html.Span(row.description),
                    html.Span(row.txn_date),
                    html.Span(format_money(row.amount_cents, row.currency)),
                ],
                className=theme.SAME_SHOP_ROW_CLASS,
            ),
            "value": format_row_id(*row.row),
        }
        for row in rows
    ]


def build_window() -> dbc.Modal:
    """Build the (closed) window.

    Returns:
        A `dbc.Modal` the callbacks open and fill.
    """
    body = [
        dbc.Checklist(
            id=ROWS_ID, options=[], value=[], className=theme.SAME_SHOP_ROWS_CLASS
        ),
        html.Div(id=MESSAGE_ID),
        html.Div(id=CATEGORY_ID, hidden=True),
        html.Div(id=SHOP_ID, hidden=True),
    ]
    stop = html.Button(
        id=STOP_ID, className=f"{theme.JUMP_LINK_CLASS} {theme.SAME_SHOP_STOP_CLASS}"
    )
    buttons = [
        dbc.Button(id=FILE_ID, color=theme.SUCCESS_COLOR, disabled=True),
        window_buttons.quiet_button("Not now", NOT_NOW_ID),
        stop,
    ]
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(id=TITLE_ID)),
            dbc.ModalBody(body),
            dbc.ModalFooter(buttons),
        ],
        id=WINDOW_ID,
        scrollable=True,
        is_open=False,
    )
