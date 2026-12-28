"""What the page "Brokerage money" draws, and the quiet links that lead to it.

How it fits the app: `finance/brokerage_marks.py` lists the money that came into a
brokerage account or left it, and what each amount counts as. This file turns that into
a table with one or two menus in each line. The page's callbacks are in
`app/pages/brokerage_money.py`.

With two or more people a line has two menus. The first says what the money was: income,
a gift, or sent to somebody. The second asks for what is missing then: the category, or
the people. Nothing is stored before both are answered, and the words beside them say
so.

Somebody who lives alone is never asked "for whom" or "to whom". A gift was theirs, and
money that went out was sent outside the app, so the first menu is enough.
"""

import datetime
from collections.abc import Collection

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import page_heading, people_choice, people_names
from app.components.messages import date_text
from finance import brokerage_marks as marks
from finance.brokerage_marks import MoneyRow
from finance.money import format_money_sign
from finance.people import Household, can_compare_people

PATH = "/investments/money"
TITLE = "Brokerage money"
EXPLANATION = "Marks change income and Who paid. They change nothing on Investments."
EXPLANATION_ALONE = "Marks change income. They change nothing on Investments."
NOTHING_MESSAGE = "No money came into a brokerage account or left one."
TRANSFERS_PATH = "/transfers"
# The `type` part of the ids. Every line has these four, told apart by `row`.
KIND_TYPE = "money-kind"
DETAIL_TYPE = "money-detail"
HOLDER_TYPE = "money-detail-holder"
NOTE_TYPE = "money-note"

NOT_EXPLAINED = "Not explained"
DELETED_HALF_TEXT = "Transfer; its other half is deleted"
SAVED_TEXT = "Saved"
NOT_SAVED_TEXT = "Not saved: try again."
# What the second menu asks for, and what the words beside it say until then.
_ASK = {
    marks.INCOME: ("Choose a category", "Not saved yet: choose a category."),
    marks.GIFT: ("Choose for whom", "Not saved yet: choose for whom."),
    marks.SENT: ("Choose a person", "Not saved yet: choose a person."),
}
_KINDS_IN = [(marks.INCOME, "Income"), (marks.GIFT, "Gift for")]
_KINDS_OUT = [(marks.SENT, "Sent to")]
_KINDS_IN_ALONE = [(marks.INCOME, "Income"), (marks.GIFT, "Gift")]
_KINDS_OUT_ALONE = [(marks.SENT, "Sent outside the app")]


# --- the links ----------------------------------------------------------------


def build_link(unexplained: int) -> dcc.Link | None:
    """Build the quiet line for Investments, or nothing when all is explained.

    Args:
        unexplained: How many deposits and wires are not explained.

    Returns:
        "4 not explained", as a link to the page.
    """
    if not unexplained:
        return None
    text = f"{unexplained} not explained"
    title = "Deposits and wires of a brokerage account"
    return dcc.Link(text, href=PATH, title=title, className=theme.QUIET_PAGE_LINK_CLASS)


# --- one line -----------------------------------------------------------------


def _id(kind: str, row_id: int) -> dict:
    """Make the id of one part of a line."""
    return {"type": kind, "row": row_id}


def explanation(household: Household) -> str:
    """Say what marks change. One person has no chart "Who paid"."""
    return EXPLANATION if can_compare_people(household) else EXPLANATION_ALONE


def needs_detail(kind: str, household: Household) -> bool:
    """Say whether a kind of mark needs a second menu.

    Args:
        kind: What the first menu says: income, a gift or sent.
        household: The people.

    Returns:
        False only for a gift or sent money of somebody who lives alone.
    """
    return kind == marks.INCOME or can_compare_people(household)


def _kinds(cents: int, household: Household) -> list[tuple[str, str]]:
    """List what a deposit (above zero) or a wire can have been."""
    if can_compare_people(household):
        return _KINDS_IN if cents > 0 else _KINDS_OUT
    return _KINDS_IN_ALONE if cents > 0 else _KINDS_OUT_ALONE


def ask_text(kind: str) -> str:
    """Say what is still missing for a kind of mark."""
    return _ASK[kind][1]


def _people_menu(
    row_id: int, household: Household, choices: Collection[str], chosen: str | None
) -> dbc.Select:
    """Build a menu of people; each choice is the id of a set."""
    return dbc.Select(
        id=_id(DETAIL_TYPE, row_id),
        options=[
            {
                "label": people_names.for_text(household, household.members_of(one)),
                "value": one,
            }
            for one in choices
        ],
        value=chosen,
        placeholder="Choose",
    )


