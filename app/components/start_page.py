"""The start of a new, empty app: three steps on Overview instead of empty charts.

How it fits the app: `queries.can_show_start` says whether there is anything to draw
yet. While there is not, `app/pages/dashboard.py` shows this page. The steps lead to
pages that exist anyway (Accounts, Sync & upload, Connections), so there is only one
form for each thing. Only the name can be typed here, because it is a single box.

Nothing remembers which steps are done. Each visit asks the database: is there a name,
is there an account? So the steps can be done in any order, and one that was done
somewhere else is ticked here too.

Everything on this page is text or a component. Dash never reads a name as HTML, so a
name such as "<b>" is shown exactly as it was typed.
"""

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import page_heading
from finance import people
from finance.people import Household

HOLDER_ID = "start-steps"
NAME_ID = "start-name"
NAME_SAVE_ID = "start-name-save"
NAME_CHANGE_ID = "start-name-change"
PROBLEM_ID = "start-name-problem"

ADD_ACCOUNT_PATH = "/data/accounts?add=1"
UPLOAD_PATH = "/data"
CONNECT_PATH = "/data/connections"
CASH_ENTRY_PATH = "/cash-entry"
SETTINGS_PATH = "/settings"

INTRODUCTION = (
    "Three steps, and your money shows up here. Your data is stored on this computer."
)
NAME_TITLE = "What is your name?"
ACCOUNT_TITLE = "Add your first account"
ACCOUNT_TEXT = (
    "A checking account is a good start. You give it a name, its bank and its currency."
    " Choose its CSV format too, so that it can take files from the bank."
)
MONEY_TITLE = "Bring in your transactions"
MONEY_TEXT = (
    "Upload a file from your bank, or connect the bank so that new ones arrive by"
    " themselves."
)
AFTER_STEP_TWO = "After step 2."
STARTING_NAME_KEPT = (
    f'The app calls everybody "{people.STARTING_NAME}" at first. Type a name, or go on'
    " without one."
)


def upload_or_connect() -> html.Div:
    """Build the two ways to bring in transactions.

    Accounts shows the same two after the first account was added.
    """
    return html.Div(
        [
            dbc.Button("Upload a file", href=UPLOAD_PATH, color=theme.SUCCESS_COLOR),
            dbc.Button(
                "Connect a bank",
                href=CONNECT_PATH,
                color=theme.SECONDARY_BUTTON_COLOR,
                outline=True,
            ),
        ],
        className=theme.START_ROW_CLASS,
    )


def add_account_first() -> html.P:
    """Say on a page that needs an account that there is none, with the way to one."""
    link = dcc.Link("Add an account", href=ADD_ACCOUNT_PATH)
    return html.P([link, " first."], className="mb-0")


def typed_entries_only() -> html.P:
    """Say what can be done while no account has a file format.

    Neither a file nor a bank connection can go into such an account, and its format
    cannot be changed later. So the two buttons would lead nowhere.
    """
    text = [
        "Your accounts take typed entries only: ",
        dcc.Link("add a cash entry", href=CASH_ENTRY_PATH),
        ". For a file from a bank or a connection, ",
        dcc.Link("add an account", href=ADD_ACCOUNT_PATH),
        " and choose its CSV format.",
    ]
    return html.P(text, className="mb-0")


def _step(number: int, title: str, is_done: bool, *content: object) -> html.Div:
    """Build one card: its number, or a tick when it is done, and what belongs to it."""
    mark, look = str(number), theme.START_NUMBER_CLASS
    if is_done:
        # The tick is only a drawing, so a screen reader is told in words.
        done = html.Span("Done", className="visually-hidden")
        mark, look = [page_heading.icon("check"), done], theme.START_DONE_CLASS
    return html.Div(
        [html.Div(mark, className=look), html.Div([html.H2(title), *content])],
        className=theme.START_STEP_CLASS,
    )


def _done_line(what: str, action: object) -> html.Div:
    """Build the line of a finished step: what there is, and how to go on."""
    return html.Div([html.Span(what), action], className=theme.START_ROW_CLASS)


def _name_step(name: str, is_changing: bool) -> html.Div:
    """Build the first step: a box, or the name and "Change".

    Args:
        name: The person's name; "" while they have only the starting name.
        is_changing: True shows the box although there is a name.
    """
    if name and not is_changing:
        change = dbc.Button(
            "Change",
            id=NAME_CHANGE_ID,
            color=theme.TEXT_BUTTON_COLOR,
            className=theme.START_LINK_CLASS,
        )
        return _step(1, NAME_TITLE, True, _done_line(name, change))
    # Enter in the box saves too ("n_submit" counts it).
    box = dbc.Input(
        id=NAME_ID,
        value=name,
        placeholder="Your name",
        autocomplete="off",
        autofocus=is_changing,
    )
    # A placeholder is no name for a box: a screen reader needs a real label.
    label = dbc.Label("Your name", html_for=NAME_ID, className="visually-hidden")
    save = dbc.Button("Save", id=NAME_SAVE_ID, color=theme.SUCCESS_COLOR)
    row = html.Div([label, box, save], className=theme.START_ROW_CLASS)
    return _step(1, NAME_TITLE, False, row, html.Div(id=PROBLEM_ID))


def _account_step(account_name: str | None) -> html.Div:
    """Build the second step: the way to the form, or the first account's name."""
    if account_name:
        another = dcc.Link("Add another", href=ADD_ACCOUNT_PATH)
        return _step(2, ACCOUNT_TITLE, True, _done_line(account_name, another))
    button = dbc.Button(
        "Add an account",
        href=ADD_ACCOUNT_PATH,
        color=theme.SECONDARY_BUTTON_COLOR,
        outline=True,
    )
    return _step(2, ACCOUNT_TITLE, False, html.P(ACCOUNT_TEXT), button)


def _money_step(has_account: bool, takes_files: bool) -> html.Div:
    """Build the third step. It waits for an account, where transactions belong."""
    if takes_files:
        ways = upload_or_connect()
    elif has_account:
        ways = typed_entries_only()
    else:
        ways = html.P(AFTER_STEP_TWO, className=theme.MUTED_TEXT_CLASS)
    return _step(3, MONEY_TITLE, False, html.P(MONEY_TEXT), ways)


def steps(
    household: Household,
    account_name: str | None,
    takes_files: bool,
    is_changing: bool = False,
) -> list:
    """Build everything on the page.

    Args:
        household: The people. The first one is asked for a name.
        account_name: The first account, or None while there is none.
        takes_files: Whether any account has a file format.
        is_changing: True after "Change": the name stands in the box again.

    Returns:
        The heading, the three steps, and where a second person can be added.
    """
    has_name = not people.has_starting_name(household)
    name = household.people[0].name if has_name else ""
    parts = [
        html.H1(f"Welcome, {name}" if name else "Welcome"),
        html.P(INTRODUCTION, className=theme.MUTED_TEXT_CLASS),
        _name_step(name, is_changing),
        _account_step(account_name),
        _money_step(account_name is not None, takes_files),
    ]
    if not people.can_compare_people(household):
        later = [
            "Living with somebody? You can add them later on ",
            dcc.Link("Settings", href=SETTINGS_PATH),
            ".",
        ]
        parts.append(html.P(later, className=theme.MUTED_TEXT_CLASS))
    return parts
