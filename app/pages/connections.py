"""Data Management > Connections: linking accounts to the bank-data services.

One folded line per service (SimpleFIN, Enable Banking). Opened, it holds that
service's linked accounts and everything that can be done with it. This is the
only page that looks at the saved secrets, and only to say whether a service is
set up.

Like every page file, this only arranges pieces and holds short callbacks; the
logic lives in `app/components/` and `finance/`.
"""

import datetime
import sqlite3

import dash
import dash_bootstrap_components as dbc
from dash import html

from app import run_mode
from app.components import (
    connection_card,
    enable_banking_area,
    link_cells,
    page_heading,
    simplefin_area,
    sync_area,
)
from app.components.messages import error_alert, success_alert, warning_alert
from app.database import open_connection
from finance import credentials, data_status
from finance.sync import (
    consents,
    daily_job,
    enable_banking,
    enable_banking_setup,
    links,
    problems,
    simplefin,
    simplefin_setup,
    status,
)

dash.register_page(
    __name__,
    path="/data/connections",
    name="Connections",
    order=12,
    menu_tab="/data",
    menu_label="Connections",
    menu_icon="connections",
)

# The services, in the order their cards are shown.
SERVICES = ("simplefin", "enable_banking")
# A problem with one of these actions is fixed here, so the service's dot says so.
ACTIONS_FIXED_HERE = (problems.ACTION_RENEW, problems.ACTION_CONNECTIONS)


def layout(open: str | None = None, **_query: str) -> html.Div:  # noqa: A002
    """Build the page (Dash calls this each time the page is visited).

    Args:
        open: From the address, `?open=simplefin` or `?open=enable_banking`:
            the card to start opened. Anything else opens none.
        _query: Any other words in the address; they are ignored.

    Returns:
        The heading, then one card per service.
    """
    bank_state, unsafe_key_message = _enable_banking_state()
    can_renew = bank_state == enable_banking_area.STATE_READY
    simplefin_state, unsafe_message = _simplefin_state()
    with open_connection() as connection:
        account_links = links.list_links(connection)
        permission_view = _permission_view(connection, can_renew)
        counts = status.requests_in_last_run(connection)
        state_lines = _state_lines(connection, simplefin_state, bank_state)

    areas = {
        "simplefin": simplefin_area.build_simplefin_area(
            simplefin_state, unsafe_message
        ),
        "enable_banking": enable_banking_area.build_enable_banking_area(
            bank_state, unsafe_key_message, permission_view
        ),
    }
    cards = []
    for service in SERVICES:
        linked = sync_area.service_links(account_links, service)
        contents = [
            html.Div(
                sync_area.build_links_table(linked),
                id=sync_area.links_box_id(service),
            ),
            areas[service],
            connection_card.request_count_text(service, counts),
        ]
        state_line = state_lines[service]
        card = connection_card.build_card(
            service, state_line, contents, open == service
        )
        cards.append(card)
    return html.Div([page_heading.heading("Connections"), *cards])


def _state_words(
    service: str, state: str, linked_count: int, consent_lines: list
) -> tuple[list[str], str]:
    """Choose what a service's closed card says, and its dot.

    Args:
        service: The service word.
        state: The service area's `STATE_*` word.
        linked_count: How many app accounts are linked to it.
        consent_lines: The bank permissions (Enable Banking only).

    Returns:
        The parts of the line and a `data_status.DOT_*` word.
    """
    # Both areas use the same words for debug mode and an unsafe secret.
    if state == simplefin_area.STATE_DEBUG:
        return [connection_card.DEBUG_TEXT], data_status.DOT_WAITING
    if state == simplefin_area.STATE_UNSAFE:
        return [connection_card.UNSAFE_TEXT], data_status.DOT_NEEDS_YOU
    if state == simplefin_area.STATE_NOT_CONNECTED:
        return [connection_card.NOT_CONNECTED_TEXT], data_status.DOT_WAITING
    if state == enable_banking_area.STATE_NOT_SET_UP:
        return [connection_card.NOT_SET_UP_TEXT], data_status.DOT_WAITING

    words = connection_card.connected_words(linked_count, consent_lines)
    if service == "enable_banking" and not consent_lines:
        words.append(connection_card.NO_PERMISSION_TEXT)
    return words, data_status.DOT_OK


