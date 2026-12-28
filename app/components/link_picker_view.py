"""The link windows: pick what to link a row to, or change an existing link.

Key ideas for a beginner:

- The picker is a `dbc.Modal` (an in-page window) with a search box, a grid of
  results, and a small "plan" section. When a result is selected, `finance`
  works out what linking would do (`linking.plan_link`) and this section shows
  it: a sentence, plus only the questions that plan needs (an item name, which
  item to keep, a "move these pieces" tick, a role).
- Every question's input is always in the page but hidden until needed. A
  Dash callback can only read inputs that exist, and hiding keeps the Link
  button's callback simple: an input that was not asked about stays empty.
- Nothing here does money maths or decides what a link means; that is
  `finance/linking.py`.
"""

import dash_bootstrap_components as dbc
import pandas as pd
from dash import html

from app import theme
from app.components import grid, window_buttons
from finance import items
from finance.linking import (
    PLAN_MERGE,
    PLAN_MOVE_PIECES,
    PLAN_NEW_ITEM,
    LinkPlan,
)
from finance.money import format_money

# Component IDs: the page's callbacks refer to these by name.
WINDOW_ID = "link-window"
TITLE_ID = "link-title"
SOURCE_ID = "link-source"
SEARCH_ID = "link-search"
RESULTS_ID = "link-results"
PLAN_ID = "link-plan"
NAME_ID = "link-new-name"
KEEP_ID = "link-keep"
MOVE_ID = "link-move"
ROLE_ID = "link-role"
APPLY_ID = "link-apply"
CANCEL_ID = "link-cancel"
MESSAGE_ID = "link-message"
# Money in that is a refund, not a sale. Shown for money in only.
REFUND_INSTEAD_ID = "link-refund-instead"

LINKED_WINDOW_ID = "linked-window"
LINKED_TITLE_ID = "linked-title"
LINKED_ROLE_ROW_ID = "linked-role-row"
LINKED_ROLE_ID = "linked-role"
LINKED_UNLINK_ID = "linked-unlink"
LINKED_RELINK_ID = "linked-relink"
LINKED_CLOSE_ID = "linked-close"
LINKED_MESSAGE_ID = "linked-message"

HIDDEN_CLASS = "d-none"
SEARCH_DELAY_PLACEHOLDER = "Search items, descriptions, amounts, dates"
LINKED_IN_TEXT = "in"
ROLE_CHOICES = [items.PURCHASE, items.COST, items.FEE]

RESULT_COLUMNS = [
    {**grid.text_column("label", "Result"), "flex": 1, "minWidth": 260},
    grid.text_column("amount_text", "Amount"),
    grid.text_column("category", "Category"),
    grid.text_column("notes", "Notes"),
]
# AG Grid marks a row with a class when its expression is true. The expression
# only reads a field of the row.
RESULT_ROW_CLASS_RULES = {
    theme.LINKED_RESULT_CLASS: "params.data.linked_item_name != null"
}


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


def _none_if_missing(value: object) -> object:
    """Turn a pandas missing value into None.

    Args:
        value: A cell from a results table.

    Returns:
        None for a missing value, otherwise the value as a plain Python one.
    """
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return value


