"""The Categories page: add, rename, move, describe, merge and delete categories.

Like every page file, this only arranges pieces and holds short callbacks. A
*callback* reads inputs, calls one `finance/` function, and hands the result
to a display piece. The logic lives in `finance/categories.py` and
`finance/category_changes.py`; the list is drawn in
`app/components/categories_view.py` and the opened category's panel in
`app/components/category_panel.py`.

This page does not use the filter bar's dates or person: the list is the same
whatever dates are chosen, and an opened category's amounts cover the last 12 months.
"""

import datetime
import sqlite3
from collections.abc import Callable

import dash
from dash import ctx, html
from dash.exceptions import PreventUpdate

from app import theme
from app.components import categories_view, category_panel, page_heading
from app.components.messages import error_alert, success_alert
from app.database import back_up_before_merge, open_connection
from finance import backup, categories, category_changes, group_colors, queries

# menu_tab: the main tab this page sits under in the menu. Rules (order
# 10.5) is its other half: it has no side bar entry of its own.
dash.register_page(
    __name__,
    path="/categories",
    name="Categories",
    order=10,
    menu_tab="/data",
    menu_label="Categories & rules",
    menu_icon="categories",
)


def _group_list(connection: sqlite3.Connection, open_name: str | None) -> list:
    """Read the categories and draw them by group.

    Args:
        connection: The callback's open connection.
        open_name: The category to open, or None.

    Returns:
        The rows of the list.
    """
    frame = categories.list_categories(connection)
    if not open_name:
        return categories_view.build_group_list(frame)
    today = datetime.date.today()
    amounts = queries.get_category_amounts(connection, open_name, today)
    return categories_view.build_group_list(frame, open_name, amounts)


def layout(open: str | None = None, **_query: str) -> html.Div:  # noqa: A002
    """Build the page (Dash calls this each time the page is visited).

    Args:
        open: From the address, `?open=<category name>`: the one to open.
        _query: Any other words in the address; they are ignored.

    Returns:
        The heading, the folded add form, the message area, and the list.
    """
    with open_connection() as connection:
        group_names = categories.group_names(connection)
        rows = _group_list(connection, open)

    add_fold = html.Details(
        [
            html.Summary("Add a category", className=theme.MAIN_SUMMARY_CLASS),
            page_heading.card(categories_view.build_category_form(group_names)),
        ],
        className=theme.ADD_FOLD_CLASS,
    )
    return html.Div(
        [
            page_heading.heading(page_heading.CATEGORIES_AND_RULES_TITLE, add_fold),
            html.Div(
                page_heading.categories_switch(page_heading.CATEGORIES_PATH),
                className=theme.SWITCH_ROW_CLASS,
            ),
            html.Div(id=categories_view.MESSAGE_ID),
            page_heading.card(html.Div(rows, id=categories_view.LIST_ID)),
        ]
    )


@dash.callback(
    dash.Output(categories_view.MESSAGE_ID, "children"),
    dash.Output(categories_view.LIST_ID, "children"),
    dash.Output(categories_view.NAME_ID, "value"),
    dash.Output(categories_view.MEANING_ID, "value"),
    dash.Input(categories_view.ADD_ID, "n_clicks"),
    dash.State(categories_view.NAME_ID, "value"),
    dash.State(categories_view.GROUP_ID, "value"),
    dash.State(categories_view.MEANING_ID, "value"),
    prevent_initial_call=True,
)
def add_category_from_form(
    n_clicks: int | None,
    name: str | None,
    group_name: str | None,
    meaning: str | None,
) -> tuple:
    """Add the category typed in the form.

    Args:
        n_clicks: How many times Add was clicked; empty when the button was
            only just drawn, and then nothing happens.
        name: The new category's name.
        group_name: Its group (a new name makes a new group).
        meaning: An optional short description.

    Returns:
        The message, the redrawn list, and the name and meaning boxes' new
        values (cleared after a good add, left alone after a refusal). The
        group box keeps its text so several categories can be added in a row.
    """
    if not n_clicks:
        return (dash.no_update,) * 4
    with open_connection() as connection:
        try:
            categories.add_category(connection, name or "", group_name or "", meaning)
        except categories.CategoryError as error:
            no_change = dash.no_update
            return error_alert(str(error)), no_change, no_change, no_change
        rows = _group_list(connection, None)
    return success_alert(categories_view.CATEGORY_ADDED_MESSAGE), rows, "", ""


