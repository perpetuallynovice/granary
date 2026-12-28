"""The list on the Review page: its heading, its filters, its grid and the parts below.

How it fits the app: `finance/review_queue.py` decides which rows are on the page, in
which order and with what suggestion. This file draws them, and `app/pages/review.py`
connects the buttons. Review Mode, one card at a time, is in `review_card.py`.

What the page shows is written in its address, such as `/review?show=money-in&own=1`.
So the browser's Back button works. `ReviewView` is that address, taken apart.

The rule for when something shows is a function of its own here, named `can_...`, so it
is easy to find and to change.
"""

import datetime
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlencode

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import (
    bulk_category_window,
    category_window,
    grid,
    messages,
    page_heading,
    refund_window,
    review_text,
)
from app.components.transactions_grid import (
    ARROW_COLUMN,
    DATE_COLUMN_WIDTH,
    DESCRIPTION_MIN_WIDTH,
    MONEY_COLUMN_WIDTH,
    piece_mark,
)
from finance import category_jobs, review_queue
from finance.categories import ADD_ANOTHER_LABEL
from finance.money import format_money
from finance.review_queue import ReviewRow

PATH = "/review"

# Around the page: what the address asks for, this tab's code, and what is drawn.
VIEW_ID = "review-view"
TAB_ID = "review-tab"
BODY_ID = "review-body"
WARNINGS_ID = "review-job-warnings"
GO_ID = "review-go"

GRID_ID = "review-grid"
HEADING_ID = "review-heading"
OWN_ID = "review-own"
OWN_COUNT_ID = "review-own-count"
MESSAGE_ID = "review-message"
ACCEPT_HOLDER_ID = "review-accept-holder"
ACCEPT_ID = "review-accept"
RUN_AGAIN_ID = "review-run-memory-again"
MEMORY_LINE_ID = "review-memory-line"

RUN_AGAIN_LABEL = "Run shop memory again"
RUN_FAILED_MESSAGE = (
    "That did not fully work; the warning at the top says what failed. "
    "The list shows the stored rows."
)
MEMORY_NOT_RUN_MESSAGE = (
    "Shop memory has not run yet. It runs after each upload and each sync."
)
NO_ROWS_MESSAGE = "Nothing is waiting."
OWN_LABEL = "Show what Claude decided on its own"
ACCEPT_LABEL = "Accept ticked suggestions"
REVIEW_MODE_LABEL = "Review Mode"
DELAYED_MARK = "delayed"

SHOW_LABELS = {
    review_queue.SHOW_ALL: "All",
    review_queue.SHOW_MONEY_IN: "Money in",
    review_queue.SHOW_REFUNDS: "Refunds",
}
# `?show=claude` once opened a list of its own. Old links still work.
OLD_CLAUDE_VALUE = "claude"
CARDS_VALUE = "cards"
OLDEST_VALUE = "oldest"

# The grid's hidden column. The box in an opened row writes the chosen category into
# it, and that change is what the page saves.
CATEGORY_FIELD = "chosen_category"
SUGGESTION_COLUMN = "suggestion"
PLACE_COLUMN = "place_name"
# Widths in pixels in a wide window; `review_list.js` has those of a narrow one.
SUGGESTION_COLUMN_WIDTH = 230
PLACE_COLUMN_WIDTH = 170
# Up to this many rows fit into the list's usual height.
SHORT_LIST_ROWS = 12

CATEGORIES_PAGE = category_window.REVIEW
BULK_PAGE = bulk_category_window.REVIEW
REFUND_PAGE = refund_window.REVIEW


# --- the address --------------------------------------------------------------


