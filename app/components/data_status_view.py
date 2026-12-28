"""The top of Sync & upload: headline, yellow box and the folded account list.

How it fits the app: `finance/data_status.py` works out what to say; this file
only draws it. The page's callbacks draw it again after a sync or an upload.

Two ideas a beginner needs:

- `html.Details` is the browser's own folding block: a click on its `Summary`
  opens or closes it, with the keyboard too, and no Python runs.
- A *pattern-matching id* is a dictionary used as a component id. All the
  "Upload CSV" buttons share a `type`, so one callback can listen to all of
  them and see which was pressed.

No callback lives in this file.
"""

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from finance import data_status
from finance.sync import problems

# The "type" part of the yellow box's button ids.
UPLOAD_BUTTON_TYPE = "problem-upload"
SYNC_BUTTON_TYPE = "problem-sync"
# The upload card's place on the page, which "Upload CSV" jumps to.
UPLOAD_CARD_ID = "upload-card"
CONNECTIONS_PATH = "/data/connections"

UPLOAD_LABEL = "Upload CSV"
RENEW_LABEL = "Renew"
CONNECTIONS_LABEL = "Open Connections"
SYNC_LABEL = "Sync now"
HIDE_ACCOUNTS_LABEL = "Hide accounts"

# What a dot means, in words, for people who cannot see its color.
DOT_WORDS = {
    data_status.DOT_OK: "Fine:",
    data_status.DOT_NEEDS_YOU: "Needs you:",
    data_status.DOT_WAITING: "Waiting:",
}


def _see_all_label(count: int) -> str:
    """Write the folded list's label."""
    return "See the account" if count == 1 else f"See all {count} accounts"


def _connections_button(label: str, service: str | None) -> dbc.Button:
    """Build a link to the Connections page with a service already open."""
    address = CONNECTIONS_PATH
    if service is not None:
        address = f"{address}?open={service}"
    return dbc.Button(label, href=address, color=theme.QUIET_BUTTON_COLOR)


def _problem_button(
    problem: problems.Problem, number: int, can_sync: bool
) -> dbc.Button | None:
    """Build a yellow box line's one button.

    Args:
        problem: The line.
        number: The line's position, which keeps every button id different.
        can_sync: False in debug mode or with nothing linked.

    Returns:
        The button, or None for a line without one.
    """
    if problem.action == problems.ACTION_RENEW:
        return _connections_button(RENEW_LABEL, problem.service)
    if problem.action == problems.ACTION_CONNECTIONS:
        return _connections_button(CONNECTIONS_LABEL, problem.service)
    if problem.action == problems.ACTION_UPLOAD_CSV:
        # A plain link to the upload card, so the browser scrolls there; the
        # click also reaches a callback, which chooses the account.
        return dbc.Button(
            UPLOAD_LABEL,
            id={
                "type": UPLOAD_BUTTON_TYPE,
                "line": number,
                "account": problem.account_id,
            },
            href=f"#{UPLOAD_CARD_ID}",
            external_link=True,
            color=theme.QUIET_BUTTON_COLOR,
        )
    if problem.action == problems.ACTION_SYNC and can_sync:
        return dbc.Button(
            SYNC_LABEL,
            id={"type": SYNC_BUTTON_TYPE, "line": number},
            color=theme.QUIET_BUTTON_COLOR,
        )
    return None


def _needs_box(found: list[problems.Problem], can_sync: bool) -> html.Div:
    """Build the yellow box: one line and at most one button per problem."""
    rows = []
    for number, problem in enumerate(found):
        parts = [html.Span(problem.text)]
        button = _problem_button(problem, number, can_sync)
        if button is not None:
            parts.append(button)
        rows.append(html.Div(parts, className=theme.NEEDS_ROW_CLASS))
    return html.Div(rows, className=theme.NEEDS_BOX_CLASS)


def _account_row(line: data_status.AccountLine) -> html.Div:
    """Build one account's line: its dot, name and few words."""
    return html.Div(
        [
            html.Span(className=theme.DOT_CLASSES[line.dot], **{"aria-hidden": "true"}),
            html.Span(DOT_WORDS[line.dot], className="visually-hidden"),
            html.Span(line.name, className=theme.ACCOUNT_NAME_CLASS),
            html.Span(line.text, className=theme.ACCOUNT_WORDS_CLASS),
        ],
        className=theme.ACCOUNT_ROW_CLASS,
    )


def _account_list(lines: list[data_status.AccountLine], is_open: bool) -> html.Details:
    """Build the folded list of every account."""
    # Both labels are there; the style sheet shows the one that fits.
    summary = html.Summary(
        [
            html.Span(_see_all_label(len(lines)), className=theme.WHEN_FOLDED_CLASS),
            html.Span(HIDE_ACCOUNTS_LABEL, className=theme.WHEN_OPEN_CLASS),
        ]
    )
    rows = [_account_row(line) for line in lines]
    return html.Details(
        [summary, html.Div(rows)], open=is_open, className=theme.FOLD_CLASS
    )


def build(
    overview: data_status.Overview, debug: bool, accounts_open: bool = False
) -> list:
    """Build what the status card holds.

    Args:
        overview: What `data_status.read_overview` returned.
        debug: True when the app runs in debug mode (sync is off).
        accounts_open: True to show the account list unfolded.

    Returns:
        The card's pieces.
    """
    head = [html.H2(overview.headline, className=theme.HEADLINE_CLASS)]
    if overview.last_sync_text is not None:
        head.append(
            html.Span(overview.last_sync_text, className=theme.MUTED_TEXT_CLASS)
        )
    parts: list = [html.Div(head, className=theme.HEADLINE_ROW_CLASS)]
    if overview.problems:
        can_sync = overview.has_links and not debug
        parts.append(_needs_box(overview.problems, can_sync))
    if overview.lines:
        parts.append(_account_list(overview.lines, accounts_open))
    return parts