# --- The opened category's panel --------------------------------------------------

# Keep the address in step with the opened category, so reloading the page after a
# rename opens it again. It runs in the browser (a *clientside callback*, written in
# JavaScript), and `replaceState` changes the address without loading anything.
dash.clientside_callback(
    """
    function (name) {
        const page = window.location.pathname;
        if (name && page.endsWith("/categories")) {
            const address = page + "?open=" + encodeURIComponent(name);
            window.history.replaceState(null, "", address);
        }
        return window.dash_clientside.no_update;
    }
    """,
    dash.Output(category_panel.OPEN_NAME_ID, "name"),
    dash.Input(category_panel.OPEN_NAME_ID, "value"),
)


def _build_form(connection: sqlite3.Connection, form: str, name: str) -> object:
    """Build the form a link asked for.

    Args:
        connection: The callback's open connection.
        form: One of the form names in `category_panel`.
        name: The opened category.

    Returns:
        The form, or None for `CLOSED` or a category that is gone.
    """
    if form == category_panel.DELETE_FORM:
        problem = categories.delete_problem(connection, name)
        return category_panel.delete_form(name, problem)
    if form == category_panel.MERGE:
        choices = categories.category_choices(connection, include_special=False)
        return category_panel.merge_form(name, choices)
    simple_forms = {
        category_panel.RENAME: category_panel.rename_form,
        category_panel.MOVE: category_panel.move_form,
        category_panel.MEANING: category_panel.meaning_form,
    }
    for category in categories.list_categories(connection).to_dict("records"):
        if category["name"] != name:
            continue
        if form == category_panel.RENAME_GROUP:
            numbers = group_colors.read_numbers(connection)
            return category_panel.group_form(category, numbers)
        if form in simple_forms:
            return simple_forms[form](category)
    return None


@dash.callback(
    dash.Output(category_panel.FORM_ID, "children"),
    dash.Input({"type": category_panel.FORM_LINK_TYPE, "form": dash.ALL}, "n_clicks"),
    dash.State(category_panel.OPEN_NAME_ID, "value"),
    prevent_initial_call=True,
)
def open_form(_clicks: list, name: str | None) -> object:
    """Show the form of the clicked link, in place of any other.

    Args:
        _clicks: The click counts of all links; `ctx` says which one it was.
        name: The opened category.

    Returns:
        The form, or None, which closes it.

    Raises:
        PreventUpdate: If a link was only just drawn and nobody clicked.
    """
    if not name or not ctx.triggered or not ctx.triggered[0]["value"]:
        raise PreventUpdate
    with open_connection() as connection:
        return _build_form(connection, ctx.triggered_id["form"], name)


def _save(
    change: Callable[[sqlite3.Connection], object],
    good_message: str,
    open_name: str | None,
) -> tuple:
    """Make one change and draw the list again.

    Args:
        change: The change; it is given the open connection.
        good_message: What to say when it was stored.
        open_name: The category whose panel is open afterwards.

    Returns:
        The message and the list. After a refusal the list stays as it is, so what
        was typed is still there.
    """
    with open_connection() as connection:
        try:
            change(connection)
        except categories.CategoryError as error:
            return error_alert(str(error)), dash.no_update
        except sqlite3.Error:
            message = error_alert(category_panel.SAVE_FAILED_MESSAGE)
            return message, dash.no_update
        return success_alert(good_message), _group_list(connection, open_name)


