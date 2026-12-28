"""What the Duplicates page draws, and what its buttons do.

A *possible duplicate* is a row that arrived a second way (for example by bank
sync after a CSV) and looks like a row we already have (see
`finance/duplicates.py`). It is left out of every total until the user says
otherwise. The page has two looks:

* a **list** of pairs (waiting, or already decided), and
* **Review Mode**, one pair at a time as two cards side by side.

Which one shows is written in the address (`?view=review&pair=7`), so the
browser's Back button works and nothing has to be remembered.

This file holds everything about the page that is not a callback, so tests can
reach it without a browser. The button actions take an open database
connection, call one function in `finance/`, and return the message to show, so
no logic (and no SQL) sits in a callback.
"""

import datetime
import sqlite3
from dataclasses import dataclass
from urllib.parse import parse_qs

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import page_heading, upload_area
from app.components.messages import (
    count_text,
    date_text,
    error_alert,
    success_alert,
)
from finance import duplicate_pairs, duplicates
from finance.duplicate_pairs import Pair, Side
from finance.money import format_money_sign

PATH = "/possible-duplicates"
WAITING_VIEW = "waiting"
DECIDED_VIEW = "decided"
REVIEW_VIEW = "review"
VIEWS = (WAITING_VIEW, DECIDED_VIEW, REVIEW_VIEW)

BODY_ID = "duplicates-body"
MESSAGE_ID = "duplicates-message"
# The `type` part of the buttons' dictionary ids. Dash calls these
# "pattern-matching" ids: one callback can listen to every button of a type.
CONFIRM_TYPE = "duplicates-confirm"
KEEP_TYPE = "duplicates-keep"
UNDO_TYPE = "duplicates-undo"
CONFIRM_ALL_TYPE = "duplicates-confirm-all"
PROGRESS_TYPE = "duplicates-progress"

EXPLANATION = (
    "A row that arrived a second way and looks like one you already have. "
    "It is left out of every total until you say otherwise."
)
NONE_WAITING_MESSAGE = "No possible duplicates are waiting."
NONE_DECIDED_MESSAGE = "No pairs have been decided yet."
ALL_DONE_MESSAGE = "All done"
ALREADY_DECIDED_MESSAGE = "That pair has already been decided."
WARNING_WORDS = "Third identical charge nearby"
CHOICE_LABELS = {
    duplicates.CONFIRMED: "Duplicate",
    duplicates.KEPT_BOTH: "Not a duplicate",
}
SIDE_COUNTED = "Counted"
SIDE_LEFT_OUT = "Left out for now"
SIDE_DELETED = "Deleted"


@dataclass(frozen=True)
class Outcome:
    """What one button press did.

    Attributes:
        message: The message to show under the page.
        changed: True when the data changed.
    """

    message: html.Div | dbc.Alert
    changed: bool


# --- reading the address ------------------------------------------------------


def chosen_view(view: str | None) -> str:
    """Turn the address's `view` value into a known view (the list by default)."""
    return view if view in VIEWS else WAITING_VIEW


def view_from_search(search: str | None) -> str:
    """Read the view out of an address's query text, such as `?view=decided`.

    Args:
        search: The part of the address from the `?` on, or None.

    Returns:
        `waiting`, `decided` or `review`.
    """
    values = parse_qs((search or "").lstrip("?")).get("view", [None])
    return chosen_view(values[0])


def chosen_pair(pair: str | None) -> int | None:
    """Turn the address's `pair` value into a mark number, or None if unusable."""
    if pair is None or not pair.isdecimal():
        return None
    return int(pair)


# --- wording ------------------------------------------------------------------


def days_text(days_apart: int) -> str:
    """Write how far apart two dates are."""
    if days_apart == 0:
        return "same day"
    return f"{count_text(days_apart, 'day', 'days')} apart"


def verdict_sentence(pair: Pair) -> str:
    """Sum up a pair in one line, such as "Same amount and text, 1 day apart."."""
    start = (
        "Same amount, different text" if pair.texts_differ else "Same amount and text"
    )
    return f"{start}, {days_text(pair.days_apart)}."


def left_over_sentence(warned: int) -> str:
    """Say how many warned pairs the confirm-all button leaves alone."""
    if warned == 0:
        return ""
    if warned == 1:
        return "1 has a warning: check it one by one."
    return f"{warned} have a warning: check them one by one."


