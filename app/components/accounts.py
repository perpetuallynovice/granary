"""Pieces of the Accounts page: one line per account, its settings, and options.

The lines and the upload dropdown are built from the table that
`queries.list_account_statuses` returns, so this file holds no SQL.

Each line is a link to `/data/accounts?open=<id>`. Clicking it draws the page
again with that one account opened, so the form and the past balances only ever
exist for one account at a time.
"""

from collections.abc import Collection

import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from app import theme
from app.components import people_choice, people_names
from finance import parsers, records
from finance.money import format_money
from finance.parsers.common import ACCOUNT_TYPE_LABELS, ACCOUNT_TYPES, INVESTMENT_KIND
from finance.people import Household, can_compare_people, can_tick_people
from finance.sync import snapshots

# Select values are text, so choices such as "manual entries only" and
# "suggested type" need a text value of their own. Never an empty text: the box
# keeps that for "nothing chosen" and would look blank.
MANUAL_ONLY = "manual"
# In Account settings: the type box's first line for a bank account whose type
# is empty (an empty type means "Brokerage", which such an account is not).
NO_TYPE = "not_set"
NO_TYPE_LABEL = "Not set"
SUGGESTED_TYPE = "suggested"
BROKERAGE_TYPE = "brokerage"

# The Currency box starts with this value already typed in (a real value, not
# grey hint text), so leaving the box alone gives a US dollar account.
DEFAULT_CURRENCY = "USD"
# A brokerage account has no checking/savings/credit card type, so the type
# box shows this single choice.
BROKERAGE_TYPE_LABEL = "Brokerage"

NAME_ID = "new-account-name"
BANK_ID = "new-account-bank"
CURRENCY_ID = "new-account-currency"
OWNER_ID = "new-account-owner"
# The quiet line under the tick boxes, such as "Joint: Ana and Ben".
OWNER_LINE_ID = "new-account-owner-line"
FORMAT_ID = "new-account-format"
TYPE_ID = "new-account-type"
SAVE_ID = "new-account-save"
MESSAGE_ID = "new-account-message"

# The opened account's settings form.
SETTINGS_ACCOUNT_ID = "account-settings-account"
SETTINGS_OWNER_ID = "account-settings-owner"
SETTINGS_OWNER_LINE_ID = "account-settings-owner-line"
SETTINGS_LONG_TERM_ID = "account-settings-long-term"
SETTINGS_TYPE_ID = "account-settings-type"
SETTINGS_SAVE_ID = "account-settings-save"
SETTINGS_CONFIRM_ID = "account-settings-confirm"
SETTINGS_MESSAGE_ID = "account-settings-message"
# The quiet line of an opened account; it is written again when a file's day is saved.
FACTS_ID = "account-facts"
# The list of account lines; it is drawn again after a change.
LIST_ID = "account-list"

# `d-none` is Bootstrap's class for "not shown at all". The confirm button is
# always on the page (a callback can only listen to something that exists) and is
# shown only while a new owner waits to be confirmed.
CONFIRM_HIDDEN_CLASS = "d-none"
CONFIRM_SHOWN_CLASS = "ms-2"

NO_ACCOUNTS_MESSAGE = "No accounts yet. Add one with the button above."

PAGE_PATH = "/data/accounts"

# An ISO time looks like 2026-10-30T09:00:00; the first 16 characters are the
# date and the hour and minute.
UPLOAD_TIME_LENGTH = 16


def _format_upload_time(uploaded_at: str | None) -> str:
    """Show an upload time as `2026-10-30 09:00`.

    Text slicing is safe here because the time is always stored as ISO text.

    Args:
        uploaded_at: ISO time text, or None.

    Returns:
        The readable time, or an empty string when there was no upload.
    """
    # pd.isna is True for both None and pandas' own missing value (NaN).
    if pd.isna(uploaded_at):
        return ""
    return uploaded_at[:UPLOAD_TIME_LENGTH].replace("T", " ")


def _balance_pieces(balance: snapshots.LatestBalance | None) -> list:
    """Write the right-hand side of a line: the latest saved balance.

    Args:
        balance: The account's newest saved balance, or None.

    Returns:
        Always two pieces, so every line's columns match: the "sign not proven"
        mark (empty when it does not apply) and the amount. Hovering over the
        amount shows the day it was saved.
    """
    if balance is None:
        return [
            html.Span("", className=theme.ACCOUNT_MARK_CLASS),
            html.Span("", className=theme.ACCOUNT_AMOUNT_CLASS),
        ]
    mark = snapshots.balance_mark(balance.signs_proven)
    return [
        html.Span(mark, className=theme.ACCOUNT_MARK_CLASS),
        html.Span(
            format_money(balance.balance_cents, balance.currency),
            title=snapshots.describe_balance(balance),
            className=theme.ACCOUNT_AMOUNT_CLASS,
        ),
    ]


