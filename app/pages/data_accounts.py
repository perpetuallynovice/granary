"""Data Management > Accounts: one line per account; one can be opened.

Like every page file, this only arranges pieces and holds short callbacks; the
logic lives in `app/components/` and `finance/`. A *callback* reads inputs,
calls one `finance/` function, and hands the result to a display piece.
"""

import datetime
import sqlite3

import dash
from dash import html

from app import theme
from app.components import (
    accounts,
    balance_history_area,
    file_days,
    page_heading,
    people_choice,
    start_page,
)
from app.components.accounts import (
    build_add_account_form,
    build_groups,
    build_settings_form,
    chosen_format,
    chosen_type,
)
from app.components.messages import error_alert, success_alert, warning_alert
from app.database import open_connection
from finance import (
    past_values,
    people,
    queries,
    records,
    schwab_files,
    typed_dates,
)
from finance.sync import snapshots

CHOOSE_ACCOUNT_MESSAGE = "Choose an account first."
CHOOSE_TYPE_MESSAGE = "Choose the account's type first. Nothing was saved."
SETTINGS_SAVED_MESSAGE = "Settings saved."

dash.register_page(
    __name__,
    path="/data/accounts",
    name="Accounts",
    order=11,
    menu_tab="/data",
    menu_label="Accounts",
    menu_icon="accounts",
)


def _values_of(connection: sqlite3.Connection, account_id: int) -> list:
    """Give one account's typed past values, newest first."""
    return [
        value
        for value in past_values.list_past_values(connection)
        if value.account_id == account_id
    ]


def _panel(
    connection: sqlite3.Connection, account: dict, saved_note: object
) -> html.Div:
    """Build what shows under the opened account.

    Args:
        connection: An open connection.
        account: The account, one row of `queries.list_account_statuses`.
        saved_note: What to say after a settings save, or None.

    Returns:
        Two halves side by side: the settings with the Schwab files (if there are
        any), and the past balances.
    """
    account_id = int(account["account_id"])
    history = balance_history_area.build_section(
        _values_of(connection, account_id),
        queries.get_month_end_balances(connection, account_id),
        datetime.date.today(),
    )
    files = file_days.build_section(schwab_files.list_files(connection, account_id))
    household = people.read_household(connection)
    form = build_settings_form(account, household, saved_note)
    settings = html.Div([form, files])
    return html.Div(
        [settings, history],
        className=theme.ACCOUNT_PANEL_CLASS,
    )


def _account_cards(
    connection: sqlite3.Connection,
    open_value: str | None,
    saved_note: object = None,
) -> list:
    """Read the accounts and draw their lines, with one opened if asked.

    Args:
        connection: An open connection.
        open_value: The id of the account to open, as text. Anything that is
            not one of the accounts opens nothing.
        saved_note: What to say in the opened account after a save.

    Returns:
        The cards of account lines.
    """
    frame = queries.list_account_statuses(connection)
    open_id, panel = None, None
    for account in frame.to_dict("records"):
        if str(account["account_id"]) == open_value:
            open_id = account["account_id"]
            panel = _panel(connection, account, saved_note)
    balances = snapshots.latest_balances(connection)
    household = people.read_household(connection)
    return build_groups(frame, balances, household, open_id, panel)


