"""The Categories window: one main category and any number of extra ones.

How it fits the app: "+ add another", the last choice of a Category drop-down on
Transactions, Review and Rules, opens this small window (a *modal*: a box on top of
the page). It shows the row, its main category and its extras. Saving is done by
`finance/extra_categories.py`, or `finance/rules.py` for a rule.

Several pages use the window (Review Mode counts as one), and Dash allows each ID only
one meaning in the whole app, so every function here takes the page's name and makes
that page's own IDs.
"""

import datetime
import sqlite3
from collections.abc import Callable, Sequence

import dash
import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import window_buttons
from app.components.grid import edited_value
from finance import categories, extra_categories, rules
from finance.categories import ADD_ANOTHER_LABEL
from finance.extra_categories import RowCategories
from finance.money import format_money

# The pages that have the window.
TRANSACTIONS = "transactions"
REVIEW = "review"
REVIEW_CARDS = "review-cards"
RULES = "rules"

# The parts of the window that callbacks refer to.
WINDOW = "window"
CONTENT = "content"
MAIN = "main"
ALSO = "also"
MESSAGE = "message"
SAVE = "save"
CANCEL = "cancel"
USE_RULE = "use-rule"

TITLE = "Categories"
SWAP_HINT = "Choosing one of these as the main category swaps the two."
FROM_RULE_TEXT = 'From the rule "{pattern}".'
BY_HAND_TEXT = "Chosen by hand."
TRANSFER_RULE_REFUSAL = "A transfer has no extra categories."
USE_RULE_LABEL = "Use the rule's again"
SAVE_FAILED_MESSAGE = "That was not saved: the database could not be written."


def part_id(page: str, part: str) -> str:
    """Name one part of one page's window.

    Args:
        page: One of the pages above.
        part: One of the part names above.

    Returns:
        The component ID, such as `review-categories-save`.
    """
    return f"{page}-categories-{part}"


def asked_row(changes: list[dict] | None, field: str) -> dict | None:
    """Find the row where "+ add another" was chosen.

    Args:
        changes: The grid's `cellValueChanged` list.
        field: The grid's Category column.

    Returns:
        That row's data, or None when something else was edited.
    """
    for change in changes or []:
        if is_add_another(change, field):
            return change["data"]
    return None


def is_add_another(change: dict, field: str) -> bool:
    """Say whether a cell change is the command "+ add another".

    Args:
        change: One entry of the grid's `cellValueChanged` list.
        field: The grid's Category column.

    Returns:
        True if it is, so the page must not save it as a category.
    """
    return change.get("colId") == field and edited_value(change) == ADD_ANOTHER_LABEL


def build_window(page: str) -> dbc.Modal:
    """Build a page's (closed) Categories window.

    Args:
        page: The page it belongs to.

    Returns:
        A `dbc.Modal`. Its content is made when it opens; until then it holds an
        empty form, because a callback may only read parts that exist.
    """
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(TITLE)),
            html.Div(_form(page, [], None, (), "", False), id=part_id(page, CONTENT)),
        ],
        id=part_id(page, WINDOW),
        is_open=False,
        # A click beside the window does not close it, so no choice is lost.
        backdrop="static",
    )


# "+ add another" means "let me choose one", so the list of extras opens together with
# the window. A clientside callback runs in the browser, not in Python; the function is
# in `app/assets/category_extras.js`. It changes nothing on the page, so it has no
# Output.
for _page in (TRANSACTIONS, REVIEW, REVIEW_CARDS, RULES):
    dash.clientside_callback(
        dash.ClientsideFunction(
            namespace="categoryWindow", function_name="openExtrasList"
        ),
        dash.Input(part_id(_page, WINDOW), "is_open"),
        dash.State(part_id(_page, ALSO), "id"),
        prevent_initial_call=True,
    )


def row_content(
    page: str,
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    suggested: str | None = None,
) -> list:
    """Build what the window shows for a transaction or a piece of one.

    Args:
        page: `TRANSACTIONS`, `REVIEW` or `REVIEW_CARDS`.
        connection: The callback's own connection.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.
        suggested: On Review, the category on the screen. It fills the main box, so
            that Save stores what was shown.

    Returns:
        The window's content.

    Raises:
        ExtraCategoryError: If the row no longer exists as shown.
    """
    row = extra_categories.read_extras(connection, transaction_id, split_id)
    amount = format_money(row.amount_cents, row.currency)
    day = datetime.date.fromisoformat(row.txn_date)
    heading = f"{row.description} · {amount} · {day.day} {day:%b %Y}"
    if row.refusal is not None:
        return _refused(page, heading, row.refusal)
    choices = categories.category_choices(connection, include_special=False)
    primary = suggested or row.primary
    return _form(
        page,
        choices,
        # `uncategorized` is not in the list, so the box then starts empty.
        primary if primary in choices else None,
        row.extras,
        heading,
        row.can_use_rule,
        source_text(row),
    )


def rule_content(connection: sqlite3.Connection, rule_id: int) -> list:
    """Build what the window shows for a rule.

    Args:
        connection: The callback's own connection.
        rule_id: The rule.

    Returns:
        The window's content.

    Raises:
        RuleError: If the rule no longer exists.
    """
    pattern, category = rules.read_rule_text(connection, rule_id)
    heading = f'Rule "{pattern}"'
    if category == categories.TRANSFER_NAME:
        return _refused(RULES, heading, TRANSFER_RULE_REFUSAL)
    choices = categories.category_choices(connection, include_special=False)
    extras = rules.read_rule_extras(connection, rule_id)
    return _form(RULES, choices, category, extras, heading, False)


