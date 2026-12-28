"""The Transactions page's columns and rows.

The grid itself comes from `grid.py`. This file says WHICH columns the
Transactions table has, and turns a `queries.get_transactions` table into
rows. A split receipt appears as its pieces, each labelled in the Piece column.
"""

from collections.abc import Collection, Mapping, Sequence

import pandas as pd

from app import theme
from app.components import grid, opened_row, people_names
from finance.categories import TRANSFER_NAME
from finance.cost_for import ForState
from finance.money import format_money
from finance.people import Household, can_compare_people
from finance.queries import (
    PAID_NOTE_RECEIVED,
    PAID_NOTE_REFUND_EVEN,
    PAID_NOTE_SENT,
    SHOW_ALL,
    SHOW_CHOICES,
    SHOW_MONEY_IN,
    SHOW_MONEY_OUT,
    MoneyInSummary,
)
from finance.records import INCOME, REFUND, format_row_id, parse_row_id
from finance.refund_guards import RowRef
from finance.refund_suggestions import Suggestion
from finance.transfers import MADE_BY_DETECTED, MADE_BY_USER

GRID_ID = "transactions-grid"
GROUP_ID = "transactions-group"
ALL_GROUPS_LABEL = "All groups"
# A value of its own, so the box shows "All groups" and is not drawn empty.
ALL_GROUPS_VALUE = "__all_groups__"
NO_TRANSACTIONS_MESSAGE = "No transactions for these dates and person."
# One person has no choice of a person that could be the reason.
AND_PERSON = " and person"

# The Show choice: a radio above the grid that narrows the rows to money out
# or money in. The values are the words in the page address, so a link such as
# `/transactions?show=money-in` can open the page already narrowed.
SHOW_ID = "transactions-show"
SHOW_OPTIONS = [
    ("All", SHOW_ALL),
    ("Money out", SHOW_MONEY_OUT),
    ("Money in", SHOW_MONEY_IN),
]
TRANSACTIONS_ADDRESS = "/transactions"

# The narrowing from a clicked chart (see `drill_down.py`): the Store holding
# it, a second Store that only the page layout writes (it restores the filter
# dates once on load), the "Showing: ..." bar and its text, and the button
# that clears it.
NARROWING_ID = "transactions-narrowing"
ADDRESS_DATES_ID = "transactions-address-dates"
NARROWING_BAR_ID = "transactions-narrowing-bar"
NARROWING_TEXT_ID = "transactions-narrowing-text"
SHOW_EVERYTHING_ID = "transactions-show-everything"

# On Money in, a refund is greyed and says it is not income.
NOT_COUNTED_NOTE = "not counted as income"
# It may be the other half of money a brokerage account got before.
HELD_BACK_NOTE = "not counted: may be a transfer, decide on Transfers"
MONEY_IN_TOTAL_ID = "transactions-money-in-total"
GRID_HOLDER_ID = "transactions-grid-holder"
NO_MONEY_IN_MESSAGE = "No money came in during these dates."
NO_MONEY_IN_SEARCH_MESSAGE = "No money in matches this search for these dates."
MONEY_IN_LINE = (
    "Income: {amount}. Income rows only; refunds and transfers are not counted. "
    "The grid's column filters do not change this total."
)

# Shown when a save fails. It names only the column, never cell text,
# descriptions, or amounts.
SAVE_FAILED_MESSAGE = (
    "The {field} change was not saved. The grid shows the stored value again."
)
ROW_CHANGED_MESSAGE = (
    "That row has changed since the grid loaded. Change the filters to refresh."
)

# The words on the clickable lines of an opened row.
BREAK_UP_LABEL = "Break up"
EDIT_SPLIT_LABEL = "Edit split"
WAS_SPLIT_LABEL = "was split before"
# The names of those lines, which a click sends back (`clicked_line`).
BREAK_UP_LINE = "break_up"
ITEM_LINE = "item"
REFUND_LINE = "refund"
LINK_TO_INCOME_LABEL = "Link to Income"
LINK_TO_PURCHASE_LABEL = "Link to Purchase"
LINKED_LABEL_SEPARATOR = " · "
# A refund and the purchase it cancels name each other.
REFUND_OF_LABEL = "Refund of {date}"
ON_HOLD_NOTE = " (on hold)"
LIKELY_MARK = "?"
REFUNDED_LABEL = "Refunded {date}"
SEVERAL_REFUNDS_LABEL = "{count} refunds"
ARROW_COLUMN = "arrow"

