"""The shared table (grid) that every page of the app uses.

Key ideas for a beginner:

- AG Grid is a table component for the browser: it sorts, filters, and lets
  cells be edited. `dash_ag_grid` is its Dash wrapper.
- A *column definition* is a small dict telling AG Grid about one column: its
  header, which field of each row it shows, whether it can be edited.
- An AG Grid "function" string is a short JavaScript expression the browser
  runs. Ours only READ a field of the row, or call a helper from
  `app/assets/`. Money never becomes a float in the browser.

Money stays as whole cents in the row (so sorting uses the real amount). The
text people see, like `-84.50 NZD`, is made here in Python by
`finance.money.format_money` and stored next to it as `<field>_display`.
A money column's filter compares whole cents too, so "Greater than 0" finds
money coming in; `app/assets/money_filter.js` turns the typed "-84.50" into
-8450 cents, digit by digit, without fractions.
"""

from collections.abc import Callable

import dash
import dash_ag_grid as dag
import pandas as pd
from dash import html

from app import theme
from finance.categories import ADD_ANOTHER_LABEL
from finance.extra_lists import names_from_json
from finance.money import format_money

# Marks a column as money. AG Grid ignores unknown keys, so this private key
# lets `frame_to_row_data` find the money columns without guessing.
MONEY_KIND_KEY = "_kind"
MONEY_KIND = "money"
CURRENCY_FIELD_KEY = "_currency_field"
DISPLAY_SUFFIX = "_display"

# Shown instead of an amount that has no exchange rate.
NO_RATE_TEXT = "no rate"

# The filter settings every money column shares. AG Grid's number filter
# offers "Equals", "Greater than", "Between" and so on. It compares the row's
# whole cents with what is typed, which the two helpers in
# `app/assets/money_filter.js` translate between money ("-84.50") and cents
# (-8450), by the same rules as typed amounts. `allowedCharPattern` lists the
# characters the box accepts: digits, minus, point, comma, "$", and space.
MONEY_FILTER = "agNumberColumnFilter"
MONEY_FILTER_PARAMS = {
    "numberParser": {"function": "typedMoneyToCents(params)"},
    "numberFormatter": {"function": "centsToTypedMoney(params)"},
    "allowedCharPattern": "\\d\\-.,$\\s",
}

# Where a grid's edit event keeps the newly typed value. See `edited_value`.
EDITED_VALUE_KEY = "value"
DOCUMENTED_EDITED_VALUE_KEY = "newValue"

# AG Grid's name for the text it shows when a grid has no rows. "Locale text"
# is the grid's table of built-in words (its labels, in any language); we
# replace this one entry with our own message. See `build_grid`.
NO_ROWS_TEXT_KEY = "noRowsToShow"


# The browser function (in `app/assets/category_extras.js`) that draws a
# small "+1" after a category, and the two row fields it reads.
EXTRAS_RENDERER = "CategoryWithExtras"
EXTRAS_COUNT_FIELD = "extras_count"
EXTRAS_NOTE_FIELD = "extras_note"


def edited_value(change: dict) -> object:
    """Return the new value from one entry of a grid's `cellValueChanged` list.

    Surprising: dash-ag-grid's documentation says the new value is under
    `newValue`, but the browser really sends it under `value`. Reading
    `newValue` raised `KeyError` on every edit. This function reads `value`,
    and falls back to `newValue` in case a later dash-ag-grid version starts
    sending what its documentation says.

    Args:
        change: One edit event: `colId`, `oldValue`, `value`, `data`, and more.

    Returns:
        What the person typed or chose in the cell.
    """
    if EDITED_VALUE_KEY in change:
        return change[EDITED_VALUE_KEY]
    return change[DOCUMENTED_EDITED_VALUE_KEY]


def text_column(field: str, header: str) -> dict:
    """Describe a read-only text column.

    Args:
        field: The row field it shows.
        header: The column title.

    Returns:
        A column definition.
    """
    return {"field": field, "headerName": header}