def _account_line(
    account: dict, balance: snapshots.LatestBalance | None, is_open: bool
) -> dcc.Link:
    """Build one account's line. A click opens it, or closes it when open."""
    target = PAGE_PATH if is_open else f"{PAGE_PATH}?open={account['account_id']}"
    css_class = theme.OPEN_ACCOUNT_LINE_CLASS if is_open else theme.ACCOUNT_LINE_CLASS
    return dcc.Link(
        [
            html.Span(account["name"], className=theme.ACCOUNT_NAME_CLASS),
            html.Span(
                account["account_type_label"], className=theme.ACCOUNT_TYPE_CLASS
            ),
            *_balance_pieces(balance),
            html.Span("", className=theme.CHEVRON_CLASS),
        ],
        href=target,
        className=css_class,
    )


def build_groups(
    frame: pd.DataFrame,
    balances: dict[int, snapshots.LatestBalance],
    household: Household,
    open_id: int | None = None,
    panel: html.Div | None = None,
) -> list:
    """Build the account lines, one card per owner: each person, then joint ones.

    Args:
        frame: A table shaped like `queries.list_account_statuses`.
        balances: From `snapshots.latest_balances`.
        household: The people, for their names, order and colors.
        open_id: The opened account, or None.
        panel: What to show under the opened account's line.

    Returns:
        The cards (an owner with no account has none), or a note when there
        are no accounts.
    """
    if frame.empty:
        return [html.Div(NO_ACCOUNTS_MESSAGE, className=theme.CARD_CLASS)]

    cards = []
    accounts = frame.to_dict("records")
    owners = {account["owner"] for account in accounts}
    for owner in sorted(owners, key=household.place_of):
        owned = [account for account in accounts if account["owner"] == owner]
        pieces = _owner_heading(household, owner)
        for account in owned:
            is_open = account["account_id"] == open_id
            balance = balances.get(account["account_id"])
            pieces.append(_account_line(account, balance, is_open))
            if is_open and panel is not None:
                pieces.append(panel)
        cards.append(html.Div(pieces, className=theme.CARD_CLASS))
    return cards


def _owner_heading(household: Household, owner: str) -> list:
    """Build the heading of an owner's card, or nothing for a household of one."""
    if not can_compare_people(household):
        return []
    dot = html.Span(**theme.owner_dot_look(household, owner))
    name = people_names.owner_name(household, owner)
    return [html.H2([dot, name], className=theme.OWNER_HEADING_CLASS)]


def facts_text(account: dict) -> str:
    """Say what an opened account is: bank, currency, how far its data reaches.

    Args:
        account: One row of `queries.list_account_statuses`, as a dictionary.

    Returns:
        A short line of text.
    """
    facts = [account["bank"], account["currency"], account["status_text"]]
    uploaded = _format_upload_time(account["uploaded_at"])
    if uploaded:
        facts.append(f"last upload {uploaded}")
    return " · ".join(facts)


def account_facts(account: dict) -> html.P:
    """Build the quiet paragraph with an opened account's facts."""
    return html.P(facts_text(account), id=FACTS_ID, className=theme.MUTED_TEXT_CLASS)


def upload_options(frame: pd.DataFrame, household: Household) -> list[dict]:
    """List the accounts a file can be uploaded to.

    Accounts with no CSV format (manual entries only) are left out. Values
    are text because `dbc.Select` values are text.

    Args:
        frame: A table shaped like `queries.list_account_statuses`.
        household: The people, for the owners' names.

    Returns:
        Options like `{"label": "Schwab Checking (Ana, Checking)", "value": "3"}`,
        without the owner for one person.
    """
    options = []
    for account in frame.to_dict("records"):
        if pd.isna(account["export_format"]):
            continue
        type_label = account["account_type_label"]
        label = people_names.account_label(household, account, type_label)
        options.append({"label": label, "value": str(account["account_id"])})
    return options


def format_options() -> list[dict]:
    """List the CSV formats an account can use, plus manual entries only.

    Only formats with a tested parser appear. A new parser added to
    `parsers._ALL_FORMATS` shows up here by itself.

    Returns:
        Options for `dbc.Select`.
    """
    options = []
    for export_format in parsers.FORMATS.values():
        options.append({"label": export_format.label, "value": export_format.key})
    options.append({"label": "Manual entries only", "value": MANUAL_ONLY})
    return options


