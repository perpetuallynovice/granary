"""The page "Brokerage money": say what each deposit and wire was.

It is reached from the quiet line on Investments and from "Who carried what". Like every
page file, this only arranges pieces and holds short callbacks:
`finance/brokerage_marks.py` lists and stores, and
`app/components/brokerage_money_view.py` draws.
"""

import datetime
import sqlite3

import dash
from dash import html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import brokerage_money_view as view
from app.components import people_choice
from app.database import open_connection
from finance import brokerage_marks as marks
from finance import categories, people, transfers
from finance.brokerage_marks import Choice

# in_side_bar: it is reached by its links only, so Investments still needs no side bar.
dash.register_page(
    __name__,
    path=view.PATH,
    name=view.TITLE,
    order=7.5,
    menu_tab="/investments",
    menu_label=view.TITLE,
    in_side_bar=False,
)


def layout(**_parameters: object) -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The heading, its one sentence, and the table as it is now.
    """
    with open_connection() as connection:
        household = people.read_household(connection)
        body = view.build_body(
            marks.list_money_rows(connection),
            household,
            categories.category_choices(connection, include_special=False),
            datetime.date.today(),
        )
    title = html.Div(
        [
            html.H1(view.TITLE),
            html.P(view.explanation(household), className=theme.MUTED_TEXT_CLASS),
        ]
    )
    return html.Div(
        [html.Div(title, className=theme.PAGE_HEADING_CLASS), body],
        className=theme.DELETED_PAGE_CLASS,
    )


def _part(kind: str) -> dict:
    """Name one part of the line in which something was chosen.

    `MATCH` ties the parts together: a choice in line 7 only changes line 7.
    """
    return {"type": kind, "row": dash.MATCH}


@dash.callback(
    dash.Output(_part(view.HOLDER_TYPE), "children"),
    dash.Output(_part(view.NOTE_TYPE), "children"),
    dash.Output(_part(view.KIND_TYPE), "disabled"),
    dash.Input(_part(view.KIND_TYPE), "value"),
    prevent_initial_call=True,
)
def choose_kind(kind: str) -> tuple:
    """Ask for what is missing, store the mark when nothing is, or take it away.

    Args:
        kind: What the first menu says now.

    Returns:
        The second menu, the words beside it, and whether the first menu is locked.
    """
    row_id = dash.ctx.triggered_id["row"]
    with open_connection() as connection:
        if kind == marks.UNEXPLAINED:
            return _remove(connection, row_id)
        household = people.read_household(connection)
        if not view.needs_detail(kind, household):
            words = _store(connection, row_id, Choice(kind))
            return None, words, not isinstance(words, str)
        row = _find(connection, row_id)
        stored = view.stored_detail(row) if row and row.kind == kind else None
        detail = view.build_detail(
            row_id,
            kind,
            stored,
            household,
            categories.category_choices(connection, include_special=False),
        )
    return detail, "" if stored else view.ask_text(kind), False


def _find(connection: sqlite3.Connection, row_id: int) -> marks.MoneyRow | None:
    """Read one line as it is now."""
    for row in marks.list_money_rows(connection):
        if row.activity_id == row_id:
            return row
    return None


def _remove(connection: sqlite3.Connection, row_id: int) -> tuple:
    """Take a mark away, and look whether the row is half of a transfer after all.

    A marked row is never paired by itself. Without its mark it is a row like any other,
    so the search for transfers runs again.
    """
    try:
        marks.remove_mark(connection, row_id)
        transfers.detect_transfers(connection)
    except sqlite3.Error:
        return None, view.NOT_SAVED_TEXT, False
    row = _find(connection, row_id)
    words = view.fixed_words(row) if row else None
    return None, words or view.SAVED_TEXT, words is not None


@dash.callback(
    dash.Output(_part(view.NOTE_TYPE), "children", allow_duplicate=True),
    dash.Input(_part(view.DETAIL_TYPE), "value"),
    dash.State(_part(view.KIND_TYPE), "value"),
    prevent_initial_call=True,
)
def choose_detail(detail: str | list[str] | None, kind: str) -> str | list:
    """Store the mark, now that both menus are answered.

    Args:
        detail: The category, the person, or whom a gift is for.
        kind: What the first menu says.

    Returns:
        The words beside the menus.

    Raises:
        PreventUpdate: If the menu was only just drawn with what is stored already.
    """
    row_id = dash.ctx.triggered_id["row"]
    if detail is None:
        raise PreventUpdate
    with open_connection() as connection:
        household = people.read_household(connection)
        choice = _choice(kind, detail, household)
        row = _find(connection, row_id)
        if row is not None and _is_nothing_new(row, choice, household):
            raise PreventUpdate
        return _store(connection, row_id, choice)


def _store(connection: sqlite3.Connection, row_id: int, choice: Choice) -> str | list:
    """Store a mark, and give the words that stand beside the menus then."""
    try:
        marks.mark(connection, row_id, choice)
    except ValueError as refusal:
        return str(refusal)
    except sqlite3.Error:
        return view.NOT_SAVED_TEXT
    # The mark itself can show that a bank row may be the other half.
    row = _find(connection, row_id)
    return (view.fixed_words(row) if row else None) or view.SAVED_TEXT


def _choice(kind: str, detail: str | list[str], household: people.Household) -> Choice:
    """Turn the two menus into what `brokerage_marks.mark` takes."""
    if kind == marks.INCOME:
        return Choice(kind, category=detail)
    if kind == marks.SENT:
        return Choice(kind, sent_to=detail)
    return Choice(kind, gift_for=people_choice.chosen_people(household, detail))


def _is_nothing_new(
    row: marks.MoneyRow, choice: Choice, household: people.Household
) -> bool:
    """Say whether a row has exactly this mark already, or nobody was ticked yet."""
    if row.kind != choice.kind:
        return choice.kind == marks.GIFT and not choice.gift_for
    if row.kind == marks.GIFT:
        return set(household.members_of(row.gift_for)) == set(choice.gift_for)
    return (row.category, row.sent_to) == (choice.category, choice.sent_to)
