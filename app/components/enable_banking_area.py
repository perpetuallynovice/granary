"""The "Enable Banking" area of the Connections page: permissions given at a bank.

Like `simplefin_area.py`, these functions only BUILD display pieces from values
they are given. They run no SQL, read no secret and send nothing; the Connections
page's callbacks do that and hand the results here.

What the area shows depends on its *state*, which the page works out:

* `STATE_DEBUG`: the app runs in debug mode, so everything that would send
  something is switched off and a sentence says why.
* `STATE_UNSAFE`: the saved key can be read by other users; the message names
  the file and the `chmod` command that fixes it.
* `STATE_NOT_SET_UP`: no key is saved yet, so the setup steps are listed.
* `STATE_READY`: choose a bank, log in there, paste the address it ends on.

In every state the area also lists the permissions there are and the accounts
they cover.

The pasted address holds a one-time code from the bank. Its box shows
dots, is told not to remember anything (`persistence=False`), and is emptied by
the Finish callback whether it worked or not.
"""

from dataclasses import dataclass

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components.link_cells import LinkCells
from finance.sync.consents import BankConsent, ConsentLine
from finance.sync.enable_banking_setup import COUNTRIES, RETURN_ADDRESSES
from finance.sync.links import AccountLink, LinkableAccount

SERVICE = "enable_banking"

# The ids the Connections page's callbacks read and write.
COUNTRY_ID = "enable-banking-country"
SHOW_BANKS_ID = "enable-banking-show-banks"
BANK_ID = "enable-banking-bank"
START_ID = "enable-banking-start"
LOGIN_LINK_ID = "enable-banking-login-link"
ADDRESS_ID = "enable-banking-address"
FINISH_ID = "enable-banking-finish"
MESSAGE_ID = "enable-banking-message"
PERMISSIONS_ID = "enable-banking-permissions"

# The `type` words of the pieces that appear once per row.
RENEW_BUTTON_TYPE = "enable-banking-renew"
LINK_CELLS = LinkCells(
    SERVICE, "enable-banking-cell", "enable-banking-choice", "enable-banking-link"
)

STATE_DEBUG = "debug"
STATE_UNSAFE = "unsafe"
STATE_NOT_SET_UP = "not_set_up"
STATE_READY = "ready"

DEFAULT_COUNTRY = "DE"

DEBUG_MESSAGE = "Enable Banking is off while the app runs in debug mode."
INTRO_TEXT = (
    "Reads accounts through Enable Banking. The account's owner gives permission on"
    " the bank's own page and renews it about twice a year."
)
SAVE_KEY_COMMAND = ".venv/bin/python -m finance.sync enable-banking-save-key FILE"
PASTE_HELP = (
    "After the login, your browser ends on a page it cannot open. That is expected."
    " Copy the whole address from the address bar and paste it here."
)
CHOOSE_BANK_MESSAGE = "Show the banks and choose one first."
NOT_SAVED_MESSAGE = (
    "The permission could not be saved. Nothing was changed. Start the login again."
)
NO_PERMISSIONS_TEXT = "No bank permission yet."
LINKING_OFF_TEXT = (
    "These accounts cannot be linked yet. First save a real reply and check"
    " it in Terminal (enable-banking-save-sample); then linking is switched on."
)
MISSING_ACCOUNT_TEXT = (
    "{account}: no bank permission covers this account any more, so it does not"
    " sync. Its link and everything saved are kept. Renew the permission and choose"
    " this account at the bank, or upload its CSV."
)

# The service's words for a kind of account, in plain English.
KIND_LABELS = {
    "CACC": "Current account",
    "CARD": "Card",
    "CASH": "Cash account",
    "LOAN": "Loan",
    "OTHR": "Other",
    "SVGS": "Savings",
}


@dataclass(frozen=True)
class PermissionView:
    """Everything the permissions part of the area is built from.

    Attributes:
        consent_lines: One line per permission, with its end in words.
        bank_consents: The same permissions, with the accounts they cover.
        account_links: Every link, of any service.
        linkable: The app accounts that have no link yet.
        can_renew: False when no login can be started (no key, or debug mode).
        is_linking_on: True once the reader was checked on a real reply.
    """

    consent_lines: list[ConsentLine]
    bank_consents: list[BankConsent]
    account_links: list[AccountLink]
    linkable: list[LinkableAccount]
    can_renew: bool
    is_linking_on: bool