# The words used in the "Category from" column, one constant per word.
HAND_LABEL = "hand"
MONTHLY_LABEL = "monthly charge"
RULE_LABEL = "rule"
REMEMBERED_LABEL = "remembered"
CLAUDE_LABEL = "Claude"
TRANSFER_LABEL = "transfer"
ITS_PURCHASE_LABEL = "its purchase"
FOUND_AUTOMATICALLY_NOTE = "found automatically"
CHOSEN_NOTE = "chosen"

# The choices in the "In as" drop-down. "account default" clears the choice, so
# the row follows its account's type again (a refund on a credit card, income
# elsewhere).
ACCOUNT_DEFAULT_CHOICE = "account default"
IN_AS_CHOICES = [REFUND, INCOME, ACCOUNT_DEFAULT_CHOICE]

# The "In as" cell shows `money_in_kind_display` (the words "refund (not
# counted as income)" on Money in) while the cell still HOLDS `money_in_kind`.
# The drop-down editor runs this formatter on each of its choices with no row,
# so the plain `params.data.money_in_kind_display` would crash it with
# "params.data is undefined"; the `params.data ? ... : params.value` form is
# safe. (Checked in the browser.)
IN_AS_FORMATTER = "params.data ? params.data.money_in_kind_display : params.value"

# Clears "Funded by": the row then counts toward whoever paid.
NOBODY_ELSE = ""

# How `transfer_made_by` (from the view) reads on screen.
_TRANSFER_NOTES = {
    MADE_BY_DETECTED: FOUND_AUTOMATICALLY_NOTE,
    MADE_BY_USER: CHOSEN_NOTE,
}

# Only manual rows (typed in by hand) can have their date, amount, and
# description fixed; bank rows stay as the bank reported them. The browser only
# compares a field of the row.
MANUAL_ROW_ONLY = "params.data.source == 'manual'"

# A marked deposit or wire of a brokerage account stands in the list, but
# it is no row of `transactions`. It has no tick box, and nothing can be typed into it;
# its mark is changed on the page "Brokerage money".
NOT_FROM_BROKER = "params.data.source != 'brokerage'"

# Which finance field each manually editable grid column changes.
MANUAL_EDIT_FIELDS = {
    "txn_date": "txn_date",
    "amount_cents": "amount",
    "description": "description",
}

# The Place drop-down: its field, its two special choices, and the words beside it.
PLACE_COLUMN = "place_choice"
# Which rows the Place cell can be changed on (read by the browser).
NOT_A_TRANSFER = "params.data.category != 'transfer'"
PLACE_FROM_COLUMN = "place_from"
NO_LOCATION_CHOICE = "No location"
FROM_STAYS_CHOICE = "From your stays"
PLACE_CORRECTED_LABEL = "corrected"
PLACE_STAY_LABEL = "from your stay"
NO_STAY_LABEL = "no stay on this date"
NO_EXCHANGE_RATE_TEXT = "no exchange rate"

# Editing these changes which rows are shown or what the totals are, so the
# whole grid is read again after a good save. `paid_by` and `funded_by` are
# saved on the whole receipt, so sibling pieces change too, and under a person
# filter the row may leave the view.
# Place also reloads: a place correction can change which rule gives the category.
RELOAD_AFTER_EDIT = (
    "txn_date",
    "amount_cents",
    "paid_by",
    "funded_by",
    PLACE_COLUMN,
)

# Whom a cost is for: the ids of the people as one text (`people_names.for_value`).
FOR_COLUMN = "for_people"

# Whom income was a gift for, written the same way; "" when it is no gift.
GIFT_COLUMN = "gift_people"
# The columns that say whose something is.
PEOPLE_COLUMNS = ("paid_by", "funded_by", FOR_COLUMN)

# The extra fields whose edit reloads a narrowed list (see `reload_after_edit`).
NARROWED_RELOAD_FIELDS = ("category", "money_in_kind", GIFT_COLUMN)


# Column widths in pixels in a wide window. The browser uses narrower ones in a
# narrow window (`app/assets/transactions_list.js`).
DATE_COLUMN_WIDTH = 120
ACCOUNT_COLUMN_WIDTH = 170
MONEY_COLUMN_WIDTH = 140
DESCRIPTION_MIN_WIDTH = 60
CATEGORY_COLUMN_WIDTH = 190


def show_from_address(value: str | None) -> str:
    """Read the Show choice from the page address's `?show=` value.

    Anything that is not one of the three known words (a missing value, a
    typo, different capitals) means "All", so a bad link still opens the page.

    Args:
        value: The text after `show=` in the address, or None.

    Returns:
        One of `finance.queries.SHOW_CHOICES`.
    """
    if value in SHOW_CHOICES:
        return value
    return SHOW_ALL