def _editable_setting(editable_expression: str | None) -> bool | dict:
    """Say whether a column is editable, everywhere or row by row.

    Args:
        editable_expression: Optional browser expression that decides, row by
            row, whether the cell can be edited. It only reads a row field.

    Returns:
        True (every row), or the AG Grid form of a per-row expression.
    """
    if editable_expression is None:
        return True
    return {"function": editable_expression}


def editable_text_column(
    field: str, header: str, editable_expression: str | None = None
) -> dict:
    """Describe a text column the user can edit.

    Args:
        field: The row field it shows.
        header: The column title.
        editable_expression: Optional browser expression that decides, row by
            row, whether the cell can be edited (for example
            `params.data.source == 'manual'`).

    Returns:
        A column definition with editing turned on.
    """
    return {
        "field": field,
        "headerName": header,
        "editable": _editable_setting(editable_expression),
    }


def action_column(
    field: str, header: str, cell_class: str = theme.ACTION_CELL_CLASS
) -> dict:
    """Describe a column whose cells act like buttons.

    The cell is read-only text (for example `Break up`) styled to look
    clickable. A click fills the grid's `cellClicked` property with the
    clicked column (`colId`) and row (`rowId`), so a Dash callback can react
    without any JavaScript. An empty text means there is nothing to click.

    Args:
        field: The row field holding the label.
        header: The column title.
        cell_class: How the cell looks; pass `theme.DANGER_ACTION_CELL_CLASS`
            for one that deletes or disconnects.

    Returns:
        A column definition.
    """
    return {
        "field": field,
        "headerName": header,
        "editable": False,
        "cellClass": cell_class,
    }


def select_column(
    field: str,
    header: str,
    choices: list[str],
    editable_expression: str | None = None,
) -> dict:
    """Describe a column edited by picking from a drop-down list.

    This uses AG Grid's built-in drop-down editor (`agSelectCellEditor`), so
    no extra package is needed.

    Args:
        field: The row field it shows.
        header: The column title.
        choices: The values the drop-down offers.
        editable_expression: Optional browser expression that decides, row by
            row, whether the cell can be edited (for example
            `params.data.amount_cents > 0`). It only reads a row field and
            compares it: no money maths happens in the browser.

    Returns:
        A column definition.
    """
    return {
        "field": field,
        "headerName": header,
        "editable": _editable_setting(editable_expression),
        "cellEditor": "agSelectCellEditor",
        "cellEditorParams": {"values": choices},
    }


def person_column(field: str, header: str, choices: list[str]) -> dict:
    """Describe a "who" drop-down that shows names while it holds a person's id.

    Args:
        field: The row field.
        header: The column title.
        choices: The stored ids offered.

    Returns:
        A column definition. The cell keeps the id, so that is what gets saved; the
        filter looks at the names, so typing "Ana" finds the rows. The grid must be
        given the names (`context` of `build_grid`).
    """
    return {
        **select_column(field, header, choices),
        "valueFormatter": {"function": "personName(params)"},
        "filterValueGetter": {"function": f"personName(params, '{field}')"},
    }


def with_extras(column: dict) -> dict:
    """Let a category column draw "+1" on rows with extra categories.

    The cell's VALUE stays the plain category, so sorting, filtering and editing work
    as before; only the drawing adds the small number. The row must have been through
    `fill_extras`.

    Args:
        column: A column definition whose cells show a category.

    Returns:
        A copy with the drawing function named.
    """
    return {**column, "cellRenderer": EXTRAS_RENDERER}


def category_column(field: str, header: str, choices: list[str]) -> dict:
    """Describe a Category drop-down, with "+ add another" as its last choice.

    Args:
        field: The row field it shows.
        header: The column title.
        choices: The categories it offers.

    Returns:
        A column definition. The page must catch "+ add another" (see
        `category_window.asked_row`): it is a command and is never saved.
    """
    return select_column(field, header, [*choices, ADD_ANOTHER_LABEL])