def _shop(pair: Pair) -> str:
    """Name a pair by the bank's text of its first side."""
    return pair.first.description


# --- the list -----------------------------------------------------------------


def _review_address(mark_id: int) -> str:
    """Write the address of one pair's card."""
    return f"{PATH}?view={REVIEW_VIEW}&pair={mark_id}"


def _warning_mark() -> list:
    """Build the small "!" beside a shop, with words for a screen reader."""
    return [
        html.Span(
            "!",
            className=theme.DUPLICATES_WARNING_MARK_CLASS,
            title=WARNING_WORDS,
            **{"aria-hidden": "true"},
        ),
        html.Span(f" {WARNING_WORDS}", className="visually-hidden"),
    ]


def undo_button(mark_id: int) -> dbc.Button:
    """Build the Undo button of one pair."""
    return dbc.Button(
        "Undo",
        id={"type": UNDO_TYPE, "mark": mark_id},
        color=theme.DUPLICATES_UNDO_COLOR,
        n_clicks=0,
    )


def _shop_cell(pair: Pair, is_waiting: bool) -> html.Td:
    """Build the first cell: the shop, a link while it waits, any warning."""
    if not is_waiting:
        return html.Td(_shop(pair))
    # The style sheet stretches this link over the whole row.
    link = dcc.Link(
        _shop(pair),
        href=_review_address(pair.mark_id),
        className=theme.DUPLICATES_ROW_LINK_CLASS,
    )
    warning = _warning_mark() if pair.third_charge_date else []
    return html.Td([link, *warning])


def _date_cell(
    pair: Pair, side: Side, short_label: str, today: datetime.date
) -> html.Td:
    """Build one date cell.

    The headings say "CSV date" and "Sync date". A pair from two bank services
    has no CSV side, so its cells name each service. `data-label` is what a
    phone-width window writes before the value, where there are no headings.
    """
    text = date_text(side.txn_date, today)
    if not (pair.first.is_csv or pair.second.is_csv):
        # "CSV" and "Sync" would be wrong, so the service's name is enough.
        text = f"{text} ({side.method_label})"
        short_label = ""
    shown = text
    if side.is_deleted:
        shown = [text, html.Div(SIDE_DELETED, className=theme.MUTED_TEXT_CLASS)]
    return html.Td(shown, **{"data-label": short_label})


def _row(pair: Pair, is_waiting: bool, today: datetime.date) -> html.Tr:
    """Build one table row."""
    number_class = theme.DUPLICATES_NUMBER_CLASS
    cells = [
        _shop_cell(pair, is_waiting),
        html.Td(
            format_money_sign(pair.amount_cents, pair.currency),
            className=number_class,
        ),
        _date_cell(pair, pair.first, "CSV", today),
        _date_cell(pair, pair.second, "Sync", today),
        html.Td(
            f"{pair.score}%",
            className=theme.DUPLICATES_SCORE_CLASS,
            **{"data-label": "Match"},
        ),
    ]
    if not is_waiting:
        cells.append(html.Td(CHOICE_LABELS[pair.status]))
        # A deleted row has to be restored first: until then there is nothing to decide.
        is_deleted = pair.first.is_deleted or pair.second.is_deleted
        cells.append(html.Td(None if is_deleted else undo_button(pair.mark_id)))
    return html.Tr(cells)


def pair_table(pairs: list[Pair], is_waiting: bool, today: datetime.date) -> html.Div:
    """Build the list of pairs.

    Args:
        pairs: The pairs, newest found first.
        is_waiting: True for the waiting list; False adds Choice and Undo.
        today: Today's date, to decide whether a date needs its year.

    Returns:
        A white card holding the table.
    """
    number_class = theme.DUPLICATES_NUMBER_CLASS
    headings = [
        html.Th("Shop"),
        html.Th("Amount", className=number_class),
        html.Th("CSV date"),
        html.Th("Sync date"),
        html.Th("Match"),
    ]
    if not is_waiting:
        headings += [html.Th("Choice"), html.Th(html.Span("Undo"))]
    table = html.Table(
        [
            html.Thead(html.Tr(headings)),
            html.Tbody([_row(pair, is_waiting, today) for pair in pairs]),
        ],
        className=theme.DUPLICATES_TABLE_CLASS,
    )
    return page_heading.card(table)