def _with_width(column: dict, width: int) -> dict:
    """Return a copy of a column definition with a fixed width.

    Args:
        column: A column definition from a `grid.*_column` function.
        width: The width in pixels.

    Returns:
        A new column definition; the one given is not changed.
    """
    return {**column, "width": width}


def _hidden(column: dict) -> dict:
    """Return a copy of a column that starts out of sight.

    A hidden column still exists, so a value chosen in the opened row is saved
    through the same path as a value typed in a cell.

    Args:
        column: A column definition.

    Returns:
        A new column definition.
    """
    return {**column, "hide": True}


def _list_columns(category_choices: list[str]) -> list[dict]:
    """Describe the five columns the list always has room for.

    Args:
        category_choices: The categories the Category drop-down offers.

    Returns:
        Description, Amount, Date, Category and Account.
    """
    # flex lets the description take the leftover width, and it gives way first.
    description = {
        **grid.editable_text_column("description", "Description", MANUAL_ROW_ONLY),
        "flex": 1,
        "minWidth": DESCRIPTION_MIN_WIDTH,
        "cellRenderer": "TransactionDescription",
    }
    # The bank's own amount and currency. Sorting compares the converted value.
    amount = {
        **grid.money_column(
            "amount_cents", "Amount", editable_expression=MANUAL_ROW_ONLY
        ),
        "comparator": {"function": "byConverted"},
        "type": "rightAligned",
    }
    # "Initial" means only until you choose another sort, which then stays.
    newest_first = {
        **grid.editable_text_column("txn_date", "Date", MANUAL_ROW_ONLY),
        "initialSort": "desc",
    }
    category = grid.with_extras(
        grid.category_column("category", "Category", category_choices)
    )
    return [
        description,
        _with_width(amount, MONEY_COLUMN_WIDTH),
        _with_width(newest_first, DATE_COLUMN_WIDTH),
        _with_width(category, CATEGORY_COLUMN_WIDTH),
        _with_width(grid.text_column("account_name", "Account"), ACCOUNT_COLUMN_WIDTH),
    ]


def without_person_choice(message: str, household: Household) -> str:
    """Leave "and person" out of a sentence when there is no person to choose.

    Args:
        message: A sentence such as `NO_TRANSACTIONS_MESSAGE`.
        household: The people.

    Returns:
        "No transactions for these dates." for one person, else the sentence unchanged.
    """
    if can_compare_people(household):
        return message
    return message.replace(AND_PERSON, "")


def _wide_columns(place_choices: list[str], person_ids: Sequence[str]) -> list[dict]:
    """Describe the columns that join only in a wider window, in joining order.

    Args:
        place_choices: What the Place drop-down offers.
        person_ids: Who can have paid: single people only. `finance/` refuses several
            together as well, because a drop-down is only a convenience.

    Returns:
        Group, Paid by, Place, Item and Note, all hidden until the browser finds
        room for them (`app/assets/transactions_list.js`).
    """
    columns = [
        _with_width(grid.text_column("category_group", "Group"), 160),
        _with_width(grid.person_column("paid_by", "Paid by", list(person_ids)), 110),
        _with_width(
            grid.select_column(PLACE_COLUMN, "Place", place_choices, NOT_A_TRANSFER),
            160,
        ),
        _with_width(grid.text_column("item_text", "Item"), 190),
        _with_width(grid.editable_text_column("notes", "Note"), 260),
    ]
    return [_hidden(column) for column in columns]


def _opened_only_columns(person_ids: Sequence[str]) -> list[dict]:
    """Describe the fields that are only ever changed in the opened row.

    Args:
        person_ids: Who can have funded a row: single people only.

    Returns:
        Counts as, Funded by, For and Gift for, never shown as columns.
    """
    # Only money coming in can be a refund or income, so the drop-down opens
    # only on rows with a positive amount (the browser just compares a field).
    counts_as = {
        **grid.select_column(
            "money_in_kind", "Counts as", IN_AS_CHOICES, "params.data.amount_cents > 0"
        ),
        "valueFormatter": {"function": IN_AS_FORMATTER},
    }
    columns = [
        counts_as,
        grid.person_column("funded_by", "Funded by", [NOBODY_ELSE, *person_ids]),
        # The opened row draws the choice itself (`app/assets/cost_for.js`).
        grid.editable_text_column(FOR_COLUMN, "For"),
        grid.editable_text_column(GIFT_COLUMN, "Gift for"),
    ]
    return [_hidden(column) for column in columns]