def _state_lines(
    connection: sqlite3.Connection, simplefin_state: str, bank_state: str
) -> dict[str, list]:
    """Build both services' state lines.

    Args:
        connection: An open connection.
        simplefin_state: The SimpleFIN area's state.
        bank_state: The Enable Banking area's state.

    Returns:
        Service word -> the pieces of its line.
    """
    now = datetime.datetime.now().astimezone()
    account_links = links.list_links(connection)
    found = problems.list_problems(connection, daily_job.is_installed(), now)
    need_you = {
        problem.service for problem in found if problem.action in ACTIONS_FIXED_HERE
    }
    bank_lines = consents.consent_lines(connection, now)
    states = {"simplefin": simplefin_state, "enable_banking": bank_state}

    lines = {}
    for service, state in states.items():
        linked_count = len(sync_area.service_links(account_links, service))
        consent_lines = bank_lines if service == "enable_banking" else []
        words, dot = _state_words(service, state, linked_count, consent_lines)
        if service in need_you:
            dot = data_status.DOT_NEEDS_YOU
        lines[service] = connection_card.build_state(words, dot)
    return lines


@dash.callback(
    dash.Output(connection_card.state_id("simplefin"), "children"),
    dash.Output(connection_card.state_id("enable_banking"), "children"),
    dash.Input(sync_area.links_box_id("simplefin"), "children"),
    dash.Input(sync_area.links_box_id("enable_banking"), "children"),
    dash.Input(simplefin_area.STATUS_ID, "children"),
    dash.Input(enable_banking_area.PERMISSIONS_ID, "children"),
    prevent_initial_call=True,
)
def refresh_state_lines(*_changed: object) -> tuple[list, list]:
    """Rewrite both state lines after a link, a connect or a new permission.

    Args:
        _changed: The parts that changed (only used as triggers).

    Returns:
        SimpleFIN's line and Enable Banking's line.
    """
    simplefin_state, _message = _simplefin_state()
    bank_state, _key_message = _enable_banking_state()
    with open_connection() as connection:
        lines = _state_lines(connection, simplefin_state, bank_state)
    return lines["simplefin"], lines["enable_banking"]


def _simplefin_state() -> tuple[str, str]:
    """Work out which state the SimpleFIN area shows.

    In debug mode the secret is not even looked at.

    Returns:
        A `simplefin_area.STATE_*` word, and the unsafe-secret message (empty
        unless the state is `STATE_UNSAFE`).
    """
    if run_mode.is_debug():
        return simplefin_area.STATE_DEBUG, ""
    try:
        connected = simplefin_setup.is_connected()
    except credentials.UnsafeSecretError as error:
        # Its message names the file and the chmod to run, never a secret.
        return simplefin_area.STATE_UNSAFE, str(error)
    if connected:
        return simplefin_area.STATE_CONNECTED, ""
    return simplefin_area.STATE_NOT_CONNECTED, ""


def _enable_banking_state() -> tuple[str, str]:
    """Work out which state the Enable Banking area shows.

    In debug mode the key is not even looked at.

    Returns:
        An `enable_banking_area.STATE_*` word, and the unsafe-secret message
        (empty unless the state is `STATE_UNSAFE`).
    """
    if run_mode.is_debug():
        return enable_banking_area.STATE_DEBUG, ""
    try:
        is_set_up = enable_banking_setup.is_set_up()
    except credentials.UnsafeSecretError as error:
        # Its message names the file and the chmod to run, never a secret.
        return enable_banking_area.STATE_UNSAFE, str(error)
    if is_set_up:
        return enable_banking_area.STATE_READY, ""
    return enable_banking_area.STATE_NOT_SET_UP, ""


