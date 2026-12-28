"""Start the app.

Run it from the project folder:

    python -m app.main                            # uses data/finance.db
    python -m app.main --database data/sample.db  # use another database file

What happens: the database file is created if missing (empty, with the full
table layout), a Dash app is built with the shared page shell (top bar, side
bar, filter bar, and the current page), and a small web server starts on this
computer only. Open the address it prints in your browser.

Debug mode is OFF by default. Dash's debug mode shows Python tracebacks in the
browser and restarts the server on every file save, which is handy while
editing but noisy otherwise. Add `--debug` to turn it on. Debug mode also
turns bank sync off (no start-up sync, and the Sync button is disabled),
because Dash's debug page and console could expose values a sync handles.

Unless debug mode is on, a bank sync of every linked account with automatic
sync on starts in the background as the app opens (`finance/sync/background.py`).
Pages never wait for it.
"""

import argparse
import datetime
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
from dash import Dash, html

from app import run_mode, theme
from app.components.filter_bar import build_filter_bar, default_settings
from app.components.navbar import SIDE_BAR_HOLDER_ID, build_top_bar
from app.components.overview_visuals import OLD_ADDRESSES
from app.database import DEFAULT_DATABASE_PATH, open_connection, prepare_database
from finance import (
    migrations,
    people,
    queries,
)
from finance.app_name import APP_TITLE
from finance.sync import background, reasons

# Fixed in code, not an option, so the app can never be opened from another
# computer (constitution, PRIVACY).
HOST = "127.0.0.1"
DEFAULT_PORT = 8050

APP_FOLDER = Path(__file__).parent

# Two lines for the page's head, which Dash does not write by itself. The first names
# the icon for the home screen of an iPhone or iPad. The second names the *web
# manifest*, a small file that tells a browser the app's name, icon and colors. The icon
# of the browser tab needs no line: Dash finds `assets/favicon.ico` by its name.
HEAD_LINKS = (
    f'<link rel="apple-touch-icon" href="{theme.BRAND_FOLDER_URL}'
    f'{theme.TOUCH_ICON_FILE}">\n'
    f'<link rel="manifest" href="{theme.BRAND_FOLDER_URL}{theme.MANIFEST_FILE}">\n'
)


def build_layout() -> html.Div:
    """Build the page shell: top bar, side bar, filter bar, and the current page.

    Dash calls this function on every browser load (it is given as a
    function, not a finished layout), so the defaults are read fresh.

    Returns:
        The whole page as a Dash component.
    """
    # Read the years that have data, and the currencies amounts can be shown
    # in, so the filter bar can offer them. No exchange rates are fetched
    # here: the app never waits on the internet before it opens.
    with open_connection() as connection:
        years = queries.list_years(connection)
        currencies = queries.list_reporting_currencies(connection)
        household = people.read_household(connection)

    settings = default_settings(years, datetime.date.today())

    # The side bar's holder is empty until the menu's callback draws it for the
    # page's address; on a tab without subpages it stays empty and takes no room.
    side_bar = html.Div(id=SIDE_BAR_HOLDER_ID, className=theme.SIDE_HOLDER_CLASS)
    page = html.Main(
        dbc.Container(
            [
                build_filter_bar(years, settings, currencies, household),
                dash.page_container,
            ],
            fluid=True,
            className="px-0",
        ),
        className=theme.MAIN_CLASS,
    )
    return html.Div(
        [
            build_top_bar(dash.page_registry.values()),
            html.Div([side_bar, page], className=theme.SHELL_CLASS),
        ]
    )


def add_old_addresses(dash_app: Dash) -> None:
    """Send the old Map and People addresses to their charts on Overview.

    Map and People used to be pages (`/map`, `/people`). They are visuals on Overview
    now, so those addresses answer with a permanent redirect (HTTP 301, as `/upload`
    does) to `/#map` and `/#people`. It has to be the server that redirects: the `#`
    part of an address never reaches the server, but `/map` does. A script on the page
    then reads the `#` part and scrolls there.

    Args:
        dash_app: The app to add the redirects to.
    """
    for old_address, new_address in OLD_ADDRESSES.items():
        # With and without a slash at the end, because the app answers both.
        for address in (old_address, old_address + "/"):
            dash_app.backend.add_redirect_rule(dash_app, address, new_address)


def create_app(database_path: Path) -> Dash:
    """Prepare the database and build the Dash app.

    The Dash object is called `dash_app` everywhere so it is not confused
    with this `app` package.

    Args:
        database_path: The SQLite file to use (created if missing).

    Returns:
        The Dash app, ready to run.
    """
    prepare_database(database_path)

    # assets_ignore keeps Dash from auto-loading the theme file; it is loaded
    # once, by name, through external_stylesheets, BEFORE the other styles.
    dash_app = Dash(
        __name__,
        use_pages=True,
        pages_folder=str(APP_FOLDER / "pages"),
        assets_folder=str(APP_FOLDER / "assets"),
        assets_ignore=theme.THEME_FILE_PATTERN,
        external_stylesheets=[theme.THEME_STYLESHEET],
        # Components on a page exist only while that page is open, so Dash
        # must not complain about callbacks that name them.
        suppress_callback_exceptions=True,
        title=APP_TITLE,
    )
    # `index_string` is the page around the app. Our lines go after the icon of the tab.
    dash_app.index_string = dash_app.index_string.replace(
        "{%favicon%}", "{%favicon%}\n" + HEAD_LINKS
    )
    dash_app.layout = build_layout
    add_old_addresses(dash_app)
    return dash_app


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    """Read the command line.

    Args:
        argv: The arguments (without the program name), or None to use
            the real command line.

    Returns:
        A namespace with `database`, `port`, and `debug`.
    """
    parser = argparse.ArgumentParser(description=f"Run the {APP_TITLE} app.")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--debug", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """Start the app and print the address to open.

    Args:
        argv: Command line arguments, or None to use the real ones.

    Raises:
        SystemExit: With code 1, if an older version of the app made the database.
            Neither the server nor the background sync has started then.
    """
    arguments = parse_arguments(argv)
    run_mode.set_debug(arguments.debug)
    try:
        dash_app = create_app(arguments.database)
    except migrations.OldDatabaseError as refusal:
        print(refusal)
        raise SystemExit(1) from None

    # Sync linked accounts in the background while the app opens. It runs on
    # its own thread, so no page ever waits for it, and any failure is
    # recorded rather than shown (constitution: a sync never blocks or breaks
    # start-up). It stays off in debug mode, where secrets could be exposed.
    if not arguments.debug:
        background.start_in_background(arguments.database, reasons.STARTED_BY_STARTUP)

    print(f"Open http://{HOST}:{arguments.port} in your browser.")
    dash_app.run(host=HOST, port=arguments.port, debug=arguments.debug)


if __name__ == "__main__":
    main()
