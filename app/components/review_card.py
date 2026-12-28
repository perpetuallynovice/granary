"""Review Mode: one row at a time, as a large card.

How it fits the app: `finance/review_queue.py` gives the rows in their order, and the
card shows the first of them. Pressing a button decides that row, so the next one comes
up. The callbacks are in `review_card_callbacks.py`; this file only draws.

Two ideas for a beginner:

- Every button carries in its own ID which row it is about, and the green one also the
  category that is written on it. So a click always means what was on the screen, even
  if a bank sync put another row first in the meantime. Such an ID is a dictionary; Dash
  calls it a *pattern-matching* ID, and one callback can listen to all of a type.
- Everything that changes after a choice is inside one box (`CARD_ID`), which is drawn
  anew each time. The windows are beside that box, so they stay as they are.
"""

import datetime
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import replace
from types import MappingProxyType

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import (
    category_window,
    page_heading,
    refund_window,
    review_text,
    same_shop_window,
    shortcut_keys,
)
from app.components.duplicates_view import date_text
from app.components.messages import error_alert
from app.components.review_actions import Outcome
from app.components.review_view import ReviewView
from app.components.transactions_grid import piece_mark
from finance import categories, review_queue, shortcuts
from finance.money import format_money
from finance.review_queue import ReviewRow

CARD_ID = "review-card"
# The row the Categories window was opened for.
ASKED_ID = "review-card-asked"
# The `type` part of the pattern-matching IDs.
ACCEPT_TYPE = "review-card-accept"
PICK_TYPE = "review-card-pick"
ADD_TYPE = "review-card-add"
DELAY_TYPE = "review-card-delay"
PURCHASE_TYPE = "review-card-purchase"
NO_PURCHASE_TYPE = "review-card-no-purchase"
UNDO_TYPE = "review-card-undo"
PROGRESS_TYPE = "review-card-progress"
ORDER_TYPE = "review-card-order"

CATEGORIES_PAGE = category_window.REVIEW_CARDS
REFUND_PAGE = refund_window.REVIEW_CARDS

NO_SUGGESTION_TEXT = "Claude has no suggestion for this one."
ALL_DONE_TEXT = "All done"
PICK_LABEL = "Pick another category"
DELAY_LABEL = "Delay"
PURCHASE_LABEL = "Likely purchase"
NO_PURCHASE_LABEL = "No purchase"
OWN_DECISION_LABEL = "Claude decided"
# The link names the order a click gives.
OLDEST_FIRST_LABEL = "Oldest first"
NEWEST_FIRST_LABEL = "Newest first"
# Action name -> what its button carries so that a key can press it.
ShortcutExtras = Mapping[str, Mapping[str, str]]
NO_SHORTCUTS: ShortcutExtras = MappingProxyType({})
SOURCE_LABELS = {
    review_queue.FROM_CLAUDE: "Claude suggests",
    review_queue.FROM_RULE: "Your rule suggests",
    review_queue.FROM_MONTHLY: "Monthly charge",
}


# --- when something shows ------------------------------------------------------


def can_accept_card(row: ReviewRow) -> bool:
    """Say whether the green button shows: only when there is something to accept."""
    return row.suggestion is not None


def can_ask_for_purchase(row: ReviewRow) -> bool:
    """Say whether a card asks about a purchase instead of a category."""
    return row.likely_purchase is not None


def can_change_order(rows: Sequence[ReviewRow]) -> bool:
    """Say whether the order link shows: only when there are two cards to order."""
    return len(rows) > 1


# --- wording -------------------------------------------------------------------


def count_text(rows: Sequence[ReviewRow]) -> str:
    """Write how many cards are left.

    Args:
        rows: The rows still in line.

    Returns:
        `8 left`, or `3 left, all delayed` when only delayed rows come round again.
        Nothing at the end, where the page says "All done".
    """
    if not rows:
        return ""
    text = f"{len(rows)} left"
    if rows and all(row.is_delayed for row in rows):
        return f"{text}, all delayed"
    return text