def fill_extras(row: dict) -> None:
    """Add what the "+1" needs to a row: how many extras, and their names.

    Args:
        row: A grid row with the `extra_categories` list text; changed in place.
    """
    names = names_from_json(row.get("extra_categories"))
    row[EXTRAS_COUNT_FIELD] = len(names)
    row[EXTRAS_NOTE_FIELD] = f"Also: {', '.join(names)}" if names else ""


def checkbox_column(field: str, header: str) -> dict:
    """Describe a column edited with a tick box.

    AG Grid draws a real checkbox when a column's data type is `boolean`, and
    the cell flips between ticked and unticked on a click. The row must hold
    `True` or `False` (not 0 or 1) for the box to draw, so the page turns the
    database's 0/1 into booleans before sending rows.

    Args:
        field: The row field it shows (a boolean).
        header: The column title.

    Returns:
        A column definition.
    """
    return {
        "field": field,
        "headerName": header,
        "editable": True,
        "cellDataType": "boolean",
        "cellRenderer": "agCheckboxCellRenderer",
        "cellEditor": "agCheckboxCellEditor",
    }


def money_column(
    field: str,
    header: str,
    currency_field: str = "currency",
    editable_expression: str | None = None,
) -> dict:
    """Describe a money column that sorts and filters by cents, showing text.

    The cell shows the row's `<field>_display` text. The filter is a number
    filter on the real whole-cents amount, so "Greater than 0" finds money
    coming in and "Less than -100" finds spending over 100. Amounts are typed
    as shown, with the sign: spending of 84.50 is "-84.50". Surprising: the
    filter compares numbers only, so with several currencies in one list,
    "Greater than 100" finds 100 EUR and 100 USD alike.

    Args:
        field: The row field holding whole cents.
        header: The column title.
        currency_field: The row field holding this amount's currency code.
            Each money column names its own, because a row can show an
            amount in the reporting currency next to the original.
        editable_expression: Optional browser expression that makes the cell
            editable on some rows. The editor is AG Grid's text editor with
            `useFormatter`, which starts it from the text shown (`-30.00 NZD`)
            instead of the whole-cents number; whatever is typed goes to
            `finance`, which reads it as exact money.

    Returns:
        A column definition.
    """
    display_expression = f"params.data.{field}{DISPLAY_SUFFIX}"
    column = {
        "field": field,
        "headerName": header,
        "valueFormatter": {"function": display_expression},
        # A copy, so a page that changes one column's filter cannot change
        # every other money column's by accident.
        "filter": MONEY_FILTER,
        "filterParams": dict(MONEY_FILTER_PARAMS),
        MONEY_KIND_KEY: MONEY_KIND,
        CURRENCY_FIELD_KEY: currency_field,
    }
    if editable_expression is not None:
        column["editable"] = {"function": editable_expression}
        column["cellEditor"] = "agTextCellEditor"
        column["cellEditorParams"] = {"useFormatter": True}
        # By default AG Grid sees a number in the row and converts whatever is
        # typed into a number itself: "-19.99" arrives as a float and "19,99"
        # as nothing. Turning that off hands Python the typed text untouched.
        column["cellDataType"] = False
    return column


def _clean_columns(columns: list[dict]) -> list[dict]:
    """Remove our private marker keys before columns go to the browser."""
    private_keys = (MONEY_KIND_KEY, CURRENCY_FIELD_KEY)
    cleaned = []
    for column in columns:
        cleaned.append({k: v for k, v in column.items() if k not in private_keys})
    return cleaned