@dataclass(frozen=True)
class ReviewView:
    """What the page's address asks for.

    Attributes:
        show: One of `review_queue.SHOW_CHOICES`.
        with_own: True to add what Claude decided by itself.
        is_cards: True for Review Mode, False for the list.
        oldest_first: True when Review Mode starts with the oldest row. The list
            has its own column sorting and takes no notice.
    """

    show: str = review_queue.SHOW_ALL
    with_own: bool = False
    is_cards: bool = False
    oldest_first: bool = False

    @property
    def address(self) -> str:
        """The page's address for this view; usual choices are left out."""
        values = {}
        if self.show != review_queue.SHOW_ALL:
            values["show"] = self.show
        if self.with_own:
            values["own"] = "1"
        if self.is_cards:
            values["view"] = CARDS_VALUE
        if self.oldest_first:
            values["order"] = OLDEST_VALUE
        return f"{PATH}?{urlencode(values)}" if values else PATH


def view_from_address(
    show: str | None = None,
    own: str | None = None,
    view: str | None = None,
    order: str | None = None,
) -> ReviewView:
    """Read the address. An unknown word means the usual choice.

    Args:
        show: The text after `show=`.
        own: The text after `own=`; `1` ticks the box.
        view: The text after `view=`; `cards` opens Review Mode.
        order: The text after `order=`; `oldest` turns the cards round.

    Returns:
        The view.
    """
    is_old_link = show == OLD_CLAUDE_VALUE
    known = show if show in review_queue.SHOW_CHOICES else review_queue.SHOW_ALL
    with_own = (own == "1" or is_old_link) and can_show_own_decisions_box(known)
    is_cards = view == CARDS_VALUE
    return ReviewView(known, with_own, is_cards, order == OLDEST_VALUE)


# --- when something shows ------------------------------------------------------


def can_open_review_mode(rows: Sequence[ReviewRow]) -> bool:
    """Say whether "Review Mode" shows: only when there is a card to show."""
    return bool(rows)


def can_show_own_decisions_box(show: str) -> bool:
    """Say whether the box for Claude's own decisions shows.

    Args:
        show: The filter. Refunds asks about purchases, so who chose the category does
            not matter there.

    Returns:
        True on All and Money in.
    """
    return show != review_queue.SHOW_REFUNDS


def can_accept_all(ticked: Sequence[dict] | None) -> bool:
    """Say whether "Accept ticked suggestions" shows.

    Args:
        ticked: The ticked rows, as the grid gives them.

    Returns:
        True when at least one of them has a suggestion.
    """
    return any(row.get("suggested_category") for row in ticked or [])


def can_choose_category(show: str) -> bool:
    """Say whether a category can be chosen: everywhere but on Refunds."""
    return show != review_queue.SHOW_REFUNDS


# --- wording -------------------------------------------------------------------


def count_text(show: str, rows: Sequence[ReviewRow]) -> str:
    """Write the line under the heading.

    Args:
        show: The filter.
        rows: The rows of the list. Claude's own decisions are not counted.

    Returns:
        For example `8 waiting for a category`.
    """
    count = review_queue.count_waiting(rows)
    if count == 0:
        return "Nothing is waiting"
    if show == review_queue.SHOW_REFUNDS:
        return messages.count_text(
            count, "refund has a likely purchase", "refunds have a likely purchase"
        )
    return f"{count} waiting for a category"


def _when_text(finished_at: str) -> str:
    """Write the time a job finished for the line above the grid.

    Args:
        finished_at: ISO text from the `category_job_runs` table.

    Returns:
        For example `18 Nov 2026, 14:02`.
    """
    moment = datetime.datetime.fromisoformat(finished_at)
    return f"{moment.day} {moment:%b %Y}, {moment:%H:%M}"


def memory_line_text(
    memory: category_jobs.JobRun | None, monthly: category_jobs.JobRun | None
) -> str:
    """Write the line above the grid that says what the last run did.

    Args:
        memory: Shop memory's last run, or None when it has never run.
        monthly: The last search for monthly charges, or None likewise.

    Returns:
        Plain text with counts only, for example `Shop memory last ran 18 Dec 2026,
        06:31: 12 rows remembered, 9 monthly charges found.`
    """
    if memory is None:
        return MEMORY_NOT_RUN_MESSAGE
    when = _when_text(memory.finished_at)
    if memory.failed:
        return f"Shop memory last ran {when} and failed."

    remembered = messages.count_text(memory.row_count, "row", "rows") + " remembered"
    # A failed search shows in the warning box; its old count would mislead here.
    if monthly is None or monthly.failed:
        return f"Shop memory last ran {when}: {remembered}."
    found = messages.count_text(monthly.row_count, "monthly charge", "monthly charges")
    return f"Shop memory last ran {when}: {remembered}, {found} found."


