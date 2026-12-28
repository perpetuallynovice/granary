"""Data Management > Sync & upload: fetch from the banks, or load a bank file.

This page used to be called "Upload and accounts" and lived at `/upload`.
`/upload` now redirects here (see `redirect_from` below). The file keeps the
name `upload.py` so its registry key, `pages.upload`, does not change; renaming
it would gain the person using the app nothing. The account list
and the service connections that were once here have pages of their own
(`data_accounts.py`, `connections.py`).

Like every page file, this only arranges pieces and holds short callbacks; the
logic lives in `app/components/` and `finance/`. A *callback* reads inputs,
calls one `finance/` function, and hands the result to a display piece.
"""

import dash
import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from app import run_mode, theme
from app.components import (
    data_status_view,
    file_days,
    page_heading,
    people_choice,
    start_page,
    sync_area,
)
from app.components.accounts import upload_options
from app.components.filter_bar import SETTINGS_ID, fx_message
from app.components.messages import error_alert, warning_alert
from app.components.upload_area import (
    build_upload_area,
    decode_upload,
    duplicates_alert,
    loaded_alert,
)
from app.database import open_connection, read_household
from finance import data_status, fx, queries, schwab_files, uploads
from finance.sync import daily_job, reasons, runner, status

ACCOUNT_SELECT_ID = "upload-account"
FILE_ID = "upload-file"
RESULT_ID = "upload-result"

CHOOSE_ACCOUNT_MESSAGE = "Choose an account first."
NOT_LOADED_MESSAGE = "Not loaded: {reason}. Nothing was stored."

# redirect_from lists both spellings because the app shows a page for an
# address with a trailing slash too, so /upload/ must lead to /data.
dash.register_page(
    __name__,
    path="/data",
    name="Data Management",
    order=9,
    menu_tab="/data",
    menu_label="Sync & upload",
    menu_icon="sync",
    redirect_from=["/upload", "/upload/"],
)


def _read_status_card(accounts_open: bool = False) -> list:
    """Read the overview and draw the status card's pieces.

    Args:
        accounts_open: True to unfold the account list.

    Returns:
        The headline, the yellow box (if any) and the account list.
    """
    with open_connection() as connection:
        overview = data_status.read_overview(connection, daily_job.is_installed())
    return data_status_view.build(overview, run_mode.is_debug(), accounts_open)


def _heading(has_links: bool) -> html.Div:
    """Build the heading row with "Sync now" at the right."""
    button = dbc.Button(
        data_status_view.SYNC_LABEL,
        id=sync_area.SYNC_BUTTON_ID,
        disabled=run_mode.is_debug() or not has_links,
        color=theme.SUCCESS_COLOR,
    )
    return page_heading.heading("Sync & upload", html.Div(button))


def _upload_card(statuses: pd.DataFrame) -> html.Div:
    """Build the "Upload a CSV" card: the account at the left, the drop area.

    While no account can take a file, a sentence with a link stands there instead. The
    menu and the drop area are then out of sight, because callbacks write to them.
    """
    options = upload_options(statuses, read_household())
    account = html.Div(
        [
            dbc.Label("Account", html_for=ACCOUNT_SELECT_ID),
            dbc.Select(
                id=ACCOUNT_SELECT_ID,
                options=options,
                placeholder="Choose an account",
            ),
        ]
    )
    row = html.Div(
        [account, build_upload_area(FILE_ID)],
        className=theme.UPLOAD_ROW_CLASS if options else people_choice.HIDDEN_CLASS,
    )
    pieces = [html.H4("Upload a CSV"), row, html.Div(id=RESULT_ID)]
    if statuses.empty:
        pieces.insert(1, start_page.add_account_first())
    elif not options:
        pieces.insert(1, start_page.typed_entries_only())
    return html.Div(
        page_heading.card(*pieces),
        id=data_status_view.UPLOAD_CARD_ID,
    )