def _panel_callback(button_id: str, *box_ids: str) -> Callable:
    """Make the `@dash.callback` that every button of the panel uses.

    Args:
        button_id: The button.
        box_ids: The boxes it reads, after the opened category's name.

    Returns:
        The decorator: click in, message and redrawn list out.
    """
    return dash.callback(
        dash.Output(categories_view.MESSAGE_ID, "children", allow_duplicate=True),
        dash.Output(categories_view.LIST_ID, "children", allow_duplicate=True),
        dash.Input(button_id, "n_clicks"),
        dash.State(category_panel.OPEN_NAME_ID, "value"),
        *[dash.State(box_id, "value") for box_id in box_ids],
        prevent_initial_call=True,
    )


@_panel_callback(category_panel.RENAME_SAVE_ID, category_panel.NAME_BOX_ID)
def save_name(n_clicks: int | None, name: str, new_name: str | None) -> tuple:
    """Rename the opened category everywhere.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category.
        new_name: The New name box.

    Returns:
        The message and the list, opened at the new name.
    """
    if not n_clicks:
        raise PreventUpdate
    return _save(
        lambda connection: category_changes.rename_category(
            connection, name, new_name or ""
        ),
        category_panel.CATEGORY_SAVED_MESSAGE,
        (new_name or "").strip(),
    )


@_panel_callback(category_panel.MOVE_SAVE_ID, category_panel.GROUP_BOX_ID)
def save_group(n_clicks: int | None, name: str, group_name: str | None) -> tuple:
    """Move the opened category to another group.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category.
        group_name: The Group box; a new name makes a new group.

    Returns:
        The message and the list, still opened.
    """
    if not n_clicks:
        raise PreventUpdate
    return _save(
        lambda connection: categories.set_group(connection, name, group_name or ""),
        category_panel.CATEGORY_SAVED_MESSAGE,
        name,
    )


@_panel_callback(category_panel.MEANING_SAVE_ID, category_panel.MEANING_BOX_ID)
def save_meaning(n_clicks: int | None, name: str, meaning: str | None) -> tuple:
    """Save the opened category's meaning.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category.
        meaning: The Meaning box; empty text clears it.

    Returns:
        The message and the list, still opened.
    """
    if not n_clicks:
        raise PreventUpdate
    return _save(
        lambda connection: categories.set_meaning(connection, name, meaning),
        category_panel.CATEGORY_SAVED_MESSAGE,
        name,
    )


@_panel_callback(category_panel.DELETE_ID)
def delete_open_category(n_clicks: int | None, name: str) -> tuple:
    """Delete the opened category, if nothing uses it.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category.

    Returns:
        The message and the list.
    """
    if not n_clicks:
        raise PreventUpdate
    return _save(
        lambda connection: categories.delete_category(connection, name),
        category_panel.CATEGORY_DELETED_MESSAGE,
        None,
    )