def type_options() -> list[dict]:
    """List the account types, starting with "Suggested for this format".

    Returns:
        Options for `dbc.Select`.
    """
    options = [{"label": "Suggested for this format", "value": SUGGESTED_TYPE}]
    for account_type in ACCOUNT_TYPES:
        options.append(
            {"label": ACCOUNT_TYPE_LABELS[account_type], "value": account_type}
        )
    return options


def settings_type_value(export_format: str | None, account_type: object) -> str:
    """Work out which line of the settings form's type box is chosen.

    Args:
        export_format: The account's CSV format key, or None.
        account_type: The stored type. An empty one can arrive from a table as
            None or as pandas' "not a number", so anything but text is empty.

    Returns:
        The stored type, or the value of "Brokerage" or "Not set".
    """
    if is_brokerage_choice(export_format):
        return BROKERAGE_TYPE
    return account_type if isinstance(account_type, str) else NO_TYPE


def settings_type_options(export_format: str | None, has_type: bool) -> list[dict]:
    """List the types the settings form offers for an existing account.

    Args:
        export_format: The account's CSV format key, or None.
        has_type: False when its stored type is empty.

    Returns:
        Options for `dbc.Select`: only "Brokerage" for a brokerage format,
        otherwise the bank account types, with "Not set" first when the type
        is missing.
    """
    if is_brokerage_choice(export_format):
        return [{"label": BROKERAGE_TYPE_LABEL, "value": BROKERAGE_TYPE}]
    options = [
        {"label": ACCOUNT_TYPE_LABELS[account_type], "value": account_type}
        for account_type in ACCOUNT_TYPES
    ]
    if not has_type:
        options.insert(0, {"label": NO_TYPE_LABEL, "value": NO_TYPE})
    return options


def is_brokerage_choice(format_value: str | None) -> bool:
    """Say whether the CSV format box is on a brokerage format.

    Args:
        format_value: The format box's value.

    Returns:
        True for a format that holds brokerage activity (such as Schwab
        brokerage); False for a bank format or manual entries only.
    """
    export_format = chosen_format(format_value)
    # A value that names no format (such as the box's empty first line) is
    # not a brokerage format. Checking here avoids `get_format` raising.
    if export_format not in parsers.FORMATS:
        return False
    return parsers.FORMATS[export_format].kind == INVESTMENT_KIND


def type_options_for_format(format_value: str | None) -> list[dict]:
    """List the account types that make sense for the chosen CSV format.

    Args:
        format_value: The format box's value.

    Returns:
        Options for `dbc.Select`: only "Brokerage" for a brokerage format
        (such an account has no other type), otherwise the usual list.
    """
    if is_brokerage_choice(format_value):
        return [{"label": BROKERAGE_TYPE_LABEL, "value": BROKERAGE_TYPE}]
    return type_options()


def chosen_format(value: str | None) -> str | None:
    """Turn the format box's value into what `add_account` expects.

    Args:
        value: The box's value.

    Returns:
        The format key, or None for manual entries only.
    """
    if value is None or value == MANUAL_ONLY:
        return None
    return value


def chosen_type(value: str | None) -> str | None:
    """Turn the type box's value into what `add_account` expects.

    Args:
        value: The box's value.

    Returns:
        The type, or None for a choice that is not a stored type: "suggested",
        "Not set", or "Brokerage" (stored as an empty type).
    """
    if value in (None, SUGGESTED_TYPE, NO_TYPE, BROKERAGE_TYPE):
        return None
    return value


def _labelled(label: str, control: object) -> dbc.Col:
    """Put a small label above a form control."""
    return dbc.Col([dbc.Label(label), control], md=4, className="mb-2")


def owner_line(household: Household, person_ids: Collection[str]) -> str:
    """Write the line under the tick boxes for the owners.

    Args:
        household: The people.
        person_ids: Who is ticked.

    Returns:
        "Joint: Ana and Ben" for two or more, nothing for one, and what to do when
        nobody is ticked.
    """
    if not person_ids:
        return records.TICK_OWNER_MESSAGE
    if len(person_ids) == 1:
        return ""
    return people_names.owners_text(household, person_ids)