def facts_text(row: ReviewRow, today: datetime.date) -> str:
    """Write the small line at the top of a card.

    Args:
        row: The row on the card.
        today: Today's date, to decide whether the year is needed.

    Returns:
        For example `Wed, Dec 16 · L Town Giro · Lisbon`.
    """
    day = datetime.date.fromisoformat(row.txn_date)
    piece = piece_mark(
        {
            "split_id": row.row[1],
            "piece_number": row.piece_number,
            "piece_count": row.piece_count,
        }
    )
    facts = [
        f"{day:%a}, {date_text(day, today)}",
        row.account_name,
        row.place_name,
        piece,
    ]
    return " · ".join(fact for fact in facts if fact)


# --- the card --------------------------------------------------------------------


def _green_button(
    button_id: dict,
    label: str,
    name: list,
    extras: ShortcutExtras,
    also: str | None = None,
) -> html.Button:
    """Build the large green button: small words, a name, and a check mark.

    Args:
        button_id: Its ID.
        label: The small words.
        name: The large ones.
        extras: The keys of the buttons.
        also: More words for while the mouse rests on it.

    Returns:
        The button.
    """
    words = html.Span(
        [html.Small(label), html.Span(name, className=theme.REVIEW_CARD_CHOICE_CLASS)]
    )
    more = dict(extras.get(shortcuts.ACCEPT, {}))
    if also:
        more["title"] = " · ".join(text for text in (also, more.get("title")) if text)
    return html.Button(
        [words, page_heading.icon("check")],
        id=button_id,
        className=theme.button_class(
            theme.SUCCESS_COLOR, theme.REVIEW_CARD_ACCEPT_CLASS
        ),
        n_clicks=0,
        **more,
    )


def _accept_button(row: ReviewRow, extras: ShortcutExtras) -> html.Button:
    """Build the green button that accepts a suggestion.

    Args:
        row: A row with a suggestion.
        extras: The keys of the buttons.

    Returns:
        The button. Its ID holds the row and exactly the category written on it.
    """
    suggestion = row.suggestion
    label = SOURCE_LABELS[suggestion.source]
    if row.is_own_decision:
        label = OWN_DECISION_LABEL
    name = [html.Span(suggestion.category)]
    # The extras belong to the category the row has now, not to another suggestion.
    if row.extra_categories and suggestion.category == row.category:
        also = f"Also: {', '.join(row.extra_categories)}"
        count = f"+{len(row.extra_categories)}"
        name.append(html.Span(count, className=theme.REVIEW_CARD_EXTRAS_CLASS))
    else:
        also = None
    button_id = {
        "type": ACCEPT_TYPE,
        "row": row.row_key,
        "category": suggestion.category,
    }
    return _green_button(button_id, label, name, extras, also)


def _suggestion_part(row: ReviewRow, extras: ShortcutExtras) -> list:
    """Build the green button with what Claude says, or say there is no suggestion."""
    if not can_accept_card(row):
        return [html.P(NO_SUGGESTION_TEXT, className=theme.REVIEW_CARD_NOTE_CLASS)]
    pieces = [_accept_button(row, extras)]
    note = review_text.claude_text(row)
    if note:
        pieces.append(html.P(note, className=theme.REVIEW_CARD_NOTE_CLASS))
    return pieces


def _purchase_part(
    row: ReviewRow, today: datetime.date, extras: ShortcutExtras
) -> list:
    """Build a refund's card: the likely purchase, why, and "No purchase".

    Args:
        row: A row with a likely purchase.
        today: Today's date, to decide whether the year is needed.
        extras: The keys of the buttons.

    Returns:
        The pieces. The green button only opens the refund window; it links nothing.
    """
    purchase = row.likely_purchase
    day = date_text(datetime.date.fromisoformat(purchase.txn_date), today)
    green = _green_button(
        {"type": PURCHASE_TYPE, "row": row.row_key},
        PURCHASE_LABEL,
        [f"{purchase.description}, {day}"],
        extras,
    )
    reason = review_text.REASON_SENTENCES[purchase.reason]
    none = dbc.Button(
        NO_PURCHASE_LABEL,
        id={"type": NO_PURCHASE_TYPE, "row": row.row_key},
        color=theme.SECONDARY_BUTTON_COLOR,
        outline=True,
        className=theme.REVIEW_CARD_NONE_CLASS,
        n_clicks=0,
    )
    return [
        green,
        html.P(reason, className=theme.REVIEW_CARD_NOTE_CLASS),
        html.Div(
            [none, _delay_button(row, extras)], className=theme.REVIEW_CARD_ROW_CLASS
        ),
    ]