def build_detail(
    row_id: int,
    kind: str,
    stored: str | None,
    household: Household,
    categories: list[str],
) -> dbc.Select | dbc.Checklist:
    """Build the second menu of a line.

    Args:
        row_id: The brokerage row.
        kind: What the first menu says: income, a gift or sent.
        stored: The category, set of people or person that is stored; None for nothing.
        household: The people.
        categories: The categories somebody can choose.

    Returns:
        A menu. For a gift, from three people on, a tick box for each of them.
    """
    if kind == marks.INCOME:
        menu = dbc.Select(
            id=_id(DETAIL_TYPE, row_id),
            options=[{"label": name, "value": name} for name in categories],
            value=stored,
            placeholder=_ASK[kind][0],
        )
    elif kind == marks.SENT:
        menu = _people_menu(row_id, household, household.person_ids, stored)
    else:
        choices = dict.fromkeys((household.everyone_id, *household.person_ids))
        options = _people_menu(row_id, household, choices, stored).options
        menu = people_choice.build(
            _id(DETAIL_TYPE, row_id),
            household,
            options,
            household.members_of(stored) if stored else (),
            placeholder=_ASK[kind][0],
            is_in_a_row=True,
        )
    return html.Div(menu, title=_ASK[kind][0])


def stored_detail(row: MoneyRow) -> str | None:
    """Give what is stored beside the kind of a mark."""
    return row.category or row.gift_for or row.sent_to


def fixed_words(row: MoneyRow) -> list | None:
    """Say why a line has no menu, or None when it has one.

    Args:
        row: The brokerage row as it is now.

    Returns:
        Words, for a transfer, a move, or a row that waits for a decision.
    """
    if row.state == marks.TRANSFER:
        other = row.other_account
        words = f"Transfer with {other}" if other else DELETED_HALF_TEXT
        return [html.Span(words, className=theme.DELETED_QUIET_CLASS)]
    if row.state == marks.MOVED:
        words = "Moved between brokerage accounts"
        return [html.Span(words, className=theme.DELETED_QUIET_CLASS)]
    if row.state == marks.WAITING:
        return [
            "May be a transfer. ",
            dcc.Link("Decide on Transfers", href=TRANSFERS_PATH),
        ]
    return None


def _menus(row: MoneyRow, household: Household, categories: list[str]) -> html.Div:
    """Build the two menus of a line, and the place for the words beside them."""
    kinds = _kinds(row.cents, household)
    kind_menu = dbc.Select(
        id=_id(KIND_TYPE, row.activity_id),
        options=[
            {"label": words, "value": kind}
            for kind, words in [(marks.UNEXPLAINED, NOT_EXPLAINED), *kinds]
        ],
        value=row.state,
    )
    detail = None
    if row.state != marks.UNEXPLAINED and needs_detail(row.state, household):
        detail = build_detail(
            row.activity_id, row.state, stored_detail(row), household, categories
        )
    return html.Div(
        [
            html.Div(kind_menu, title="What it was"),
            html.Div(detail, id=_id(HOLDER_TYPE, row.activity_id)),
            html.Span(
                id=_id(NOTE_TYPE, row.activity_id),
                className=theme.DELETED_QUIET_CLASS,
                role="status",
            ),
        ],
        className=theme.MONEY_MENUS_CLASS,
    )


def _table_row(
    row: MoneyRow, household: Household, categories: list[str], today: datetime.date
) -> html.Tr:
    """Build one line of the table."""
    words = fixed_words(row)
    name = html.Div(row.account_name, className=theme.DELETED_ACCOUNT_BELOW_CLASS)
    return html.Tr(
        [
            html.Td([date_text(row.day, today), name]),
            html.Td(row.account_name, className=theme.DELETED_ACCOUNT_CLASS),
            html.Td(
                format_money_sign(row.cents, row.currency),
                className=theme.DELETED_NUMBER_CLASS,
            ),
            html.Td(words or _menus(row, household, categories)),
        ]
    )


def build_body(
    rows: list[MoneyRow],
    household: Household,
    categories: list[str],
    today: datetime.date,
) -> html.Div:
    """Build the card with every deposit and wire.

    Args:
        rows: From `brokerage_marks.list_money_rows`, newest first.
        household: The people.
        categories: The categories somebody can choose for income.
        today: Today's date, to decide whether a date needs its year.

    Returns:
        A card with the table, or with one sentence when there is no such row.
    """
    if not rows:
        return page_heading.card(html.P(NOTHING_MESSAGE))
    headings = html.Tr(
        [
            html.Th("Date"),
            html.Th("Account", className=theme.DELETED_ACCOUNT_CLASS),
            html.Th("Amount", className=theme.DELETED_NUMBER_CLASS),
            html.Th("What it was"),
        ]
    )
    lines = [_table_row(row, household, categories, today) for row in rows]
    return page_heading.card(
        html.Table(
            [html.Thead(headings), html.Tbody(lines)], className=theme.MONEY_TABLE_CLASS
        )
    )