def result_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn search results into rows for the results grid.

    Args:
        frame: From `search.search_link_candidates`.

    Returns:
        One dict per result. `row_key` is the result's key, `label` says
        `in Van` when the result already belongs to an item, and
        `amount_text` is the money as text (empty for an item).
    """
    rows = []
    for record in frame.to_dict("records"):
        row = {name: _none_if_missing(value) for name, value in record.items()}
        label = row["label"]
        if row["linked_item_name"]:
            label = f"{label} · {LINKED_IN_TEXT} {row['linked_item_name']}"
        amount_text = ""
        if row["amount_cents"] is not None:
            amount_text = format_money(row["amount_cents"], row["currency"])
        rows.append(
            {
                "row_key": row["result_key"],
                "label": label,
                "amount_text": amount_text,
                "category": row["category"],
                "notes": row["notes"],
                "linked_item_name": row["linked_item_name"],
            }
        )
    return rows


def source_text(row: dict) -> str:
    """Describe the clicked row for the top of the window.

    Args:
        row: A plain row dict with date, account, description, amount, currency.

    Returns:
        For example `2026-06-07 · K Checking · TEST BUYER · 6,900.00 USD`.
    """
    money = format_money(row["amount_cents"], row["currency"])
    return f"{row['txn_date']} · {row['account_name']} · {row['description']} · {money}"


# ---------------------------------------------------------------------------
# The plan section
# ---------------------------------------------------------------------------


def visible_questions(plan: LinkPlan) -> set[str]:
    """Say which questions a plan needs asked.

    Args:
        plan: From `linking.plan_link`.

    Returns:
        A subset of the input IDs `NAME_ID`, `KEEP_ID`, `MOVE_ID`, `ROLE_ID`.
    """
    needed = set()
    if plan.kind == PLAN_NEW_ITEM:
        needed.add(NAME_ID)
    if plan.kind == PLAN_MERGE:
        needed.add(KEEP_ID)
    if plan.kind == PLAN_MOVE_PIECES:
        needed.add(MOVE_ID)
    if plan.role_needed:
        needed.add(ROLE_ID)
    return needed


def _question(show: bool, component: object) -> html.Div:
    """Wrap one question so it can be hidden.

    Args:
        show: True to show it.
        component: The input (with its label).

    Returns:
        A wrapper that is hidden when `show` is False.
    """
    return html.Div(component, className="mb-2" if show else HIDDEN_CLASS)


def plan_section(plan: LinkPlan, item_names: dict[int, str] | None = None) -> list:
    """Build the plan's sentence and its questions.

    Args:
        plan: From `linking.plan_link`.
        item_names: `{item_id: name}`, used to label the two items of a merge.

    Returns:
        Components: the message, then all four inputs, with only the ones this
        plan needs shown.
    """
    names = item_names or {}
    shown = visible_questions(plan)
    keep_options = [
        {"label": names.get(item_id, "item"), "value": item_id}
        for item_id in (plan.merge_item_ids or ())
    ]
    role_options = [{"label": role, "value": role} for role in ROLE_CHOICES]

    name_input = dbc.InputGroup(
        [
            dbc.InputGroupText("Name of the new item"),
            dbc.Input(id=NAME_ID, value=plan.suggested_name or ""),
        ]
    )
    keep_input = html.Div(
        [html.Div("Keep which item?"), dbc.RadioItems(id=KEEP_ID, options=keep_options)]
    )
    move_input = dbc.Checkbox(
        id=MOVE_ID,
        label=f"Move {plan.pieces_to_move} piece(s) to this item",
        value=False,
    )
    role_input = dbc.InputGroup(
        [
            dbc.InputGroupText("This money-out row is a"),
            dbc.Select(
                id=ROLE_ID,
                options=role_options,
                value=plan.suggested_role if ROLE_ID in shown else None,
            ),
        ]
    )
    return [
        html.P(plan.message),
        _question(NAME_ID in shown, name_input),
        _question(KEEP_ID in shown, keep_input),
        _question(MOVE_ID in shown, move_input),
        _question(ROLE_ID in shown, role_input),
    ]


def answers_from_inputs(
    role: str | None, name: str | None, keep: int | None, move: bool | None
) -> dict:
    """Turn the window's inputs into `linking.apply_link` keyword arguments.

    Questions that were hidden are empty, so they come out as "not answered".

    Args:
        role: The role select's value.
        name: The name box's text.
        keep: The merge radio's value (an item id).
        move: The "move pieces" tick.

    Returns:
        A dict with `role`, `new_item_name`, `keep_item_id`, `move_pieces`.
    """
    clean_name = (name or "").strip()
    return {
        "role": role or None,
        "new_item_name": clean_name or None,
        "keep_item_id": None if keep is None else int(keep),
        "move_pieces": bool(move),
    }


def refund_instead_class(amount_cents: int) -> str:
    """Show "This is a refund instead" only when the window was opened from money in."""
    return theme.JUMP_LINK_CLASS if amount_cents > 0 else HIDDEN_CLASS


# ---------------------------------------------------------------------------
# The windows
# ---------------------------------------------------------------------------


def build_link_window() -> dbc.Modal:
    """Build the (closed) picker window.

    Returns:
        A `dbc.Modal` the page's callbacks open and fill.
    """
    body = dbc.ModalBody(
        [
            html.Div(id=SOURCE_ID, className="mb-2"),
            dbc.Input(
                id=SEARCH_ID,
                debounce=True,
                placeholder=SEARCH_DELAY_PLACEHOLDER,
                className="mb-2",
            ),
            grid.build_grid(
                RESULTS_ID,
                RESULT_COLUMNS,
                "Nothing matches. Try other words.",
                row_selection=True,
                plain=True,
                height=theme.WINDOW_LIST_HEIGHT,
                row_class_rules=RESULT_ROW_CLASS_RULES,
            ),
            html.Div(id=PLAN_ID, className="mt-3"),
            html.Div(id=MESSAGE_ID),
            html.Button(
                "This is a refund instead", id=REFUND_INSTEAD_ID, className=HIDDEN_CLASS
            ),
        ]
    )
    footer = dbc.ModalFooter(
        [
            dbc.Button("Link", id=APPLY_ID, color=theme.SUCCESS_COLOR),
            # White with a thin edge, so only "Link" is green.
            window_buttons.quiet_button("Cancel", CANCEL_ID),
        ]
    )
    return dbc.Modal(
        [dbc.ModalHeader(dbc.ModalTitle(id=TITLE_ID)), body, footer],
        id=WINDOW_ID,
        size=theme.WINDOW_SIZE,
        scrollable=True,
        is_open=False,
        backdrop="static",
    )


def build_linked_row_window() -> dbc.Modal:
    """Build the (closed) window for a row that is already linked.

    Returns:
        A `dbc.Modal` with the role, "Unlink", and "Link to another row...".
    """
    role_row = html.Div(
        dbc.InputGroup(
            [
                dbc.InputGroupText("This row is a"),
                dbc.Select(
                    id=LINKED_ROLE_ID,
                    options=[{"label": r, "value": r} for r in ROLE_CHOICES],
                ),
            ]
        ),
        id=LINKED_ROLE_ROW_ID,
        className="mb-3",
    )
    body = dbc.ModalBody([role_row, html.Div(id=LINKED_MESSAGE_ID)])
    footer = dbc.ModalFooter(
        [
            dbc.Button("Unlink", id=LINKED_UNLINK_ID, color=theme.ERROR_COLOR),
            dbc.Button("Link to another row…", id=LINKED_RELINK_ID),
            window_buttons.quiet_button("Close", LINKED_CLOSE_ID),
        ]
    )
    return dbc.Modal(
        [dbc.ModalHeader(dbc.ModalTitle(id=LINKED_TITLE_ID)), body, footer],
        id=LINKED_WINDOW_ID,
        is_open=False,
        backdrop="static",
    )