def build_grid(
    grid_id: str,
    columns: list[dict],
    no_rows_message: str,
    row_selection: bool = False,
    plain: bool = False,
    height: str | None = None,
    row_class_rules: dict[str, str] | None = None,
    fixed_row_sizes: bool = False,
    multiple_rows: bool = False,
    tick_all: bool = False,
    can_tick: str | None = None,
    row_height: str | None = None,
    fixed_columns: bool = False,
    heading_filters: bool = False,
    listeners: dict[str, list[str]] | None = None,
    fit_width: bool = False,
    row_height_px: int | None = None,
    context: dict | None = None,
) -> dag.AgGrid:
    """Build an empty grid with the app's theme, sorting, and filters.

    Args:
        grid_id: The component ID, so a callback can fill it.
        columns: Column definitions from the `*_column` functions.
        no_rows_message: Text shown when there are no rows.
        row_selection: True lets one row be selected by clicking it. "Row
            selection" is how a button elsewhere on the page (such as
            "Delete rule") learns which row to act on.
        plain: True turns off sorting and the filter boxes. A grid that is a
            form (such as the lines of the Break Up window) must keep its rows
            in the order they were typed.
        height: A CSS height, or None for the standard grid height.
        row_class_rules: Optional `{css class: browser expression}`. A row
            gets the class when its expression is true (AG Grid's
            `rowClassRules`). The expression only reads a field of the row,
            such as `params.data.linked_item_name != null`.
        fixed_row_sizes: True sets the row, header and filter-row heights
            to the theme's numbers (the same as AG Grid's own defaults). The
            Items list needs this so `grid_height_for_rows` can add the
            heights up exactly. Other grids leave it False and are untouched.
        multiple_rows: With `row_selection`, True lets several rows be
            selected at once (each row gets a tick box), for a button that
            acts on many rows, such as "Accept suggestion". False keeps one
            selected row at a time.
        tick_all: True gives every row a tick box and the heading a "tick all"
            box. It ticks the rows the filters leave showing. A click elsewhere
            on a row does not tick it.
        can_tick: With `tick_all`, a browser expression that says which rows have a
            tick box, or None for all of them.
        row_height: A browser expression giving a row's height, or None for the
            usual height (used by the list whose rows open).
        fixed_columns: True stops columns being dragged wider or moved.
        heading_filters: True drops the row of filter boxes: each heading keeps
            a filter button that is always visible.
        listeners: More `{event name: [browser expression]}` to run when the
            grid does something.
        fit_width: True makes every column fit the grid's width, so there is no
            sideways scrolling on a wide window: smaller cell padding, text and
            headings that wrap, and filter buttons in the headings instead of the
            row of filter boxes.
        row_height_px: One height for every row, or None for the usual one.
        context: What the browser's own functions may read besides the row, such as
            the people's names (`people_names.grid_context`).

    Returns:
        The grid component. A callback sends it rows later.
    """
    # The no-rows message goes in `localeText`, which AG Grid shows as plain
    # text. Its other setting, `overlayNoRowsTemplate`, wants an HTML snippet:
    # given plain text it logged an error and showed "No Rows To Show".
    grid_options = {
        "theme": theme.GRID_THEME_OPTION,
        "localeText": {NO_ROWS_TEXT_KEY: no_rows_message},
        # Edit with Enter or a double-click, not a single click.
        "singleClickEdit": False,
    }
    if context is not None:
        grid_options["context"] = context
    if fixed_row_sizes:
        grid_options["rowHeight"] = theme.GRID_ROW_HEIGHT_PX
        grid_options["headerHeight"] = theme.GRID_HEADER_HEIGHT_PX
        grid_options["floatingFiltersHeight"] = theme.GRID_HEADER_HEIGHT_PX
    if row_height_px is not None:
        grid_options["rowHeight"] = row_height_px
    if row_class_rules is not None:
        grid_options["rowClassRules"] = row_class_rules
    if row_selection:
        # enableClickSelection: a click on the row selects it (AG Grid 35 only
        # does this when asked).
        grid_options["rowSelection"] = {
            "mode": "multiRow" if multiple_rows else "singleRow",
            "checkboxes": multiple_rows,
            "enableClickSelection": True,
        }

    if tick_all:
        grid_options["rowSelection"] = {
            "mode": "multiRow",
            "checkboxes": True,
            "headerCheckbox": True,
            "selectAll": "filtered",
            "enableClickSelection": False,
        }
        if can_tick is not None:
            grid_options["rowSelection"] |= {
                "isRowSelectable": {"function": can_tick},
                "hideDisabledCheckboxes": True,
            }
        grid_options["selectionColumnDef"] = {"width": theme.TICK_COLUMN_WIDTH_PX}
    # A fitted grid has no room for filter boxes under narrow headings.
    if fit_width:
        heading_filters = True
        grid_options["headerHeight"] = theme.GRID_HEADER_HEIGHT_PX
    if row_height is not None:
        grid_options["getRowHeight"] = {"function": row_height}
        # Draw every column, so the cell that holds an opened row's lines exists.
        grid_options["suppressColumnVirtualisation"] = True
    if heading_filters:
        # Without this the filter button shows only under the mouse.
        grid_options["suppressMenuHide"] = True

    # A cell is only drawn again when its own value changes, but "+1" can change while
    # the category stays. So a grid that draws it redraws those cells whenever new rows
    # arrive. An "event listener" is a piece of code the browser runs at such a moment.
    event_listeners = {name: list(calls) for name, calls in (listeners or {}).items()}
    if any(column.get("cellRenderer") == EXTRAS_RENDERER for column in columns):
        event_listeners.setdefault("rowDataUpdated", []).append(
            "redrawCategoryCells(params)"
        )

    default_column = {
        "sortable": not plain,
        "filter": not plain,
        "floatingFilter": not plain and not heading_filters,
        "resizable": not fixed_columns,
    }
    if fixed_columns:
        default_column["suppressMovable"] = True

    class_name = theme.GRID_CLASS_NAME
    sizing = {}
    if fit_width:
        default_column["wrapText"] = True
        default_column["wrapHeaderText"] = True
        # A column with no width of its own gets no narrower than this.
        default_column["minWidth"] = theme.FITTED_COLUMN_MIN_WIDTH_PX
        # Rows grow to hold wrapped text, unless the page needs a known height.
        default_column["autoHeight"] = not fixed_row_sizes
        class_name = f"{class_name} {theme.FITTED_GRID_CLASS}"
        # "responsive" fits the columns again whenever the grid's width changes,
        # including when a hidden grid is first shown.
        sizing["columnSize"] = "responsiveSizeToFit"

    return dag.AgGrid(
        **sizing,
        id=grid_id,
        className=class_name,
        columnDefs=_clean_columns(columns),
        rowData=[],
        defaultColDef=default_column,
        # getRowId lets the page update one row in place after a save.
        getRowId="params.data.row_key",
        dashGridOptions=grid_options,
        eventListeners=event_listeners,
        style={"height": height or theme.GRID_HEIGHT},
    )