def _arrow_column(place_choices: list[str]) -> dict:
    """Describe the far-right arrow, which opens a row and draws its lines.

    Args:
        place_choices: What the Place drop-down of the opened row offers.

    Returns:
        A column definition. `suppressKeyboardEvent` keeps the grid from acting
        on keys pressed inside the opened row.
    """
    return {
        "colId": ARROW_COLUMN,
        "field": "opened_lines",
        "headerName": "",
        "width": theme.TICK_COLUMN_WIDTH_PX,
        "sortable": False,
        "filter": False,
        "cellRenderer": "TransactionArrow",
        "cellRendererParams": {"places": place_choices},
        "cellClass": "fern-arrow-cell",
        "suppressKeyboardEvent": {"function": "openedRowKeys(params)"},
    }


def group_options(group_names: list[str], special_groups: list[str]) -> list[dict]:
    """Build the Group drop-down's options.

    Args:
        group_names: Every group that has a category, sorted.
        special_groups: The built-in groups (`Uncategorized`, `No group`) that
            some row currently falls in.

    Returns:
        `All groups` first, then each group, then the built-in groups.
    """
    options = [{"label": ALL_GROUPS_LABEL, "value": ALL_GROUPS_VALUE}]
    for name in [*group_names, *special_groups]:
        options.append({"label": name, "value": name})
    return options


def group_from_choice(choice: str | None) -> str | None:
    """Turn the Group drop-down's value into the group a query filters by.

    Args:
        choice: The drop-down's value (empty or None means all groups).

    Returns:
        The group name, or None for all groups.
    """
    if not choice or choice == ALL_GROUPS_VALUE:
        return None
    return choice


def transaction_grid_columns(
    place_names: list[str],
    category_choices: list[str] | None = None,
    person_ids: Sequence[str] = (),
    names_people: bool = True,
) -> list[dict]:
    """Describe the Transactions grid's columns.

    This is a function (not a constant) because the Place and Category
    drop-downs offer what exists now, and those lists change.

    Args:
        place_names: The names of every place, for the Place drop-down.
        category_choices: The categories the Category drop-down offers
            (`categories.category_choices`); None gives an empty list, which
            is enough when only the field names are needed.
        person_ids: The single people, for "Paid by" and "Funded by".
        names_people: False in a household of one, which has no "Paid by", "Funded by"
            or "For".

    Returns:
        The column definitions, in display order: the five of the list, the five
        of a wider window, the four of the opened row only, and the arrow.
    """
    place_choices = [NO_LOCATION_CHOICE, FROM_STAYS_CHOICE, *place_names]
    columns = [
        *_list_columns(category_choices or []),
        *_wide_columns(place_choices, person_ids),
        *_opened_only_columns(person_ids),
        _arrow_column(place_choices),
    ]
    if not names_people:
        columns = [one for one in columns if one["field"] not in PEOPLE_COLUMNS]
    return [_locked_for_broker(column) for column in columns]


def _locked_for_broker(column: dict) -> dict:
    """Stop a column from being typed into on a marked brokerage row."""
    editable = column.get("editable")
    if not editable:
        return column
    condition = NOT_FROM_BROKER
    if isinstance(editable, dict):
        condition = f"{NOT_FROM_BROKER} && ({editable['function']})"
    return {**column, "editable": {"function": condition}}


def reload_after_edit(field: str, show: str, narrowed: bool = False) -> bool:
    """Say whether the whole grid must be read again after a good edit.

    Args:
        field: The edited column's field name.
        show: The Show choice. A category edit can turn a row into a transfer,
            which leaves Money in and Money out, so those views reload on it.
            "In as" never reloads: the row stays in Money in either way.
        narrowed: True when the list is narrowed to a clicked chart part.

    Returns:
        True if the grid should be re-read.
    """
    if field in RELOAD_AFTER_EDIT:
        return True

    # An edit of the category or of "In as" can move a row out of the bar that
    # was clicked (a rent row recategorized, or a deposit made a refund), so a
    # narrowed list reads again and the row leaves at once.
    if narrowed and field in NARROWED_RELOAD_FIELDS:
        return True
    return field == "category" and show != SHOW_ALL


def income_note(row: dict, show: str, is_held_back: bool = False) -> str:
    """Say whether a row is money in that does not count as income.

    Args:
        row: A plain row dict with `money_in_kind` and `amount_cents`.
        show: The Show choice. The note about refunds appears on Money in only.
        is_held_back: True while the row may be the other half of money that was
            counted in a brokerage account already.

    Returns:
        `HELD_BACK_NOTE`, or `NOT_COUNTED_NOTE` for a refund row on Money in,
        otherwise "".
    """
    if is_held_back and row["money_in_kind"] == INCOME:
        return HELD_BACK_NOTE
    if (
        show == SHOW_MONEY_IN
        and row["amount_cents"] > 0
        and row["money_in_kind"] == REFUND
    ):
        return NOT_COUNTED_NOTE
    return ""