def _bulk_row(waiting: list[Pair]) -> html.Div:
    """Build the confirm-all button and the sentence about warned pairs."""
    unwarned = len(duplicate_pairs.without_warning(waiting))
    pieces = []
    if unwarned:
        pieces.append(
            dbc.Button(
                f"Confirm {unwarned} without a warning",
                # The newest pair on screen: one found later is not confirmed
                # by a button that never counted it.
                id={"type": CONFIRM_ALL_TYPE, "index": max(p.mark_id for p in waiting)},
                color=theme.DUPLICATES_PLAIN_COLOR,
                n_clicks=0,
            )
        )
    pieces.append(html.Span(left_over_sentence(len(waiting) - unwarned)))
    return html.Div(pieces, className=theme.DUPLICATES_BULK_CLASS)


def _list_heading(waiting_count: int, view: str) -> list:
    """Build the heading, the count, the explanation and the two-way switch."""
    review_button = None
    if waiting_count:
        review_button = dcc.Link(
            [page_heading.icon("review-mode"), "Review Mode"],
            href=f"{PATH}?view={REVIEW_VIEW}",
            className=theme.DUPLICATES_REVIEW_MODE_CLASS,
        )
    noun = "pair might be" if waiting_count == 1 else "pairs might be"
    count_line = f"{waiting_count} {noun} the same purchase"

    links = []
    for name, label in ((WAITING_VIEW, "Waiting"), (DECIDED_VIEW, "Decided")):
        css_class = (
            theme.CURRENT_SWITCH_CHOICE_CLASS
            if name == view
            else theme.SWITCH_CHOICE_CLASS
        )
        links.append(dcc.Link(label, href=f"{PATH}?view={name}", className=css_class))
    # The count sits directly under the title, with the button beside both.
    title = html.Div(
        [
            html.H1("Duplicates"),
            html.P(count_line, className=theme.DUPLICATES_QUIET_CLASS),
        ]
    )
    heading_row = [title] if review_button is None else [title, review_button]
    return [
        html.Div(heading_row, className=theme.PAGE_HEADING_CLASS),
        html.P(EXPLANATION, className=theme.DUPLICATES_QUIET_CLASS),
        html.Div(links, className=f"{theme.SWITCH_CLASS} d-inline-flex mb-3"),
    ]


def list_body(
    connection: sqlite3.Connection, view: str, today: datetime.date
) -> html.Div:
    """Build the list look of the page, waiting or decided.

    Args:
        connection: The callback's open connection.
        view: `waiting` or `decided`.
        today: Today's date.

    Returns:
        The page body.
    """
    waiting = duplicate_pairs.list_pairs(connection)
    pieces = _list_heading(len(waiting), view)
    if view == DECIDED_VIEW:
        decided = duplicate_pairs.list_pairs(
            connection, (duplicates.CONFIRMED, duplicates.KEPT_BOTH)
        )
        if decided:
            pieces.append(pair_table(decided, False, today))
        else:
            pieces.append(page_heading.card(html.P(NONE_DECIDED_MESSAGE)))
    elif waiting:
        pieces += [pair_table(waiting, True, today), _bulk_row(waiting)]
    else:
        pieces.append(page_heading.card(html.P(NONE_WAITING_MESSAGE)))
    return html.Div(pieces)


# --- Review Mode --------------------------------------------------------------


def _side_title(side: Side, other: Side) -> str:
    """Name a side: the CSV, the bank sync, or the service when both synced."""
    if side.is_csv:
        return "From your CSV"
    if other.is_csv:
        return "From bank sync"
    return f"From {side.method_label}"


def _field(label: str, value: str, is_different: bool) -> list:
    """Build one labelled value, highlighted when the two sides differ."""
    css_class = theme.DUPLICATES_VALUE_CLASS
    if is_different:
        css_class += f" {theme.DUPLICATES_DIFFERENT_CLASS}"
    return [
        html.Div(label, className=theme.DUPLICATES_LABEL_CLASS),
        html.Div(html.Span(value, className=css_class)),
    ]


def _side_card(pair: Pair, side: Side, other: Side, today: datetime.date) -> html.Div:
    """Build one side of a pair's card."""
    day = side.txn_date
    weekday_date = f"{day:%a}, {date_text(day, today)}"
    head = html.Div(
        [
            html.H3(_side_title(side, other)),
            html.Span(SIDE_LEFT_OUT if side.left_out else SIDE_COUNTED),
        ],
        className=theme.DUPLICATES_SIDE_HEAD_CLASS,
    )
    return html.Div(
        [
            head,
            html.Div(
                format_money_sign(pair.amount_cents, pair.currency),
                className=theme.DUPLICATES_AMOUNT_CLASS,
            ),
            *_field("Date", weekday_date, pair.dates_differ),
            *_field("Bank's text", side.description, pair.texts_differ),
        ],
        className=theme.DUPLICATES_SIDE_CLASS,
    )