def renew_button_id(bank_name: str, country: str) -> dict:
    """The id of one permission's Renew button."""
    return {"type": RENEW_BUTTON_TYPE, "bank": bank_name, "country": country}


# --- setting up and logging in --------------------------------------------------


def _setup_steps() -> html.Div:
    """Build the list of steps shown until a key is saved."""
    return html.Div(
        [
            html.P("Enable Banking is not set up yet. Steps for the account's owner:"),
            html.Ol(
                [
                    html.Li("Sign up at enablebanking.com (API applications)."),
                    html.Li(
                        [
                            "Register a production application with this return"
                            " address: ",
                            html.Code(RETURN_ADDRESSES[0]),
                            ". If the site refuses it, use ",
                            html.Code(RETURN_ADDRESSES[1]),
                            " instead.",
                        ]
                    ),
                    html.Li("Activate it there by linking your own accounts."),
                    html.Li(
                        [
                            "On this computer, save the downloaded key in Terminal: ",
                            html.Code(SAVE_KEY_COMMAND),
                        ]
                    ),
                    html.Li("Open this page again."),
                ]
            ),
        ]
    )


def _bank_form() -> dbc.Row:
    """Build the country and bank boxes with their two buttons."""
    country_box = dbc.Select(
        id=COUNTRY_ID,
        options=[{"label": name, "value": code} for code, name in COUNTRIES.items()],
        value=DEFAULT_COUNTRY,
    )
    show_button = dbc.Button(
        "Show banks", id=SHOW_BANKS_ID, color=theme.SECONDARY_BUTTON_COLOR
    )
    bank_box = dbc.Select(id=BANK_ID, options=[], placeholder="Show the banks first")
    start_button = dbc.Button("Start bank login", id=START_ID)
    return dbc.Row(
        [
            dbc.Col(
                [dbc.Label("Country"), dbc.InputGroup([country_box, show_button])],
                md=5,
                className="mb-2",
            ),
            dbc.Col(
                [dbc.Label("Bank"), dbc.InputGroup([bank_box, start_button])],
                md=7,
                className="mb-2",
            ),
        ]
    )


def _address_form() -> html.Div:
    """Build the box for the pasted address and the Finish button."""
    address_box = dbc.Input(
        id=ADDRESS_ID,
        type="password",
        placeholder="Address from the address bar",
        autoComplete="off",
        # Dash can keep a box's text in the browser's storage. Never this one.
        persistence=False,
    )
    return html.Div(
        [
            html.Small(PASTE_HELP, className=theme.MUTED_TEXT_CLASS),
            dbc.InputGroup(
                [address_box, dbc.Button("Finish", id=FINISH_ID)], className="mt-1 mb-2"
            ),
        ]
    )


def build_login_link(bank_name: str, login_address: str) -> html.P:
    """Build the link to the bank's own login page.

    Args:
        bank_name: The bank.
        login_address: The address Enable Banking gave for this login.

    Returns:
        A sentence holding the link. It opens in a new tab, and `noreferrer`
        keeps the browser from telling the bank which page it came from.
    """
    return html.P(
        [
            html.A(
                f"Open the login page of {bank_name}",
                href=login_address,
                target="_blank",
                rel="noopener noreferrer",
            ),
            " and log in there. Then paste the address your browser ends on under"
            ' "Finish a bank login" below.',
        ]
    )


def _fold(title: str, contents: object) -> html.Details:
    """Fold a form away behind a line that looks like a button."""
    return html.Details(
        [html.Summary(title, className=theme.BUTTON_SUMMARY_CLASS), contents]
    )


def _build_setup(state: str, unsafe_message: str) -> html.Div | html.P | dbc.Alert:
    """Build the part of the area that depends on its state."""
    if state == STATE_DEBUG:
        return html.P(DEBUG_MESSAGE, className=theme.MUTED_TEXT_CLASS)
    if state == STATE_UNSAFE:
        return dbc.Alert(unsafe_message, color=theme.WARNING_COLOR)
    if state == STATE_NOT_SET_UP:
        return _setup_steps()
    # Both forms are folded: most visits only look. A Renew button (further
    # down) shows the login link between them.
    return html.Div(
        [
            _fold("Add a bank", _bank_form()),
            dcc.Loading(html.Div(id=LOGIN_LINK_ID)),
            _fold("Finish a bank login", _address_form()),
        ]
    )


