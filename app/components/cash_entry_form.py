"""The Add cash entry form.

Some money never touches a bank (a cash sale of a couch). This form types such
an entry in; `finance/manual_entries.py` checks it and stores it as a manual
row. This file only lays out the boxes and turns tables into drop-down
choices. The role choices follow the direction, because money in can only be a
sale and money out can only be a purchase, cost, or fee.
"""

import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from app import theme
from app.components import date_box
from finance import items
from finance.manual_entries import DIRECTION_IN, DIRECTION_OUT

DATE_ID = "cash-date"
ACCOUNT_ID = "cash-account"
DIRECTION_ID = "cash-direction"
AMOUNT_ID = "cash-amount"
DESCRIPTION_ID = "cash-description"
CATEGORY_ID = "cash-category"
NOTES_ID = "cash-notes"
ITEM_ID = "cash-item"
ROLE_ID = "cash-role"
SAVE_ID = "cash-save"
MESSAGE_ID = "cash-message"

DIRECTION_CHOICES = [
    {"label": "Money in", "value": DIRECTION_IN},
    {"label": "Money out", "value": DIRECTION_OUT},
]
SAVED_MESSAGE = "Saved."

date_box.connect(DATE_ID)


def role_choices(direction: str | None) -> list[str]:
    """List the roles an entry may have for its direction.

    Args:
        direction: `in`, `out`, or None when not chosen yet.

    Returns:
        `sale` for money in; `purchase`, `cost`, `fee` for money out; nothing
        before a direction is chosen.
    """
    if direction == DIRECTION_IN:
        return [items.SALE]
    if direction == DIRECTION_OUT:
        return [items.PURCHASE, items.COST, items.FEE]
    return []


def account_options(accounts: pd.DataFrame) -> list[dict]:
    """Make the account drop-down's choices.

    Args:
        accounts: From `manual_entries.list_entry_accounts`.

    Returns:
        Choices labelled with the account's name and currency.
    """
    return [
        {"label": f"{row.name} ({row.currency})", "value": int(row.account_id)}
        for row in accounts.itertuples()
    ]


def item_options(choices: pd.DataFrame) -> list[dict]:
    """Make the item drop-down's choices.

    Args:
        choices: From `items.list_item_choices`.

    Returns:
        Choices labelled with the item's name and, when known, the date it
        was first bought (two items can share a name).
    """
    options = []
    for row in choices.itertuples():
        label = row.name
        if isinstance(row.first_purchase_date, str):
            label = f"{row.name} (first bought {row.first_purchase_date})"
        options.append({"label": label, "value": int(row.item_id)})
    return options


def role_select_options(direction: str | None) -> list[dict]:
    """Make the role drop-down's choices for a direction.

    Args:
        direction: `in`, `out`, or None.

    Returns:
        Select options.
    """
    return [{"label": role, "value": role} for role in role_choices(direction)]


def _labelled(label: str, component: object, width: int) -> dbc.Col:
    """Put a label above a box, in a column of the form.

    Args:
        label: The text above the box.
        component: The box.
        width: The column's width (out of 12) on a wide screen.

    Returns:
        The column.
    """
    return dbc.Col([dbc.Label(label), component], md=width)


def _when_where_row(accounts: pd.DataFrame) -> dbc.Row:
    """Build the date, account, and direction row.

    Args:
        accounts: From `manual_entries.list_entry_accounts`.

    Returns:
        The row.
    """
    day_box = date_box.build(DATE_ID)
    account_box = dbc.Select(id=ACCOUNT_ID, options=account_options(accounts))
    direction_box = dbc.RadioItems(
        id=DIRECTION_ID, options=DIRECTION_CHOICES, inline=True
    )
    return dbc.Row(
        [
            _labelled("Date", day_box, 3),
            _labelled("Account", account_box, 5),
            _labelled("Money in or out", direction_box, 4),
        ],
        className="mb-3",
    )


def _what_row(category_choices: list[str]) -> dbc.Row:
    """Build the amount, description, and category row.

    Args:
        category_choices: Every category, for the Category drop-down.

    Returns:
        The row.
    """
    amount_box = dbc.Input(id=AMOUNT_ID, placeholder="for example 300.00")
    category_options = [{"label": "", "value": ""}]
    category_options += [{"label": name, "value": name} for name in category_choices]
    category_box = dbc.Select(id=CATEGORY_ID, options=category_options, value="")
    return dbc.Row(
        [
            _labelled("Amount (no minus sign)", amount_box, 3),
            _labelled("Description", dbc.Input(id=DESCRIPTION_ID), 5),
            _labelled("Category (optional)", category_box, 4),
        ],
        className="mb-3",
    )


def _link_row(item_choices: pd.DataFrame) -> dbc.Row:
    """Build the note, item, and role row.

    Args:
        item_choices: From `items.list_item_choices`.

    Returns:
        The row.
    """
    item_box = dcc.Dropdown(
        id=ITEM_ID,
        options=item_options(item_choices),
        searchable=True,
        clearable=True,
    )
    return dbc.Row(
        [
            _labelled("Note (optional)", dbc.Input(id=NOTES_ID), 4),
            _labelled("Item (optional)", item_box, 5),
            _labelled("Role", dbc.Select(id=ROLE_ID, options=[]), 3),
        ],
        className="mb-3",
    )


def build_cash_entry_form(
    accounts: pd.DataFrame, item_choices: pd.DataFrame, category_choices: list[str]
) -> html.Div:
    """Build the form.

    Args:
        accounts: From `manual_entries.list_entry_accounts`.
        item_choices: From `items.list_item_choices`.
        category_choices: Every category.

    Returns:
        The form with every box and the Save button.
    """
    return html.Div(
        [
            _when_where_row(accounts),
            _what_row(category_choices),
            _link_row(item_choices),
            dbc.Button("Save", id=SAVE_ID, color=theme.SUCCESS_COLOR),
            html.Div(id=MESSAGE_ID, className="mt-3"),
        ]
    )