def layout(**query: str) -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Args:
        query: What follows `?` in the address; `open=accounts` unfolds the
            account list.

    Returns:
        The heading, the status card and the upload card.
    """
    with open_connection() as connection:
        statuses = queries.list_account_statuses(connection)
        overview = data_status.read_overview(connection, daily_job.is_installed())

    debug = run_mode.is_debug()
    accounts_open = query.get("open") == "accounts"
    parts = [_heading(overview.has_links)]
    if debug:
        note = sync_area.DEBUG_MESSAGE
        parts.append(html.P(note, className=theme.MUTED_TEXT_CLASS))
    parts.append(dcc.Loading(html.Div(id=sync_area.SYNC_RESULT_ID)))
    card_pieces = data_status_view.build(overview, debug, accounts_open)
    parts.append(page_heading.card(html.Div(card_pieces, id=sync_area.SYNC_STATUS_ID)))
    parts.append(_upload_card(statuses))
    return html.Div(parts)


def _load_file(
    file_name: str | None,
    contents: str | None,
    account_id: str,
    reporting_currency: str,
) -> list[dbc.Alert | html.Div]:
    """Decode and load one dropped file; describe the outcome in alerts.

    After a good load, any exchange rates the new rows need are fetched. If
    that fails the upload still counts as loaded; a warning says so.

    Args:
        file_name: The dropped file's name.
        contents: The `data:...;base64,...` text.
        account_id: The chosen account, as text.
        reporting_currency: The currency amounts are being shown in.

    Returns:
        A success alert, for a Schwab investment file the field "This file runs
        through", and any possible-duplicates, gap or rates warning; or one error.
    """
    try:
        file_bytes = decode_upload(file_name, contents)
        with open_connection() as connection:
            result = uploads.load_upload(
                connection, int(account_id), file_name, file_bytes
            )
            rates = fx.fetch_missing_rates(connection, reporting_currency)
            # None for every file that is not a Schwab investment file.
            file = schwab_files.read_file(connection, result.upload_id)
    # UploadError (a bad file) is a kind of ValueError, so this one branch
    # catches both it and any other refusal from the finance code.
    except ValueError as error:
        reason = str(error)
    else:
        alerts = [loaded_alert(result)]
        if file is not None:
            alerts.append(file_days.upload_field(file))
        # Rows left out as possible duplicates: say so, with a link to check.
        if result.possible_duplicates > 0:
            alerts.append(duplicates_alert(result.possible_duplicates))
        if result.gap_warning:
            alerts.append(warning_alert(result.gap_warning))
        rates_text = fx_message(rates)
        if rates_text:
            alerts.append(warning_alert(rates_text))
        return alerts

    return [error_alert(NOT_LOADED_MESSAGE.format(reason=reason.rstrip(".")))]


@dash.callback(
    dash.Output(RESULT_ID, "children"),
    dash.Output(ACCOUNT_SELECT_ID, "options"),
    dash.Output(FILE_ID, "contents"),
    dash.Output(sync_area.SYNC_STATUS_ID, "children"),
    dash.Input(FILE_ID, "contents"),
    dash.State(FILE_ID, "filename"),
    dash.State(ACCOUNT_SELECT_ID, "value"),
    dash.State(SETTINGS_ID, "data"),
    prevent_initial_call=True,
)
def upload_file(
    contents: str | None,
    file_name: str | None,
    account_id: str | None,
    settings: dict,
):
    """Load the dropped file into the chosen account.

    Args:
        contents: The dropped file as base64 text (None after our own reset).
        file_name: The dropped file's name.
        account_id: The chosen account, as text, or None.
        settings: The filter Store's data (for the reporting currency).

    Returns:
        The result alerts, the dropdown options (each shows how current its
        account is), None to reset the upload box, and the status card.
    """
    # The reset below sends None back to us; ignore that echo.
    if contents is None:
        no_change = dash.no_update
        return no_change, no_change, no_change, no_change

    if not account_id:
        message = [error_alert(CHOOSE_ACCOUNT_MESSAGE)]
    else:
        message = _load_file(file_name, contents, account_id, settings["currency"])

    with open_connection() as connection:
        statuses = queries.list_account_statuses(connection)

    # Resetting contents to None matters: Dash only fires on a CHANGE, so
    # without it the same file could not be dropped twice.
    return (
        message,
        upload_options(statuses, read_household()),
        None,
        _read_status_card(),
    )


@dash.callback(
    dash.Output(sync_area.SYNC_RESULT_ID, "children"),
    # allow_duplicate=True: upload_file also updates these two.
    dash.Output(sync_area.SYNC_STATUS_ID, "children", allow_duplicate=True),
    dash.Output(ACCOUNT_SELECT_ID, "options", allow_duplicate=True),
    dash.Input(sync_area.SYNC_BUTTON_ID, "n_clicks"),
    prevent_initial_call=True,
)
def sync_now(_clicks: int | None):
    """Sync every linked account now and refresh what the page shows.

    Synced rows change an account's "current through" date, so the dropdown is
    refreshed too (as an upload does).

    Args:
        _clicks: The button's click count (only used as the trigger).

    Returns:
        The small result box (usually nothing), the status card and the
        dropdown options. In debug mode only a message.
    """
    if run_mode.is_debug():
        no_change = dash.no_update
        message = sync_area.build_result([sync_area.DEBUG_MESSAGE])
        return message, no_change, no_change

    with open_connection() as connection:
        report = runner.run_sync(connection, reasons.STARTED_BY_BUTTON)
        statuses = queries.list_account_statuses(connection)

    return (
        sync_area.build_result(
            status.describe_report(report), status.count_left_out(report)
        ),
        _read_status_card(),
        upload_options(statuses, read_household()),
    )


@dash.callback(
    dash.Output(sync_area.SYNC_STATUS_ID, "children", allow_duplicate=True),
    dash.Input({"type": file_days.MESSAGE_TYPE, "upload": dash.ALL}, "children"),
    prevent_initial_call=True,
)
def refresh_status(messages: list):
    """Draw the status card again after the day of a Schwab file was saved.

    Args:
        messages: What stands under the field of the file just loaded.

    Returns:
        The status card, whose "current through" uses the new day.
    """
    if not file_days.was_a_day_saved(messages):
        return dash.no_update
    return _read_status_card()


def press_top_button(box_clicks: list, top_clicks: int | None):
    """Turn a click on a "Sync now" in the yellow box into one on the top button.

    Args:
        box_clicks: The click counts of the box's buttons.
        top_clicks: The top button's click count.

    Returns:
        The top button's new count, or no change.
    """
    # Drawing the box again also calls this, with no button clicked. Without
    # this check every sync would start the next one.
    if not any(box_clicks):
        return dash.no_update
    return (top_clicks or 0) + 1


dash.callback(
    dash.Output(sync_area.SYNC_BUTTON_ID, "n_clicks"),
    dash.Input(
        {"type": data_status_view.SYNC_BUTTON_TYPE, "line": dash.ALL}, "n_clicks"
    ),
    dash.State(sync_area.SYNC_BUTTON_ID, "n_clicks"),
    prevent_initial_call=True,
)(press_top_button)


def chosen_account(clicked_id: dict | None, box_clicks: list):
    """Say which account an "Upload CSV" button asks for.

    Args:
        clicked_id: The id of the button that called, or None.
        box_clicks: The click counts of every "Upload CSV" button.

    Returns:
        The account as the dropdown's text value, or no change.
    """
    if clicked_id is None or not any(box_clicks):
        return dash.no_update
    return str(clicked_id["account"])


@dash.callback(
    dash.Output(ACCOUNT_SELECT_ID, "value"),
    dash.Input(
        {
            "type": data_status_view.UPLOAD_BUTTON_TYPE,
            "line": dash.ALL,
            "account": dash.ALL,
        },
        "n_clicks",
    ),
    prevent_initial_call=True,
)
def choose_upload_account(box_clicks: list):
    """Choose the account in the upload card when "Upload CSV" is pressed.

    `dash.ctx.triggered_id` is the id of whichever button called.

    Args:
        box_clicks: The click counts of every "Upload CSV" button.

    Returns:
        The account's dropdown value, or no change.
    """
    return chosen_account(dash.ctx.triggered_id, box_clicks)