def memory_line(connection: sqlite3.Connection) -> str:
    """Write the line about the last run, from the database.

    Args:
        connection: The callback's own connection.

    Returns:
        The text from `memory_line_text`.
    """
    return memory_line_text(
        category_jobs.last_run(connection, category_jobs.SHOP_MEMORY_JOB),
        category_jobs.last_run(connection, category_jobs.MONTHLY_JOB),
    )


# --- the grid's columns and rows -----------------------------------------------


def grid_columns(show: str, choices: list[str]) -> list[dict]:
    """Describe the list's columns.

    Args:
        show: The filter.
        choices: The categories the box in an opened row offers.

    Returns:
        Description, Amount, Suggestion, Date, Location, the hidden field a chosen
        category goes through, and the arrow.
    """
    description = {
        **grid.text_column("description", "Description"),
        "flex": 1,
        "minWidth": DESCRIPTION_MIN_WIDTH,
        "cellRenderer": "ReviewDescription",
    }
    # Sorting compares the amounts in one currency, as on Transactions.
    amount = {
        **grid.money_column("amount_cents", "Amount"),
        "comparator": {"function": "byConverted"},
        "type": "rightAligned",
        "width": MONEY_COLUMN_WIDTH,
    }
    suggestion = {
        **grid.text_column(SUGGESTION_COLUMN, "Suggestion"),
        "cellRenderer": "ReviewSuggestion",
        "width": SUGGESTION_COLUMN_WIDTH,
    }
    chosen = {
        **grid.category_column(CATEGORY_FIELD, "Category", choices),
        "hide": True,
    }
    return [
        description,
        amount,
        suggestion,
        {**grid.text_column("txn_date", "Date"), "width": DATE_COLUMN_WIDTH},
        {**grid.text_column(PLACE_COLUMN, "Location"), "width": PLACE_COLUMN_WIDTH},
        *([chosen] if can_choose_category(show) else []),
        _arrow_column(choices),
    ]


def _arrow_column(choices: list[str]) -> dict:
    """Describe the far-right arrow, which opens a row and draws its lines.

    Args:
        choices: The categories the box in an opened row offers.

    Returns:
        A column definition.
    """
    return {
        "colId": ARROW_COLUMN,
        "field": "opened_lines",
        "headerName": "",
        "width": theme.TICK_COLUMN_WIDTH_PX,
        "sortable": False,
        "filter": False,
        "cellRenderer": "ReviewArrow",
        "cellRendererParams": {"choices": [*choices, ADD_ANOTHER_LABEL]},
        "cellClass": "fern-arrow-cell",
        "suppressKeyboardEvent": {"function": "reviewRowKeys(params)"},
    }


def grid_rows(rows: Sequence[ReviewRow]) -> list[dict]:
    """Turn the rows of the page into rows of the grid, in the same order.

    Args:
        rows: From `review_queue.read_queue`.

    Returns:
        One dict per row, with finished texts for everything that shows.
    """
    return [_grid_row(row) for row in rows]


