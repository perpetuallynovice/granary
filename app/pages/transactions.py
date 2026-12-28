"""The Transactions page: a searchable grid of effective rows.

This file only arranges pieces and holds short callbacks. Anything with real
logic lives in `app/components/` (a page file cannot be imported before the
app exists, so tests could not reach it). Every callback does the same three
things: read its inputs, call one `finance/` function, hand the result to a
display piece.

The Show choice (All, Money out, Money in) is a radio above the grid. It can
start from the address (`/transactions?show=money-in`), and every callback that
reloads the grid reads it, the same way they read the search box.
"""

import datetime
import sqlite3
from typing import Any

import dash
import dash_bootstrap_components as dbc
import pandas as pd
from dash import ctx, dcc, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import (
    break_up_view,
    bulk_callbacks,
    bulk_category_window,
    bulk_for_window,
    category_window,
    delete_window,
    deleted_view,
    drill_down,
    link_picker_view,
    page_heading,
    people_choice,
    people_names,
    refund_callbacks,
    refund_window,
    window_buttons,
)
from app.components.category_window import (
    ALSO,
    CANCEL,
    CONTENT,
    MAIN,
    MESSAGE,
    SAVE,
    USE_RULE,
    WINDOW,
)
from app.components.filter_bar import (
    CURRENCY_ID,
    END_DATE_ID,
    PERSON_ID,
    SETTINGS_ID,
    START_DATE_ID,
    YEAR_ID,
    filters_from_settings,
    year_for_dates,
)
from app.components.grid import build_grid, edited_value
from app.components.messages import (
    error_alert,
    problem_list_alert,
    saving_window,
    success_alert,
    warning_alert,
)
from app.components.transactions_grid import (
    ADDRESS_DATES_ID,
    ALL_GROUPS_VALUE,
    BREAK_UP_LINE,
    FOR_COLUMN,
    FROM_STAYS_CHOICE,
    GIFT_COLUMN,
    GRID_HOLDER_ID,
    GRID_ID,
    GROUP_ID,
    ITEM_LINE,
    MANUAL_EDIT_FIELDS,
    MONEY_IN_TOTAL_ID,
    NARROWING_BAR_ID,
    NARROWING_ID,
    NARROWING_TEXT_ID,
    NO_LOCATION_CHOICE,
    NO_TRANSACTIONS_MESSAGE,
    NOT_FROM_BROKER,
    PLACE_COLUMN,
    REFUND_LINE,
    ROW_CHANGED_MESSAGE,
    SAVE_FAILED_MESSAGE,
    SHOW_EVERYTHING_ID,
    SHOW_ID,
    chosen_money_in_kind,
    clicked_line,
    clicked_row,
    group_from_choice,
    group_options,
    integrity_message,
    money_in_line,
    reload_after_edit,
    revert_row,
    row_from_key,
    transaction_grid_columns,
    transaction_rows,
    without_person_choice,
)
from app.database import (
    open_connection,
    read_household,
)
from finance import (
    break_up,
    brokerage_marks,
    bulk_categories,
    bulk_for,
    categories,
    cost_for,
    deleted,
    deleted_list,
    extra_categories,
    gift_for,
    items,
    linking,
    manual_entries,
    map_corrections,
    people,
    places,
    queries,
    records,
    refund_links,
    refund_suggestions,
    refund_windows,
    search,
    splits,
)
from finance.break_up import BreakUpError

SEARCH_ID = "transactions-search"
CATEGORY_FIELD = "category"
CATEGORIES_PAGE = category_window.TRANSACTIONS
BULK_PAGE = bulk_category_window.TRANSACTIONS
MESSAGE_ID = "transactions-message"
INTEGRITY_ID = "transactions-integrity"
ADD_CASH_ID = "transactions-add-cash"
DELETED_LINK_ID = "transactions-deleted-link"
# The line above the list: "Also filtered by ..." with its Clear button, both
# written by the browser (`app/assets/transactions_list.js`).
ALSO_BAR_ID = "transactions-also"
ALSO_TEXT_ID = "transactions-also-text"
ALSO_CLEAR_ID = "transactions-also-clear"


def bulk_id(part: str) -> str:
    """Name one part of this page's "Change category" line or window.

    Args:
        part: One of the part names in `bulk_category_window.py`.

    Returns:
        The component ID.
    """
    return bulk_category_window.part_id(BULK_PAGE, part)


# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/transactions",
    name="Transactions",
    order=3,
    menu_tab="/transactions",
    menu_label="All",
    menu_icon="all",
)


def layout(show: str | None = None, **other_parameters: object) -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Dash Pages passes every value of the address's query string to `layout()`
    as a keyword argument: `?show=` arrives as `show`, and the rest (`kind`,
    `category`, `start` and so on, written by a click on a Dashboard chart)
    arrive in `other_parameters`. Unknown ones are simply ignored.

    Args:
        show: The `?show=` text from the address, if any.
        other_parameters: The other address values, by name.

    Returns:
        The "Showing" line, search box, the Show choice, the message area,
        and the empty grid.
    """
    # A clicked chart bar arrives as a narrowing in the address. A bad or
    # missing one gives None, and the page opens as it always did.
    household = read_household()
    narrowing = drill_down.narrowing_from_address(
        {"show": show, **other_parameters}, household
    )
    narrowing_data = None if narrowing is None else narrowing.as_store()

    # The Place and Category drop-downs offer what exists right now, and the
    # Group drop-down offers every group that has a category (plus the two
    # built-in groups when some row falls in them).
    with open_connection() as connection:
        place_names = [row["name"] for row in places.list_places(connection)]
        category_choices = categories.category_choices(connection)
        group_choices = group_options(
            categories.group_names(connection),
            queries.list_special_groups_in_use(connection),
        )
        deleted_link = _read_deleted_link(connection)
    return html.Div(
        [
            page_heading.heading(
                "Transactions",
                _heading_actions(deleted_link),
            ),
            # Both Stores hold the narrowing from the address (memory storage:
            # gone when the page closes). The second is written only here,
            # never by a callback, so it can start `restore_filter_bar`
            # once on load without making a callback loop.
            dcc.Store(id=NARROWING_ID, storage_type="memory", data=narrowing_data),
            dcc.Store(id=ADDRESS_DATES_ID, storage_type="memory", data=narrowing_data),
            page_heading.card(
                _narrowing_bar(),
                _tools(group_choices, narrowing, show),
                html.Div(id=INTEGRITY_ID),
                html.Div(id=MESSAGE_ID),
                _line_above_the_list(household),
                _list_holder(place_names, category_choices, household),
                break_up_view.build_break_up_window(category_choices, household),
                link_picker_view.build_link_window(),
                link_picker_view.build_linked_row_window(),
                refund_window.build_refund_window(),
                refund_window.build_linked_window(),
                category_window.build_window(CATEGORIES_PAGE),
                bulk_category_window.build_window(BULK_PAGE),
                bulk_for_window.build_window(household),
                delete_window.build_window(),
            ),
        ],
        className=theme.TRANSACTIONS_PAGE_CLASS,
    )


def _read_deleted_link(connection: sqlite3.Connection) -> dcc.Link | None:
    """Make the link "Deleted (3)", or nothing while nothing is deleted."""
    numbers = deleted_list.count_for_link(connection, datetime.date.today())
    return deleted_view.build_link(numbers)


def _heading_actions(deleted_link: dcc.Link | None) -> html.Div:
    """Build what stands at the right of the heading.

    Args:
        deleted_link: The link to the deleted transactions, if there are any.

    Returns:
        The link, in a holder that a callback fills again, and "Add cash entry".
    """
    return html.Div(
        [
            html.Div(deleted_link, id=DELETED_LINK_ID),
            window_buttons.quiet_button(
                "Add cash entry", ADD_CASH_ID, href="/cash-entry"
            ),
        ],
        className=theme.HEADING_ACTIONS_CLASS,
    )


def _narrowing_bar() -> html.Div:
    """Build the "Showing: ..." bar, shown only while a chart click narrows."""
    return html.Div(
        [
            html.Span(id=NARROWING_TEXT_ID),
            dbc.Button(
                drill_down.SHOW_EVERYTHING_LABEL,
                id=SHOW_EVERYTHING_ID,
                size="sm",
                outline=True,
                color=theme.SECONDARY_BUTTON_COLOR,
            ),
        ],
        id=NARROWING_BAR_ID,
        hidden=True,
        className=theme.NARROWING_BAR_CLASS,
    )


def _tools(
    group_choices: list[dict],
    narrowing: drill_down.Narrowing | None,
    show: str | None,
) -> html.Div:
    """Build the search box, the group filter and the money choice, on one line.

    Args:
        group_choices: The Group drop-down's options.
        narrowing: What a clicked chart narrowed the list to, or None.
        show: The `?show=` text from the address.

    Returns:
        The line.
    """
    return html.Div(
        [
            dbc.Input(
                id=SEARCH_ID,
                debounce=True,
                placeholder="Search description, category, notes",
            ),
            dbc.Select(id=GROUP_ID, options=group_choices, value=ALL_GROUPS_VALUE),
            dbc.RadioItems(
                id=SHOW_ID,
                options=drill_down.show_options(locked=narrowing is not None),
                value=drill_down.show_for(narrowing, show),
                inline=True,
            ),
        ],
        className=theme.TRANSACTIONS_TOOLS_CLASS,
    )


def _line_above_the_list(household: people.Household) -> html.Div:
    """Build the line that holds the ticked rows, the Undo message or the total.

    "Also filtered by ..." comes after whichever of them shows.

    It keeps one height, so the list never jumps.

    Args:
        household: The people. Alone, nobody needs "Change who it is for".
    """
    return html.Div(
        [
            *bulk_category_window.build_line_parts(
                BULK_PAGE,
                [
                    bulk_for_window.build_open_button(household),
                    delete_window.build_ticked_button(),
                ],
            ),
            html.Div(id=MONEY_IN_TOTAL_ID),
            html.Div(
                [
                    html.Span(id=ALSO_TEXT_ID),
                    dbc.Button(
                        "Clear",
                        id=ALSO_CLEAR_ID,
                        color=theme.LINK_BUTTON_COLOR,
                        size="sm",
                    ),
                ],
                id=ALSO_BAR_ID,
                hidden=True,
            ),
        ],
        className=theme.TRANSACTIONS_LINE_CLASS,
    )


def _list_holder(
    place_names: list[str], category_choices: list[str], household: people.Household
) -> html.Div:
    """Build the list, in a holder that can be hidden.

    Hiding (not rebuilding) the grid when Money in has no rows lets the plain
    message show alone.

    Args:
        place_names: Every place, for the Place drop-downs.
        category_choices: Every category, for the Category drop-down.
        household: The people, for "Paid by" and "Funded by".

    Returns:
        The holder with the grid in it.
    """
    # Each entry names browser code (in `app/assets/transactions_list.js`) to run
    # when the grid does that thing.
    listeners = {
        "gridSizeChanged": ["fitColumns(params)"],
        "cellEditingStopped": ["afterEditing(params)"],
        "filterChanged": ["afterFilter(params)"],
        "sortChanged": ["afterSort(params)"],
        "rowDataUpdated": ["afterRows(params)"],
    }
    return html.Div(
        build_grid(
            GRID_ID,
            transaction_grid_columns(
                place_names,
                category_choices,
                household.person_ids,
                people.can_compare_people(household),
            ),
            without_person_choice(NO_TRANSACTIONS_MESSAGE, household),
            row_class_rules={theme.NOT_COUNTED_ROW_CLASS: "params.data.income_note"},
            tick_all=True,
            can_tick=NOT_FROM_BROKER,
            height=theme.LINE_LIST_HEIGHT,
            row_height="openRowHeight(params)",
            fixed_columns=True,
            heading_filters=True,
            listeners=listeners,
            context=people_names.grid_context(household),
        ),
        id=GRID_HOLDER_ID,
    )


# The columns that fit are chosen once more when the rows arrive.
dash.clientside_callback(
    dash.ClientsideFunction("transactionsList", "fitWhenRowsArrive"),
    dash.Input(GRID_ID, "rowData"),
)


def _read_grid_rows(
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> list[dict]:
    """Read the grid rows for the chosen dates, person, search text, and group.

    Args:
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        The grid rows.
    """
    household = read_household()
    target = drill_down.active_target(narrowing, settings, household)
    filters = filters_from_settings(
        settings,
        household,
        search_text,
        show,
        target,
        category_group=group_from_choice(category_group),
        refunds=drill_down.active_refunds(narrowing, settings, household),
    )
    with open_connection() as connection:
        frame = queries.get_transactions(connection, filters)
        shown = frame.to_dict("records")
        likely = refund_suggestions.find_for_rows(connection, shown)
        for_states = cost_for.read_states(connection, shown)
        gifts = gift_for.read_states(connection, shown)
        held_back = brokerage_marks.read_marks(connection).held_back
    return transaction_rows(
        frame, household, show, likely, for_states, gifts, held_back
    )


@dash.callback(
    dash.Output(GRID_ID, "rowData"),
    dash.Output(INTEGRITY_ID, "children"),
    dash.Input(SETTINGS_ID, "data"),
    dash.Input(SEARCH_ID, "value"),
    dash.Input(SHOW_ID, "value"),
    dash.Input(NARROWING_ID, "data"),
    dash.Input(GROUP_ID, "value"),
)
def show_transactions(
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Fill the grid, and warn if any split receipt does not add up.

    Args:
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        The grid rows, and the integrity warning (empty when all is well).
    """
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    with open_connection() as connection:
        mismatches = splits.find_split_mismatches(connection)
    message = integrity_message(len(mismatches))
    return rows, warning_alert(message) if message else None