def _money_in_kind_display(row: dict, note: str) -> str:
    """Build the words the "In as" cell shows.

    Args:
        row: A plain row dict with `money_in_kind`.
        note: The row's `income_note` (empty unless it is a refund on Money in).

    Returns:
        `refund (not counted as income)` when there is a note, otherwise the
        stored kind (`refund`, `income`, or empty for money out).
    """
    kind = row["money_in_kind"] or ""
    if note:
        return f"{kind} ({note})"
    return kind


def money_in_line(summary: MoneyInSummary, has_search: bool) -> str:
    """Write the line above the grid on Money in.

    Args:
        summary: From `queries.get_money_in_summary`.
        has_search: True when the search box has text (changes the empty message).

    Returns:
        The income total (plus the left-out sentence if any rows had no
        exchange rate), or the "nothing came in" message when the list is empty.
    """
    if summary.money_in_rows == 0:
        return NO_MONEY_IN_SEARCH_MESSAGE if has_search else NO_MONEY_IN_MESSAGE
    amount = format_money(summary.income_cents, summary.currency)
    line = MONEY_IN_LINE.format(amount=amount)
    left_out = left_out_message(summary.rows_left_out, summary.currency)
    return f"{line} {left_out}" if left_out else line


def row_key(row: dict) -> str:
    """Make the grid's row ID: `7` for a whole row, `9-3` for a piece.

    Args:
        row: A plain row dict with `transaction_id` and `split_id`.

    Returns:
        The ID text.
    """
    return format_row_id(row["transaction_id"], row["split_id"])


def row_from_key(row_key: str) -> tuple[int, int | None]:
    """Turn a grid row ID back into the transaction and piece it names.

    This is the inverse of `row_key`. A cell click gives us only the row's ID.

    Args:
        row_key: `7` for a whole row, or `9-3` for piece 3 of transaction 9.

    Returns:
        `(transaction_id, split_id)`; `split_id` is None for a whole row.

    Raises:
        ValueError: If the text is not a row ID.
    """
    return parse_row_id(row_key)


def clicked_row(
    click: dict | None, column_ids: tuple[str, ...] | None = None
) -> tuple[int, int | None] | None:
    """Say which row a cell click was on, if it was one we care about.

    The grid's `cellClicked` property holds the last click as a dict with the
    column (`colId`), the row's ID (`rowId`, our `row_key`), and the cell's
    text (`value`).

    Args:
        click: The grid's `cellClicked` value (None before any click).
        column_ids: The columns that count, or None for any column. An action
            cell with no text (nothing to do) never counts.

    Returns:
        `(transaction_id, split_id)`, or None when there was no click, it was
        in another column, or the cell was empty.
    """
    if not click or click.get("rowId") is None:
        return None
    if column_ids is not None:
        if click.get("colId") not in column_ids or not click.get("value"):
            return None
    return row_from_key(click["rowId"])


def clicked_line(click: dict | None, line: str) -> tuple[int, int | None] | None:
    """Say which row a click on a line of an opened row was on.

    The drawing code sends the grid's `cellRendererData`: the row's ID (`rowId`)
    and, as `value`, the name of the line that was clicked.

    Args:
        click: The grid's `cellRendererData` (None before any click).
        line: The line that counts, such as `refund`.

    Returns:
        `(transaction_id, split_id)`, or None when another line was clicked.
    """
    if not click or click.get("value") != line:
        return None
    return clicked_row(click)


def break_up_label(row: dict) -> str:
    """Say what the "Break up" line of a row should read.

    Args:
        row: A plain row dict.

    Returns:
        `Break up` on a whole row, `Edit split` on a piece, and nothing on a
        0.00 row (there is nothing to split).
    """
    if row["split_id"] is not None:
        return EDIT_SPLIT_LABEL
    if row["amount_cents"] == 0:
        return ""
    return BREAK_UP_LABEL


def piece_label(row: dict) -> str:
    """Describe a piece of a split receipt, or a row that was split before.

    Args:
        row: A plain row dict.

    Returns:
        Text like `piece 1 of 2 of -120.00 NZD` on a piece, `was split before`
        on a whole row whose split was undone, otherwise an empty string.
    """
    if row["split_id"] is None:
        return WAS_SPLIT_LABEL if row["has_split_history"] else ""
    original = format_money(row["original_amount_cents"], row["currency"])
    return f"piece {row['piece_number']} of {row['piece_count']} of {original}"


def is_unlinked_refund(row: dict) -> bool:
    """Say whether a row is money in that lowers spending and has no purchase yet.

    Args:
        row: A plain row dict.

    Returns:
        True for money in counted as a refund that is not a transfer.
    """
    return (
        row["amount_cents"] > 0
        and row["money_in_kind"] == REFUND
        and row["category"] != TRANSFER_NAME
    )


