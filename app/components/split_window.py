"""The window "Divide K Brokerage": what the money in one account is for.

How it fits the app: it belongs to the visual "What the money is for". "Change" beside
an account opens it. The user marks each holding, or types one percentage; the totals at
the bottom follow at once, and nothing is stored before Save. The rules are in
`finance/money_purpose.py`, storing is in `finance/account_splits.py`, and the callbacks
are in `split_window_callbacks.py`. This file only builds the parts.

Key ideas for a beginner:

- The window is a `dbc.Modal`: an in-page window on top of the page. It is on the page
  once; opening it fills it for one account.
- Each holding has two boxes to tick that look like one switch. A box can be unticked,
  so a second click takes the mark away. A few lines in `app/assets/split_window.js`
  make sure that only one of the two is on.
- What is chosen lives in these form fields only. No figure is kept in the browser.
"""

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import window_buttons
from finance.account_splits import SplitWindow, WindowHolding
from finance.money import format_whole_dollars
from finance.money_purpose import (
    CURRENT_USE,
    METHOD_HOLDINGS,
    METHOD_PERCENTAGE,
    SAVINGS,
    HoldingKey,
    Parts,
)
from finance.queries import DEFAULT_REPORTING_CURRENCY

# The visual this window belongs to. After Save every copy of it is drawn again.
VISUAL_KEY = "money-purpose"

WINDOW_ID = "split-window"
TITLE_ID = "split-title"
CONTENT_ID = "split-content"
ACCOUNT_ID = "split-account"
METHOD_ID = "split-method"
MARKS_ID = "split-marks"
PERCENT_ROW_ID = "split-percent-row"
PERCENT_ID = "split-percent"
REST_ID = "split-rest"
LIVE_ID = "split-live"
MESSAGE_ID = "split-message"
SAVE_ID = "split-save"
CANCEL_ID = "split-cancel"
OPEN_TYPE = "split-open"
MARK_TYPE = "split-mark"

# Two buttons can open the window for one account; each needs an id of its own.
SPOT_CHANGE = "change"
SPOT_NOTE = "note"

METHOD_WORDS = (
    (METHOD_HOLDINGS, "Mark each holding"),
    (METHOD_PERCENTAGE, "One percentage"),
)
PURPOSE_WORDS = ((CURRENT_USE, "Current use"), (SAVINGS, "Short-term savings"))
NOT_MARKED_WORDS = "Not marked yet"
PERCENT_LABEL = "Percent short-term savings"
SAVINGS_WORDS = "% short-term savings,"
REST_WORDS = "% current use"
ALWAYS_WORDS = "The whole balance is always divided this way, whatever it holds."
NO_HOLDINGS_WORDS = "No holdings are known for this account. Use one percentage."
UNKNOWN = "\u2013"


def open_id(place: object, account: object, spot: object) -> dict:
    """Build the id of a button that opens the window."""
    return {"type": OPEN_TYPE, "place": place, "account": account, "spot": spot}


def mark_id(kind: object, key: object) -> dict:
    """Build the id of a holding's switch. It holds the holding's key."""
    return {"type": MARK_TYPE, "kind": kind, "key": key}


def amount_words(cents: int, currency: str) -> str:
    """Write whole dollars; another currency gets its code, as "9,640 EUR"."""
    text = format_whole_dollars(cents)
    if currency == DEFAULT_REPORTING_CURRENCY:
        return text
    return f"{text.replace('$', '')} {currency}"


def title(window: SplitWindow) -> str:
    """Write the heading."""
    return f"Divide {window.name}"


# --- The contents --------------------


def _mark_switch(line: WindowHolding) -> html.Div:
    """Build a holding's switch: current use, short-term savings, or neither."""
    boxes = dbc.Checklist(
        id=mark_id(*line.key),
        options=[{"value": key, "label": words} for key, words in PURPOSE_WORDS],
        value=[line.purpose] if line.purpose else [],
        inline=True,
        inputClassName="btn-check",
        labelClassName=theme.SEGMENT_CLASS,
    )
    return html.Div(
        boxes, role="group", className=theme.SEGMENTS_CLASS, **{"aria-label": line.name}
    )


def _holding_line(line: WindowHolding, currency: str) -> html.Div:
    """Build one holding: its name, its value and its switch."""
    value = amount_words(line.value_cents, currency)
    words = html.Div(
        [html.Div(line.name), html.Div(value, className=theme.INVEST_QUIET_CLASS)]
    )
    return html.Div([words, _mark_switch(line)], className=theme.SPLIT_LINE_CLASS)