def _delay_button(row: ReviewRow, extras: ShortcutExtras) -> html.Button:
    """Build "Delay", which sends the row to the end of the line for now."""
    return html.Button(
        DELAY_LABEL,
        id={"type": DELAY_TYPE, "row": row.row_key},
        className=theme.button_class(
            theme.SECONDARY_BUTTON_COLOR, theme.REVIEW_CARD_DELAY_CLASS
        ),
        n_clicks=0,
        **extras.get(shortcuts.DELAY, {}),
    )


def _choice_row(row: ReviewRow, choices: list[str], extras: ShortcutExtras) -> list:
    """Build "Pick another category", Delay, and the small "+ add another" below.

    Args:
        row: The row on the card.
        choices: The categories offered.
        extras: The keys of the buttons.

    Returns:
        The two pieces.
    """
    pick = html.Div(
        dcc.Dropdown(
            id={"type": PICK_TYPE, "row": row.row_key},
            options=choices,
            placeholder=PICK_LABEL,
            clearable=False,
        ),
        className=theme.REVIEW_CARD_PICK_CLASS,
    )
    add = dbc.Button(
        categories.ADD_ANOTHER_LABEL,
        id={"type": ADD_TYPE, "row": row.row_key},
        color=theme.LINK_BUTTON_COLOR,
        size="sm",
        n_clicks=0,
    )
    both = html.Div(
        [pick, _delay_button(row, extras)], className=theme.REVIEW_CARD_ROW_CLASS
    )
    return [both, add]


def card(
    row: ReviewRow,
    choices: list[str],
    today: datetime.date,
    extras: ShortcutExtras = NO_SHORTCUTS,
) -> html.Div:
    """Build one card.

    Args:
        row: The row.
        choices: The categories offered.
        today: Today's date.
        extras: The keys of the buttons.

    Returns:
        The card. One that Claude decided by itself is tinted.
    """
    css_class = theme.REVIEW_CARD_CLASS
    if row.is_own_decision:
        css_class += f" {theme.REVIEW_CARD_OWN_CLASS}"
    pieces = [
        html.P(facts_text(row, today), className=theme.REVIEW_CARD_FACTS_CLASS),
        html.H2(row.description),
        html.Div(
            format_money(row.amount_cents, row.currency),
            className=theme.REVIEW_CARD_AMOUNT_CLASS,
        ),
    ]
    if can_ask_for_purchase(row):
        pieces += _purchase_part(row, today, extras)
    else:
        pieces += [*_suggestion_part(row, extras), *_choice_row(row, choices, extras)]
    # `tabIndex=-1`: `shortcuts.js` can give it the focus, and Tab still skips it.
    return html.Div(
        pieces, className=css_class, tabIndex=-1, **{"data-shortcut-focus": "true"}
    )


# --- around the card ---------------------------------------------------------------


def _order_link(view: ReviewView) -> html.Button:
    """Build the quiet link that turns the order of the cards round."""
    return html.Button(
        NEWEST_FIRST_LABEL if view.oldest_first else OLDEST_FIRST_LABEL,
        id={"type": ORDER_TYPE, "index": 0},
        className=theme.button_class(
            theme.LINK_BUTTON_COLOR, theme.QUIET_TEXT_BUTTON_CLASS
        ),
        n_clicks=0,
    )


def _top(view: ReviewView, rows: Sequence[ReviewRow], most_left: int) -> list:
    """Build "Back to list", the order link, the count and the bar.

    Args:
        view: What the address asks for.
        rows: The rows still in line.
        most_left: The highest number of rows left since Review Mode was opened.

    Returns:
        The pieces. The bar's `max` also remembers `most_left` for the next card.
    """
    back = dcc.Link(
        [page_heading.icon("back"), "Back to list"],
        href=replace(view, is_cards=False).address,
        className=theme.DUPLICATES_BACK_CLASS,
    )
    most_left = max(most_left, len(rows))
    bar = html.Progress(
        id={"type": PROGRESS_TYPE, "index": 0},
        value=str(most_left - len(rows)),
        # An empty bar needs a length as well, so never 0.
        max=str(max(most_left, 1)),
        className=theme.DUPLICATES_PROGRESS_CLASS,
        **{"aria-label": "Rows decided"},
    )
    count = [html.Span(count_text(rows))]
    if can_change_order(rows):
        count.insert(0, _order_link(view))
    top = html.Div(
        [back, html.Div(count, className=theme.REVIEW_CARD_COUNT_CLASS)],
        className=theme.DUPLICATES_TOP_CLASS,
    )
    return [top, bar]