def _grid_row(row: ReviewRow) -> dict:
    """Build one row of the grid.

    Args:
        row: A row of the page.

    Returns:
        Its fields.
    """
    transaction_id, split_id = row.row
    suggestion = row.suggestion
    # The extras belong to the category the row has now, so they are named only beside
    # that one, never beside another category Claude suggests.
    extras = ()
    if suggestion is not None and suggestion.category == row.category:
        extras = row.extra_categories
    fields = {
        "row_key": row.row_key,
        "transaction_id": transaction_id,
        "split_id": split_id,
        "description": row.description,
        "piece_mark": piece_mark(
            {
                "split_id": split_id,
                "piece_number": row.piece_number,
                "piece_count": row.piece_count,
            }
        ),
        "delayed_mark": DELAYED_MARK if row.is_delayed else "",
        "amount_cents": row.amount_cents,
        "amount_cents" + grid.DISPLAY_SUFFIX: format_money(
            row.amount_cents, row.currency
        ),
        "converted_cents": row.converted_cents,
        "suggested_category": suggestion.category if suggestion else None,
        SUGGESTION_COLUMN: _suggestion_text(row),
        "is_purchase": row.likely_purchase is not None,
        grid.EXTRAS_COUNT_FIELD: len(extras),
        grid.EXTRAS_NOTE_FIELD: f"Also: {', '.join(extras)}" if extras else "",
        "txn_date": row.txn_date,
        PLACE_COLUMN: row.place_name,
        "account_name": row.account_name,
        "claude_text": review_text.claude_text(row),
        "why": review_text.why_text(row),
        "notes": row.notes,
        CATEGORY_FIELD: None,
        "is_own_decision": row.is_own_decision,
    }
    fields["opened_lines"] = ",".join(_opened_lines(fields))
    return fields


def _suggestion_text(row: ReviewRow) -> str:
    """Write the Suggestion cell: a purchase, a category, or that there is none."""
    if row.likely_purchase is not None:
        return review_text.purchase_text(row.likely_purchase)
    if row.suggestion is None:
        return review_text.NO_SUGGESTION
    return row.suggestion.category


def _opened_lines(fields: dict) -> list[str]:
    """List the lines of an opened row; a line without a value is left out.

    Args:
        fields: The grid row.

    Returns:
        The names of the lines, in order. The browser leaves out the full text while
        it is not cut off, and Location and Date while they are columns.
    """
    names = ["full_text"]
    if fields["claude_text"]:
        names.append("claude")
    if not fields["is_purchase"]:
        names.append("category")
    if fields["why"]:
        names.append("why")
    if fields["notes"]:
        names.append("note")
    names.append("account")
    if fields[PLACE_COLUMN]:
        names.append("place")
    return [*names, "date"]


# --- the parts of the page -------------------------------------------------------


def heading(view: ReviewView, rows: Sequence[ReviewRow]) -> list:
    """Build the heading: the name, the count, and the way to Review Mode.

    Args:
        view: What the address asks for.
        rows: The rows of the list.

    Returns:
        The pieces.
    """
    title = html.Div(
        [
            html.H1("Review"),
            html.P(count_text(view.show, rows), className=theme.DUPLICATES_QUIET_CLASS),
        ]
    )
    if not can_open_review_mode(rows):
        return [title]
    button = dcc.Link(
        [page_heading.icon("review-mode"), REVIEW_MODE_LABEL],
        href=replace(view, is_cards=True).address,
        className=theme.DUPLICATES_REVIEW_MODE_CLASS,
    )
    return [title, button]


def _filters(view: ReviewView, own_count: int) -> html.Div:
    """Build the three filters and the box for Claude's own decisions.

    Args:
        view: What the address asks for.
        own_count: How many rows the box adds.

    Returns:
        The row above the list.
    """
    links = []
    for show, label in SHOW_LABELS.items():
        is_here = show == view.show
        with_own = view.with_own and can_show_own_decisions_box(show)
        links.append(
            dcc.Link(
                label,
                href=replace(view, show=show, with_own=with_own).address,
                className=(
                    theme.CURRENT_SWITCH_CHOICE_CLASS
                    if is_here
                    else theme.SWITCH_CHOICE_CLASS
                ),
            )
        )
    own_box = html.Div(
        [
            dbc.Checkbox(id=OWN_ID, label=OWN_LABEL, value=view.with_own),
            html.Span(own_count, id=OWN_COUNT_ID, className=theme.REVIEW_QUIET_CLASS),
        ],
        hidden=not can_show_own_decisions_box(view.show),
        className=theme.REVIEW_OWN_CLASS,
    )
    return html.Div(
        [html.Div(links, className=theme.SWITCH_CLASS), own_box],
        className=theme.REVIEW_FILTERS_CLASS,
    )