def refund_line(row: dict, likely_purchase_date: str | None = None) -> str:
    """Say what the "Refund" line of an opened row reads.

    `finance.refund_windows.window_for` says which window a click then opens.

    Args:
        row: A plain row dict.
        likely_purchase_date: The date of the suggested purchase, for a refund.

    Returns:
        `Refund of <date>` on a linked refund; `Refunded <date>` or `2 refunds` on a
        purchase that was refunded; `Refund of <date>?` with a likely purchase;
        `Link to Purchase` on another refund; otherwise "" (no line).
    """
    if row["refund_link_id"] is not None:
        label = REFUND_OF_LABEL.format(date=row["purchase_txn_date"])
        return label + (ON_HOLD_NOTE if row["refund_link_on_hold"] else "")
    if row["refund_count"] > 1:
        return SEVERAL_REFUNDS_LABEL.format(count=row["refund_count"])
    if row["refund_count"] == 1:
        return REFUNDED_LABEL.format(date=row["latest_refund_date"])
    if likely_purchase_date is not None:
        return REFUND_OF_LABEL.format(date=likely_purchase_date) + LIKELY_MARK
    return LINK_TO_PURCHASE_LABEL if is_unlinked_refund(row) else ""


def item_line(row: dict) -> str:
    """Say what the "Item" line of an opened row reads.

    Args:
        row: A plain row dict.

    Returns:
        The item's name and role (`Van · cost`) when linked to an item; otherwise
        `Link to Income` on money out, `Link to Purchase` on money in that is not a
        refund, and "" (no line) on a refund, a linked refund and a 0.00 row.
    """
    if row["item_name"]:
        return LINKED_LABEL_SEPARATOR.join([row["item_name"], row["item_role"]])
    if row["refund_link_id"] is not None or is_unlinked_refund(row):
        return ""
    if row["amount_cents"] < 0:
        return LINK_TO_INCOME_LABEL
    if row["amount_cents"] > 0:
        return LINK_TO_PURCHASE_LABEL
    return ""


def integrity_message(mismatched_receipts: int) -> str:
    """Warn when some receipt's pieces do not add up to the bank's amount.

    The message names only how many receipts are affected, never amounts or
    descriptions.

    Args:
        mismatched_receipts: How many split receipts do not add up.

    Returns:
        A plain sentence, or an empty string when everything adds up.
    """
    if mismatched_receipts == 0:
        return ""
    noun = "receipt" if mismatched_receipts == 1 else "receipts"
    return (
        f"Warning: {mismatched_receipts} split {noun} no longer add up to the "
        "bank's amount. Open Break up on the affected rows to fix them."
    )


def chosen_money_in_kind(value: str | None) -> str | None:
    """Turn the "In as" drop-down's choice into the value finance expects.

    Args:
        value: What the drop-down holds after an edit.

    Returns:
        None for "account default" (clear the choice); anything else is passed
        on unchanged, and `finance/records.py` refuses what it does not allow.
    """
    if value == ACCOUNT_DEFAULT_CHOICE:
        return None
    return value


def left_out_message(count: int, currency: str) -> str:
    """Say how many rows the totals had to leave out for lack of a rate.

    Args:
        count: Rows with no exchange rate.
        currency: The reporting currency.

    Returns:
        A plain sentence, or an empty string when nothing was left out.
    """
    if count == 0:
        return ""
    if count == 1:
        return (
            f"1 row could not be converted to {currency} (no exchange rate) "
            "and is left out of these totals."
        )
    return (
        f"{count} rows could not be converted to {currency} (no exchange rate) "
        "and are left out of these totals."
    )


def category_label(row: dict) -> str:
    """Say where a row's category came from.

    Args:
        row: A plain row dict with `category_source`, `rule_pattern` and
            `transfer_made_by`.

    Returns:
        `hand`, `rule: <text>`, `monthly charge` (or `monthly charge · rule:
        <text>` when a rule named its category), `remembered` (shop memory),
        `Claude` (a suggestion Claude saved for a shop it knows), `transfer:
        found automatically`, `transfer: chosen`, `its purchase` (a linked refund), or
        an empty string when nothing set the category.
    """
    source = row["category_source"]
    if source == "hand":
        return HAND_LABEL
    if source == "remembered":
        return REMEMBERED_LABEL
    if source == "claude":
        return CLAUDE_LABEL
    if source == "refund":
        return ITS_PURCHASE_LABEL
    if source == "monthly":
        if row.get("rule_pattern"):
            return f"{MONTHLY_LABEL} · {RULE_LABEL}: {row['rule_pattern']}"
        return MONTHLY_LABEL
    if source == "rule":
        return f"{RULE_LABEL}: {row['rule_pattern']}"
    if source == "transfer":
        note = _TRANSFER_NOTES[row["transfer_made_by"]]
        return f"{TRANSFER_LABEL}: {note}"
    return ""