def _permission_view(
    connection: sqlite3.Connection, can_renew: bool
) -> enable_banking_area.PermissionView:
    """Collect what the Enable Banking area's lists are built from.

    Args:
        connection: An open connection.
        can_renew: False when no login can be started.

    Returns:
        The permissions, the accounts they cover, and the links.
    """
    now = datetime.datetime.now().astimezone()
    return enable_banking_area.PermissionView(
        consent_lines=consents.consent_lines(connection, now),
        bank_consents=consents.list_consents(connection),
        account_links=links.list_links(connection),
        linkable=links.linkable_accounts(connection),
        can_renew=can_renew,
        is_linking_on=enable_banking.READER_IS_CHECKED,
    )


@dash.callback(
    dash.Input({"type": sync_area.AUTO_SYNC_SWITCH_TYPE, "link": dash.ALL}, "value"),
    prevent_initial_call=True,
)
def switch_automatic_sync(_values: list[bool]) -> None:
    """Store a changed "Automatic sync" switch.

    The switch already shows its own new state, so this callback has no
    output. `dash.ctx.triggered_id` says which switch changed (its id is a
    dictionary holding the link's number).

    Args:
        _values: Every switch's value (the changed one is read from `ctx`).
    """
    changed = dash.ctx.triggered_id
    if changed is None:
        return
    link_id = changed["link"]
    switch_is_on = bool(dash.ctx.triggered[0]["value"])
    with open_connection() as connection:
        links.set_automatic_sync(connection, link_id, switch_is_on)


@dash.callback(
    dash.Output(simplefin_area.MESSAGE_ID, "children"),
    dash.Output(simplefin_area.TOKEN_ID, "value"),
    dash.Output(simplefin_area.STATUS_ID, "children"),
    dash.Input(simplefin_area.CONNECT_ID, "n_clicks"),
    dash.State(simplefin_area.TOKEN_ID, "value"),
    prevent_initial_call=True,
)
def connect_simplefin(_clicks: int | None, token_text: str | None):
    """Claim the pasted setup token and save SimpleFIN's access address.

    The token field is ALWAYS emptied, whether Connect worked or not, so the
    token does not stay on the page.

    Args:
        _clicks: The Connect button's click count (only used as the trigger).
        token_text: What was pasted into the token field.

    Returns:
        The message, the emptied token field, and the connection line (only
        changed after a successful Connect). In debug mode only the message:
        nothing is sent.
    """
    cleared_field = ""
    if run_mode.is_debug():
        message = warning_alert(simplefin_area.DEBUG_MESSAGE)
        return message, cleared_field, dash.no_update

    try:
        with open_connection() as connection:
            simplefin_setup.connect(connection, token_text or "")
    except (simplefin_setup.SetupError, credentials.UnsafeSecretError) as error:
        # Both messages are fixed texts that hold no token or address.
        return error_alert(str(error)), cleared_field, dash.no_update

    connected_line = simplefin_area.build_connection_status(
        simplefin_area.STATE_CONNECTED
    )
    message = success_alert(simplefin_area.CONNECTED_MESSAGE)
    return message, cleared_field, connected_line


def _was_pressed() -> bool:
    """Say whether the callback fired because a button was really clicked.

    Dash also fires a callback when its button is newly drawn on the page (by
    another callback). The click count is then empty, and nothing must happen.
    """
    return dash.ctx.triggered_id is not None and bool(dash.ctx.triggered[0]["value"])


