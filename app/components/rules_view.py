"""The Rules page's form, grid columns, and row-building helpers.

A *rule* says "if a description contains this text, give the row this
category" (see `finance/rules.py`). This file holds everything about the page
that is not a callback, so tests can reach it without a browser: the IDs the
callbacks use, the grid's columns, and the functions that turn query results
into grid rows and back.
"""

import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from app import theme
from app.components import grid
from finance.categories import ADD_ANOTHER_LABEL, SPECIAL_CATEGORIES
from finance.rules import ALL_ACCOUNTS_LABEL, ANYWHERE_LABEL, DIRECTION_LABELS

PATTERN_ID = "rule-pattern"
CATEGORY_ID = "rule-category"
EXTRAS_ID = "rule-extras"
REVIEW_ID = "rule-review"
NOTE_ID = "rule-note"
ACCOUNT_ID = "rule-account"
PLACE_ID = "rule-place"
DIRECTION_ID = "rule-direction"
ADD_ID = "rule-add"
GRID_ID = "rules-grid"
# Wide enough for a word such as "Subscriptions" without breaking it.
LONG_WORD_WIDTH_PIXELS = 128
DELETE_ID = "rule-delete"
MESSAGE_ID = "rules-message"

NO_RULES_MESSAGE = "No rules yet. Add one above."
SELECT_A_RULE_MESSAGE = "Select a rule first."
RULE_ADDED_MESSAGE = "Rule added."
RULE_DELETED_MESSAGE = "Rule deleted."
RULE_GONE_MESSAGE = "That rule was already deleted."


def rules_grid_columns(
    accounts_frame: pd.DataFrame,
    place_rows: list[dict],
    category_choices: list[str] | None = None,
) -> list[dict]:
    """List the Rules grid's columns.

    Args:
        accounts_frame: A table shaped like `queries.list_accounts`, used for
            the Account drop-down.
        place_rows: Places shaped like `places.list_places`, used for the
            Place drop-down.
        category_choices: The categories the Category drop-down offers (the
            list plus `transfer`); None gives an empty list.

    Returns:
        Column definitions: Text and Note are editable, Category, Account,
        Place and Money (Both / In / Out) are drop-downs, Review is a tick
        box, and Group and Rows decided are read-only.
    """
    # The rule's text wraps onto more lines instead of being cut off.
    text_column = grid.editable_text_column("pattern", "Text")
    text_column |= {"wrapText": True, "autoHeight": True, "minWidth": 220, "flex": 2}
    columns = [
        text_column,
        grid.with_extras(
            grid.category_column("category", "Category", category_choices or [])
        ),
        grid.text_column("category_group", "Group"),
        grid.checkbox_column("needs_review", "Review"),
        grid.editable_text_column("note", "Note"),
        grid.select_column("account_name", "Account", account_choices(accounts_frame)),
        grid.select_column("place_name", "Place", place_choices(place_rows)),
        grid.select_column("direction", "Money", direction_choices()),
        grid.text_column("rows_decided", "Rows decided"),
    ]
    # The other columns share the rest of the width, so all fit a wide window.
    for column in columns[1:]:
        column.update({"flex": 1, "minWidth": 100, "wrapText": True})
        column.update({"autoHeight": True})
    # Category and group names are single long words that must not break.
    for column in columns:
        if column["field"] in ("category", "category_group"):
            column["minWidth"] = LONG_WORD_WIDTH_PIXELS
    # Titles wrap too ("Rows decided").
    for column in columns:
        column.update({"wrapHeaderText": True, "autoHeaderHeight": True})
    return columns


def direction_choices() -> list[str]:
    """List the Money drop-down's choices.

    Returns:
        "Both", "In" and "Out": whether a rule applies to money going in, out,
        or either way.
    """
    return list(DIRECTION_LABELS.values())


def account_choices(accounts_frame: pd.DataFrame) -> list[str]:
    """List the account drop-down's choices.

    Args:
        accounts_frame: A table shaped like `queries.list_accounts`.

    Returns:
        "All accounts" first, then each account name in the frame's order.
    """
    return [ALL_ACCOUNTS_LABEL] + list(accounts_frame["name"])


def account_id_for_name(name: str, accounts_frame: pd.DataFrame) -> int | None:
    """Find the account a drop-down choice stands for.

    Args:
        name: "All accounts" or an account name.
        accounts_frame: A table shaped like `queries.list_accounts`.

    Returns:
        None for "All accounts", else the account's id.

    Raises:
        ValueError: If no account has that name.
    """
    if name == ALL_ACCOUNTS_LABEL:
        return None
    for account_id, account_name in zip(
        accounts_frame["account_id"], accounts_frame["name"], strict=True
    ):
        if account_name == name:
            return int(account_id)
    raise ValueError("unknown account name")


