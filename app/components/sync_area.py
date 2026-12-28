"""Bank sync pieces: the linked-accounts table and the Sync button's small box.

These functions only BUILD display pieces from values they are given (a list of
links, some lines of text). They run no SQL and call no sync
code, so they are easy to test; the pages' callbacks do the work and hand the
results here. The linked-accounts table is shown on the Connections page.

Key idea for a beginner: a *pattern-matching id* is a dictionary used as a
component id, such as `{"type": "auto-sync-switch", "link": 3}`. It lets one
callback listen to every switch of that type, however many there are.
"""

import datetime

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import deleted_view
from finance.sync import links

SYNC_BUTTON_ID = "sync-button"
SYNC_STATUS_ID = "sync-status"
SYNC_RESULT_ID = "sync-result"
# Each service's linked accounts have their own box: see `links_box_id`.
SYNC_LINKS_ID = "sync-links"
AUTO_SYNC_SWITCH_TYPE = "auto-sync-switch"
UNLINK_BUTTON_TYPE = "unlink-button"

DEBUG_MESSAGE = "Bank sync is off while the app runs in debug mode."


def links_box_id(service: str) -> str:
    """The id of the box that holds one service's linked accounts."""
    return f"{SYNC_LINKS_ID}-{service}"


def build_result(lines: list[str], left_out: int = 0) -> dbc.Alert | None:
    """Build the box shown after a Sync button press.

    Args:
        lines: From `status.describe_report`, or the debug message.
        left_out: How many rows the sync left out because they look like deleted ones.

    Returns:
        An information alert with one line per entry, or None with no line.
    """
    parts = [html.Div(line) for line in lines]
    if left_out:
        parts.append(html.Div(deleted_view.left_out_message(left_out)))
    if not parts:
        return None
    return dbc.Alert(
        parts,
        color=theme.INFO_COLOR,
        dismissable=True,
    )


def _sign_text(link: links.AccountLink) -> str:
    """Write where a link's sign check stands.

    Args:
        link: The account's link.

    Returns:
        "waiting for a matching CSV", "confirmed 16 Dec 2026" or
        "does not match the CSV (16 Dec 2026)", with the local date. A
        brokerage account has no transactions to check, so "Not needed".
    """
    if link.is_brokerage:
        return "Not needed"
    if link.sign_checked_at is None:
        return "waiting for a matching CSV"
    checked = datetime.datetime.fromisoformat(link.sign_checked_at).astimezone()
    shown_date = checked.strftime("%d %b %Y")
    if link.sign_status == links.SIGN_CONFIRMED:
        return f"confirmed {shown_date}"
    if link.sign_status == links.SIGN_REFUSED:
        return f"does not match the CSV ({shown_date})"
    return "waiting for a matching CSV"


def service_links(
    account_links: list[links.AccountLink], service: str
) -> list[links.AccountLink]:
    """Keep only the links of one service."""
    return [link for link in account_links if link.service == service]


def _link_row(link: links.AccountLink) -> html.Tr:
    """Build one linked account's table row.

    Args:
        link: The account's link.

    Returns:
        The row: account, sign check, automatic-sync switch and Unlink button.
    """
    switch = dbc.Switch(
        id={"type": AUTO_SYNC_SWITCH_TYPE, "link": link.link_id},
        value=link.automatic_sync,
    )
    unlink_button = dbc.Button(
        "Unlink",
        id={"type": UNLINK_BUTTON_TYPE, "link": link.link_id},
        size="sm",
        color=theme.TEXT_BUTTON_COLOR,
        className=theme.QUIET_LINK_CLASS,
    )
    return html.Tr(
        [
            html.Td(link.account_name),
            html.Td(_sign_text(link)),
            html.Td(switch),
            html.Td(unlink_button),
        ]
    )


def build_links_table(account_links: list[links.AccountLink]) -> html.Div:
    """Build the "Linked accounts" table with an automatic-sync switch each.

    Args:
        account_links: The links.

    Returns:
        The heading and table, or an empty block when nothing is linked.
    """
    if not account_links:
        return html.Div()

    rows = [_link_row(link) for link in account_links]
    titles = ["Account", "Sign check", "Automatic sync", ""]
    header = html.Thead(html.Tr([html.Th(title) for title in titles]))
    return html.Div(
        [
            html.H4("Linked accounts"),
            dbc.Table([header, html.Tbody(rows)], size="sm", responsive=True),
        ]
    )