@dash.callback(
    dash.Output(simplefin_area.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(simplefin_area.ACCOUNTS_ID, "children"),
    dash.Input(simplefin_area.SHOW_ID, "n_clicks"),
    prevent_initial_call=True,
)
def show_simplefin_accounts(clicks: int | None):
    """Ask SimpleFIN which accounts it has and show them for linking.

    Args:
        clicks: The Show button's click count; empty when the button was only
            just drawn, and then no request is sent.

    Returns:
        The message (empty on success) and the account table.
    """
    if not clicks:
        return dash.no_update, dash.no_update
    if run_mode.is_debug():
        return warning_alert(simplefin_area.DEBUG_MESSAGE), dash.no_update

    try:
        with open_connection() as connection:
            found = simplefin.list_accounts(connection)
            account_links = links.list_links(connection)
            linkable = links.linkable_accounts(connection)
    except simplefin.LIST_ERRORS as error:
        return error_alert(simplefin.describe_failure(error)), dash.no_update

    table = simplefin_area.build_account_table(found, account_links, linkable)
    return None, table


def _chosen_account(
    pressed: dict, choices: list[str | None], choice_ids: list[dict]
) -> str | None:
    """Find what was picked in the dropdown of the row whose Link was pressed.

    Args:
        pressed: The pressed button's id.
        choices: Every dropdown's value.
        choice_ids: Every dropdown's id, in the same order.

    Returns:
        The chosen app account id as text, or None.
    """
    for choice, choice_id in zip(choices, choice_ids, strict=True):
        if choice_id["account"] == pressed["account"]:
            return choice
    return None


def _link_chosen(pressed: dict, choice: str | None, service: str) -> dbc.Alert:
    """Link the pressed row's account and say how it went.

    Args:
        pressed: The pressed button's id (the service's ID and the currency).
        choice: The chosen app account id as text, or None.
        service: The service word, such as `simplefin`.

    Returns:
        "Linked.", or the refusal as an error.
    """
    if not choice:
        return error_alert(link_cells.CHOOSE_ACCOUNT_MESSAGE)
    try:
        with open_connection() as connection:
            links.link_account(
                connection,
                int(choice),
                service,
                pressed["account"],
                service_currency=pressed["currency"],
            )
    except ValueError as error:
        return error_alert(f"Not linked: {error}.")
    return success_alert(link_cells.LINKED_MESSAGE)


def _link_pressed_row(
    area_cells: link_cells.LinkCells,
    choices: list[str | None],
    choice_ids: list[dict],
    cell_ids: list[dict],
):
    """Link the row whose Link button was pressed, and redraw what changed.

    The rows already on the page are reused: only their "Link to" cells are
    rebuilt, so no new request is sent to the service. Both services' Link
    callbacks use this.

    Args:
        area_cells: The area the button belongs to.
        choices: Every dropdown's value.
        choice_ids: Every dropdown's id, in the same order.
        cell_ids: Every "Link to" cell's id.

    Returns:
        The message, that service's linked accounts and every cell's new content.
    """
    if not _was_pressed():
        no_change = dash.no_update
        return no_change, no_change, [no_change] * len(cell_ids)

    pressed = dash.ctx.triggered_id
    choice = _chosen_account(pressed, choices, choice_ids)
    message = _link_chosen(pressed, choice, area_cells.service)
    with open_connection() as connection:
        account_links = links.list_links(connection)
        linkable = [
            account
            for account in links.linkable_accounts(connection)
            if area_cells.offers(account)
        ]

    cells = [
        area_cells.build(cell["account"], cell["currency"], account_links, linkable)
        for cell in cell_ids
    ]
    linked = sync_area.service_links(account_links, area_cells.service)
    return message, sync_area.build_links_table(linked), cells


@dash.callback(
    dash.Output(simplefin_area.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(sync_area.links_box_id("simplefin"), "children"),
    dash.Output(
        {"type": simplefin_area.CELL_TYPE, "account": dash.ALL, "currency": dash.ALL},
        "children",
    ),
    dash.Input(
        {
            "type": simplefin_area.LINK_BUTTON_TYPE,
            "account": dash.ALL,
            "currency": dash.ALL,
        },
        "n_clicks",
    ),
    dash.State(
        {"type": simplefin_area.CHOICE_TYPE, "account": dash.ALL, "currency": dash.ALL},
        "value",
    ),
    dash.State(
        {"type": simplefin_area.CHOICE_TYPE, "account": dash.ALL, "currency": dash.ALL},
        "id",
    ),
    dash.State(
        {"type": simplefin_area.CELL_TYPE, "account": dash.ALL, "currency": dash.ALL},
        "id",
    ),
    prevent_initial_call=True,
)
def link_simplefin_account(
    _clicks: list[int | None],
    choices: list[str | None],
    choice_ids: list[dict],
    cell_ids: list[dict],
):
    """Link a SimpleFIN account (see `_link_pressed_row`).

    Args:
        _clicks: Every Link button's click count.
        choices: Every dropdown's value.
        choice_ids: Every dropdown's id, in the same order.
        cell_ids: Every "Link to" cell's id.

    Returns:
        The message, the linked-accounts table and every cell's new content.
    """
    return _link_pressed_row(simplefin_area.LINK_CELLS, choices, choice_ids, cell_ids)


@dash.callback(
    dash.Output(sync_area.links_box_id("simplefin"), "children", allow_duplicate=True),
    dash.Output(
        sync_area.links_box_id("enable_banking"), "children", allow_duplicate=True
    ),
    dash.Input({"type": sync_area.UNLINK_BUTTON_TYPE, "link": dash.ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def unlink_account(_clicks: list[int | None]):
    """Remove the link whose Unlink button was pressed.

    Args:
        _clicks: Every Unlink button's click count.

    Returns:
        Each service's linked accounts, SimpleFIN's first.
    """
    if not _was_pressed():
        return dash.no_update, dash.no_update

    with open_connection() as connection:
        links.unlink_account(connection, dash.ctx.triggered_id["link"])
        account_links = links.list_links(connection)
    tables = [
        sync_area.build_links_table(sync_area.service_links(account_links, service))
        for service in SERVICES
    ]
    return tuple(tables)


# --- Enable Banking ---------------------------------------------------------------

# What these steps can refuse with. Both messages are fixed texts that hold no
# key, code or address.
ENABLE_BANKING_ERRORS = (
    enable_banking_setup.SetupError,
    credentials.UnsafeSecretError,
)


@dash.callback(
    dash.Output(enable_banking_area.MESSAGE_ID, "children"),
    dash.Output(enable_banking_area.BANK_ID, "options"),
    dash.Output(enable_banking_area.BANK_ID, "value"),
    dash.Input(enable_banking_area.SHOW_BANKS_ID, "n_clicks"),
    dash.State(enable_banking_area.COUNTRY_ID, "value"),
    prevent_initial_call=True,
)
def show_banks(clicks: int | None, country: str | None):
    """Ask Enable Banking which banks of the chosen country it offers.

    Args:
        clicks: The button's click count; empty when it was only just drawn,
            and then nothing is sent.
        country: The chosen country's code.

    Returns:
        The message (empty on success), the bank box's options, and no bank
        chosen yet.
    """
    if not clicks:
        return dash.no_update, dash.no_update, dash.no_update
    if run_mode.is_debug():
        message = warning_alert(enable_banking_area.DEBUG_MESSAGE)
        return message, dash.no_update, dash.no_update

    try:
        with open_connection() as connection:
            banks = enable_banking_setup.list_banks(connection, country or "")
    except ENABLE_BANKING_ERRORS as error:
        return error_alert(str(error)), dash.no_update, dash.no_update
    return None, [{"label": bank.name, "value": bank.name} for bank in banks], None


@dash.callback(
    dash.Output(enable_banking_area.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(enable_banking_area.LOGIN_LINK_ID, "children"),
    dash.Input(enable_banking_area.START_ID, "n_clicks"),
    dash.Input(
        {
            "type": enable_banking_area.RENEW_BUTTON_TYPE,
            "bank": dash.ALL,
            "country": dash.ALL,
        },
        "n_clicks",
    ),
    dash.State(enable_banking_area.BANK_ID, "value"),
    dash.State(enable_banking_area.COUNTRY_ID, "value"),
    prevent_initial_call=True,
)
def start_bank_login(
    _clicks: int | None,
    _renew_clicks: list[int | None],
    bank_name: str | None,
    country: str | None,
):
    """Start a bank login and show the link to the bank's own login page.

    "Start bank login" uses the chosen bank; "Renew" uses its own row's bank.

    Args:
        _clicks: The Start button's click count (only a trigger).
        _renew_clicks: Every Renew button's click count (only triggers).
        bank_name: The chosen bank.
        country: The chosen country's code.

    Returns:
        The message (empty on success) and the link. An older link is taken
        away when a login fails, because it would no longer work.
    """
    if not _was_pressed():
        return dash.no_update, dash.no_update
    if run_mode.is_debug():
        return warning_alert(enable_banking_area.DEBUG_MESSAGE), None

    # A Renew button's id is a dictionary that names its bank.
    pressed = dash.ctx.triggered_id
    if isinstance(pressed, dict):
        bank_name, country = pressed["bank"], pressed["country"]
    if not bank_name or not country:
        return error_alert(enable_banking_area.CHOOSE_BANK_MESSAGE), None

    try:
        with open_connection() as connection:
            login_address = enable_banking_setup.start_login(
                connection, bank_name, country
            )
    except ENABLE_BANKING_ERRORS as error:
        return error_alert(str(error)), None
    return None, enable_banking_area.build_login_link(bank_name, login_address)


@dash.callback(
    dash.Output(enable_banking_area.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(enable_banking_area.ADDRESS_ID, "value"),
    dash.Output(enable_banking_area.LOGIN_LINK_ID, "children", allow_duplicate=True),
    dash.Output(enable_banking_area.PERMISSIONS_ID, "children"),
    dash.Input(enable_banking_area.FINISH_ID, "n_clicks"),
    dash.State(enable_banking_area.ADDRESS_ID, "value"),
    prevent_initial_call=True,
)
def finish_bank_login(clicks: int | None, pasted_address: str | None):
    """Finish a bank login with the address the browser ended on.

    The box is ALWAYS emptied, whether this worked or not: the address holds a
    one-time code that must not stay on the page.

    Args:
        clicks: The Finish button's click count; empty when it was only just
            drawn.
        pasted_address: What was pasted into the box.

    Returns:
        The message, the emptied box, the login link (taken away after a
        success) and the permissions.
    """
    no_change, emptied_box = dash.no_update, ""
    if not clicks:
        return no_change, no_change, no_change, no_change
    if run_mode.is_debug():
        message = warning_alert(enable_banking_area.DEBUG_MESSAGE)
        return message, emptied_box, no_change, no_change

    try:
        with open_connection() as connection:
            consent = enable_banking_setup.finish_login(
                connection, pasted_address or ""
            )
            view = _permission_view(connection, can_renew=True)
    except ENABLE_BANKING_ERRORS as error:
        return error_alert(str(error)), emptied_box, no_change, no_change
    except sqlite3.Error:
        # Caught here too, so the box is emptied even when saving goes wrong.
        message = error_alert(enable_banking_area.NOT_SAVED_MESSAGE)
        return message, emptied_box, no_change, no_change

    return (
        success_alert(f"Permission saved for {consent.bank_name}."),
        emptied_box,
        None,
        enable_banking_area.build_permissions(view),
    )


def _bank_row_ids(piece_type: str) -> dict:
    """Match one piece of every covered account's row (`dash.ALL` = any)."""
    return {"type": piece_type, "account": dash.ALL, "currency": dash.ALL}


@dash.callback(
    dash.Output(enable_banking_area.MESSAGE_ID, "children", allow_duplicate=True),
    dash.Output(
        sync_area.links_box_id("enable_banking"), "children", allow_duplicate=True
    ),
    dash.Output(_bank_row_ids(enable_banking_area.LINK_CELLS.cell_type), "children"),
    dash.Input(_bank_row_ids(enable_banking_area.LINK_CELLS.button_type), "n_clicks"),
    dash.State(_bank_row_ids(enable_banking_area.LINK_CELLS.choice_type), "value"),
    dash.State(_bank_row_ids(enable_banking_area.LINK_CELLS.choice_type), "id"),
    dash.State(_bank_row_ids(enable_banking_area.LINK_CELLS.cell_type), "id"),
    prevent_initial_call=True,
)
def link_enable_banking_account(
    _clicks: list[int | None],
    choices: list[str | None],
    choice_ids: list[dict],
    cell_ids: list[dict],
):
    """Link one of the covered accounts (see `_link_pressed_row`).

    Args:
        _clicks: Every Link button's click count.
        choices: Every dropdown's value.
        choice_ids: Every dropdown's id, in the same order.
        cell_ids: Every "Link to" cell's id.

    Returns:
        The message, the linked-accounts table and every cell's new content.
    """
    return _link_pressed_row(
        enable_banking_area.LINK_CELLS, choices, choice_ids, cell_ids
    )