def transfer_label(row: dict) -> str:
    """Say which row a transfer is paired with.

    This is shown as well as in "Category from" because a row marked as a
    transfer by hand shows `hand` there.

    Args:
        row: A plain row dict with the `partner_*` fields and
            `transfer_made_by`.

    Returns:
        For example `2025-01-25 · K Card (found automatically)`, or an empty
        string when the row is not in a confirmed pair.
    """
    if row["transfer_made_by"] is None:
        return ""
    note = _TRANSFER_NOTES[row["transfer_made_by"]]
    return f"{row['partner_txn_date']} · {row['partner_account_name']} ({note})"


def place_source_label(row: dict) -> str:
    """Say where a row's place came from.

    Args:
        row: A plain row dict with `place_source` and `omit_from_map`.

    Returns:
        `corrected` when the row (or its receipt) was given a place by hand,
        `from your stay` when the payer's stay supplied it, `no stay on this
        date` when the row has no place, and "" for a "No location" row.
    """
    if row["omit_from_map"]:
        return ""
    if row["place_source"] == "correction":
        return PLACE_CORRECTED_LABEL
    if row["place_source"] == "stay":
        return PLACE_STAY_LABEL
    return NO_STAY_LABEL


def place_choice(row: dict) -> str:
    """Say what the Place drop-down of a row shows.

    Args:
        row: A plain row dict with `place_name` and `omit_from_map`.

    Returns:
        `No location` for a row kept off the Map, else the place's name or "".
    """
    if row["omit_from_map"]:
        return NO_LOCATION_CHOICE
    return row["place_name"] or ""


def converted_text(row: dict) -> str:
    """Say what a row in another currency is worth in the chosen one.

    Args:
        row: A plain row dict with `currency`, `reporting_currency` and
            `reporting_amount_cents`.

    Returns:
        Such as `-129.60 USD`; `no exchange rate` when there is none; "" when the
        row is already in the chosen currency.
    """
    if row["currency"] == row["reporting_currency"]:
        return ""
    cents = row["reporting_amount_cents"]
    if cents is None:
        return NO_EXCHANGE_RATE_TEXT
    return format_money(cents, row["reporting_currency"])


def piece_mark(row: dict) -> str:
    """Make the small grey mark beside a piece's description.

    Args:
        row: A plain row dict.

    Returns:
        `piece 1 of 2` on a piece, else "".
    """
    if row["split_id"] is None:
        return ""
    return f"piece {row['piece_number']} of {row['piece_count']}"


# Beside a refund in the list behind a "Who paid" dot. In the month that
# holds the purchase too, the refund and the sending cancel each other out.
REFUND_SENT_WORDS = "Money of {buyer}'s refund, arrived with {receiver}"
REFUND_EVEN_WORDS = "; adds nothing here"


def paid_words(note: object, household: Household) -> str:
    """Name a transfer in the list behind a "Who paid" dot.

    Args:
        note: The row's `paid_note`: `sent:` or `received:` and a person's id, one of
            the three for a refund with two ids, or empty.
        household: The people, for their names.

    Returns:
        `Sent to Ana`, `Received from Ben`, `Money of Ana's refund, arrived with Ben`,
        or "" for any other row, and always in a household of one.
    """
    if not isinstance(note, str) or not can_compare_people(household):
        return ""
    for start, words in (
        (PAID_NOTE_SENT, "Sent to"),
        (PAID_NOTE_RECEIVED, "Received from"),
    ):
        if note.startswith(start):
            return f"{words} {household.name_of(note.removeprefix(start))}"
    if note == "":
        return ""

    # What is left is a refund that arrived with somebody else: `refund-sent:p1:p2`.
    kind, buyer, receiver = note.split(":")
    words = REFUND_SENT_WORDS.format(
        buyer=household.name_of(buyer), receiver=household.name_of(receiver)
    )
    return words + (REFUND_EVEN_WORDS if f"{kind}:" == PAID_NOTE_REFUND_EVEN else "")


def fill_for(row: dict, state: ForState | None, household: Household) -> None:
    """Add whom a row is for; the row is changed in place.

    Args:
        row: A grid row.
        state: From `cost_for.read_states`; None for a transfer or income.
        household: The people. A household of one has no "For" at all.
    """
    row[FOR_COLUMN] = row["for_words"] = ""
    row["for_is_default"] = False
    if state is None or not can_compare_people(household):
        return
    row[FOR_COLUMN] = people_names.for_value(state.person_ids)
    row["for_is_default"] = state.is_default
    is_everybody = set(state.person_ids) == set(household.person_ids)
    row["for_words"] = (
        people_names.EVERYBODY_WORD
        if is_everybody
        else household.names_of(state.person_ids)
    )