# --- permissions and the accounts they cover ------------------------------------


def _table(titles: list[str], rows: list[html.Tr]) -> dbc.Table:
    """Put rows under a header line."""
    header = html.Thead(html.Tr([html.Th(title) for title in titles]))
    return dbc.Table([header, html.Tbody(rows)], size="sm", responsive=True)


def _permission_row(line: ConsentLine, can_renew: bool) -> html.Tr:
    """Build one permission's row: the bank, its end, and Renew."""
    renew = dbc.Button(
        "Renew permission",
        id=renew_button_id(line.bank_name, line.country),
        size="sm",
        color=theme.OUTLINE_BUTTON_COLOR,
        outline=True,
        disabled=not can_renew,
    )
    return html.Tr([html.Td(line.bank_name), html.Td(line.until), html.Td(renew)])


def _covered_table(view: PermissionView) -> dbc.Table:
    """Build the table of the accounts all permissions cover.

    Args:
        view: What to show.

    Returns:
        One row per covered account: bank, product, currency and kind. The
        "Link to" column is only there when linking is switched on.
    """
    linkable = [account for account in view.linkable if LINK_CELLS.offers(account)]
    rows = []
    for consent in view.bank_consents:
        for account in consent.accounts:
            cells = [
                html.Td(consent.bank_name),
                html.Td(account.label),
                html.Td(account.currency),
                html.Td(KIND_LABELS.get(account.kind, account.kind)),
            ]
            if view.is_linking_on:
                row_key = (account.service_account_id, account.currency)
                cell = LINK_CELLS.build(*row_key, view.account_links, linkable)
                cells.append(html.Td(cell, id=LINK_CELLS.cell_id(*row_key)))
            rows.append(html.Tr(cells))
    titles = ["Bank", "Account", "Currency", "Kind"]
    if view.is_linking_on:
        titles.append("Link to")
    return _table(titles, rows)


def _missing_accounts(view: PermissionView) -> list[str]:
    """Name the linked accounts that no permission covers any more."""
    covered = {
        account.service_account_id
        for consent in view.bank_consents
        for account in consent.accounts
    }
    return [
        MISSING_ACCOUNT_TEXT.format(account=link.account_name)
        for link in view.account_links
        if link.service == SERVICE and link.service_account_id not in covered
    ]


def build_permissions(view: PermissionView) -> list:
    """Build the permissions, the covered accounts and what is missing.

    The Finish and Link callbacks rebuild this part.

    Args:
        view: What to show.

    Returns:
        The pieces to put inside the `PERMISSIONS_ID` box.
    """
    missing = [
        dbc.Alert(text, color=theme.WARNING_COLOR) for text in _missing_accounts(view)
    ]
    if not view.consent_lines:
        return [html.P(NO_PERMISSIONS_TEXT, className=theme.MUTED_TEXT_CLASS), *missing]

    permission_rows = [
        _permission_row(line, view.can_renew) for line in view.consent_lines
    ]
    parts = [
        html.H4("Bank permissions"),
        _table(["Bank", "Permission", ""], permission_rows),
        html.H4("Covered accounts"),
        _covered_table(view),
    ]
    if not view.is_linking_on:
        parts.append(html.P(LINKING_OFF_TEXT, className=theme.MUTED_TEXT_CLASS))
    return [*parts, *missing]


def build_enable_banking_area(
    state: str, unsafe_message: str, view: PermissionView
) -> html.Div:
    """Build the whole Enable Banking area.

    Args:
        state: One of the `STATE_*` words (see the module docstring).
        unsafe_message: The `UnsafeSecretError` text, for `STATE_UNSAFE`.
        view: The permissions and covered accounts.

    Returns:
        The area: what it is for, setup or login part, a message box, and the
        permissions box.
    """
    return html.Div(
        [
            html.P(INTRO_TEXT, className=theme.MUTED_TEXT_CLASS),
            _build_setup(state, unsafe_message),
            html.Div(id=MESSAGE_ID),
            html.Div(id=PERMISSIONS_ID, children=build_permissions(view)),
        ]
    )
