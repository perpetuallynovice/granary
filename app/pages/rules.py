"""The Rules page: add, edit, and delete categorization rules.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* reads inputs, calls one `finance/` function, and hands the result
to a display piece. The logic lives in `finance/rules.py` and
`app/components/rules_view.py`.
"""

import datetime
import sqlite3

import dash
import dash_bootstrap_components as dbc
from dash import html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import category_window, page_heading, rules_view
from app.components.category_window import (
    ALSO,
    CANCEL,
    CONTENT,
    MAIN,
    MESSAGE,
    SAVE,
    WINDOW,
)
from app.components.grid import build_grid, edited_value
from app.components.messages import error_alert, success_alert
from app.database import open_connection
from finance import categories, places, queries, rules

# Every date there is, and everyone: what the "rows decided" counts cover.
ALL_ROWS = queries.Filters(datetime.date.min, datetime.date.max)

CATEGORY_FIELD = "category"
CATEGORIES_PAGE = category_window.RULES

# menu_tab: the main tab this page sits under in the menu.
dash.register_page(
    __name__,
    path="/rules",
    name="Rules",
    order=10.5,
    menu_tab="/data",
    menu_label="Categories & rules",
    menu_entry="/categories",
)


def layout() -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Returns:
        The add form, the rules grid, the Delete rule button, and the message.
    """
    with open_connection() as connection:
        category_choices = categories.category_choices(
            connection, include_special=False
        ) + [categories.TRANSFER_NAME]
        accounts_frame = queries.list_accounts(connection)
        place_rows = places.list_places(connection)

    return html.Div(
        [
            # The form and how rules work are folded away: most visits only look.
            page_heading.heading(
                page_heading.CATEGORIES_AND_RULES_TITLE,
                _add_rule_fold(category_choices, accounts_frame, place_rows),
            ),
            html.Div(
                page_heading.categories_switch(page_heading.RULES_PATH),
                className=theme.SWITCH_ROW_CLASS,
            ),
            page_heading.card(
                html.Div(id=rules_view.MESSAGE_ID),
                build_grid(
                    rules_view.GRID_ID,
                    rules_view.rules_grid_columns(
                        accounts_frame, place_rows, category_choices
                    ),
                    rules_view.NO_RULES_MESSAGE,
                    row_selection=True,
                ),
                dbc.Button(
                    "Delete rule",
                    id=rules_view.DELETE_ID,
                    color=theme.ERROR_COLOR,
                    className="mt-2",
                ),
                category_window.build_window(CATEGORIES_PAGE),
            ),
        ]
    )


def _add_rule_fold(
    category_choices: list[str], accounts_frame: object, place_rows: list[dict]
) -> html.Details:
    """Build the folded "Add a rule" form with the words on how rules work.

    Args:
        category_choices: The categories a rule may give.
        accounts_frame: A table shaped like `queries.list_accounts`.
        place_rows: Places shaped like `places.list_places`.

    Returns:
        The fold.
    """
    explanation = html.P(
        "A rule gives a category to every row whose description contains its text "
        "as whole words ('REWE' matches 'REWE MARKT' but not 'BREWER'). When "
        "several rules match, the longest text wins. A category you set by hand "
        "always wins. Turn Review on to send the rows a rule decides to the "
        "Review page."
    )
    form = rules_view.build_rule_form(category_choices, accounts_frame, place_rows)
    return html.Details(
        [
            html.Summary("Add a rule", className=theme.BUTTON_SUMMARY_CLASS),
            page_heading.card(explanation, form),
        ],
        className=theme.ADD_FOLD_CLASS,
    )


def _current_rule_rows(connection: sqlite3.Connection) -> list[dict]:
    """Read every rule as grid rows, counting all the rows each one decides.

    Data Management pages have no date bar, so the count covers all dates and
    both people. A narrower count could show 0 for a busy rule and make it look
    safe to delete.

    Args:
        connection: The callback's open connection.

    Returns:
        The grid rows.
    """
    frame = rules.list_rules(connection, ALL_ROWS)
    return rules_view.rule_rows(frame)


@dash.callback(
    dash.Output(rules_view.GRID_ID, "rowData"),
    # A component's own id never changes, so this runs once, when the page opens.
    dash.Input(rules_view.GRID_ID, "id"),
)
def show_rules(_grid_id: str) -> list[dict]:
    """Fill the grid when the page opens.

    Args:
        _grid_id: The grid's id (only the page opening matters).

    Returns:
        The grid rows.
    """
    with open_connection() as connection:
        return _current_rule_rows(connection)


@dash.callback(
    dash.Output(rules_view.MESSAGE_ID, "children"),
    dash.Output(rules_view.GRID_ID, "rowData", allow_duplicate=True),
    dash.Output(rules_view.PATTERN_ID, "value"),
    dash.Output(rules_view.NOTE_ID, "value"),
    dash.Output(rules_view.EXTRAS_ID, "value"),
    dash.Input(rules_view.ADD_ID, "n_clicks"),
    dash.State(rules_view.PATTERN_ID, "value"),
    dash.State(rules_view.CATEGORY_ID, "value"),
    dash.State(rules_view.ACCOUNT_ID, "value"),
    dash.State(rules_view.PLACE_ID, "value"),
    dash.State(rules_view.DIRECTION_ID, "value"),
    dash.State(rules_view.REVIEW_ID, "value"),
    dash.State(rules_view.NOTE_ID, "value"),
    dash.State(rules_view.EXTRAS_ID, "value"),
    prevent_initial_call=True,
)
def add_rule_from_form(
    n_clicks: int | None,
    pattern: str | None,
    category: str | None,
    account_name: str | None,
    place_name: str | None,
    direction_label: str | None,
    needs_review: bool | None,
    note: str | None,
    extras: list[str] | None = None,
) -> tuple:
    """Add the rule typed in the form.

    Args:
        n_clicks: How many times Add rule was clicked (unused).
        pattern: The text to find.
        category: The category to give.
        account_name: "All accounts" or an account name.
        place_name: "Anywhere" or a place name.
        direction_label: "Both", "In" or "Out" (money direction).
        needs_review: Whether rows the rule decides wait on the Review page.
        note: Why the rule exists (optional).
        extras: The extra categories, or None when the box was never unfolded.

    Returns:
        The message, the refreshed rows, and the text, note and extras boxes' new
        values (cleared after a good add, left alone after a refusal).
    """
    with open_connection() as connection:
        try:
            accounts_frame = queries.list_accounts(connection)
            account_id = rules_view.account_id_for_name(
                account_name or rules_view.ALL_ACCOUNTS_LABEL, accounts_frame
            )
            place_id = rules_view.place_id_for_name(
                place_name or rules_view.ANYWHERE_LABEL, places.list_places(connection)
            )
            rules.add_rule(
                connection,
                pattern or "",
                category or "",
                account_id,
                place_id,
                needs_review=bool(needs_review),
                note=note,
                direction=rules.direction_from_label(direction_label),
                extras=extras or (),
            )
        except (rules.RuleError, ValueError) as error:
            no_change = dash.no_update
            return error_alert(str(error)), no_change, no_change, no_change, no_change
        rows = _current_rule_rows(connection)
    return success_alert(rules_view.RULE_ADDED_MESSAGE), rows, "", "", []


def _save_review_or_note(connection: sqlite3.Connection, change: dict) -> bool:
    """Save an edit of the Review tick box or the Note, if that is what it was.

    These two change only their own column, so they skip the full rule check.

    Args:
        connection: The callback's open connection.
        change: One entry of the grid's `cellValueChanged` list.

    Returns:
        True if the edit was a Review or Note edit (and has been saved).

    Raises:
        RuleError: If the rule no longer exists.
    """
    rule_id = change["data"]["rule_id"]
    if change["colId"] == "needs_review":
        rules.set_rule_review(connection, rule_id, bool(edited_value(change)))
        return True
    if change["colId"] == "note":
        rules.set_rule_note(connection, rule_id, edited_value(change))
        return True
    return False


@dash.callback(
    dash.Output(rules_view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(rules_view.GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(rules_view.GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def save_rule_edit(changes: list[dict] | None) -> tuple:
    """Save each edited cell, then show the stored rules again.

    Reloading the rows after a refusal puts the old value back in the cell.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        The message (empty after a good save) and the refreshed rows.
    """
    if not changes:
        return dash.no_update, dash.no_update

    message = ""
    with open_connection() as connection:
        try:
            accounts_frame = queries.list_accounts(connection)
            place_rows = places.list_places(connection)
            for change in changes:
                data = change["data"]
                # "+ add another" opens the Categories window; it is no category.
                if category_window.is_add_another(change, CATEGORY_FIELD):
                    continue
                if _save_review_or_note(connection, change):
                    continue
                account_id = rules_view.account_id_for_name(
                    data["account_name"], accounts_frame
                )
                place_id = rules_view.place_id_for_name(data["place_name"], place_rows)
                rules.update_rule(
                    connection,
                    data["rule_id"],
                    data["pattern"],
                    data["category"],
                    account_id,
                    place_id,
                    needs_review=bool(data["needs_review"]),
                    note=data["note"],
                    direction=rules.direction_from_label(data["direction"]),
                )
        except (rules.RuleError, ValueError) as error:
            message = error_alert(str(error))
        rows = _current_rule_rows(connection)
    return message, rows


@dash.callback(
    dash.Output(rules_view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(rules_view.GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(rules_view.DELETE_ID, "n_clicks"),
    dash.State(rules_view.GRID_ID, "selectedRows"),
    prevent_initial_call=True,
)
def delete_selected_rule(
    n_clicks: int | None, selected_rows: list[dict] | None
) -> tuple:
    """Delete the rule that is selected in the grid.

    Args:
        n_clicks: How many times Delete rule was clicked (unused).
        selected_rows: The grid's selected rows (at most one).

    Returns:
        The message and the refreshed rows.
    """
    if not selected_rows:
        return error_alert(rules_view.SELECT_A_RULE_MESSAGE), dash.no_update

    with open_connection() as connection:
        was_deleted = rules.delete_rule(connection, selected_rows[0]["rule_id"])
        rows = _current_rule_rows(connection)
    if not was_deleted:
        return error_alert(rules_view.RULE_GONE_MESSAGE), rows
    return success_alert(rules_view.RULE_DELETED_MESSAGE), rows


# --- The Categories window (several categories for one rule) ---------------------


@dash.callback(
    dash.Output(category_window.part_id(CATEGORIES_PAGE, WINDOW), "is_open"),
    dash.Output(category_window.part_id(CATEGORIES_PAGE, CONTENT), "children"),
    dash.Input(rules_view.GRID_ID, "cellValueChanged"),
    prevent_initial_call=True,
)
def open_category_window(changes: list[dict] | None) -> tuple:
    """Open the window when "+ add another" was chosen in the Category column.

    Args:
        changes: The grid's list of cell changes.

    Returns:
        True, and the window's content for that rule.

    Raises:
        PreventUpdate: If another cell was edited, or the rule is gone.
    """
    data = category_window.asked_row(changes, CATEGORY_FIELD)
    if data is None:
        raise PreventUpdate
    try:
        with open_connection() as connection:
            content = category_window.rule_content(connection, data["rule_id"])
    except rules.RuleError:
        raise PreventUpdate from None
    return True, content


@dash.callback(
    dash.Output(
        category_window.part_id(CATEGORIES_PAGE, WINDOW),
        "is_open",
        allow_duplicate=True,
    ),
    dash.Output(category_window.part_id(CATEGORIES_PAGE, MESSAGE), "children"),
    dash.Output(rules_view.GRID_ID, "rowData", allow_duplicate=True),
    dash.Input(category_window.part_id(CATEGORIES_PAGE, SAVE), "n_clicks"),
    dash.State(rules_view.GRID_ID, "cellValueChanged"),
    dash.State(category_window.part_id(CATEGORIES_PAGE, MAIN), "value"),
    dash.State(category_window.part_id(CATEGORIES_PAGE, ALSO), "value"),
    prevent_initial_call=True,
)
def save_category_window(
    n_clicks: int | None,
    changes: list[dict] | None,
    primary: str | None,
    extras: list[str] | None,
) -> tuple:
    """Save the rule's category and extras, then show the rules again.

    Args:
        n_clicks: Click count of Save.
        changes: The cell change that opened the window; it names the rule.
        primary: The chosen main category.
        extras: The chosen extras.

    Returns:
        Whether the window stays open, its message, and the grid's rows.

    Raises:
        PreventUpdate: If the button was only just drawn and nobody clicked.
    """
    data = category_window.asked_row(changes, CATEGORY_FIELD)
    if data is None or not n_clicks:
        raise PreventUpdate
    with open_connection() as connection:
        problem = category_window.save_rule(
            connection, data["rule_id"], primary, extras
        )
        if problem is not None:
            return True, error_alert(problem), dash.no_update
        return False, None, _current_rule_rows(connection)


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