def fill_gift(row: dict, person_ids: Collection[str] | None) -> None:
    """Add whom income was a gift for; the row is changed in place.

    Args:
        row: A grid row.
        person_ids: From `gift_for.read_states`: nobody when it is no gift, None when
            the row cannot be one.
    """
    row["can_be_gift"] = person_ids is not None
    row[GIFT_COLUMN] = people_names.for_value(person_ids or ())


def _fill_row(
    row: dict,
    show: str,
    likely: Suggestion | None,
    household: Household,
    is_held_back: bool = False,
) -> None:
    """Add the words and marks one row needs; the row is changed in place.

    Args:
        row: A plain row dict with its money text already made.
        show: The Show choice.
        likely: The suggested purchase of a refund, or None.
        household: The people, for their names.
        is_held_back: True while the row waits for a decision on Transfers.
    """
    grid.fill_extras(row)

    # The Place drop-down and the words beside it.
    row["place_choice"] = place_choice(row)
    row["place_from"] = place_source_label(row)
    # A transfer moves your own money, so it was spent nowhere.
    if row.get("category") == TRANSFER_NAME:
        row["place_choice"] = row["place_from"] = ""

    # The clickable lines, and what shows beside the description.
    row["break_up_label"] = break_up_label(row)
    row["piece_label"] = piece_label(row)
    row["piece_mark"] = piece_mark(row)
    row["paid_words"] = paid_words(row.get("paid_note"), household)
    row["refund_line"] = refund_line(row, likely.txn_date if likely else None)
    row["item_line"] = item_line(row)
    row["item_text"] = row["item_line"] if row["item_name"] else ""
    row["likely_refund"] = likely is not None and row["refund_link_id"] is None

    # A linked refund takes these from its purchase, so they are read only.
    # A link "on hold" changes nothing, so then the refund goes by its own values.
    row["follows_purchase"] = (
        row["refund_link_id"] is not None and not row["refund_link_on_hold"]
    )

    row["category_label"] = category_label(row)
    row["transfer_label"] = transfer_label(row)
    row["income_note"] = income_note(row, show, is_held_back)
    row["money_in_kind_display"] = _money_in_kind_display(row, row["income_note"])

    # The converted amount: as text to read, and as cents to sort by.
    row["converted_text"] = converted_text(row)
    row["converted_cents"] = row["reporting_amount_cents"]

    lines = opened_row.lines_for(row, can_compare_people(household))
    row["opened_lines"] = ",".join(lines)


def transaction_rows(
    frame: pd.DataFrame,
    household: Household,
    show: str = SHOW_ALL,
    suggestions: Mapping[RowRef, Suggestion] | None = None,
    for_states: Mapping[RowRef, ForState] | None = None,
    gifts: Mapping[int, Collection[str]] | None = None,
    held_back: Collection[int] = (),
) -> list[dict]:
    """Turn a transactions table into grid rows.

    Args:
        frame: A table shaped like `queries.get_transactions`.
        household: The people, for their names.
        show: The Show choice, which decides the `income_note` of each row.
        suggestions: The likely purchases of the refunds among them, from
            `refund_suggestions.find_for_rows`.
        for_states: Whom each row is for, from `cost_for.read_states`.
        gifts: Whom each income was a gift for, from `gift_for.read_states`.
        held_back: The deposits that do not count yet, from
            `brokerage_marks.read_marks`.

    Returns:
        One dict per row, with money text, a `row_key`, and the words and marks
        of the list and of the opened row (see `opened_row.py`).
    """
    rows = grid.frame_to_row_data(frame, transaction_grid_columns([]), row_key)
    for row in rows:
        ref = (row["transaction_id"], row["split_id"])
        likely = (suggestions or {}).get(ref)
        fill_for(row, (for_states or {}).get(ref), household)
        fill_gift(row, (gifts or {}).get(row["transaction_id"]))
        is_held_back = row["transaction_id"] in held_back
        _fill_row(row, show, likely, household, is_held_back)
    return rows


def revert_row(change: dict) -> dict:
    """Build the row as it was before a failed edit.

    Args:
        change: One entry of the grid's `cellValueChanged` list (`colId`,
            `oldValue`, `data`, and more).

    Returns:
        A copy of the row's data with the edited cell set back to its old
        value. The original dict is not modified.
    """
    row = dict(change["data"])
    row[change["colId"]] = change["oldValue"]
    return row
