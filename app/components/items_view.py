"""The Items page's columns, rows, and text.

An *item* is a thing bought and maybe resold (a van, a couch). The page shows
one row per item with what it cost, what it sold for, and the net, all in the
reporting currency. The numbers come from `queries.get_item_summary`; this file
only turns them into grid rows and short sentences. No money maths happens
here: sums and conversions are `finance`'s job.
"""

import pandas as pd

from app import theme
from app.components import grid, transactions_grid
from finance import items
from finance.money import format_money

ITEMS_GRID_ID = "items-grid"
ROWS_GRID_ID = "items-rows-grid"
NO_ITEMS_MESSAGE = "No items yet. Add one above, or link a purchase to a sale."
NO_LINKED_ROWS_MESSAGE = "Select an item to see the rows linked to it."
UNLINK_LABEL = "Unlink"
UNLINK_COLUMN = "unlink_label"

COUNT_ALL_TIME = "all"
COUNT_SELECTED_DATES = "selected"
COUNT_MODE_CHOICES = [
    {"label": "All time", "value": COUNT_ALL_TIME},
    {"label": "Only the selected dates", "value": COUNT_SELECTED_DATES},
]

SALE_BEFORE_PURCHASE_FLAG = "sale before purchase"
FLAG_SEPARATOR = "; "

# The table fits its width, so `width` is a column's SHARE of the space: money and
# dates need more of it than a count of days. The same number is the narrowest the
# column may get, so that a narrow window scrolls instead of cutting words off. The
# shares add up to less than the table's 1086 px at a 1440 px window, which leaves
# room for a scrollbar on a computer that always shows one.


def _wide(column: dict, width: int) -> dict:
    """Give a column its share of a fitted table's width, also its narrowest."""
    return {**column, "width": width, "minWidth": width}


def _whole(column: dict) -> dict:
    """Keep a column's words on one line, so a date is never split."""
    return {**column, "cellClass": theme.ONE_LINE_CELL_CLASS}


ITEM_GRID_COLUMNS = [
    _wide(grid.editable_text_column("name", "Name"), 74),
    _wide(grid.select_column("status", "Status", list(items.ITEM_STATUSES)), 72),
    _whole(_wide(grid.money_column("cost_cents", "Cost"), 98)),
    _whole(_wide(grid.money_column("proceeds_cents", "Proceeds"), 98)),
    _whole(_wide(grid.money_column("net_cents", "Net"), 100)),
    _wide(grid.text_column("days_held", "Days held"), 60),
    _whole(_wide(grid.text_column("first_purchase_date", "First purchase"), 86)),
    _whole(_wide(grid.text_column("last_sale_date", "Last sale"), 86)),
    _wide(grid.text_column("bought_at", "Bought at"), 82),
    _wide(grid.text_column("sold_at", "Sold at"), 60),
    _wide(grid.editable_text_column("estimate_text", "Estimated resale value"), 102),
    _wide(grid.editable_text_column("notes", "Notes"), 80),
    # The full text shows on hover, should two flags not fit in the row.
    _wide({**grid.text_column("flag_text", "Flags"), "tooltipField": "flag_text"}, 66),
]

LINKED_ROW_COLUMNS = [
    _whole(_wide(grid.text_column("txn_date", "Date"), 110)),
    _wide(grid.text_column("account_name", "Account"), 150),
    _wide(grid.text_column("description", "Description"), 300),
    _wide(grid.text_column("item_role", "Role"), 100),
    _whole(_wide(grid.money_column("amount_cents", "Amount"), 130)),
    _wide(
        grid.action_column(UNLINK_COLUMN, "Unlink", theme.DANGER_ACTION_CELL_CLASS),
        80,
    ),
]

# Which grid column edits which `items.update_item` field.
EDIT_FIELDS = {
    "name": "name",
    "status": "status",
    "notes": "notes",
    "estimate_text": "estimate",
}


def estimate_text(cents: int | None, currency: str | None) -> str:
    """Write an item's estimated resale value as it is typed.

    Args:
        cents: The estimate in cents, or None.
        currency: Its currency, or None.

    Returns:
        For example `300.00 NZD`, or an empty string when there is none.
    """
    if cents is None or currency is None:
        return ""
    return format_money(cents, currency)


def flag_text(sale_before_purchase: bool, rows_left_out: int) -> str:
    """Say what is odd about an item's figures.

    Args:
        sale_before_purchase: True when the first sale predates the purchase.
        rows_left_out: Linked rows with no exchange rate.

    Returns:
        For example `sale before purchase; 2 rows not converted`, or an empty
        string.
    """
    flags = []
    if sale_before_purchase:
        flags.append(SALE_BEFORE_PURCHASE_FLAG)
    if rows_left_out == 1:
        flags.append("1 row not converted")
    elif rows_left_out > 1:
        flags.append(f"{rows_left_out} rows not converted")
    return FLAG_SEPARATOR.join(flags)


def item_rows(summary: pd.DataFrame) -> list[dict]:
    """Turn the item summary into grid rows.

    Args:
        summary: From `queries.get_item_summary`.

    Returns:
        One dict per item, with money text, `estimate_text`, and `flag_text`.
        A missing `days_held` is an empty cell.
    """
    rows = grid.frame_to_row_data(summary, ITEM_GRID_COLUMNS, _item_key)
    for row in rows:
        row["estimate_text"] = estimate_text(
            row["estimated_resale_cents"], row["estimated_resale_currency"]
        )
        row["flag_text"] = flag_text(row["sale_before_purchase"], row["rows_left_out"])
    return rows


def _item_key(row: dict) -> str:
    """Make the grid's row ID for an item.

    Args:
        row: A plain row dict.

    Returns:
        The item's id as text.
    """
    return str(row["item_id"])


def totals_text(totals: dict) -> str:
    """Write the totals line under the item list.

    Args:
        totals: From `queries.get_item_totals`.

    Returns:
        For example `Total cost 9,770.00 USD · Total proceeds ... · Net ...`.
    """
    currency = totals["currency"]
    return (
        f"Total cost {format_money(totals['cost_cents'], currency)}"
        f" · Total proceeds {format_money(totals['proceeds_cents'], currency)}"
        f" · Net {format_money(totals['net_cents'], currency)}"
    )


def item_row_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn an item's linked rows into grid rows.

    Args:
        frame: From `queries.get_item_rows`.

    Returns:
        One dict per row or piece, with money text and an `Unlink` cell.
    """
    rows = grid.frame_to_row_data(frame, LINKED_ROW_COLUMNS, transactions_grid.row_key)
    for row in rows:
        row[UNLINK_COLUMN] = UNLINK_LABEL
    return rows
