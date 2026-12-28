"""The Categories page's list, panel and "add a category" form.

A *category* is the label on a spending or income row ("Groceries"); a *group*
is the heading above several categories ("Food"). The list lives in
`finance/categories.py`. This file holds everything about the page that is not
a callback, so tests can reach it without a browser: the IDs the callbacks use
and the functions that draw the list.

The page shows one row per group with its categories as *chips* (small rounded
labels). A chip is a link to `/categories?open=<name>`, which draws the page
again with that category's panel under its group (`category_panel.py`).
"""

from urllib.parse import quote

import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from app import theme
from app.components import category_panel
from app.components.category_panel import GROUP_SUGGESTIONS_ID
from finance.queries import CategoryAmounts

NAME_ID = "category-name"
GROUP_ID = "category-group"
MEANING_ID = "category-meaning"
ADD_ID = "category-add"
LIST_ID = "category-list"
MESSAGE_ID = "categories-message"

PAGE_PATH = "/categories"

NO_CATEGORIES_MESSAGE = "No categories yet. Add one with the button above."
CATEGORY_ADDED_MESSAGE = "Category added."


def _chip(name: str, is_open: bool) -> dcc.Link:
    """Build one category's chip. A click opens it, or closes it when open."""
    target = PAGE_PATH if is_open else f"{PAGE_PATH}?open={quote(name)}"
    css_class = theme.OPEN_CHIP_CLASS if is_open else theme.CHIP_CLASS
    return dcc.Link(name, href=target, className=css_class)


def _group_suggestions(group_names: list[str]) -> html.Datalist:
    """Build the hidden list of groups a Group box offers while typing.

    A Datalist is a list of suggestions the browser offers in a text box that
    points at it with `list=`; a new name can still be typed.
    """
    return html.Datalist(
        id=GROUP_SUGGESTIONS_ID,
        children=[html.Option(value=name) for name in group_names],
    )


def build_group_list(
    frame: pd.DataFrame,
    open_name: str | None = None,
    amounts: CategoryAmounts | None = None,
) -> list:
    """Build one row per group, with the opened category's panel under it.

    Args:
        frame: A table shaped like `categories.list_categories` (already
            ordered by group, then name).
        open_name: The opened category, or None. A name that is not listed
            opens nothing.
        amounts: The opened category's amounts, for its panel.

    Returns:
        The rows, or a note when there are no categories.
    """
    if frame.empty:
        return [html.P(NO_CATEGORIES_MESSAGE, className=theme.MUTED_TEXT_CLASS)]

    groups: dict[str, list[dict]] = {}
    for category in frame.to_dict("records"):
        groups.setdefault(category["group_name"], []).append(category)

    pieces = []
    for group_name, members in groups.items():
        chips = [
            _chip(category["name"], category["name"] == open_name)
            for category in members
        ]
        pieces.append(
            html.Div(
                [html.H2(group_name), html.Div(chips, className=theme.CHIPS_CLASS)],
                className=theme.GROUP_ROW_CLASS,
            )
        )
        for category in members:
            if category["name"] == open_name:
                pieces.append(category_panel.build_panel(category, amounts))
    return pieces


def build_category_form(group_names: list[str]) -> html.Div:
    """Build the "add a category" form.

    Args:
        group_names: The existing groups, offered as suggestions while typing
            (a new group can still be typed).

    Returns:
        The Category box, Group box with its suggestions, Meaning box, and
        Add button.
    """
    return html.Div(
        dbc.Row(
            [
                dbc.Col(dbc.Input(id=NAME_ID, placeholder="Category"), md=3),
                dbc.Col(
                    [
                        dbc.Input(
                            id=GROUP_ID,
                            placeholder="Group",
                            list=GROUP_SUGGESTIONS_ID,
                        ),
                        _group_suggestions(group_names),
                    ],
                    md=3,
                ),
                dbc.Col(
                    dbc.Input(id=MEANING_ID, placeholder="Meaning (optional)"), md=4
                ),
                dbc.Col(dbc.Button("Add", id=ADD_ID), width="auto"),
            ],
            className="g-2 mb-3",
        )
    )