def layout(
    open: str | None = None,  # noqa: A002
    add: str | None = None,
    **_query: str,
) -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Args:
        open: From the address, `?open=<account id>`: the account to open.
        add: From the address, `?add=1`: unfold "Add an account", as the start does.
        _query: Any other words in the address; they are ignored.

    Returns:
        The heading, the folded "Add an account" form, and the account lines.
    """
    with open_connection() as connection:
        cards = _account_cards(connection, open)
        household = people.read_household(connection)
    add_account_fold = html.Details(
        [
            html.Summary("Add an account", className=theme.BUTTON_SUMMARY_CLASS),
            build_add_account_form(household),
        ],
        className=theme.ADD_FOLD_CLASS,
    )
    if add == "1":
        add_account_fold.open = True
    return html.Div(
        [
            page_heading.heading("Accounts", add_account_fold),
            html.Div(cards, id=accounts.LIST_ID),
        ]
    )


def _create_account(
    name: str,
    bank: str,
    owner: str | list[str] | None,
    currency: str,
    format_value: str | None,
    type_value: str | None,
) -> list[str]:
    """Turn the drop-downs' choices into finance values, then add the account.

    Returns:
        The list of problems; empty means the account was added.
    """
    export_format = chosen_format(format_value)
    account_type = chosen_type(type_value)
    with open_connection() as connection:
        household = people.read_household(connection)
        owner_ids = people_choice.chosen_people(household, owner)
        return records.add_account_from_form(
            connection, name, bank, owner_ids, currency, export_format, account_type
        )


@dash.callback(
    dash.Output(accounts.MESSAGE_ID, "children"),
    dash.Output(accounts.LIST_ID, "children"),
    dash.Output(accounts.NAME_ID, "value"),
    dash.Output(accounts.BANK_ID, "value"),
    dash.Output(accounts.CURRENCY_ID, "value"),
    dash.Input(accounts.SAVE_ID, "n_clicks"),
    dash.State(accounts.NAME_ID, "value"),
    dash.State(accounts.BANK_ID, "value"),
    dash.State(accounts.OWNER_ID, "value"),
    dash.State(accounts.CURRENCY_ID, "value"),
    dash.State(accounts.FORMAT_ID, "value"),
    dash.State(accounts.TYPE_ID, "value"),
    prevent_initial_call=True,
)
def add_account(
    _clicks: int | None,
    name: str | None,
    bank: str | None,
    owner: str | list[str] | None,
    currency: str | None,
    format_value: str | None,
    type_value: str | None,
):
    """Add the account described by the form and refresh the list.

    Args:
        _clicks: The button's click count (only used as the trigger).
        name: The Name box.
        bank: The Bank box.
        owner: What was chosen in the menu, or the ticked people.
        currency: The Currency box.
        format_value: The chosen CSV format.
        type_value: The chosen account type.

    Returns:
        The message, the refreshed table, and the three text boxes (cleared
        after a good save, left alone otherwise).
    """
    # Dash also calls this when the button is first drawn, with no click yet.
    if not _clicks:
        return (dash.no_update,) * 5
    name_text, bank_text, currency_text = name or "", bank or "", currency or ""
    problems = _create_account(
        name_text, bank_text, owner, currency_text, format_value, type_value
    )
    if problems:
        no_change = dash.no_update
        return (
            [error_alert(problem) for problem in problems],
            no_change,
            no_change,
            no_change,
            no_change,
        )

    with open_connection() as connection:
        cards = _account_cards(connection, None)
        formats = queries.list_accounts(connection)["export_format"]
    added = success_alert(f"Added {name_text.strip()}.")
    takes_files = format_value != accounts.MANUAL_ONLY
    # After the first account, and the first one that takes files, say what comes next.
    if takes_files and formats.notna().sum() == 1:
        added = html.Div([added, start_page.upload_or_connect()])
    elif len(formats) == 1:
        added = html.Div([added, start_page.typed_entries_only()])
    # Name and Bank are cleared; Currency goes back to its starting value.
    return (
        added,
        cards,
        "",
        "",
        accounts.DEFAULT_CURRENCY,
    )


@dash.callback(
    dash.Output(accounts.SETTINGS_CONFIRM_ID, "className"),
    dash.Output(accounts.SETTINGS_MESSAGE_ID, "children"),
    dash.Input(accounts.SETTINGS_OWNER_ID, "value"),
    dash.Input(accounts.SETTINGS_LONG_TERM_ID, "value"),
    dash.Input(accounts.SETTINGS_TYPE_ID, "value"),
    prevent_initial_call=True,
)
def forget_waiting_confirmation(_owner: object, _long: object, _type: object):
    """Hide the confirm button when anything in the settings form changes.

    The button must only ever confirm exactly what its warning described.

    Args:
        _owner: The chosen owner (only used as a trigger, like the rest).
        _long: The long-term switch.
        _type: The chosen type.

    Returns:
        The hidden class and an empty message.
    """
    return accounts.CONFIRM_HIDDEN_CLASS, None


@dash.callback(
    dash.Output(accounts.SETTINGS_MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(accounts.SETTINGS_CONFIRM_ID, "className", allow_duplicate=True),
    # allow_duplicate=True lets this callback update an output that another
    # callback (add_account) also updates.
    dash.Output(accounts.LIST_ID, "children", allow_duplicate=True),
    dash.Input(accounts.SETTINGS_SAVE_ID, "n_clicks"),
    dash.Input(accounts.SETTINGS_CONFIRM_ID, "n_clicks"),
    dash.State(accounts.SETTINGS_ACCOUNT_ID, "value"),
    dash.State(accounts.SETTINGS_OWNER_ID, "value"),
    dash.State(accounts.SETTINGS_LONG_TERM_ID, "value"),
    dash.State(accounts.SETTINGS_TYPE_ID, "value"),
    prevent_initial_call=True,
)
def save_account_settings(
    _save_clicks: int | None,
    _confirm_clicks: int | None,
    account_id: str | None,
    owner: str | list[str] | None,
    is_long_term: bool | None,
    type_value: str | None,
):
    """Save the settings form; a change that moves past figures waits.

    A new owner, or a type that becomes or stops being "Credit card", is only
    saved once its warnings were confirmed.

    Args:
        _save_clicks: The Save button's click count (only a trigger).
        _confirm_clicks: The confirm button's click count (only a trigger).
        account_id: The chosen account, as text, or None.
        owner: What was chosen in the menu, or the ticked people.
        is_long_term: The long-term switch.
        type_value: The chosen type ("Brokerage" and "Not set" mean none).

    Returns:
        The message, the confirm button's class, and the account lines drawn
        again (unchanged when nothing was saved).
    """
    hidden, no_change = accounts.CONFIRM_HIDDEN_CLASS, dash.no_update
    # Dash also calls this when the buttons are first drawn, with no click yet.
    if not (_save_clicks or _confirm_clicks):
        return no_change, no_change, no_change
    if not account_id:
        return error_alert(CHOOSE_ACCOUNT_MESSAGE), hidden, no_change

    is_confirmed = dash.ctx.triggered_id == accounts.SETTINGS_CONFIRM_ID
    account_key, new_type = int(account_id), chosen_type(type_value)
    with open_connection() as connection:
        if records.is_type_missing(connection, account_key, new_type):
            return error_alert(CHOOSE_TYPE_MESSAGE), hidden, no_change
        household = people.read_household(connection)
        # One person is not asked, and then the only person is meant.
        chosen = people_choice.chosen_people(household, owner)
        owner_ids = people.people_or_only_one(household, chosen)
        problem = records.owner_problem(household, owner_ids)
        if problem is not None:
            return error_alert(problem), hidden, no_change
        warnings = records.settings_change_warnings(
            connection, account_key, owner_ids, new_type
        )
        if warnings and not is_confirmed:
            shown = accounts.CONFIRM_SHOWN_CLASS
            alerts = [warning_alert(warning) for warning in warnings]
            return alerts, shown, no_change
        records.save_settings_for(
            connection, account_key, owner_ids, bool(is_long_term), new_type
        )
        saved = success_alert(SETTINGS_SAVED_MESSAGE)
        cards = _account_cards(connection, account_id, saved)
    return None, hidden, cards


def _follow_owner_boxes(choice_id: str, line_id: str) -> None:
    """Register the callback that writes the line under the boxes for the owners.

    Args:
        choice_id: The menu or the boxes.
        line_id: The line.
    """

    @dash.callback(
        dash.Output(line_id, "children"),
        dash.Input(choice_id, "value"),
        prevent_initial_call=True,
    )
    def show_owner_line(value: str | list[str] | None) -> str:
        """Say who owns the account now. A menu needs no such line."""
        with open_connection() as connection:
            household = people.read_household(connection)
        if not people.can_tick_people(household):
            return ""
        chosen = people_choice.chosen_people(household, value)
        return accounts.owner_line(household, chosen)


_follow_owner_boxes(accounts.OWNER_ID, accounts.OWNER_LINE_ID)
_follow_owner_boxes(accounts.SETTINGS_OWNER_ID, accounts.SETTINGS_OWNER_LINE_ID)


@dash.callback(
    dash.Output(accounts.TYPE_ID, "options"),
    dash.Output(accounts.TYPE_ID, "value"),
    dash.Input(accounts.FORMAT_ID, "value"),
)
def show_types_for_format(format_value: str | None):
    """Offer only the account types that fit the chosen CSV format.

    Choosing "Schwab brokerage" leaves one choice, "Brokerage". Any other
    format brings the usual list back. The box is reset to its first choice
    either way, so a type picked for the old format is not carried over.

    Args:
        format_value: The chosen CSV format.

    Returns:
        The type box's options and its new value.
    """
    options = accounts.type_options_for_format(format_value)
    return options, options[0]["value"]


@dash.callback(
    dash.Output(accounts.FACTS_ID, "children"),
    dash.Input({"type": file_days.MESSAGE_TYPE, "upload": dash.ALL}, "children"),
    dash.State(accounts.SETTINGS_ACCOUNT_ID, "value"),
    prevent_initial_call=True,
)
def refresh_facts(messages: list, account_value: str | None) -> str:
    """Write how current the opened account is, after a file's day was saved.

    Args:
        messages: What stands under each file's field.
        account_value: The opened account's id (text), or None.

    Returns:
        The account's facts, read again.
    """
    if not file_days.was_a_day_saved(messages):
        return dash.no_update
    with open_connection() as connection:
        frame = queries.list_account_statuses(connection)
    for account in frame.to_dict("records"):
        if str(account["account_id"]) == account_value:
            return accounts.facts_text(account)
    return dash.no_update


def _was_pressed() -> bool:
    """Say whether the callback fired because a button was really clicked.

    Dash also fires a callback when its button is newly drawn on the page (by
    another callback). The click count is then empty, and nothing must happen.
    """
    return dash.ctx.triggered_id is not None and bool(dash.ctx.triggered[0]["value"])


# --- Balance history --------------------------------------------------------------
#
# They all act on the opened account (the hidden box in the settings form). Each
# callback opens one new connection and calls `finance/past_values.py` or
# `finance/queries.py`; nothing is worked out here.
#
# `Piece` is what a callback can put in an Output: a component, or `no_update`.
Piece = object


def _history_views(account_value: str | None) -> tuple[Piece, Piece]:
    """Read the opened account's typed values and month-end balances.

    Args:
        account_value: The account's id (text), or None.

    Returns:
        The list of typed values and the months, ready to show.
    """
    account_id = balance_history_area.chosen_account(account_value)
    with open_connection() as connection:
        values = _values_of(connection, account_id)
        month_ends = queries.get_month_end_balances(connection, account_id)
    return (
        balance_history_area.build_values_list(values),
        balance_history_area.build_months(month_ends),
    )


def _save_values(
    form: str,
    account_value: str | None,
    date_text: str | None,
    amount_text: str | None,
    pasted_text: str | None,
    agreed: str | None = None,
) -> tuple[Piece, Piece, Piece, Piece, Piece]:
    """Save one of the two forms, then refresh the list and the table.

    Args:
        form: `ONE_VALUE` or `PASTED_VALUES`.
        account_value: The chosen account (text), or None.
        date_text: What the date box shows.
        amount_text: The typed amount.
        pasted_text: The pasted lines.
        agreed: The confirmation of the Replace button, if that was pressed.

    Returns:
        The message, the list of typed values, the month-end table, the amount
        box and the paste box. A box is cleared after its save and kept after a
        refusal or a question, so it can be corrected.
    """
    account_id = balance_history_area.chosen_account(account_value)
    today = datetime.date.today()
    unchanged = (dash.no_update,) * 4
    try:
        with open_connection() as connection:
            if form == balance_history_area.PASTED_VALUES:
                result = past_values.add_pasted_values(
                    connection, account_id, pasted_text, today, agreed=agreed
                )
            else:
                result = past_values.add_past_value(
                    connection,
                    account_id,
                    typed_dates.read_typed_date(date_text),
                    amount_text,
                    today,
                    agreed=agreed,
                )
    except past_values.DayTakenError as taken:
        return (balance_history_area.replace_offer(taken, form), *unchanged)
    except (past_values.PastValueError, typed_dates.TypedDateError) as refusal:
        return (error_alert(str(refusal)), *unchanged)

    values_list, table = _history_views(account_value)
    message = balance_history_area.saved_message(result)
    if form == balance_history_area.PASTED_VALUES:
        return message, values_list, table, dash.no_update, ""
    return message, values_list, table, "", dash.no_update


def _saved_outputs() -> list:
    """Name what both save callbacks update."""
    area = balance_history_area
    return [
        dash.Output(area.MESSAGE_ID, "children", allow_duplicate=True),
        dash.Output(area.LIST_ID, "children", allow_duplicate=True),
        dash.Output(area.TABLE_ID, "children", allow_duplicate=True),
        dash.Output(area.AMOUNT_ID, "value", allow_duplicate=True),
        dash.Output(area.PASTE_ID, "value", allow_duplicate=True),
    ]


def _typed_states() -> list:
    """Name what both save callbacks read from the forms."""
    return [
        dash.State(accounts.SETTINGS_ACCOUNT_ID, "value"),
        dash.State(balance_history_area.DATE_ID, "value"),
        dash.State(balance_history_area.AMOUNT_ID, "value"),
        dash.State(balance_history_area.PASTE_ID, "value"),
    ]


@dash.callback(
    *_saved_outputs(),
    dash.Input(balance_history_area.SAVE_ID, "n_clicks"),
    dash.Input(balance_history_area.SAVE_PASTED_ID, "n_clicks"),
    *_typed_states(),
    prevent_initial_call=True,
)
def save_past_value(
    _clicks: int | None,
    _pasted_clicks: int | None,
    account_value: str | None,
    date_text: str | None,
    amount_text: str | None,
    pasted_text: str | None,
) -> tuple[Piece, Piece, Piece, Piece, Piece]:
    """Save the typed value, or the pasted values.

    Args:
        _clicks: "Save value"'s click count (only a trigger).
        _pasted_clicks: "Save all"'s click count (only a trigger).
        account_value: The chosen account (text), or None.
        date_text: What the date box shows.
        amount_text: The typed amount, or None.
        pasted_text: The pasted lines, or None.

    Returns:
        What `_save_values` returns.
    """
    # Dash also calls this when the buttons are first drawn, with no click yet.
    if not _was_pressed():
        return (dash.no_update,) * 5
    form = balance_history_area.ONE_VALUE
    if dash.ctx.triggered_id == balance_history_area.SAVE_PASTED_ID:
        form = balance_history_area.PASTED_VALUES
    return _save_values(form, account_value, date_text, amount_text, pasted_text)


@dash.callback(
    *_saved_outputs(),
    dash.Input(
        {"type": balance_history_area.REPLACE_TYPE, "form": dash.ALL, "seen": dash.ALL},
        "n_clicks",
    ),
    *_typed_states(),
    prevent_initial_call=True,
)
def replace_past_values(
    _clicks: list[int | None],
    account_value: str | None,
    date_text: str | None,
    amount_text: str | None,
    pasted_text: str | None,
) -> tuple[Piece, Piece, Piece, Piece, Piece]:
    """Save again, agreeing to the replacement the pressed button described.

    If the boxes changed since the question, the confirmation no longer fits: nothing
    is saved, and a new question or a short message is shown.
    """
    if not _was_pressed():
        return (dash.no_update,) * 5
    button = dash.ctx.triggered_id
    return _save_values(
        button["form"],
        account_value,
        date_text,
        amount_text,
        pasted_text,
        agreed=button["seen"],
    )


@dash.callback(
    dash.Output(balance_history_area.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(balance_history_area.LIST_ID, "children", allow_duplicate=True),
    dash.Output(balance_history_area.TABLE_ID, "children", allow_duplicate=True),
    dash.Input(
        {"type": balance_history_area.REMOVE_TYPE, "value": dash.ALL}, "n_clicks"
    ),
    dash.State(accounts.SETTINGS_ACCOUNT_ID, "value"),
    prevent_initial_call=True,
)
def remove_past_value(
    _clicks: list[int | None], account_value: str | None
) -> tuple[Piece, Piece, Piece]:
    """Remove the typed value whose Remove button was pressed.

    Args:
        _clicks: Every Remove button's click count.
        account_value: The chosen account (text), or None.

    Returns:
        A message, the list of typed values and the month-end table. The
        message says so when the value was already gone (removed in another
        window, for example).
    """
    if not _was_pressed():
        return dash.no_update, dash.no_update, dash.no_update

    with open_connection() as connection:
        was_removed = past_values.remove_past_value(
            connection, dash.ctx.triggered_id["value"]
        )
    values_list, table = _history_views(account_value)
    message = success_alert(balance_history_area.REMOVED_MESSAGE)
    if not was_removed:
        message = warning_alert(balance_history_area.ALREADY_REMOVED_MESSAGE)
    return message, values_list, table