def table_holder_id(grid_id: str) -> str:
    """Give the id of the box around a grid made by `quiet_table`."""
    return f"{grid_id}-holder"


def empty_line_id(grid_id: str) -> str:
    """Give the id of the line shown when a grid made by `quiet_table` is empty."""
    return f"{grid_id}-empty"


def quiet_table(
    table: dag.AgGrid, empty_message: str, *below: object
) -> list[html.P | html.Div]:
    """Pair a grid with the one quiet line that replaces it when it has no rows.

    Both start hidden, so neither flashes up before the rows arrive. The page
    must also call `follow_rows` for this grid, which shows one of the two.

    Args:
        table: The grid.
        empty_message: What the line says.
        *below: Pieces that only make sense with rows, such as a Delete button.

    Returns:
        The line, and the box holding the grid and the pieces below it.
    """
    # None means "no rows read yet"; an empty list means "there are none".
    table.rowData = None
    line = html.P(
        empty_message,
        id=empty_line_id(table.id),
        className=theme.MUTED_TEXT_CLASS,
        hidden=True,
    )
    holder = html.Div([table, *below], id=table_holder_id(table.id), hidden=True)
    return [line, holder]


def table_or_line(rows: list[dict] | None) -> tuple[bool, bool]:
    """Say what to hide: the table, or the line that stands in for it.

    Args:
        rows: The grid's rows, or None before they have been read.

    Returns:
        Whether the table's box is hidden, and whether the line is hidden.
    """
    if rows is None:
        return True, True
    has_rows = len(rows) > 0
    return not has_rows, has_rows