def source_text(row: RowCategories) -> str:
    """Say where a row's extras come from.

    Args:
        row: The row the window shows.

    Returns:
        `From the rule "NETFLIX".`, `Chosen by hand.`, or empty text.
    """
    if row.source == "hand":
        return BY_HAND_TEXT
    if row.source == "rule":
        return FROM_RULE_TEXT.format(pattern=row.rule_pattern)
    return ""


def _form(
    page: str,
    choices: list[str],
    primary: str | None,
    extras: Sequence[str],
    heading: str,
    can_use_rule: bool,
    source: str = "",
) -> list:
    """Build the two boxes and the buttons.

    Args:
        page: The page the window belongs to.
        choices: The categories both boxes offer.
        primary: The main category, or None for an empty box.
        extras: The extras chosen now.
        heading: The line that says which row or rule this is.
        can_use_rule: Whether to offer "Use the rule's again".
        source: Where the extras come from.

    Returns:
        The window's body and its row of buttons.
    """
    body = dbc.ModalBody(
        [
            html.P(heading),
            dbc.Label("Main category", html_for=part_id(page, MAIN)),
            dbc.Select(
                id=part_id(page, MAIN),
                options=[{"label": name, "value": name} for name in choices],
                value=primary,
                className="mb-3",
            ),
            dbc.Label("Also", html_for=part_id(page, ALSO)),
            html.Div(
                dcc.Dropdown(
                    id=part_id(page, ALSO),
                    options=choices,
                    value=list(extras),
                    multi=True,
                    # The open list covers Save, so it closes after each choice.
                    closeOnSelect=True,
                ),
                className=theme.EXTRAS_BOX_CLASS,
            ),
            html.Div(
                [html.Div(source), html.Div(SWAP_HINT)],
                className=f"{theme.MUTED_TEXT_CLASS} mt-2",
            ),
            html.Div(id=part_id(page, MESSAGE), className="mt-2"),
        ]
    )
    return [body, _buttons(page, can_save=True, can_use_rule=can_use_rule)]


def _refused(page: str, heading: str, reason: str) -> list:
    """Build the window for a row that cannot have extras.

    The boxes and the other buttons stay in the page, hidden: the page's callbacks
    refer to them.

    Args:
        page: The page the window belongs to.
        heading: The line that says which row or rule this is.
        reason: Why it cannot.

    Returns:
        The window's body, with only a Close button to press.
    """
    hidden_boxes = html.Div(
        [
            dbc.Select(id=part_id(page, MAIN), options=[]),
            dcc.Dropdown(id=part_id(page, ALSO), options=[], multi=True),
        ],
        hidden=True,
    )
    body = dbc.ModalBody(
        [
            html.P(heading),
            html.P(reason),
            hidden_boxes,
            html.Div(id=part_id(page, MESSAGE)),
        ]
    )
    return [body, _buttons(page, can_save=False, can_use_rule=False)]


def _buttons(page: str, can_save: bool, can_use_rule: bool) -> html.Div:
    """Build Save, Cancel (or Close) and "Use the rule's again".

    Args:
        page: The page the window belongs to.
        can_save: False for a row that cannot have extras.
        can_use_rule: Whether to offer "Use the rule's again".

    Returns:
        The row of buttons; the ones that do not apply are hidden.
    """
    hidden = "d-none"
    return html.Div(
        [
            dbc.Button(
                "Save",
                id=part_id(page, SAVE),
                color=theme.SUCCESS_COLOR,
                className="" if can_save else hidden,
            ),
            window_buttons.quiet_button(
                "Cancel" if can_save else "Close", part_id(page, CANCEL)
            ),
            dbc.Button(
                USE_RULE_LABEL,
                id=part_id(page, USE_RULE),
                color=theme.TEXT_BUTTON_COLOR,
                className="" if can_use_rule else hidden,
            ),
        ],
        className=f"modal-footer {theme.WINDOW_BUTTONS_CLASS}",
    )


def save_row(
    connection: sqlite3.Connection,
    row: tuple[int, int | None],
    primary: str | None,
    extras: list[str] | None,
    keep_primary: bool,
) -> str | None:
    """Save the window's choices for a transaction or a piece.

    Args:
        connection: The callback's own connection.
        row: `(transaction_id, split_id)`.
        primary: What the Main category box holds.
        extras: What the Also box holds (None when it is empty).
        keep_primary: See `extra_categories.save_categories`.

    Returns:
        None after a good save, else the message to show in the window.
    """
    return _message_of(
        lambda: extra_categories.save_categories(
            connection, *row, primary, extras or [], keep_primary
        )
    )


def save_rule(
    connection: sqlite3.Connection,
    rule_id: int,
    primary: str | None,
    extras: list[str] | None,
) -> str | None:
    """Save the window's choices for a rule.

    Args:
        connection: The callback's own connection.
        rule_id: The rule.
        primary: What the Main category box holds.
        extras: What the Also box holds (None when it is empty).

    Returns:
        None after a good save, else the message to show in the window.
    """
    return _message_of(
        lambda: rules.set_rule_categories(connection, rule_id, primary, extras or [])
    )


def use_rule_again(
    connection: sqlite3.Connection, row: tuple[int, int | None]
) -> str | None:
    """Take back the row's own list of extras.

    Args:
        connection: The callback's own connection.
        row: `(transaction_id, split_id)`.

    Returns:
        None after a good save, else the message to show in the window.
    """
    return _message_of(lambda: extra_categories.use_rule_extras(connection, *row))


def _message_of(save: Callable[[], None]) -> str | None:
    """Run a save and turn a refusal into a message.

    Args:
        save: A function without arguments that saves.

    Returns:
        None when it worked, else a message that holds no bank data.
    """
    try:
        save()
    except ValueError as error:
        # Every refusal in `finance` is written for the screen.
        return str(error)
    except sqlite3.Error:
        return SAVE_FAILED_MESSAGE
    return None
