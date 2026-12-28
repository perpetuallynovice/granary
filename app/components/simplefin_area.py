"""The "SimpleFIN" area of the Connections page: connect once, then list accounts.

Like `sync_area.py`, these functions only BUILD display pieces from values
they are given. They run no SQL, read no secret and call no sync code; the
Connections page's callbacks do that and hand the results here.

What the area shows depends on its *state*, which the page works out and
passes in:

* `STATE_DEBUG`: the app runs in debug mode. Connect and Show handle a
  secret, so both are switched off and a sentence says why.
* `STATE_NOT_CONNECTED`: a field for the setup token and a Connect button.
* `STATE_CONNECTED`: "SimpleFIN is connected", the Show button, and the same
  field folded away under "Replace the setup token".
* `STATE_UNSAFE`: the saved secret can be read by other users; the message
  names the file and the `chmod` command that fixes it.

The token field is a *password field*: the browser shows dots instead of the
text, so the token never appears on screen.
"""

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components.link_cells import LinkCells
from finance.sync.links import AccountLink, LinkableAccount
from finance.sync.simplefin_reply import SimpleFinAccount

# The ids the Connections page's callbacks read and write.
TOKEN_ID = "simplefin-token"
CONNECT_ID = "simplefin-connect"
MESSAGE_ID = "simplefin-message"
SHOW_ID = "simplefin-show"
ACCOUNTS_ID = "simplefin-accounts"
STATUS_ID = "simplefin-status"

# The `type` words of the pieces in each row's "Link to" cell (link_cells.py).
CELL_TYPE = "simplefin-cell"
CHOICE_TYPE = "simplefin-choice"
LINK_BUTTON_TYPE = "simplefin-link"

NO_ACCOUNTS_TEXT = "SimpleFIN returned no accounts."

STATE_DEBUG = "debug"
STATE_NOT_CONNECTED = "not_connected"
STATE_CONNECTED = "connected"
STATE_UNSAFE = "unsafe"

DEBUG_MESSAGE = "SimpleFIN setup is off while the app runs in debug mode."
NOT_CONNECTED_TEXT = "Paste the setup token from SimpleFIN's site."
CONNECTED_TEXT = "SimpleFIN is connected."
CONNECTED_MESSAGE = "SimpleFIN connected."
REPLACE_TOKEN_TEXT = (
    "Replace the setup token (after turning the old one off at SimpleFIN)"
)


def _show_button(disabled: bool) -> dbc.Button:
    """Make the "Show SimpleFIN accounts" button.

    Args:
        disabled: True to switch it off (debug mode).

    Returns:
        The button.
    """
    return dbc.Button(
        "Show SimpleFIN accounts",
        id=SHOW_ID,
        disabled=disabled,
        color=theme.SECONDARY_BUTTON_COLOR,
        className="mb-2",
    )


def build_connection_status(state: str, unsafe_message: str = "") -> list:
    """Build the line that says whether SimpleFIN is connected.

    The Connect callback rebuilds this part after a successful Connect.

    Args:
        state: One of the `STATE_*` words.
        unsafe_message: The `UnsafeSecretError` text, for `STATE_UNSAFE`.

    Returns:
        The pieces to put inside the `STATUS_ID` box.
    """
    if state == STATE_DEBUG:
        return [
            html.P(DEBUG_MESSAGE, className=theme.MUTED_TEXT_CLASS),
            _show_button(disabled=True),
        ]
    if state == STATE_UNSAFE:
        return [dbc.Alert(unsafe_message, color=theme.WARNING_COLOR)]
    if state == STATE_CONNECTED:
        return [html.P(CONNECTED_TEXT), _show_button(disabled=False)]
    return [html.P(NOT_CONNECTED_TEXT)]


def _token_form(state: str) -> html.Div | html.Details:
    """Build the setup-token field and the Connect button.

    Args:
        state: One of the `STATE_*` words.

    Returns:
        The field and button; folded away under "Replace the setup token"
        when SimpleFIN is already connected. Both are switched off in debug
        mode.
    """
    debug = state == STATE_DEBUG
    fields = dbc.InputGroup(
        [
            dbc.Input(
                id=TOKEN_ID,
                type="password",
                placeholder="Setup token",
                autoComplete="off",
                disabled=debug,
            ),
            dbc.Button("Connect", id=CONNECT_ID, disabled=debug),
        ],
        className="mb-2",
    )
    if state == STATE_CONNECTED:
        return html.Details([html.Summary(REPLACE_TOKEN_TEXT), fields], open=False)
    return html.Div(fields)


def build_simplefin_area(state: str, unsafe_message: str = "") -> html.Div:
    """Build the whole SimpleFIN area.

    Args:
        state: One of the `STATE_*` words (see the module docstring).
        unsafe_message: The `UnsafeSecretError` text, for `STATE_UNSAFE`.

    Returns:
        The area: connection line, token form, a message box, and
        the account box inside a loading spinner (filled by "Show").
    """
    return html.Div(
        [
            html.Div(
                id=STATUS_ID, children=build_connection_status(state, unsafe_message)
            ),
            _token_form(state),
            html.Div(id=MESSAGE_ID),
            dcc.Loading(html.Div(id=ACCOUNTS_ID)),
        ]
    )


# The table's "Link to" cells, and the three ids the callbacks and tests use.
LINK_CELLS = LinkCells("simplefin", CELL_TYPE, CHOICE_TYPE, LINK_BUTTON_TYPE)
cell_id = LINK_CELLS.cell_id
choice_id = LINK_CELLS.choice_id
link_button_id = LINK_CELLS.button_id


def build_account_table(
    accounts: list[SimpleFinAccount],
    account_links: list[AccountLink],
    linkable: list[LinkableAccount],
) -> html.P | dbc.Table:
    """Build the table of SimpleFIN's accounts, shown after "Show".

    Args:
        accounts: What SimpleFIN says it has.
        account_links: Every existing link.
        linkable: The app accounts that have no link yet.

    Returns:
        One row per SimpleFIN account, or a sentence when there are none.
    """
    if not accounts:
        return html.P(NO_ACCOUNTS_TEXT)

    rows = []
    for account in accounts:
        cell = LINK_CELLS.build(
            account.account_id, account.currency, account_links, linkable
        )
        rows.append(
            html.Tr(
                [
                    html.Td(account.name),
                    html.Td(account.bank),
                    html.Td(account.currency),
                    html.Td(cell, id=cell_id(account.account_id, account.currency)),
                ]
            )
        )
    titles = ["SimpleFIN account", "Bank", "Currency", "Link to"]
    header = html.Thead(html.Tr([html.Th(title) for title in titles]))
    return dbc.Table([header, html.Tbody(rows)], size="sm")