def _choice_buttons(mark_id: int) -> html.Div:
    """Build "Confirm duplicate" and "Not a duplicate"."""
    return html.Div(
        [
            dbc.Button(
                "Confirm duplicate",
                id={"type": CONFIRM_TYPE, "mark": mark_id},
                color=theme.DUPLICATES_CONFIRM_COLOR,
                className=theme.DUPLICATES_CONFIRM_CLASS,
                n_clicks=0,
            ),
            dbc.Button(
                "Not a duplicate",
                id={"type": KEEP_TYPE, "mark": mark_id},
                color=theme.DUPLICATES_PLAIN_COLOR,
                className=theme.DUPLICATES_KEEP_CLASS,
                n_clicks=0,
            ),
        ],
        className=theme.DUPLICATES_CHOICES_CLASS,
    )


def pair_card(pair: Pair, today: datetime.date) -> list:
    """Build the question, the two sides, any warning and the two buttons.

    Args:
        pair: A waiting pair.
        today: Today's date.

    Returns:
        The pieces, in order.
    """
    # The days apart are already in the sentence above, so not repeated here.
    about = " \u00b7 ".join([pair.account_name, f"{pair.score}% match"])
    pieces = [
        html.Div(
            [
                html.H2("Same purchase?"),
                html.P(verdict_sentence(pair)),
                html.P(about),
            ],
            className=theme.DUPLICATES_QUESTION_CLASS,
        ),
        html.Div(
            [
                _side_card(pair, pair.first, pair.second, today),
                _side_card(pair, pair.second, pair.first, today),
            ],
            className=theme.DUPLICATES_SIDES_CLASS,
        ),
    ]
    if pair.third_charge_date:
        when = date_text(pair.third_charge_date, today)
        pieces.append(
            html.P(
                f"There is a third identical charge on {when}, so these may be "
                "separate purchases.",
                className=theme.DUPLICATES_WARNING_CLASS,
            )
        )
    pieces.append(_choice_buttons(pair.mark_id))
    return pieces


def _progress_bar(done: int, left: int) -> html.Progress:
    """Build the bar. Its `value` also remembers how many were decided."""
    return html.Progress(
        id={"type": PROGRESS_TYPE, "index": 0},
        value=str(done),
        max=str(done + left),
        className=theme.DUPLICATES_PROGRESS_CLASS,
        **{"aria-label": "Pairs decided"},
    )


def review_body(
    connection: sqlite3.Connection,
    mark_id: int | None,
    done: int,
    today: datetime.date,
) -> html.Div:
    """Build Review Mode: one waiting pair, or "All done".

    Args:
        connection: The callback's open connection.
        mark_id: The pair asked for; the first waiting one if it is not waiting.
        done: How many pairs were decided since Review Mode was opened.
        today: Today's date.

    Returns:
        The page body.
    """
    waiting = duplicate_pairs.list_pairs(connection)
    left = len(waiting)
    pieces = [
        html.Div(
            [
                dcc.Link(
                    [page_heading.icon("back"), "Back to list"],
                    href=PATH,
                    className=theme.DUPLICATES_BACK_CLASS,
                ),
                html.Span(f"{count_text(left, 'pair', 'pairs')} left"),
            ],
            className=theme.DUPLICATES_TOP_CLASS,
        )
    ]
    # An empty bar with nothing done and nothing left would say nothing.
    if done or left:
        pieces.append(_progress_bar(done, left))

    if not waiting:
        pieces.append(
            html.Div(
                html.H2(ALL_DONE_MESSAGE), className=theme.DUPLICATES_QUESTION_CLASS
            )
        )
    else:
        shown = next((one for one in waiting if one.mark_id == mark_id), waiting[0])
        pieces += pair_card(shown, today)
    return html.Div(pieces, className=theme.DUPLICATES_REVIEW_CLASS)