def _message(outcome: Outcome, extras: ShortcutExtras) -> html.Div:
    """Build the line under the card: what the last button did, with Undo.

    After it may come the question whether to file the shop's other rows as well.

    Args:
        outcome: What it did.
        extras: The keys of the buttons.

    Returns:
        The line; empty before the first choice.
    """
    if outcome.is_refused:
        pieces = [error_alert(outcome.text)]
        if outcome.last is not None:
            # Nothing was stored, so the choice before can still be taken back.
            pieces.append(html.Span(outcome.last.text))
            outcome = outcome.last
    else:
        pieces = [html.Span(outcome.text)] if outcome.text else []
    if outcome.undo_code:
        pieces.append(
            html.Button(
                "Undo",
                id={"type": UNDO_TYPE, "code": outcome.undo_code},
                className=theme.button_class(theme.LINK_BUTTON_COLOR),
                n_clicks=0,
                **extras.get(shortcuts.UNDO, {}),
            )
        )
    if same_shop_window.can_offer_the_rest(outcome.offer):
        pieces.append(html.Span("·"))
        pieces.append(same_shop_window.ask_button(outcome.offer, outcome.filed_key))
    return html.Div(pieces, className=theme.REVIEW_CARD_MESSAGE_CLASS)


def card_content(
    connection: sqlite3.Connection,
    view: ReviewView,
    rows: Sequence[ReviewRow],
    outcome: Outcome,
    most_left: int = 0,
    today: datetime.date | None = None,
) -> list:
    """Build everything that is drawn anew after each choice.

    Args:
        connection: The callback's own connection.
        view: What the address asks for.
        rows: The rows in line.
        outcome: What the last button did. After an Undo or a refusal it names the row
            whose card must show.
        most_left: See `_top`.
        today: Today's date, or None for the real one.

    Returns:
        The top, one card or "All done", and the message.
    """
    extras = shortcut_keys.current_extras(connection)
    pieces = above_the_message(connection, view, rows, most_left, outcome, today)
    return [*pieces, _message(outcome, extras)]


def above_the_message(
    connection: sqlite3.Connection,
    view: ReviewView,
    rows: Sequence[ReviewRow],
    most_left: int,
    outcome: Outcome,
    today: datetime.date | None = None,
) -> list:
    """Build the top, the bar and the card: everything but the line under the card.

    Turning the order draws only these, so the line under the card and its Undo stay.

    Args:
        connection: The callback's own connection.
        view: What the address asks for.
        rows: The rows in line.
        most_left: See `_top`.
        outcome: Names the row whose card must show, if it names one.
        today: Today's date, or None for the real one.

    Returns:
        The top, the bar, and one card or "All done".
    """
    pieces = _top(view, rows, most_left)
    if not rows:
        done = html.Div(
            html.H2(ALL_DONE_TEXT), className=theme.DUPLICATES_QUESTION_CLASS
        )
        return [*pieces, done]
    shown = next((row for row in rows if row.row_key == outcome.row_key), rows[0])
    extras = shortcut_keys.current_extras(connection)
    choices = categories.category_choices(connection)
    today = today or datetime.date.today()
    return [*pieces, card(shown, choices, today, extras)]


def card_body(
    connection: sqlite3.Connection, view: ReviewView, rows: Sequence[ReviewRow]
) -> html.Div:
    """Build Review Mode as it opens.

    Args:
        connection: The callback's own connection.
        view: What the address asks for.
        rows: The rows in line.

    Returns:
        The box for the card, and the windows beside it.
    """
    return html.Div(
        [
            # A fieldset, so that all its buttons can be switched off at once.
            html.Fieldset(
                card_content(connection, view, rows, Outcome("")),
                id=CARD_ID,
                **shortcut_keys.AREA,
            ),
            html.Div(id=ASKED_ID, hidden=True),
            category_window.build_window(CATEGORIES_PAGE),
            refund_window.build_refund_window(REFUND_PAGE),
            same_shop_window.build_window(),
        ],
        className=theme.REVIEW_CARDS_CLASS,
    )