@dash.callback(
    dash.Output(MONEY_IN_TOTAL_ID, "children"),
    dash.Output(GRID_HOLDER_ID, "hidden"),
    dash.Input(GRID_ID, "rowData"),
    dash.Input(GRID_ID, "rowTransaction"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
)
def show_total_line(
    _row_data: list[dict] | None,
    _row_transaction: dict | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple[str, bool]:
    """Write the total line above the grid: spending, net, income, or nothing.

    A spending total appears when a spending bar, a People point or a spend
    bubble was clicked, a net total when a "with income" bubble was clicked,
    an income total when an income bar was clicked or Show is Money in, and
    no total otherwise.

    This runs whenever the grid's rows change: a full reload (`rowData`) or a
    single-row save (`rowTransaction`). It listens to `rowTransaction` because
    Dash runs it only after the save callback has finished, so it never reads
    the old "In as" value. (The second run, when the grid clears
    `rowTransaction` again, changes nothing.) The rows themselves are not
    used; the total is read fresh from the database.

    Args:
        _row_data: The grid's rows (only the change matters).
        _row_transaction: The grid's last row update (only the change matters).
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice.
        narrowing: The narrowing Store's data.
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        The total line (empty when there is no total), and whether to hide
        the grid (True when the list has no rows to show).
    """
    household = read_household()
    target = drill_down.active_target(narrowing, settings, household)
    kind = drill_down.total_kind(show, target)
    if kind == drill_down.TOTAL_NONE:
        return "", False

    filters = filters_from_settings(
        settings,
        household,
        search_text,
        show,
        target,
        category_group=group_from_choice(category_group),
        refunds=drill_down.active_refunds(narrowing, settings, household),
    )
    has_search = bool(search_text)

    # One connection, one total: spending (a bar, a People point, a spend
    # bubble), net (a bubble in the "with income" view), or Money in.
    with open_connection() as connection:
        if kind == drill_down.TOTAL_SPENDING:
            spending = queries.get_spending_summary(connection, filters)
            line = drill_down.spending_line(spending, has_search, household, target)
            return line, spending.rows == 0
        if kind == drill_down.TOTAL_NET:
            net = queries.get_net_summary(connection, filters)
            return drill_down.net_line(net, has_search, household), net.rows == 0
        money_in = queries.get_money_in_summary(connection, filters)

    if target is not None:
        line = drill_down.narrowed_money_in_line(money_in, has_search, household)
    else:
        line = money_in_line(money_in, has_search)
    return line, money_in.money_in_rows == 0


@dash.callback(
    dash.Output(NARROWING_BAR_ID, "hidden"),
    dash.Output(NARROWING_TEXT_ID, "children"),
    dash.Input(NARROWING_ID, "data"),
    dash.Input(SETTINGS_ID, "data"),
)
def show_narrowing_bar(narrowing: dict | None, settings: dict) -> tuple[bool, str]:
    """Show the "Showing: ..." line while a narrowing applies.

    The line is written from the Store alone, except for a Map bubble: its
    place's current name is read from the database (one connection).

    Args:
        narrowing: The narrowing Store's data.
        settings: The filter Store's data (the line hides when the dates no
            longer match the narrowing's).

    Returns:
        Whether to hide the bar, and its text (empty when hidden).
    """
    household = read_household()
    target = drill_down.active_target(narrowing, settings, household)
    if target is None:
        return True, ""

    # Only a Map bubble names a place, and the place's CURRENT name is read now
    # (a rename shows at once; a deleted place says so). Every other target is
    # written from the Store alone, with no database.
    place_name = None
    if target.place_id is not None:
        with open_connection() as connection:
            place_name = queries.get_place_name(connection, target.place_id)
    return False, drill_down.describe_narrowing(
        drill_down.Narrowing.from_store(narrowing, household), household, place_name
    )


@dash.callback(
    dash.Output(NARROWING_ID, "data"),
    dash.Output(SHOW_ID, "value"),
    dash.Output(SHOW_ID, "options"),
    dash.Input(SHOW_EVERYTHING_ID, "n_clicks"),
    dash.Input(SETTINGS_ID, "data"),
    dash.State(NARROWING_ID, "data"),
    prevent_initial_call=True,
)
def clear_narrowing(
    _clicks: int | None, settings: dict, narrowing: dict | None
) -> tuple:
    """Clear the narrowing: "Show everything" was pressed or the dates changed.

    A change of person or currency keeps the narrowing (the list and total
    follow it). The search box is left alone. No database is read.

    Args:
        _clicks: The button's click count (only that it was the trigger matters).
        settings: The filter Store's data.
        narrowing: The narrowing Store's data.

    Returns:
        No narrowing, Show back on All, and the Show options unlocked.
    """
    pressed = ctx.triggered_id == SHOW_EVERYTHING_ID
    if not pressed and not drill_down.narrowing_after_settings_change(
        narrowing, settings, read_household()
    ):
        raise PreventUpdate
    if narrowing is None:
        raise PreventUpdate
    return None, queries.SHOW_ALL, drill_down.show_options(locked=False)


@dash.callback(
    # The filter bar's own callbacks also write these.
    dash.Output(YEAR_ID, "value", allow_duplicate=True),
    dash.Output(START_DATE_ID, "value", allow_duplicate=True),
    dash.Output(END_DATE_ID, "value", allow_duplicate=True),
    dash.Output(PERSON_ID, "value", allow_duplicate=True),
    dash.Output(CURRENCY_ID, "value", allow_duplicate=True),
    dash.Output(SETTINGS_ID, "data", allow_duplicate=True),
    dash.Input(ADDRESS_DATES_ID, "data"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call="initial_duplicate",
)
def restore_filter_bar(address_narrowing: dict | None, settings: dict) -> tuple:
    """Put the filter bar on the dates, person and currency of a narrowed address.

    A link from a chart, a reload or the Back button can open a narrowed address while
    the bar shows something else. The boxes and the Store are written together, so they
    can never disagree. This callback listens to a Store only the layout writes, never
    to `NARROWING_ID`, so clearing the narrowing can never trigger it (no loop).

    Args:
        address_narrowing: The narrowing read from the address, or None.
        settings: The filter Store's data (what the bar shows now).

    Returns:
        The year, both dates, the person, the currency, and the new settings.

    Raises:
        PreventUpdate: If the bar is right already.
    """
    wanted = drill_down.bar_to_restore(address_narrowing, settings, read_household())
    if wanted is None:
        raise PreventUpdate
    start, end = wanted["start_date"], wanted["end_date"]
    year = year_for_dates(
        datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
    )
    return year, start, end, wanted["person"], wanted["currency"], wanted


# A clientside callback runs in the browser. This one removes the narrowing
# from the address once it is cleared, so a reload stays unnarrowed (see
# `app/assets/drill_down.js`). It has no Output: it only edits the address.
dash.clientside_callback(
    dash.ClientsideFunction("drillDown", "forgetNarrowedAddress"),
    dash.Input(NARROWING_ID, "data"),
    prevent_initial_call=True,
)


def _save_place(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    place_name: str | None,
) -> None:
    """Save a row's place correction from the name chosen in the drop-down.

    Args:
        connection: An open connection.
        transaction_id: The edited row.
        split_id: The edited piece, or None for a whole row.
        place_name: The chosen name. `From your stays` (or nothing) clears the
            correction, so the row goes back to the place its date gives it.
            `No location` keeps the row off the Map and leaves its place alone.

    Raises:
        MapCorrectionError: If no place has that name any more.
    """
    if place_name == NO_LOCATION_CHOICE:
        map_corrections.set_no_location(connection, transaction_id, split_id)
        return

    # The drop-down gives a name, and the database needs an id.
    place_id = None
    if place_name and place_name != FROM_STAYS_CHOICE:
        place_id = places.find_place_id(connection, place_name)
        if place_id is None:
            raise map_corrections.MapCorrectionError("That place does not exist.")
    map_corrections.set_place(connection, transaction_id, split_id, place_id)


def _save_field(
    connection: sqlite3.Connection, data: dict, field: str, value: Any
) -> None:
    """Save one edited cell with the finance function that owns its field.

    Place goes to `map_corrections`; whom it is for to `cost_for`; whom it was a gift
    for to `gift_for`; a manual row's
    date, amount, and description to `manual_entries`; everything else to
    `records.save_correction`.

    Args:
        connection: An open connection.
        data: The edited row's data (has `transaction_id` and `split_id`).
        field: The edited column's field name.
        value: The new cell value.

    Raises:
        MapCorrectionError: If a place name no longer exists, or the Map
            correction is refused.
        CostForError: If nobody is ticked, or the row is no cost any more.
        GiftError: If the row is no income any more.
    """
    transaction_id, split_id = data["transaction_id"], data["split_id"]
    if field in MANUAL_EDIT_FIELDS:
        manual_entries.edit_manual_row(
            connection, transaction_id, MANUAL_EDIT_FIELDS[field], value
        )
    elif field == PLACE_COLUMN:
        _save_place(connection, transaction_id, split_id, value)
    elif field == FOR_COLUMN:
        chosen = people_names.for_people(value)
        cost_for.set_for(connection, (transaction_id, split_id), chosen)
    elif field == GIFT_COLUMN and value == people_names.OWN_GIFT:
        gift_for.set_own_gift(connection, transaction_id)
    elif field == GIFT_COLUMN:
        chosen = people_names.for_people(value)
        gift_for.set_gift(connection, transaction_id, chosen)
    else:
        records.save_correction(connection, transaction_id, split_id, field, value)


def _save_one_change(
    change: dict, reporting_currency: str, show: str, refunds: str
) -> tuple[dict, dbc.Alert | None]:
    """Save one edited cell and return the row to show, plus any message.

    Args:
        change: One entry of the grid's `cellValueChanged` list.
        reporting_currency: The chosen reporting currency, so the row shown
            after the save keeps its converted amount.
        show: The Show choice, so the row's "not counted as income" note
            follows an "In as" change at once.
        refunds: The refund choice of the list, so a linked refund keeps the category
            it is listed under.

    Returns:
        The row for the grid (the stored row after a good save, the old row
        after a failure) and an error alert, or None when all went well.
    """
    data = change["data"]
    field = change["colId"]
    # "+ add another" is a command, not a category: the cell goes back to what it was
    # and `open_category_window` opens the window.
    if category_window.is_add_another(change, CATEGORY_FIELD):
        return revert_row(change), None
    new_value = edited_value(change)
    if field == "money_in_kind":
        new_value = chosen_money_in_kind(new_value)
    try:
        with open_connection() as connection:
            _save_field(connection, data, field, new_value)
            frame = queries.get_effective_row(
                connection,
                data["transaction_id"],
                data["split_id"],
                reporting_currency,
                refunds,
            )
            shown = frame.to_dict("records")
            likely = refund_suggestions.find_for_rows(connection, shown)
            for_states = cost_for.read_states(connection, shown)
            gifts = gift_for.read_states(connection, shown)
            held_back = brokerage_marks.read_marks(connection).held_back
    except (
        cost_for.CostForError,
        gift_for.GiftError,
        records.PairedRowError,
        records.LinkedRefundError,
        manual_entries.ManualEditError,
        map_corrections.MapCorrectionError,
    ) as error:
        # This message holds no bank data, so it is shown as it is.
        return revert_row(change), error_alert(str(error))
    # Since Python 3.14 a list of error types needs no brackets (ruff removes them).
    except sqlite3.Error, ValueError:
        return revert_row(change), error_alert(SAVE_FAILED_MESSAGE.format(field=field))

    # The row no longer exists as shown (for example it was split meanwhile).
    if frame.empty:
        return revert_row(change), error_alert(ROW_CHANGED_MESSAGE)
    row = transaction_rows(
        frame, read_household(), show, likely, for_states, gifts, held_back
    )[0]
    # Only the list behind a "Who paid" dot knows that a row was money sent or
    # received, so reading the one row again keeps the words it had.
    row["paid_words"] = data.get("paid_words", "")
    return row, None


@dash.callback(
    dash.Output(GRID_ID, "rowTransaction"),
    dash.Output(MESSAGE_ID, "children"),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    # cellValueChanged is a LIST: one entry per edited cell.
    dash.Input(GRID_ID, "cellValueChanged"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def save_cell_edit(
    changes: list[dict] | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Save each edited cell and send the stored rows back to the grid.

    Args:
        changes: The grid's list of cell changes.
        settings: The filter Store's data (for the reporting currency).
        search_text: What is typed in the search box (for a full re-read).
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        A row update for the grid, the error messages (an empty list clears
        older messages after a good save), and all the grid rows when a date
        or amount was fixed (otherwise nothing).
    """
    if not changes:
        return dash.no_update, dash.no_update, dash.no_update

    rows = []
    messages = []
    reload_grid = False
    household = read_household()
    narrowed = drill_down.active_target(narrowing, settings, household) is not None
    refunds = drill_down.active_refunds(narrowing, settings, household)
    for change in changes:
        row, message = _save_one_change(change, settings["currency"], show, refunds)
        rows.append(row)
        if message is not None:
            messages.append(message)
        elif reload_after_edit(change["colId"], show, narrowed) or row.get(
            "refund_count"
        ):
            # A refunded purchase takes its refunds along, so their rows change too.
            reload_grid = True

    all_rows = dash.no_update
    if reload_grid:
        all_rows = _read_grid_rows(
            settings, search_text, show, narrowing, category_group
        )
    return {"update": rows}, messages, all_rows


# ---------------------------------------------------------------------------
# The Categories window (several categories for one row)
# ---------------------------------------------------------------------------


@dash.callback(
    dash.Output(category_window.part_id(CATEGORIES_PAGE, WINDOW), "is_open"),
    dash.Output(category_window.part_id(CATEGORIES_PAGE, CONTENT), "children"),
    dash.Input(GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def open_category_window(changes: list[dict] | None) -> tuple:
    """Open the window when "+ add another" was chosen in a Category cell.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        True, and the window's content for that row.

    Raises:
        PreventUpdate: If another cell was edited, or the row is gone.
    """
    data = category_window.asked_row(changes, CATEGORY_FIELD)
    if data is None:
        raise PreventUpdate
    row = row_from_key(data["row_key"])
    try:
        with open_connection() as connection:
            content = category_window.row_content(CATEGORIES_PAGE, connection, *row)
    except extra_categories.ExtraCategoryError:
        raise PreventUpdate from None
    return True, content


@dash.callback(
    dash.Output(
        category_window.part_id(CATEGORIES_PAGE, WINDOW),
        "is_open",
        allow_duplicate=True,
    ),
    dash.Output(category_window.part_id(CATEGORIES_PAGE, MESSAGE), "children"),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(category_window.part_id(CATEGORIES_PAGE, SAVE), "n_clicks"),
    dash.Input(category_window.part_id(CATEGORIES_PAGE, USE_RULE), "n_clicks"),
    dash.State(GRID_ID, "cellValueChanged"),
    dash.State(category_window.part_id(CATEGORIES_PAGE, MAIN), "value"),
    dash.State(category_window.part_id(CATEGORIES_PAGE, ALSO), "value"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def save_category_window(
    save_clicks: int | None,
    rule_clicks: int | None,
    changes: list[dict] | None,
    primary: str | None,
    extras: list[str] | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Save the window ("Save" or "Use the rule's again"), then reload the list.

    Args:
        save_clicks: Click count of Save.
        rule_clicks: Click count of "Use the rule's again".
        changes: The cell change that opened the window; it names the row.
        primary: The chosen main category.
        extras: The chosen extras.
        settings: The filter Store's data (for the re-read, as are the rest).
        search_text: What is typed in the search box.
        show: The Show choice.
        narrowing: The narrowing Store's data.
        category_group: The Group drop-down's choice.

    Returns:
        Whether the window stays open, its message, and the grid's rows.

    Raises:
        PreventUpdate: If the buttons were only just drawn and nobody clicked.
    """
    data = category_window.asked_row(changes, CATEGORY_FIELD)
    if data is None or not (save_clicks or rule_clicks):
        raise PreventUpdate
    row = row_from_key(data["row_key"])
    with open_connection() as connection:
        if ctx.triggered_id == category_window.part_id(CATEGORIES_PAGE, USE_RULE):
            problem = category_window.use_rule_again(connection, row)
        else:
            problem = category_window.save_row(
                connection, row, primary, extras, keep_primary=True
            )
    if problem is not None:
        return True, error_alert(problem), dash.no_update
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    return False, None, rows


@dash.callback(
    dash.Output(
        category_window.part_id(CATEGORIES_PAGE, WINDOW),
        "is_open",
        allow_duplicate=True,
    ),
    dash.Input(category_window.part_id(CATEGORIES_PAGE, CANCEL), "n_clicks"),
    prevent_initial_call=True,
)
def cancel_category_window(n_clicks: int | None) -> bool:
    """Close the Categories window; nothing is stored.

    Args:
        n_clicks: Click count of Cancel.

    Returns:
        False, which closes the window.

    Raises:
        PreventUpdate: If the button was only just drawn.
    """
    if not n_clicks:
        raise PreventUpdate
    return False


# ---------------------------------------------------------------------------
# The Break Up window
# ---------------------------------------------------------------------------

# A click on a line of an opened row arrives here (`clicked_line`).
CELL_CLICKED = "cellRendererData"
LINES_ROWS = "virtualRowData"


def _clicked_receipt(click: dict | None) -> tuple[int, str]:
    """Read the bank's amount of the receipt the window is open on.

    Args:
        click: The Transactions grid's `cellRendererData` value.

    Returns:
        `(amount in cents, currency)`.

    Raises:
        PreventUpdate: If no row was clicked (nothing to do).
    """
    row = clicked_row(click)
    if row is None:
        raise PreventUpdate
    with open_connection() as connection:
        return break_up.receipt_amount(connection, row[0])


@dash.callback(
    dash.Output(break_up_view.WINDOW_ID, "is_open"),
    dash.Output(break_up_view.HEADER_ID, "children"),
    dash.Output(break_up_view.LINES_ID, "rowData"),
    dash.Output(break_up_view.OPENED_VERSION_ID, "value"),
    dash.Output(break_up_view.HISTORY_ID, "children"),
    dash.Output(break_up_view.UNDO_ID, "className"),
    dash.Output(break_up_view.PROBLEMS_ID, "children"),
    dash.Output(break_up_view.REMAINING_ID, "children"),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(GRID_ID, CELL_CLICKED),
    prevent_initial_call=True,
)
def open_break_up(click: dict | None) -> tuple:
    """Open the Break Up window on the clicked row, or say why it will not open.

    Args:
        click: The grid's last cell click.

    Returns:
        Everything the window shows, or only a page message when the row
        cannot be broken up.
    """
    row = clicked_line(click, BREAK_UP_LINE)
    if row is None:
        raise PreventUpdate

    with open_connection() as connection:
        window = break_up.open_break_up(connection, row[0])
        household = people.read_household(connection)
    if window.refusal is not None:
        return (False, *[dash.no_update] * 7, error_alert(window.refusal))

    lines = list(window.lines)
    remaining = break_up.remaining_cents(window.amount_cents, lines)
    undo_class = "" if window.is_split else break_up_view.HIDDEN_CLASS
    return (
        True,
        break_up_view.header_children(window),
        break_up_view.rows_from_lines(lines),
        window.opened_version,
        break_up_view.history_children(list(window.history), lines, household),
        undo_class,
        None,
        break_up_view.remaining_text(remaining, window.currency),
        None,
    )


@dash.callback(
    dash.Output(break_up_view.REMAINING_ID, "children", allow_duplicate=True),
    dash.Input(break_up_view.LINES_ID, "cellValueChanged"),
    dash.State(break_up_view.LINES_ID, LINES_ROWS),
    dash.State(GRID_ID, CELL_CLICKED),
    prevent_initial_call=True,
)
def update_remaining(
    _changes: list[dict] | None, rows: list[dict] | None, click: dict | None
) -> str:
    """Show how much of the receipt the typed lines have not covered yet.

    Args:
        _changes: The grid's list of edited cells (only its change matters).
        rows: The lines grid's rows as they are now.
        click: The Transactions grid's last cell click (names the receipt).

    Returns:
        The "Remaining: ..." text.
    """
    amount_cents, currency = _clicked_receipt(click)
    lines = break_up_view.lines_from_rows(rows)
    remaining = break_up.remaining_cents(amount_cents, lines)
    return break_up_view.remaining_text(remaining, currency)


@dash.callback(
    dash.Output(break_up_view.LINES_ID, "rowData", allow_duplicate=True),
    dash.Input(break_up_view.ADD_LINE_ID, "n_clicks"),
    dash.State(break_up_view.LINES_ID, LINES_ROWS),
    prevent_initial_call=True,
)
def add_line(_clicks: int, rows: list[dict] | None) -> list[dict]:
    """Add an empty line at the end of the lines grid.

    Args:
        _clicks: The button's click count (only its change matters).
        rows: The lines grid's rows as they are now.

    Returns:
        The rows plus one empty row.
    """
    lines = break_up_view.lines_from_rows(rows)
    lines.append(break_up.SplitLine(amount_text=""))
    return break_up_view.rows_from_lines(lines)


@dash.callback(
    dash.Output(break_up_view.LINES_ID, "rowData", allow_duplicate=True),
    dash.Input(break_up_view.REMOVE_LINE_ID, "n_clicks"),
    dash.State(break_up_view.LINES_ID, LINES_ROWS),
    dash.State(break_up_view.LINES_ID, "selectedRows"),
    prevent_initial_call=True,
)
def remove_line(
    _clicks: int, rows: list[dict] | None, selected: list[dict] | None
) -> list[dict]:
    """Remove the selected line from the lines grid.

    Args:
        _clicks: The button's click count (only its change matters).
        rows: The lines grid's rows as they are now.
        selected: The selected row (the grid allows one).

    Returns:
        The rows without the selected one (all rows if none is selected).
    """
    if not selected:
        raise PreventUpdate
    selected_keys = {row["row_key"] for row in selected}
    kept = [row for row in rows or [] if row["row_key"] not in selected_keys]
    return break_up_view.rows_from_lines(break_up_view.lines_from_rows(kept))


@dash.callback(
    dash.Output(break_up_view.LINES_ID, "rowData", allow_duplicate=True),
    dash.Output(break_up_view.PROBLEMS_ID, "children", allow_duplicate=True),
    dash.Input(break_up_view.EVENLY_BUTTON_ID, "n_clicks"),
    dash.State(break_up_view.EVENLY_COUNT_ID, "value"),
    dash.State(break_up_view.LINES_ID, LINES_ROWS),
    dash.State(GRID_ID, CELL_CLICKED),
    prevent_initial_call=True,
)
def split_evenly(
    _clicks: int, parts: int | None, rows: list[dict] | None, click: dict | None
) -> tuple:
    """Replace the lines with an even split of the receipt.

    Args:
        _clicks: The button's click count (only its change matters).
        parts: How many lines to make.
        rows: The lines grid's rows as they are now.
        click: The Transactions grid's last cell click (names the receipt).

    Returns:
        The new rows and an empty message, or no rows and the refusal.
    """
    amount_cents, _currency = _clicked_receipt(click)
    lines = break_up_view.lines_from_rows(rows)
    try:
        new_lines = break_up.lines_split_evenly(amount_cents, lines, int(parts or 0))
    except BreakUpError as error:
        return dash.no_update, error_alert(str(error))
    return break_up_view.rows_from_lines(new_lines), None


@dash.callback(
    dash.Output(break_up_view.LINES_ID, "rowData", allow_duplicate=True),
    dash.Output(break_up_view.PROBLEMS_ID, "children", allow_duplicate=True),
    dash.Input(break_up_view.SHARED_BUTTON_ID, "n_clicks"),
    dash.State(break_up_view.SHARED_AMOUNT_ID, "value"),
    dash.State(break_up_view.LINES_ID, LINES_ROWS),
    prevent_initial_call=True,
)
def spread_shared_cost(
    _clicks: int, shared_text: str | None, rows: list[dict] | None
) -> tuple:
    """Spread a shared cost (such as tax) over the lines in proportion.

    Args:
        _clicks: The button's click count (only its change matters).
        shared_text: The shared amount as typed.
        rows: The lines grid's rows as they are now.

    Returns:
        The new rows and an empty message, or no rows and the refusal.
    """
    lines = break_up_view.lines_from_rows(rows)
    try:
        new_lines = break_up.lines_with_shared_cost(lines, shared_text or "")
    except BreakUpError as error:
        return dash.no_update, error_alert(str(error))
    return break_up_view.rows_from_lines(new_lines), None


def _finish_break_up(
    problems: list[str],
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Build the answer to a finished Save or Undo.

    Args:
        problems: From `break_up.save_break_up` or `undo_break_up`.
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        The window's open state, its message, and the grid rows. A refusal
        keeps the window open and leaves the grid alone.
    """
    if problems:
        return True, problem_list_alert(problems), dash.no_update
    return (
        False,
        None,
        _read_grid_rows(settings, search_text, show, narrowing, category_group),
    )


@dash.callback(
    dash.Output(break_up_view.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(break_up_view.PROBLEMS_ID, "children", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(break_up_view.SAVE_ID, "n_clicks"),
    dash.State(break_up_view.LINES_ID, LINES_ROWS),
    dash.State(break_up_view.OPENED_VERSION_ID, "value"),
    dash.State(GRID_ID, CELL_CLICKED),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def save_break_up(
    _clicks: int,
    rows: list[dict] | None,
    opened_version: int | None,
    click: dict | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Save the typed lines as the receipt's pieces.

    Args:
        _clicks: The button's click count (only its change matters).
        rows: The lines grid's rows as they are now.
        opened_version: The history version the window opened on.
        click: The Transactions grid's last cell click (names the receipt).
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        See `_finish_break_up`.
    """
    row = clicked_row(click)
    if row is None:
        raise PreventUpdate
    lines = break_up_view.lines_from_rows(rows)
    with open_connection() as connection:
        problems = break_up.save_break_up(
            connection, row[0], lines, opened_version or 0
        )
    return _finish_break_up(
        problems, settings, search_text, show, narrowing, category_group
    )


@dash.callback(
    dash.Output(break_up_view.UNDO_CONFIRM_ID, "is_open"),
    dash.Input(break_up_view.UNDO_ID, "n_clicks"),
    dash.Input(break_up_view.UNDO_NO_ID, "n_clicks"),
    dash.Input(break_up_view.WINDOW_ID, "is_open"),
    prevent_initial_call=True,
)
def toggle_undo_question(_undo: int, _keep: int, _window_open: bool) -> bool:
    """Show "Put the single row back?" only after "Undo break up" is clicked.

    Opening or closing the window, or choosing "No, keep it", hides it again.

    Args:
        _undo: Click count of "Undo break up".
        _keep: Click count of "No, keep it".
        _window_open: Whether the window is open.

    Returns:
        True to show the question.
    """
    return ctx.triggered_id == break_up_view.UNDO_ID


@dash.callback(
    dash.Output(break_up_view.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(break_up_view.PROBLEMS_ID, "children", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(break_up_view.UNDO_YES_ID, "n_clicks"),
    dash.State(break_up_view.OPENED_VERSION_ID, "value"),
    dash.State(GRID_ID, CELL_CLICKED),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def undo_break_up(
    _clicks: int,
    opened_version: int | None,
    click: dict | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Remove the receipt's pieces after the question was answered "Yes".

    Args:
        _clicks: The button's click count (only its change matters).
        opened_version: The history version the window opened on.
        click: The Transactions grid's last cell click (names the receipt).
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        See `_finish_break_up`.
    """
    row = clicked_row(click)
    if row is None:
        raise PreventUpdate
    with open_connection() as connection:
        problems = break_up.undo_break_up(connection, row[0], opened_version or 0)
    return _finish_break_up(
        problems, settings, search_text, show, narrowing, category_group
    )


@dash.callback(
    dash.Output(break_up_view.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Input(break_up_view.CANCEL_ID, "n_clicks"),
    prevent_initial_call=True,
)
def close_break_up(_clicks: int) -> bool:
    """Close the window without saving.

    Args:
        _clicks: The button's click count (only its change matters).

    Returns:
        False, which closes the window.
    """
    return False


# ---------------------------------------------------------------------------
# The link windows
# ---------------------------------------------------------------------------

SELECT_SOMETHING_MESSAGE = "Select a result first."


def _source_row(click: dict | None) -> tuple[int, int | None]:
    """Read which row or piece the link windows are working on.

    Args:
        click: The Transactions grid's last cell click.

    Returns:
        `(transaction_id, split_id)`.

    Raises:
        PreventUpdate: If no row was clicked.
    """
    row = clicked_row(click)
    if row is None:
        raise PreventUpdate
    return row


def _search_rows(transaction_id: int, split_id: int | None, text: str | None) -> list:
    """Run a picker search and turn the results into grid rows.

    Args:
        transaction_id: The source row.
        split_id: The source piece, or None.
        text: What is typed in the search box.

    Returns:
        The results grid's rows.
    """
    source = linking.source_target(transaction_id, split_id)
    with open_connection() as connection:
        frame = search.search_link_candidates(connection, source, text or "")
    return link_picker_view.result_rows(frame)


@dash.callback(
    dash.Output(link_picker_view.WINDOW_ID, "is_open"),
    dash.Output(link_picker_view.TITLE_ID, "children"),
    dash.Output(link_picker_view.SOURCE_ID, "children"),
    dash.Output(link_picker_view.RESULTS_ID, "rowData"),
    dash.Output(link_picker_view.SEARCH_ID, "value"),
    dash.Output(link_picker_view.PLAN_ID, "children"),
    dash.Output(link_picker_view.MESSAGE_ID, "children"),
    dash.Output(link_picker_view.LINKED_WINDOW_ID, "is_open"),
    dash.Output(link_picker_view.LINKED_TITLE_ID, "children"),
    dash.Output(link_picker_view.LINKED_ROLE_ROW_ID, "className"),
    dash.Output(link_picker_view.LINKED_ROLE_ID, "value"),
    dash.Output(link_picker_view.REFUND_INSTEAD_ID, "className"),
    dash.Input(GRID_ID, CELL_CLICKED),
    dash.Input(link_picker_view.LINKED_RELINK_ID, "n_clicks"),
    dash.Input(refund_window.SOLD_ID, "n_clicks"),
    dash.Input(refund_window.LINKED_INCOME_ID, "n_clicks"),
    prevent_initial_call=True,
)
def open_link_window(
    click: dict | None, _relink: int | None, _sold: int | None, _income: int | None
) -> tuple:
    """Open the picker on an unlinked row, or the linked-row window on a linked one.

    "Link to another row..." in the linked-row window opens the picker for the
    same row, and so do "I sold something instead" and "Link to Income instead" in the
    refund windows. A click on the "Refund" line opens nothing here: see
    `open_refund_window`.

    Args:
        click: The grid's last cell click.
        _relink: Click count of "Link to another row..." (only a change matters).
        _sold: Click count of "I sold something instead".
        _income: Click count of "Link to Income instead".

    Returns:
        Everything both windows show.
    """
    relink = ctx.triggered_id != GRID_ID
    row = clicked_row(click) if relink else clicked_line(click, ITEM_LINE)
    if row is None:
        raise PreventUpdate

    with open_connection() as connection:
        frame = queries.get_effective_row(connection, row[0], row[1])
    if frame.empty:
        raise PreventUpdate
    effective = frame.iloc[0].to_dict()
    # A linked refund takes its item from its purchase (the list may be old).
    if not relink and not pd.isna(effective["refund_link_id"]):
        raise PreventUpdate
    nothing = dash.no_update

    if (
        effective["item_id"] is not None
        and not pd.isna(effective["item_id"])
        and not relink
    ):
        money_out = effective["amount_cents"] < 0
        return (
            False, nothing, nothing, nothing, nothing, nothing, nothing,
            True,
            f"Linked to {effective['item_name']}",
            "mb-3" if money_out else link_picker_view.HIDDEN_CLASS,
            effective["item_role"] if money_out else None,
            nothing,
        )  # fmt: skip

    title = "Link to Purchase" if effective["amount_cents"] > 0 else "Link to Income"
    return (
        True,
        title,
        link_picker_view.source_text(effective),
        _search_rows(row[0], row[1], ""),
        "",
        None,
        None,
        False,
        nothing,
        nothing,
        nothing,
        link_picker_view.refund_instead_class(effective["amount_cents"]),
    )


@dash.callback(
    dash.Output(link_picker_view.RESULTS_ID, "rowData", allow_duplicate=True),
    dash.Input(link_picker_view.SEARCH_ID, "value"),
    dash.State(GRID_ID, CELL_CLICKED),
    prevent_initial_call=True,
)
def search_results(text: str | None, click: dict | None) -> list:
    """Fill the picker's results for what was typed.

    Args:
        text: The search box's text.
        click: The Transactions grid's last cell click (names the source).

    Returns:
        The results grid's rows.
    """
    transaction_id, split_id = _source_row(click)
    return _search_rows(transaction_id, split_id, text)


@dash.callback(
    dash.Output(link_picker_view.PLAN_ID, "children", allow_duplicate=True),
    dash.Output(link_picker_view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Input(link_picker_view.RESULTS_ID, "selectedRows"),
    dash.State(GRID_ID, CELL_CLICKED),
    prevent_initial_call=True,
)
def plan_choice(selected: list[dict] | None, click: dict | None) -> tuple:
    """Show what linking to the selected result would do, and what to ask.

    Args:
        selected: The results grid's selected row.
        click: The Transactions grid's last cell click (names the source).

    Returns:
        The plan section (empty with nothing selected) and an empty message.
    """
    if not selected:
        return None, None
    transaction_id, split_id = _source_row(click)
    source = linking.source_target(transaction_id, split_id)
    picked = linking.LinkTarget.from_key(selected[0]["row_key"])
    try:
        with open_connection() as connection:
            plan = linking.plan_link(connection, source, picked)
            names = items.list_item_choices(connection)
    except linking.LinkError as error:
        return None, error_alert(str(error))
    item_names = dict(zip(names["item_id"], names["name"], strict=True))
    return link_picker_view.plan_section(plan, item_names), None


@dash.callback(
    dash.Output(link_picker_view.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(link_picker_view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(link_picker_view.APPLY_ID, "n_clicks"),
    dash.State(GRID_ID, CELL_CLICKED),
    dash.State(link_picker_view.RESULTS_ID, "selectedRows"),
    dash.State(link_picker_view.ROLE_ID, "value"),
    dash.State(link_picker_view.NAME_ID, "value"),
    dash.State(link_picker_view.KEEP_ID, "value"),
    dash.State(link_picker_view.MOVE_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def apply_choice(
    _clicks: int,
    click: dict | None,
    selected: list[dict] | None,
    role: str | None,
    name: str | None,
    keep: int | None,
    move: bool | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Make the link with the answers given, then refresh the grid.

    Args:
        _clicks: The button's click count (only its change matters).
        click: The Transactions grid's last cell click (names the source).
        selected: The results grid's selected row.
        role: The role select's value.
        name: The new item's name.
        keep: The item chosen to keep in a merge.
        move: The "move pieces" tick.
        settings: The filter Store's data.
        search_text: The Transactions search box's text.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        Whether the window stays open, a message, and the grid rows.
    """
    if not selected:
        return True, error_alert(SELECT_SOMETHING_MESSAGE), dash.no_update
    transaction_id, split_id = _source_row(click)
    source = linking.source_target(transaction_id, split_id)
    picked = linking.LinkTarget.from_key(selected[0]["row_key"])
    answers = link_picker_view.answers_from_inputs(role, name, keep, move)
    try:
        with open_connection() as connection:
            linking.apply_link(connection, source, picked, **answers)
    except ValueError as error:
        return True, error_alert(str(error)), dash.no_update
    return (
        False,
        None,
        _read_grid_rows(settings, search_text, show, narrowing, category_group),
    )


@dash.callback(
    dash.Output(link_picker_view.LINKED_WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(link_picker_view.LINKED_MESSAGE_ID, "children"),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(link_picker_view.LINKED_ROLE_ID, "value"),
    dash.Input(link_picker_view.LINKED_UNLINK_ID, "n_clicks"),
    dash.State(GRID_ID, CELL_CLICKED),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def linked_row_action(
    role: str | None,
    _unlink: int | None,
    click: dict | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Change a linked row's role, or unlink it.

    Args:
        role: The role select's value.
        _unlink: Click count of "Unlink" (only a change matters).
        click: The Transactions grid's last cell click (names the row).
        settings: The filter Store's data.
        search_text: The Transactions search box's text.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        Whether the window stays open, a message, and the grid rows.
    """
    transaction_id, split_id = _source_row(click)
    try:
        with open_connection() as connection:
            if ctx.triggered_id == link_picker_view.LINKED_UNLINK_ID:
                items.unlink_transaction(connection, transaction_id, split_id)
                is_open = False
            elif role is None:
                raise PreventUpdate
            else:
                items.set_link_role(connection, transaction_id, split_id, role)
                is_open = True
    except ValueError as error:
        return True, error_alert(str(error)), dash.no_update
    return (
        is_open,
        None,
        _read_grid_rows(settings, search_text, show, narrowing, category_group),
    )


@dash.callback(
    dash.Output(link_picker_view.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(link_picker_view.LINKED_WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Input(link_picker_view.CANCEL_ID, "n_clicks"),
    dash.Input(link_picker_view.LINKED_CLOSE_ID, "n_clicks"),
    dash.Input(link_picker_view.REFUND_INSTEAD_ID, "n_clicks"),
    prevent_initial_call=True,
)
def close_link_windows(
    _cancel: int | None, _close: int | None, _refund: int | None
) -> tuple[bool, bool]:
    """Close the link windows without changing anything.

    Args:
        _cancel: Click count of the picker's "Cancel".
        _close: Click count of the linked-row window's "Close".
        _refund: Click count of "This is a refund instead", which also opens the refund
            window (`open_refund_window`).

    Returns:
        False for both windows.
    """
    return False, False


# ---------------------------------------------------------------------------
# The refund windows
# ---------------------------------------------------------------------------


# What happens inside the window is the same on Review.
refund_callbacks.register(refund_window.TRANSACTIONS)


@dash.callback(
    *refund_callbacks.open_outputs(refund_window.TRANSACTIONS),
    dash.Input(GRID_ID, CELL_CLICKED),
    dash.Input(link_picker_view.REFUND_INSTEAD_ID, "n_clicks"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def open_refund_window(
    click: dict | None, _instead: int | None, settings: dict
) -> tuple:
    """Open the refund window from a row's Refund line or from the resale window.

    Args:
        click: The grid's last cell click.
        _instead: Click count of "This is a refund instead" in the resale window.
        settings: The filter Store's data (for the reporting currency).

    Returns:
        What the window shows (`refund_callbacks.open_on`).
    """
    instead = ctx.triggered_id == link_picker_view.REFUND_INSTEAD_ID
    refund = clicked_row(click) if instead else clicked_line(click, REFUND_LINE)
    if refund is None:
        raise PreventUpdate
    return refund_callbacks.open_on(refund, settings["currency"], instead)


@dash.callback(
    dash.Output(refund_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(refund_window.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(refund_window.LINK_ID, "n_clicks"),
    dash.Input(refund_window.NO_PURCHASE_ID, "n_clicks"),
    dash.State(refund_window.LINK_ID, "value"),
    dash.State(refund_window.REFUND_ID, "children"),
    dash.State(refund_window.CURRENCY_ID, "children"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def save_refund_window(
    _link: int | None,
    _no_purchase: int | None,
    chosen: str | None,
    refund_key: str | None,
    currency: str | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Link the refund to the purchase shown, or remember that it has none.

    Args:
        _link: Click count of Link (only a change matters).
        _no_purchase: Click count of "No purchase".
        chosen: The purchase whose lines are on the screen, with their fingerprint.
        refund_key: The refund the window is about.
        currency: The currency its figures are shown in.
        settings: The filter Store's data (for the re-read, as are the rest).
        search_text: The Transactions search box's text.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        Whether the window stays open, its message (a refusal), the page's message,
        and the grid rows.
    """
    if not refund_key:
        raise PreventUpdate
    refund = row_from_key(refund_key)
    try:
        with open_connection() as connection:
            if ctx.triggered_id == refund_window.NO_PURCHASE_ID:
                refund_links.mark_no_purchase(connection, refund)
                message = refund_window.NO_PURCHASE_MESSAGE
            elif chosen is None:
                raise PreventUpdate
            else:
                row_key, fingerprint = refund_window.read_link_value(chosen)
                refund_links.link_as_shown(
                    connection, refund, row_from_key(row_key), fingerprint, currency
                )
                message = refund_window.LINKED_MESSAGE
    except refund_links.RefundLinkError as error:
        return True, error_alert(str(error)), dash.no_update, dash.no_update
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    return False, None, success_alert(message), rows


@dash.callback(
    dash.Output(refund_window.LINKED_WINDOW_ID, "is_open"),
    dash.Output(refund_window.LINKED_TITLE_ID, "children"),
    dash.Output(refund_window.LINKED_BODY_ID, "children"),
    dash.Output(refund_window.LINKED_INCOME_ID, "className"),
    dash.Output(refund_window.LINKED_MESSAGE_ID, "children"),
    dash.Input(GRID_ID, CELL_CLICKED),
    prevent_initial_call=True,
)
def open_linked_refund_window(click: dict | None) -> tuple:
    """Open the window of a refund link, from either of its two rows.

    Args:
        click: The grid's last cell click.

    Returns:
        What the window shows. "Link to Income instead" is for a purchase only.
    """
    clicked = clicked_line(click, REFUND_LINE)
    if clicked is None:
        raise PreventUpdate
    with open_connection() as connection:
        if (
            refund_windows.window_of(connection, clicked)
            != refund_windows.LINKED_WINDOW
        ):
            raise PreventUpdate
        row = refund_windows.read_row(connection, clicked)
        links = refund_links.list_links_of(connection, clicked)
        left = refund_windows.money_left(connection, clicked)
    is_purchase = row["amount_cents"] < 0
    income_class = theme.JUMP_LINK_CLASS if is_purchase else refund_window.HIDDEN_CLASS
    title = refund_window.row_title("Purchase" if is_purchase else "Refund", row)
    body = refund_window.linked_section(row, links, left)
    return True, title, body, income_class, None


@dash.callback(
    dash.Output(refund_window.LINKED_WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(refund_window.LINKED_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(
        {"type": refund_window.UNLINK_BUTTON_TYPE, "link": dash.ALL}, "n_clicks"
    ),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    prevent_initial_call=True,
)
def unlink_refund(
    clicks: list[int | None],
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Remove the link whose Unlink button was pressed.

    Args:
        clicks: Every Unlink button's click count; all empty when the buttons were only
            just drawn.
        settings: The filter Store's data (for the re-read, as are the rest).
        search_text: The Transactions search box's text.
        show: The Show choice (`all`, `money-out` or `money-in`).
        narrowing: The narrowing Store's data (None when nothing is narrowed).
        category_group: The Group drop-down's choice (None means all groups).

    Returns:
        Whether the window stays open, its message (a refusal), the page's message,
        and the grid rows.
    """
    if not any(clicks):
        raise PreventUpdate
    try:
        with open_connection() as connection:
            refund_links.unlink(connection, ctx.triggered_id["link"])
    except refund_links.RefundLinkError as error:
        return True, error_alert(str(error)), dash.no_update, dash.no_update
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    return False, None, success_alert(refund_window.UNLINKED_MESSAGE), rows


@dash.callback(
    dash.Output(refund_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(refund_window.LINKED_WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Input(refund_window.LINKED_CLOSE_ID, "n_clicks"),
    dash.Input(refund_window.SOLD_ID, "n_clicks"),
    dash.Input(refund_window.LINKED_INCOME_ID, "n_clicks"),
    prevent_initial_call=True,
)
def close_refund_windows(*_clicks: int | None) -> tuple[bool, bool]:
    """Close the refund windows without changing anything.

    The last two buttons also open the resale window (`open_link_window`).

    Args:
        _clicks: The three buttons' click counts (only a change matters).

    Returns:
        False for both windows.
    """
    return False, False


# ---------------------------------------------------------------------------
# Change several rows
# ---------------------------------------------------------------------------


@dash.callback(
    dash.Output(bulk_id(bulk_category_window.BAR), "hidden"),
    dash.Output(bulk_id(bulk_category_window.COUNT), "children"),
    dash.Output(bulk_id(bulk_category_window.DONE), "hidden"),
    dash.Output(MONEY_IN_TOTAL_ID, "hidden"),
    dash.Input(GRID_ID, "selectedRows"),
    dash.Input(
        bulk_id(bulk_category_window.DONE_TEXT),
        "children",
    ),
)
def show_line_above_the_list(selected: list[dict] | None, done: str | None) -> tuple:
    """Show one thing on the line: the ticked rows, else the message, else the total.

    Args:
        selected: The ticked rows.
        done: The message of the last change or Undo, if any.

    Returns:
        Whether the ticked part is hidden, its count, whether the message is hidden,
        and whether the total is hidden.
    """
    count = len(selected or [])
    if count:
        return False, f"{count} ticked", True, True
    return True, "", not done, bool(done)


bulk_callbacks.register(BULK_PAGE, GRID_ID)


@dash.callback(
    dash.Output(
        bulk_id(bulk_category_window.WINDOW),
        "is_open",
        allow_duplicate=True,
    ),
    dash.Output(
        bulk_id(bulk_category_window.PROBLEM),
        "children",
        allow_duplicate=True,
    ),
    dash.Output(
        bulk_id(bulk_category_window.DONE_TEXT),
        "children",
    ),
    dash.Output(bulk_id(bulk_category_window.UNDO), "value"),
    dash.Output(bulk_id(bulk_category_window.UNDO), "className"),
    dash.Output(GRID_ID, "selectedRows", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(bulk_id(bulk_category_window.SAVE), "n_clicks"),
    dash.State(bulk_id(bulk_category_window.CHOICE), "value"),
    dash.State(GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    # Off while saving, so a double click cannot store the change twice.
    running=[
        (
            dash.Output(
                bulk_id(bulk_category_window.SAVE),
                "disabled",
            ),
            True,
            False,
        )
    ],
    prevent_initial_call=True,
)
def save_bulk_category(
    _clicks: int,
    choice: str | None,
    selected: list[dict] | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Give the ticked rows the chosen category, and offer Undo.

    Args:
        _clicks: The button's click count (only its change matters).
        choice: The chosen category.
        selected: The ticked rows.
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice.
        narrowing: The narrowing Store's data.
        category_group: The Group drop-down's choice.

    Returns:
        The closed window, the message and Undo, no ticks and the fresh rows. A
        refusal keeps the window open and says why.
    """
    ticked = bulk_category_window.ticked_refs(selected)
    try:
        with open_connection() as connection:
            note = bulk_categories.change_category(connection, ticked, choice or "")
    except bulk_categories.BulkCategoryError as error:
        return (True, error_alert(str(error)), *[dash.no_update] * 5)
    except sqlite3.Error:
        message = error_alert(bulk_category_window.NOT_SAVED_MESSAGE)
        return (True, message, *[dash.no_update] * 5)
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    code = bulk_category_window.remember(note)
    message = bulk_category_window.changed_text(note)
    return False, None, message, code, "", [], rows


@dash.callback(
    dash.Output(
        bulk_id(bulk_category_window.DONE_TEXT),
        "children",
        allow_duplicate=True,
    ),
    dash.Output(
        bulk_id(bulk_category_window.UNDO),
        "className",
        allow_duplicate=True,
    ),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(bulk_id(bulk_category_window.UNDO), "n_clicks"),
    dash.State(bulk_id(bulk_category_window.UNDO), "value"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    # Off while undoing, so a second click cannot report on the first one's work.
    running=[
        (
            dash.Output(
                bulk_id(bulk_category_window.UNDO),
                "disabled",
            ),
            True,
            False,
        )
    ],
    prevent_initial_call=True,
)
def undo_bulk_category(
    _clicks: int,
    code: str | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Take the last change of several rows back.

    Args:
        _clicks: The button's click count (only its change matters).
        code: The code of the Undo note.
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice.
        narrowing: The narrowing Store's data.
        category_group: The Group drop-down's choice.

    Returns:
        What Undo did, the Undo button hidden, and the fresh rows.
    """
    note = bulk_category_window.find(code)
    if note is None:
        return (
            bulk_category_window.NO_UNDO_MESSAGE,
            break_up_view.HIDDEN_CLASS,
            dash.no_update,
        )
    try:
        with open_connection() as connection:
            message = _undo(connection, note)
    except sqlite3.Error:
        # Nothing was changed, so the note is kept and Undo can be pressed again.
        return bulk_category_window.NOT_SAVED_MESSAGE, "", dash.no_update
    bulk_category_window.forget(code)
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    return message, break_up_view.HIDDEN_CLASS, rows


def _undo(
    connection: sqlite3.Connection,
    note: bulk_category_window.AnyNote,
) -> str:
    """Take back a deletion or a change of several rows, whichever the note is about.

    Args:
        connection: The callback's open connection.
        note: What the Undo button stands for.

    Returns:
        What happened, for the line above the list.
    """
    if isinstance(note, bulk_category_window.DeletedNote):
        # Some may have been restored on the page "Deleted" in the meantime.
        waiting = deleted.still_deleted(connection, note.transaction_ids)
        if not waiting:
            return deleted.NOT_DELETED_MESSAGE
        count = deleted.restore(connection, waiting)
        back_already = len(note.transaction_ids) - len(waiting)
        return delete_window.restored_text(count, back_already)
    if isinstance(note, bulk_for.ForUndoNote):
        return bulk_category_window.undone_text(bulk_for.undo_for(connection, note))
    return bulk_category_window.undone_text(
        bulk_categories.undo_change(connection, note)
    )


# ---------------------------------------------------------------------------
# Change who several rows are for
# ---------------------------------------------------------------------------


@dash.callback(
    dash.Output(bulk_for_window.WINDOW_ID, "is_open"),
    dash.Output(bulk_for_window.TITLE_ID, "children"),
    dash.Output(bulk_for_window.NOTE_ID, "children"),
    dash.Output(bulk_for_window.CHOICE_ID, "value"),
    dash.Output(bulk_for_window.SAVE_ID, "disabled"),
    dash.Output(bulk_for_window.PROBLEM_ID, "children"),
    dash.Input(bulk_for_window.OPEN_ID, "n_clicks"),
    dash.State(GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def open_for_window(_clicks: int, selected: list[dict] | None) -> tuple:
    """Open the window on the ticked rows.

    Args:
        _clicks: The button's click count (only its change matters).
        selected: The ticked rows.

    Returns:
        The open window: its title, which rows stay, the choice, whether Save is off,
        and no problem.
    """
    ticked = bulk_category_window.ticked_refs(selected)
    if not ticked:
        raise PreventUpdate
    with open_connection() as connection:
        check = bulk_for.check_rows(connection, ticked)
    return (
        True,
        bulk_for_window.title_text(len(ticked)),
        bulk_for_window.staying_text(len(ticked), check),
        bulk_for_window.start_value(read_household()),
        not check.can_change,
        None,
    )


@dash.callback(
    dash.Output(bulk_for_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Input(bulk_for_window.CANCEL_ID, "n_clicks"),
    prevent_initial_call=True,
)
def cancel_for_window(_clicks: int) -> bool:
    """Close the window without changing anything."""
    return False


@dash.callback(
    dash.Output(bulk_for_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(bulk_for_window.PROBLEM_ID, "children", allow_duplicate=True),
    dash.Output(
        bulk_id(bulk_category_window.DONE_TEXT), "children", allow_duplicate=True
    ),
    dash.Output(bulk_id(bulk_category_window.UNDO), "value", allow_duplicate=True),
    dash.Output(bulk_id(bulk_category_window.UNDO), "className", allow_duplicate=True),
    dash.Output(GRID_ID, "selectedRows", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(bulk_for_window.SAVE_ID, "n_clicks"),
    dash.State(bulk_for_window.CHOICE_ID, "value"),
    dash.State(GRID_ID, "selectedRows"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    # Off while saving, so a double click cannot store the change twice.
    running=saving_window([bulk_for_window.SAVE_ID]),
    prevent_initial_call=True,
)
def save_for_window(
    _clicks: int,
    choice: str | list[str] | None,
    selected: list[dict] | None,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Say whom the ticked rows are for, and offer Undo.

    Args:
        _clicks: The button's click count (only its change matters).
        choice: The chosen set of people, or the ticked people.
        selected: The ticked rows.
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice.
        narrowing: The narrowing Store's data.
        category_group: The Group drop-down's choice.

    Returns:
        The closed window, the message and Undo, no ticks and the fresh rows. A
        refusal keeps the window open and says why.
    """
    household = read_household()
    ticked = bulk_category_window.ticked_refs(selected)
    chosen = people_choice.chosen_people(household, choice)
    unchanged = [dash.no_update] * 5
    try:
        with open_connection() as connection:
            note = bulk_for.change_for(connection, ticked, chosen)
    except (cost_for.CostForError, people.PeopleError) as error:
        return (True, error_alert(str(error)), *unchanged)
    except sqlite3.Error:
        return (True, error_alert(bulk_for_window.NOT_SAVED_MESSAGE), *unchanged)
    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    code = bulk_category_window.remember(note)
    message = bulk_for_window.changed_text(household, note)
    return False, None, message, code, "", [], rows


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

# What the callbacks that open the window fill, in the order of `_open_delete_window`.
_DELETE_WINDOW_OUTPUTS = (
    dash.Output(delete_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(delete_window.TITLE_ID, "children", allow_duplicate=True),
    dash.Output(delete_window.CONTENT_ID, "children", allow_duplicate=True),
    dash.Output(delete_window.DELETE_ID, "value", allow_duplicate=True),
    dash.Output(delete_window.PROBLEM_ID, "children", allow_duplicate=True),
    dash.Output(MESSAGE_ID, "children", allow_duplicate=True),
)


def _open_delete_window(transaction_ids: list[int]) -> tuple:
    """Fill the window that asks before deleting.

    Args:
        transaction_ids: The rows it is about.

    Returns:
        One value for each of `_DELETE_WINDOW_OUTPUTS`. When a row cannot be deleted,
        the window stays closed and the page says why.
    """
    with open_connection() as connection:
        try:
            plan = deleted.what_goes_along(connection, transaction_ids)
        except deleted.DeleteError as error:
            return (False, *[dash.no_update] * 4, error_alert(str(error)))
    return (True, *_delete_question(plan), None, None)


def _delete_question(plan: deleted.DeletePlan) -> tuple:
    """Write the window's title and content, and what its button remembers."""
    return (
        delete_window.title_text(plan),
        delete_window.build_content(plan, datetime.date.today()),
        delete_window.write_question(plan),
    )


@dash.callback(
    *_DELETE_WINDOW_OUTPUTS,
    dash.Input(GRID_ID, "cellRendererData"),
    prevent_initial_call=True,
)
def open_delete_for_row(click: dict | None) -> tuple:
    """Open the window for the row whose "Delete" was clicked.

    Args:
        click: The grid's last click on a line of an opened row.

    Returns:
        What `_open_delete_window` gives.
    """
    row = clicked_line(click, delete_window.DELETE_LINE)
    if row is None:
        raise PreventUpdate
    # A piece of a broken-up receipt stands for the whole receipt.
    return _open_delete_window([row[0]])


@dash.callback(
    *_DELETE_WINDOW_OUTPUTS,
    dash.Input(delete_window.DELETE_TICKED_ID, "n_clicks"),
    dash.State(GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def open_delete_for_ticked(_clicks: int, selected: list[dict] | None) -> tuple:
    """Open the window for the ticked rows.

    Args:
        _clicks: The button's click count (only its change matters).
        selected: The ticked rows.

    Returns:
        What `_open_delete_window` gives.
    """
    # Two ticked pieces of one receipt are one transaction.
    ticked = bulk_category_window.ticked_refs(selected)
    transaction_ids = list(dict.fromkeys(row[0] for row in ticked))
    if not transaction_ids:
        raise PreventUpdate
    return _open_delete_window(transaction_ids)


@dash.callback(
    dash.Output(delete_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Input(delete_window.CANCEL_ID, "n_clicks"),
    prevent_initial_call=True,
)
def cancel_delete(clicks: int | None) -> bool:
    """Close the window without deleting anything.

    Args:
        clicks: The button's click count. The button is made anew each time the window
            opens, which is no click.
    """
    if not clicks:
        raise PreventUpdate
    return False


@dash.callback(
    dash.Output(delete_window.WINDOW_ID, "is_open", allow_duplicate=True),
    dash.Output(delete_window.TITLE_ID, "children", allow_duplicate=True),
    dash.Output(delete_window.CONTENT_ID, "children", allow_duplicate=True),
    dash.Output(delete_window.DELETE_ID, "value", allow_duplicate=True),
    dash.Output(delete_window.PROBLEM_ID, "children", allow_duplicate=True),
    dash.Output(
        bulk_id(bulk_category_window.DONE_TEXT), "children", allow_duplicate=True
    ),
    dash.Output(bulk_id(bulk_category_window.UNDO), "value", allow_duplicate=True),
    dash.Output(bulk_id(bulk_category_window.UNDO), "className", allow_duplicate=True),
    dash.Output(GRID_ID, "selectedRows", allow_duplicate=True),
    dash.Output(GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(delete_window.DELETE_ID, "n_clicks"),
    dash.State(delete_window.DELETE_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    dash.State(SEARCH_ID, "value"),
    dash.State(SHOW_ID, "value"),
    dash.State(NARROWING_ID, "data"),
    dash.State(GROUP_ID, "value"),
    # Off while deleting, so a double click deletes once.
    running=saving_window([delete_window.DELETE_ID]),
    prevent_initial_call=True,
)
def confirm_delete(
    clicks: int | None,
    asked_rows: str,
    settings: dict,
    search_text: str | None,
    show: str,
    narrowing: dict | None,
    category_group: str | None = None,
) -> tuple:
    """Delete what the window named, and offer Undo.

    Args:
        clicks: The button's click count.
        asked_rows: What the button remembers (see `delete_window.write_question`).
        settings: The filter Store's data.
        search_text: What is typed in the search box.
        show: The Show choice.
        narrowing: The narrowing Store's data.
        category_group: The Group drop-down's choice.

    Returns:
        The closed window, the message and Undo, no ticks and the fresh rows. The
        window stays open when nothing was deleted, and says why.
    """
    if not clicks:
        raise PreventUpdate
    asked, fingerprint = delete_window.read_question(asked_rows)
    unchanged = [dash.no_update] * 5
    try:
        with open_connection() as connection:
            gone = deleted.delete(connection, asked, fingerprint=fingerprint)
    except deleted.PlanChangedError as error:
        # Another window paired a transfer or linked a refund since, for example. This
        # window did not say that, so it asks again.
        _, *question, _, _ = _open_delete_window(asked)
        return (True, *question, error_alert(str(error)), *unchanged)
    except deleted.DeleteError as error:
        return (True, *[dash.no_update] * 3, error_alert(str(error)), *unchanged)
    except sqlite3.Error:
        problem = error_alert(delete_window.NOT_DELETED_MESSAGE)
        return (True, *[dash.no_update] * 3, problem, *unchanged)

    rows = _read_grid_rows(settings, search_text, show, narrowing, category_group)
    code = bulk_category_window.remember(bulk_category_window.DeletedNote(gone))
    message = delete_window.deleted_text(len(gone))
    return (False, *[dash.no_update] * 3, None, message, code, "", [], rows)


@dash.callback(
    dash.Output(DELETED_LINK_ID, "children"),
    dash.Input(GRID_ID, "rowData"),
    prevent_initial_call=True,
)
def refresh_deleted_link(_rows: list[dict] | None) -> dcc.Link | None:
    """Count again what is deleted whenever the list was read again.

    Args:
        _rows: The list's rows (only their change matters).

    Returns:
        The link, or nothing while nothing is deleted.
    """
    with open_connection() as connection:
        return _read_deleted_link(connection)