def follow_rows(grid_id: str) -> None:
    """Register the callback that swaps a grid for its quiet line and back.

    A *callback* is a function Dash runs when something on the page changes; this
    one runs each time the grid is given rows.

    Args:
        grid_id: The id of a grid placed with `quiet_table`.
    """
    dash.callback(
        dash.Output(table_holder_id(grid_id), "hidden"),
        dash.Output(empty_line_id(grid_id), "hidden"),
        dash.Input(grid_id, "rowData"),
    )(table_or_line)


def grid_height_for_rows(
    row_count: int,
    row_limit: int,
    row_height_px: int = theme.GRID_ROW_HEIGHT_PX,
    heading_rows: int = 2,
) -> str:
    """Work out a grid's CSS height so it is only as tall as its rows.

    Height = header row + filter row (if any) + the shown rows + the border. The shown
    rows are the row count, but never more than `row_limit` (past that the
    grid scrolls inside itself). With no rows, room for a message is kept.

    Args:
        row_count: How many rows the grid holds now.
        row_limit: The most rows to show before the grid scrolls inside.
        row_height_px: The height of one row.
        heading_rows: 2 for a header and a row of filter boxes, 1 for a header only.

    Returns:
        A CSS height such as "350px".

    Raises:
        ValueError: If `row_count` is negative or `row_limit` is under 1.
    """
    if row_count < 0:
        raise ValueError(f"row_count cannot be negative, got {row_count}")
    if row_limit < 1:
        raise ValueError(f"row_limit must be at least 1, got {row_limit}")

    if row_count == 0:
        shown_rows = theme.GRID_EMPTY_ROW_SPACE
    else:
        shown_rows = min(row_count, row_limit)
    height_px = (
        heading_rows * theme.GRID_HEADER_HEIGHT_PX
        + shown_rows * row_height_px
        + theme.GRID_BORDER_PX
    )
    return f"{height_px}px"


def _plain_value(value: object) -> object:
    """Turn pandas/numpy values into plain Python ones the browser can read.

    Args:
        value: One cell from a DataFrame.

    Returns:
        None for a missing value (never NaN), an `int` for a whole number,
        otherwise the value unchanged.
    """
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        # numpy numbers know how to become the matching Python number.
        return value.item()
    return value


def _money_text(amount_cents: int | None, currency: str) -> str:
    """Make the text for one money cell.

    Args:
        amount_cents: Whole cents, or None when the amount has no exchange rate.
        currency: The three-letter code to show.

    Returns:
        For example `-84.50 NZD`, or `no rate` when the amount is missing.
    """
    if amount_cents is None:
        return NO_RATE_TEXT
    return format_money(amount_cents, currency)


def frame_to_row_data(
    frame: pd.DataFrame, columns: list[dict], row_key: Callable[[dict], str]
) -> list[dict]:
    """Turn a table into the list of row dicts the grid wants.

    Args:
        frame: The query result.
        columns: The grid's column definitions (to find money columns).
        row_key: Builds each row's unique ID from the plain row dict.

    Returns:
        One dict per row with plain values, a `<field>_display` text for each
        money column (`no rate` when the amount is missing), and a `row_key`.
    """
    # Each money column remembers which row field holds its currency code.
    money_columns = []
    for column in columns:
        if column.get(MONEY_KIND_KEY) == MONEY_KIND:
            money_columns.append((column["field"], column[CURRENCY_FIELD_KEY]))

    rows = []
    for record in frame.to_dict("records"):
        row = {name: _plain_value(value) for name, value in record.items()}
        for field, currency_field in money_columns:
            row[field + DISPLAY_SUFFIX] = _money_text(row[field], row[currency_field])
        row["row_key"] = row_key(row)
        rows.append(row)
    return rows