def _list_grid(view: ReviewView, choices: list[str]) -> html.Div:
    """Build the (empty) list.

    Args:
        view: What the address asks for.
        choices: The categories the box in an opened row offers.

    Returns:
        The grid. On Refunds it has no tick boxes: one purchase is linked at a time.
    """
    # Each entry names browser code (in `app/assets/review_list.js`) to run when the
    # grid does that thing.
    listeners = {
        "gridSizeChanged": ["fitReviewColumns(params)"],
        "filterChanged": ["afterReviewFilter(params)"],
        "sortChanged": ["afterReviewSort(params)"],
        "rowDataUpdated": ["afterReviewRows(params)"],
    }
    return grid.build_grid(
        GRID_ID,
        grid_columns(view.show, choices),
        NO_ROWS_MESSAGE,
        row_class_rules={theme.REVIEW_OWN_ROW_CLASS: "params.data.is_own_decision"},
        tick_all=can_choose_category(view.show),
        height=theme.LINE_LIST_HEIGHT,
        row_height="reviewRowHeight(params)",
        fixed_columns=True,
        heading_filters=True,
        listeners=listeners,
    )


def _also_line() -> html.Div:
    """Build "Also filtered by ...", which the browser fills (`list_columns.js`)."""
    return html.Div(
        [
            html.Span(id="review-also-text"),
            dbc.Button(
                "Clear",
                id="review-also-clear",
                color=theme.LINK_BUTTON_COLOR,
                size="sm",
            ),
        ],
        id="review-also",
        hidden=True,
    )


def _memory_part(connection: sqlite3.Connection) -> dcc.Loading:
    """Build the line about shop memory and its button.

    Args:
        connection: The callback's own connection.

    Returns:
        Both, inside a spinner that shows while the jobs run.
    """
    return dcc.Loading(
        html.Div(
            [
                html.Span(memory_line(connection), id=MEMORY_LINE_ID),
                dbc.Button(
                    RUN_AGAIN_LABEL,
                    id=RUN_AGAIN_ID,
                    color=theme.LINK_BUTTON_COLOR,
                    size="sm",
                ),
            ],
            className=theme.REVIEW_MEMORY_CLASS,
        )
    )


def list_body(
    connection: sqlite3.Connection,
    view: ReviewView,
    rows: Sequence[ReviewRow],
    choices: list[str],
) -> html.Div:
    """Build the list look of the page.

    Args:
        connection: The callback's own connection.
        view: What the address asks for.
        rows: The rows of the list.
        choices: The categories that can be chosen.

    Returns:
        Everything under the warnings.
    """
    own_count = review_queue.count_own_decisions(connection, view.show)
    list_grid = _list_grid(view, choices)
    list_grid.rowData = grid_rows(rows)
    if len(rows) <= SHORT_LIST_ROWS:
        # A short list is as tall as its rows, so no gap is left under it.
        list_grid.dashGridOptions["domLayout"] = "autoHeight"
        list_grid.style = {}
    line = html.Div(
        [*bulk_category_window.build_line_parts(BULK_PAGE), _also_line()],
        className=theme.TRANSACTIONS_LINE_CLASS,
    )
    accept = dbc.Button(ACCEPT_LABEL, id=ACCEPT_ID, color=theme.SUCCESS_COLOR)
    return html.Div(
        [
            html.Div(
                heading(view, rows),
                id=HEADING_ID,
                className=theme.PAGE_HEADING_CLASS,
            ),
            _filters(view, own_count),
            page_heading.card(
                html.Div(id=MESSAGE_ID),
                line,
                list_grid,
                html.Div(
                    accept,
                    id=ACCEPT_HOLDER_ID,
                    hidden=True,
                    className=theme.REVIEW_ACCEPT_CLASS,
                ),
                _memory_part(connection),
            ),
            category_window.build_window(CATEGORIES_PAGE),
            bulk_category_window.build_window(BULK_PAGE),
            refund_window.build_refund_window(REFUND_PAGE),
        ],
    )