def page_body(
    connection: sqlite3.Connection,
    view: str,
    mark_id: int | None = None,
    done: int = 0,
    today: datetime.date | None = None,
) -> html.Div:
    """Build whichever look the view asks for.

    Args:
        connection: The callback's open connection.
        view: `waiting`, `decided` or `review`.
        mark_id: For Review Mode, the pair asked for.
        done: For Review Mode, how many pairs were decided so far.
        today: Today's date, or None for the real one.

    Returns:
        The page body.
    """
    today = today or datetime.date.today()
    if view == REVIEW_VIEW:
        return review_body(connection, mark_id, done, today)
    return list_body(connection, view, today)


# --- the buttons --------------------------------------------------------------


def _find_pair(connection: sqlite3.Connection, mark_id: int) -> Pair | None:
    """Find one pair in any state, or None if the mark is gone."""
    pairs = duplicate_pairs.list_pairs(connection, duplicates.STATUSES)
    return next((pair for pair in pairs if pair.mark_id == mark_id), None)


def _done_message(sentences: list[str], mark_id: int) -> html.Div:
    """Write what happened, with Undo beside it."""
    text = " ".join(sentence for sentence in sentences if sentence)
    return html.Div(
        [html.Span(text), undo_button(mark_id)],
        className=theme.DUPLICATES_MESSAGE_CLASS,
    )


def _refused(text: str) -> Outcome:
    """An outcome that changed nothing."""
    return Outcome(error_alert(text), changed=False)


def confirm(connection: sqlite3.Connection, mark_id: int) -> Outcome:
    """Press "Confirm duplicate".

    Args:
        connection: The callback's open connection.
        mark_id: The pair.

    Returns:
        What to show; unchanged if the pair was already decided elsewhere.
    """
    pair = _find_pair(connection, mark_id)
    if pair is None:
        return _refused(duplicates.GONE_MESSAGE)
    if not duplicates.confirm_marks(connection, [mark_id]):
        return _refused(ALREADY_DECIDED_MESSAGE)
    message = _done_message([f"{_shop(pair)}: duplicate, counted once."], mark_id)
    return Outcome(message, changed=True)


def keep(connection: sqlite3.Connection, mark_id: int) -> Outcome:
    """Press "Not a duplicate": both rows count.

    Args:
        connection: The callback's open connection.
        mark_id: The pair.

    Returns:
        What to show, with the transfer and category sentences the Upload page
        uses, or an error with the reason from `finance/`.
    """
    pair = _find_pair(connection, mark_id)
    if pair is None:
        return _refused(duplicates.GONE_MESSAGE)
    try:
        result = duplicates.keep_both(connection, mark_id)
    except ValueError as error:
        return _refused(str(error))
    sentences = [
        f"{_shop(pair)}: both kept and counted.",
        upload_area.transfer_sentence(result.transfers_found, result.transfer_choices),
        upload_area.jobs_sentence(result.job_results),
    ]
    return Outcome(_done_message(sentences, mark_id), changed=True)


def undo(connection: sqlite3.Connection, mark_id: int) -> Outcome:
    """Press "Undo": the pair waits again.

    Args:
        connection: The callback's open connection.
        mark_id: A decided pair.

    Returns:
        What to show; an error in words when the undo is refused.
    """
    pair = _find_pair(connection, mark_id)
    if pair is None:
        return _refused(duplicates.GONE_MESSAGE)
    try:
        duplicates.undo_choice(connection, mark_id)
    except ValueError as error:
        return _refused(str(error))
    return Outcome(success_alert(f"{_shop(pair)}: waiting again."), changed=True)


def confirm_without_warning(
    connection: sqlite3.Connection, newest_shown: int
) -> Outcome:
    """Confirm every pair on screen that has no third identical charge.

    The pairs are worked out again now, so one that gained a warning since the
    page was drawn is left waiting.

    Args:
        connection: The callback's open connection.
        newest_shown: The highest mark number the list showed. Pairs found
            since (by a background sync) are left for a look.

    Returns:
        What to show.
    """
    waiting = [
        pair
        for pair in duplicate_pairs.list_pairs(connection)
        if pair.mark_id <= newest_shown
    ]
    unwarned = duplicate_pairs.without_warning(waiting)
    changed = duplicates.confirm_marks(connection, [pair.mark_id for pair in unwarned])
    sentences = [
        f"Confirmed {changed}.",
        left_over_sentence(len(waiting) - len(unwarned)),
    ]
    text = " ".join(sentence for sentence in sentences if sentence)
    return Outcome(success_alert(text), changed=bool(changed))