@dash.callback(
    dash.Output(categories_view.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(categories_view.LIST_ID, "children", allow_duplicate=True),
    dash.Output(category_panel.GROUP_QUESTION_ID, "children"),
    dash.Input(category_panel.GROUP_SAVE_ID, "n_clicks"),
    dash.State(category_panel.OPEN_NAME_ID, "value"),
    dash.State(category_panel.GROUP_OLD_ID, "value"),
    dash.State(category_panel.GROUP_NAME_BOX_ID, "value"),
    dash.State(category_panel.GROUP_COLOR_ID, "value"),
    dash.State(category_panel.GROUP_COLOR_BEFORE_ID, "value"),
    prevent_initial_call=True,
)
def save_group_name(
    n_clicks: int | None,
    name: str,
    group_name: str,
    new_name: str | None,
    color_number: int | None = None,
    color_before: int | None = None,
) -> tuple:
    """Rename or color a whole group, or first ask when that would join two groups.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category.
        group_name: The group as it was when the form was opened.
        new_name: The box with its new name.
        color_number: The chosen color, or None.
        color_before: The color that was chosen when the form was opened.

    Returns:
        The message, the list, and the question (or None).
    """
    if not n_clicks:
        raise PreventUpdate
    with open_connection() as connection:
        other = category_changes.find_group(connection, new_name or "", group_name)
        count = category_changes.count_in_group(connection, group_name)
    # A color nobody touched is not sent, so a name can be saved without undoing what
    # another window did to the colors meanwhile.
    new_color = None if color_number == color_before else color_number
    if other is not None:
        question = category_panel.join_question(
            group_name, other, count, is_color_chosen=new_color is not None
        )
        return None, dash.no_update, question
    message, rows = _save(
        lambda connection: category_changes.rename_group(
            connection, group_name, new_name or "", color_number=new_color
        ),
        category_panel.GROUP_SAVED_MESSAGE,
        name,
    )
    return message, rows, None


@dash.callback(
    dash.Output(category_panel.GROUP_COLOR_NOTE_ID, "children"),
    dash.Input(category_panel.GROUP_COLOR_ID, "value"),
    dash.State(category_panel.GROUP_OLD_ID, "value"),
    prevent_initial_call=True,
)
def show_group_color_note(color_number: int | None, group_name: str) -> str:
    """Say before saving which other group would get another color.

    Args:
        color_number: The chosen color, or None.
        group_name: The group whose form is open.

    Returns:
        The sentence, or "" when no other group changes.
    """
    if color_number is None:
        return ""
    with open_connection() as connection:
        numbers = group_colors.read_numbers(connection)
    return category_panel.group_color_note(numbers, group_name, color_number)


@_panel_callback(
    category_panel.GROUP_JOIN_ID,
    category_panel.GROUP_OLD_ID,
    category_panel.GROUP_JOIN_NAME_ID,
)
def join_groups(n_clicks: int | None, name: str, group_name: str, other: str) -> tuple:
    """Put all categories of one group in another, after the question.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category.
        group_name: The group that goes away.
        other: The group the question named.

    Returns:
        The message and the list, still opened.
    """
    if not n_clicks:
        raise PreventUpdate
    return _save(
        lambda connection: category_changes.rename_group(
            connection, group_name, other, join=True
        ),
        category_panel.GROUP_SAVED_MESSAGE,
        name,
    )


@dash.callback(
    dash.Output(category_panel.MERGE_WARNING_ID, "children"),
    dash.Input(category_panel.MERGE_TARGET_ID, "value"),
    dash.State(category_panel.OPEN_NAME_ID, "value"),
    prevent_initial_call=True,
)
def show_merge_warning(target: str | None, name: str) -> object:
    """Work out what the merge would change, and show it. Nothing is stored.

    Args:
        target: The category to merge into.
        name: The opened category, which would go away.

    Returns:
        The warning with its buttons, or why the two cannot be merged.
    """
    if not target:
        return None
    with open_connection() as connection:
        try:
            preview = category_changes.preview_merge(connection, name, target)
        except categories.CategoryError as error:
            return error_alert(str(error))
        except sqlite3.Error:
            return error_alert(category_panel.SAVE_FAILED_MESSAGE)
    return category_panel.merge_warning(target, preview)


@_panel_callback(category_panel.MERGE_ID, category_panel.MERGE_CONFIRMED_ID)
def merge_open_category(n_clicks: int | None, name: str, target: str) -> tuple:
    """Make a backup, then merge the opened category into the other one.

    Args:
        n_clicks: Click count; empty when the button was only just drawn.
        name: The opened category, which goes away.
        target: The category the warning named.

    Returns:
        The message and the list, opened at the category that stayed. When the
        backup fails, nothing is merged.
    """
    if not n_clicks:
        raise PreventUpdate
    try:
        back_up_before_merge()
    except backup.BackupError, sqlite3.Error, OSError:
        return error_alert(category_panel.BACKUP_FAILED_MESSAGE), dash.no_update
    return _save(
        lambda connection: category_changes.merge_categories(connection, name, target),
        category_panel.MERGED_MESSAGE.format(source=name, target=target),
        target,
    )