def _percent_row(savings_percent: int | None) -> html.Div:
    """Build the field for one percentage, with the words around it."""
    box = dbc.Input(
        id=PERCENT_ID,
        type="text",
        inputMode="numeric",
        # One more than "100" needs, so that "1000" is refused and not cut to "100".
        maxLength=4,
        value="" if savings_percent is None else str(savings_percent),
    )
    # Only a screen reader reads this label; the words beside the field say the same.
    label = html.Label(PERCENT_LABEL, htmlFor=PERCENT_ID, className="visually-hidden")
    line = html.Div(
        [
            label,
            box,
            html.Span(SAVINGS_WORDS),
            html.Strong(id=REST_ID),
            html.Span(REST_WORDS),
        ],
        className=theme.SPLIT_PERCENT_CLASS,
    )
    return html.Div([line, html.Div(ALWAYS_WORDS, className=theme.INVEST_QUIET_CLASS)])


def content(window: SplitWindow) -> list:
    """Build the inside of the window for one account.

    Both methods are always there and one of them is hidden, so a choice is not lost
    while the user looks at the other one.

    Args:
        window: From `account_splits.read_window`.

    Returns:
        The parts, from top to bottom.
    """
    method = dbc.RadioItems(
        id=METHOD_ID,
        options=[{"value": key, "label": words} for key, words in METHOD_WORDS],
        value=window.method,
        inline=True,
    )
    lines: list = [_holding_line(line, window.currency) for line in window.lines]
    if not lines:
        lines = [html.P(NO_HOLDINGS_WORDS, className=theme.INVEST_QUIET_CLASS)]
    is_by_marks = window.method == METHOD_HOLDINGS
    return [
        # Which account the window is about, for the callbacks.
        dcc.Input(id=ACCOUNT_ID, type="hidden", value=str(window.account_id)),
        method,
        html.Div(lines, id=MARKS_ID, hidden=not is_by_marks),
        html.Div(
            _percent_row(window.savings_percent), id=PERCENT_ROW_ID, hidden=is_by_marks
        ),
        html.Div(id=LIVE_ID, **{"aria-live": "polite"}),
    ]


# --- The totals at the bottom --------------------


def _figure(words: str, value: str) -> html.Div:
    """Build one total: its name above its amount."""
    return html.Div(
        [html.Div(words, className=theme.INVEST_QUIET_CLASS), html.Strong(value)]
    )


def unmarked_note(window: SplitWindow, marks: dict[HoldingKey, str]) -> html.Div | None:
    """Say which holdings have no mark, and what that means."""
    names = [line.name for line in window.lines if line.key not in marks]
    if not names:
        return None
    if len(names) == 1:
        words = f"{names[0]} is not marked yet. Until you mark it, it is"
    else:
        named = f"{', '.join(names[:-1])} and {names[-1]}"
        words = f"{named} are not marked yet. Until you mark them, they are"
    return html.Div(f"{words} not available cash.", className=theme.SPLIT_NOTE_CLASS)


def totals(window: SplitWindow, parts: Parts | None) -> html.Div:
    """Build the totals.

    Args:
        window: The window's account.
        parts: What the choices give, or None while the percentage cannot be read.

    Returns:
        Current use, savings, what is not marked or divided (if any), and the account.
    """

    def words(cents: int) -> str:
        """Write an amount of this account."""
        return amount_words(cents, window.currency)

    if parts is None:
        amounts = [_figure(name, UNKNOWN) for _purpose, name in PURPOSE_WORDS]
        whole = window.newest.cents
    else:
        named = zip(PURPOSE_WORDS, (parts.current_use, parts.savings), strict=True)
        amounts = [_figure(name, words(cents)) for (_purpose, name), cents in named]
        if parts.not_marked:
            amounts.append(_figure(NOT_MARKED_WORDS, words(parts.not_marked)))
        whole = parts.total
    return html.Div(
        [*amounts, _figure(window.name, words(whole))],
        className=theme.SPLIT_TOTALS_CLASS,
    )


def build() -> dbc.Modal:
    """Build the window, closed and empty."""
    return dbc.Modal(
        [
            # "Cancel" closes the window, so it needs no cross as well.
            dbc.ModalHeader(dbc.ModalTitle(id=TITLE_ID), close_button=False),
            dbc.ModalBody(
                [html.Div(id=CONTENT_ID), html.Div(id=MESSAGE_ID, role="alert")]
            ),
            dbc.ModalFooter(
                [
                    window_buttons.quiet_button("Cancel", CANCEL_ID),
                    dbc.Button("Save", id=SAVE_ID, color=theme.SUCCESS_COLOR),
                ]
            ),
        ],
        id=WINDOW_ID,
        class_name=theme.SPLIT_WINDOW_CLASS,
        is_open=False,
        # A click beside the window does not close it, so no choice is lost.
        backdrop="static",
    )