def place_choices(place_rows: list[dict]) -> list[str]:
    """List the place drop-down's choices.

    Args:
        place_rows: Places shaped like `places.list_places` (each has `name`).

    Returns:
        "Anywhere" first, then each place name in the given order.
    """
    return [ANYWHERE_LABEL] + [place["name"] for place in place_rows]


def place_id_for_name(name: str, place_rows: list[dict]) -> int | None:
    """Find the place a drop-down choice stands for.

    Args:
        name: "Anywhere" or a place name.
        place_rows: Places shaped like `places.list_places` (each has
            `place_id` and `name`).

    Returns:
        None for "Anywhere", else the place's id.

    Raises:
        ValueError: If no place has that name (it may have been deleted since
            the page was drawn).
    """
    if name == ANYWHERE_LABEL:
        return None
    for place in place_rows:
        if place["name"] == name:
            return int(place["place_id"])
    raise ValueError("unknown place name")


def rule_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn the rules table into grid rows.

    Args:
        frame: A table shaped like `rules.list_rules`.

    Returns:
        One dict per rule with plain Python values, a `row_key`, and what the "+1"
        after its category needs.
    """
    rows = grid.frame_to_row_data(frame, [], lambda row: str(row["rule_id"]))
    for row in rows:
        grid.fill_extras(row)
    return rows


def _extras_fold(categories: list[str]) -> html.Details:
    """Build the small "+ add another" link that unfolds a box for extras.

    Args:
        categories: The categories a rule may give. `transfer` is left out: it can
            never be an extra.

    Returns:
        The folded box. `html.Details` opens and closes in the browser by itself.
    """
    choices = [name for name in categories if name not in SPECIAL_CATEGORIES]
    return html.Details(
        [
            html.Summary(ADD_ANOTHER_LABEL, className=theme.MUTED_TEXT_CLASS),
            dcc.Dropdown(
                id=EXTRAS_ID,
                options=choices,
                multi=True,
                placeholder="Also",
                closeOnSelect=True,
            ),
        ],
        className=theme.EXTRAS_FOLD_CLASS,
    )


def build_rule_form(
    categories: list[str], accounts_frame: pd.DataFrame, place_rows: list[dict]
) -> html.Div:
    """Build the "add a rule" form.

    Args:
        categories: The categories the Category drop-down offers.
        accounts_frame: A table shaped like `queries.list_accounts`.
        place_rows: Places shaped like `places.list_places`.

    Returns:
        The text box, category drop-down with its folded extras, account drop-down,
        place drop-down, Money drop-down, Review tick box, Note box, and Add rule
        button.
    """
    category_options = [{"label": name, "value": name} for name in categories]
    options = [
        {"label": name, "value": name} for name in account_choices(accounts_frame)
    ]
    place_options = [
        {"label": name, "value": name} for name in place_choices(place_rows)
    ]
    direction_options = [{"label": name, "value": name} for name in direction_choices()]
    return html.Div(
        dbc.Row(
            [
                dbc.Col(
                    dbc.Input(id=PATTERN_ID, placeholder="Text to find", debounce=False)
                ),
                dbc.Col(
                    [
                        dbc.Select(
                            id=CATEGORY_ID,
                            options=category_options,
                            placeholder="Category",
                        ),
                        _extras_fold(categories),
                    ]
                ),
                dbc.Col(
                    dbc.Select(id=ACCOUNT_ID, options=options, value=ALL_ACCOUNTS_LABEL)
                ),
                dbc.Col(
                    dbc.Select(id=PLACE_ID, options=place_options, value=ANYWHERE_LABEL)
                ),
                dbc.Col(
                    dbc.Select(
                        id=DIRECTION_ID,
                        options=direction_options,
                        value=DIRECTION_LABELS[None],
                    ),
                    width="auto",
                ),
                dbc.Col(
                    dbc.Checkbox(id=REVIEW_ID, label="Review", value=False),
                    width="auto",
                    className=theme.RULE_REVIEW_CLASS,
                ),
                dbc.Col(dbc.Input(id=NOTE_ID, placeholder="Note (optional)")),
                dbc.Col(dbc.Button("Add rule", id=ADD_ID), width="auto"),
            ],
            className="g-2 mb-3",
        )
    )