def _owner_controls(
    household: Household,
    choice_id: str,
    line_id: str,
    start_with: Collection[str],
) -> list:
    """Build the choice of owners with its label.

    Args:
        household: The people.
        choice_id: The id of the menu or the boxes.
        line_id: The id of the line under the boxes.
        start_with: Who is chosen at the start; nobody for a new account.

    Returns:
        "Owner" and a menu; from three people on "Owners", the boxes and the line. For
        one person only the empty menu that is out of sight.
    """
    choice = people_choice.build(
        choice_id,
        household,
        people_names.account_owner_options(household),
        start_with,
        placeholder="" if start_with else "Choose an owner",
    )
    if not can_compare_people(household):
        return [choice]
    if not can_tick_people(household):
        return [dbc.Label("Owner"), choice]
    # A form that was only just opened does not ask for an owner yet.
    line = owner_line(household, start_with) if start_with else ""
    return [
        dbc.Label("Owners"),
        choice,
        html.Div(line, id=line_id, className=theme.MUTED_TEXT_CLASS),
    ]


def _new_account_owners(household: Household) -> tuple[str, ...]:
    """Give the owners a new account starts with.

    Returns:
        Of two people the one who is still there when the other one moved out, because a
        new account is almost never for somebody who left. Otherwise nobody: whose it
        is has to be said.
    """
    still_there = household.starting_ids
    if len(household.people) == 2 and len(still_there) == 1:
        return tuple(still_there)
    return ()


def _form_fields(household: Household) -> dbc.Row:
    """Build the six form controls, each with its label."""
    currency_box = dbc.Input(id=CURRENCY_ID, maxLength=3, value=DEFAULT_CURRENCY)
    owner_parts = _owner_controls(
        household, OWNER_ID, OWNER_LINE_ID, _new_account_owners(household)
    )
    owner_look = people_choice.look_for(household, "mb-2")
    format_box = dbc.Select(id=FORMAT_ID, options=format_options(), value=MANUAL_ONLY)
    type_box = dbc.Select(id=TYPE_ID, options=type_options(), value=SUGGESTED_TYPE)
    return dbc.Row(
        [
            _labelled("Name", dbc.Input(id=NAME_ID)),
            _labelled("Bank", dbc.Input(id=BANK_ID)),
            _labelled("Currency", currency_box),
            dbc.Col(owner_parts, md=4, className=owner_look),
            _labelled("CSV format", format_box),
            _labelled("Account type", type_box),
        ]
    )


def build_add_account_form(household: Household) -> dbc.Card:
    """Build the Add account form.

    Args:
        household: The people who can own the account.

    Returns:
        A card holding the six fields, the button, and a message area.
    """
    return dbc.Card(
        dbc.CardBody(
            [
                html.H5("Add an account"),
                _form_fields(household),
                dbc.Button("Add account", id=SAVE_ID, className="me-2"),
                html.Small("Deleting accounts is not offered yet."),
                html.Div(id=MESSAGE_ID, className="mt-2"),
            ]
        ),
        className="mt-4",
    )


def build_settings_form(
    account: dict, household: Household, saved_note: object = None
) -> html.Div:
    """Build the form that changes one account's owner, type and long-term mark.

    Args:
        account: The opened account, one row of `queries.list_accounts`.
        household: The people who can own it.
        saved_note: What to say after a save, or None.

    Returns:
        The controls, filled with the account's own settings, Save, the
        (hidden) confirm button and a message area.
    """
    owners = household.members[account["owner"]]
    export_format = account["export_format"]
    type_value = settings_type_value(export_format, account["account_type"])
    type_options_shown = settings_type_options(
        export_format, has_type=type_value != NO_TYPE
    )
    confirm_button = dbc.Button(
        "Confirm changes",
        id=SETTINGS_CONFIRM_ID,
        color=theme.WARNING_COLOR,
        className=CONFIRM_HIDDEN_CLASS,
    )
    return html.Div(
        [
            html.H3("Settings"),
            account_facts(account),
            # A hidden box holding which account the form and buttons act on.
            dbc.Input(
                id=SETTINGS_ACCOUNT_ID,
                type="hidden",
                value=str(account["account_id"]),
            ),
            *_owner_controls(
                household, SETTINGS_OWNER_ID, SETTINGS_OWNER_LINE_ID, owners
            ),
            dbc.Label("Type", className="mt-2"),
            dbc.Select(
                id=SETTINGS_TYPE_ID, options=type_options_shown, value=type_value
            ),
            dbc.Checkbox(
                id=SETTINGS_LONG_TERM_ID,
                label="Long-term savings",
                value=bool(account["is_long_term"]),
                className="my-3",
            ),
            dbc.Button("Save settings", id=SETTINGS_SAVE_ID),
            confirm_button,
            html.Div(id=SETTINGS_MESSAGE_ID, className="mt-2"),
            html.Div(saved_note, className="mt-2"),
        ]
    )
