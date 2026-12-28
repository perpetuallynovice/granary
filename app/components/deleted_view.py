"""What the Deleted page draws, and the quiet link that leads to it.

How it fits the app: `finance/deleted_list.py` lists what is left out as deleted, in
groups that are restored together. This file turns the groups into a plain table, and
the two numbers into the words of the link on Transactions. The page's callbacks are in
`app/pages/deleted.py`.
"""

import datetime

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import page_heading
from app.components.messages import count_text, date_text
from finance.deleted_list import DeletedGroup, LeftOutRow
from finance.money import format_money_sign

PATH = "/deleted"
BODY_ID = "deleted-body"
MESSAGE_ID = "deleted-message"
# The `type` part of the buttons' ids: one callback listens to every button of a type.
RESTORE_TYPE = "deleted-restore"
COUNT_TYPE = "deleted-count"

TITLE = "Deleted transactions"
EXPLANATION = "These count nowhere. The bank may send them again; they stay out."
NOTHING_MESSAGE = "Nothing is deleted."
COPY_WORDS = "Copy of a row that counts"
COUNT_LABEL = "Count this one"
RESTORED_MESSAGE = "Restored."
COUNTED_MESSAGE = "It counts now."
NOT_SAVED_MESSAGE = "Nothing was changed: it could not be saved. Try again."


# --- the link -----------------------------------------------------------------


def link_text(left_out: int, new_copies: int) -> str:
    """Write the words of the link on Transactions.

    Args:
        left_out: How many rows are deleted.
        new_copies: How many an upload or sync left out in the last 30 days.

    Returns:
        "Deleted (3) · 1 left out by itself", or "" when there is nothing.
    """
    if not left_out:
        return ""
    text = f"Deleted ({left_out})"
    if new_copies:
        self_words = "itself" if new_copies == 1 else "themselves"
        text += f" · {new_copies} left out by {self_words}"
    return text


def build_link(numbers: tuple[int, int]) -> dcc.Link | None:
    """Build the link, or nothing while nothing is deleted.

    Args:
        numbers: What `deleted_list.count_for_link` gives.
    """
    text = link_text(*numbers)
    if not text:
        return None
    return dcc.Link(text, href=PATH, className=theme.QUIET_PAGE_LINK_CLASS)


def left_out_message(count: int) -> list:
    """Say that an upload or sync left rows out, with a link to them.

    Args:
        count: How many rows look like deleted ones (above 0).

    Returns:
        The sentence and the link, for inside a message.
    """
    rows = count_text(count, "row", "rows")
    if count == 1:
        words, see = "it looks like one you deleted", "See it"
    else:
        words, see = "they look like ones you deleted", "See them"
    return [f"{rows} left out: {words}. ", dcc.Link(see, href=PATH)]


# --- the table ----------------------------------------------------------------


def _button(label: str, kind: str, row_id: int, css_class: str) -> dbc.Button:
    """Build one button of the table."""
    return dbc.Button(
        label,
        id={"type": kind, "row": row_id},
        color=theme.TEXT_BUTTON_COLOR,
        className=css_class,
        n_clicks=0,
    )


def _count_button(copy: LeftOutRow) -> dbc.Button:
    """Build "Count this one" for a copy."""
    return _button(
        COUNT_LABEL, COUNT_TYPE, copy.transaction_id, theme.QUIET_TEXT_BUTTON_CLASS
    )


def _table_row(
    row: LeftOutRow, words: str, button: dbc.Button | None, today: datetime.date
) -> html.Tr:
    """Build the line of one row.

    Args:
        row: The row.
        words: Quiet words behind its text, or "".
        button: What stands at the end of the line.
        today: Today's date, to decide whether a date needs its year.

    Returns:
        The line. The account stands in it twice: in its own column and, for a narrow
        window, under the text. The style sheet shows one of the two.
    """
    text = [row.description]
    if words:
        text.append(html.Span(f" · {words}", className=theme.DELETED_QUIET_CLASS))
    text.append(html.Div(row.account_name, className=theme.DELETED_ACCOUNT_BELOW_CLASS))
    left_out_on = datetime.datetime.fromisoformat(row.left_out_at).date()
    return html.Tr(
        [
            html.Td(date_text(datetime.date.fromisoformat(row.txn_date), today)),
            html.Td(text),
            html.Td(row.account_name, className=theme.DELETED_ACCOUNT_CLASS),
            html.Td(
                format_money_sign(row.amount_cents, row.currency),
                className=theme.DELETED_NUMBER_CLASS,
            ),
            html.Td(date_text(left_out_on, today)),
            html.Td(button),
        ]
    )


def _copy_row(copy: LeftOutRow, today: datetime.date) -> html.Tr:
    """Build the line of a copy, under the row it looks like."""
    came_on = datetime.datetime.fromisoformat(copy.left_out_at).date()
    words = (
        f"Came again on {date_text(came_on, today)} by {copy.method_label}, left out"
    )
    return html.Tr(
        [
            html.Td(),
            html.Td(words, className=theme.DELETED_QUIET_CLASS),
            html.Td(className=theme.DELETED_ACCOUNT_CLASS),
            html.Td(colSpan=2),
            html.Td(_count_button(copy)),
        ]
    )


def _group(group: DeletedGroup, today: datetime.date) -> html.Tbody:
    """Build the lines that belong together; the table draws one line under them."""
    if group.counts_again:
        lines = [
            _table_row(copy, COPY_WORDS, _count_button(copy), today)
            for copy in group.copies
        ]
        return html.Tbody(lines)

    label = "Restore" if len(group.rows) == 1 else "Restore both"
    restore = _button(label, RESTORE_TYPE, group.rows[0].transaction_id, "")
    # One button brings a whole group back, so only its first line has it.
    lines = [
        _table_row(row, "", restore if position == 0 else None, today)
        for position, row in enumerate(group.rows)
    ]
    lines += [_copy_row(copy, today) for copy in group.copies]
    return html.Tbody(lines)


def build_body(groups: list[DeletedGroup], today: datetime.date) -> html.Div:
    """Build the card with everything that is left out.

    Args:
        groups: From `deleted_list.list_deleted`, the newest deletion first.
        today: Today's date.

    Returns:
        A card with the table, or with one sentence when nothing is deleted.
    """
    if not groups:
        return page_heading.card(html.P(NOTHING_MESSAGE))
    headings = html.Tr(
        [
            html.Th("Date"),
            html.Th("Text"),
            html.Th("Account", className=theme.DELETED_ACCOUNT_CLASS),
            html.Th("Amount", className=theme.DELETED_NUMBER_CLASS),
            html.Th("Deleted"),
            # Without words on the screen, but with a name for a screen reader.
            html.Th(html.Span("Action", className="visually-hidden")),
        ]
    )
    return page_heading.card(
        html.Table(
            [html.Thead(headings), *[_group(one, today) for one in groups]],
            className=theme.DELETED_TABLE_CLASS,
        )
    )
