"""The menu: a bar of four tabs across the top, and a side bar of subpages.

The top bar shows the four main tabs (Overview, Transactions, Investments, Data
Management) and, at the right, the day of the last bank sync that worked and a gear
that opens the Settings page. A tab with subpages also has a narrow side bar of
icons. The side bar opens when the cursor is on it, or when the keyboard moves into
it, and then lies over the page. Opening and closing are done by the style sheet alone
(`app/assets/fern.css`), so no code runs for that.

`dash.page_registry` is Dash's list of every page that registered itself with
`dash.register_page`. The app passes that list here, so adding a page is still
one new file and there is no second list to keep in step.
Each page adds these keywords to its own `register_page` call:

- `menu_tab`: the path of its main tab. A main tab is a page whose `menu_tab`
  is its own path. A page without a valid one raises an error, so a page can
  never quietly vanish from the menu.
- `menu_label`: its name in the side bar and on its heading.
- `menu_icon`: the file name (without `.svg`) of its drawing in `assets/icons/`.
- `menu_entry`: only for a page with no entry of its own (`/rules`,
  `/cash-entry`): the path of the entry to highlight while it is showing.
- `in_side_bar`: False for a subpage that keeps its address but is left out of
  the side bar (Savings projections). Left out, it means True.
- `in_top_bar`: False for a page that is its own main tab but gets no tab in the
  bar (Settings, which the gear opens). Left out, it means True.

A "pattern-matching id" is a Dash id written as a dictionary, such as
`{"type": "menu-tab", "path": "/transactions"}`. It lets one callback address a
whole family of components at once.

The bar adapts to the window's width, so the page never has to scroll sideways:
from Bootstrap's "md" width (768 px) the tabs sit in one row, and below it they
hide behind a menu button.
"""

import datetime
from collections.abc import Iterable

import dash
import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import duplicates_view, review_view, sync_area
from app.components.filter_bar import ADDRESS_ID, FILTER_BAR_ID
from app.database import open_connection
from finance import attention as attention_reader
from finance.app_name import APP_TITLE
from finance.sync import daily_job

TOGGLER_ID = "navbar-toggler"
COLLAPSE_ID = "navbar-collapse"
# The tabs whose pages have no date bar.
SETTINGS_PATH = "/settings"
TABS_WITHOUT_DATE_BAR = ("/", "/data", SETTINGS_PATH)
# Single pages without one, whose tab has another page that still needs it. The bar
# is only hidden, so these pages still use the person and currency chosen elsewhere.
PAGES_WITHOUT_DATE_BAR = (
    "/investments",
    "/investments/money",
    "/savings",
    "/locations",
    "/cash-entry",
    "/deleted",
)
# The id of the navbar's own `dcc.Location`, which only reads the address.
MENU_LOCATION_ID = ADDRESS_ID
# Where the side bar is drawn (beside the page, in `app/main.py`'s layout).
SIDE_BAR_HOLDER_ID = "side-bar-holder"
SYNCED_ID = "menu-synced"
GEAR_ID = "menu-gear"
# Words only a screen reader reads: "(current page)" while Settings is open.
GEAR_CURRENT_ID = "menu-gear-current"
GEAR_NAME = "Settings"
GEAR_ICON = "settings"

# Parts of the pattern-matching ids of the tabs, their links and the entries.
# A click on the tab of the page that is open goes to its top (`visual_loading.js`).
MENU_TAB_TYPE = "menu-tab"
MENU_TAB_NAME_TYPE = "menu-tab-name"
MENU_ENTRY_TYPE = "menu-entry"

# The Bootstrap width name from which the tabs show as a row. Below it they
# collapse behind the menu button. The row never wraps.
EXPAND_FROM = "md"

# The entry that carries the yellow dot when a sync needs a person, and the
# entries that carry a count, with the `Attention` field holding it.
SYNC_PAGE_PATH = "/data"
COUNTED_PAGES = {
    "/review": "review_count",
    "/possible-duplicates": "duplicate_count",
}

CURRENT_PAGE_TEXT = " (current page)"
WAITING_TEXT = " something is waiting"


def _page_order(page: dict) -> int:
    """Return the number that decides where a page goes in the menu."""
    return page["order"]


def group_pages_into_tabs(
    pages: Iterable[dict],
) -> list[tuple[dict, list[dict]]]:
    """Sort pages into main tabs, each with its list of subpages.

    A page is a main tab when its `menu_tab` equals its own path. Every other
    page is a subpage of the main tab whose path it names.

    Args:
        pages: Page dicts with `name`, `relative_path`, `order`, `menu_tab`.

    Returns:
        A list of `(main_page, [sub_pages])`, main tabs sorted by `order` and
        each subpage list sorted by `order`.

    Raises:
        ValueError: If a page has no `menu_tab`, or names a path that is not
            a main tab. The message names the page's path.
    """
    page_list = list(pages)

    # First pass: find the main tabs, so the second pass can check against them.
    main_pages = {}
    for page in page_list:
        if page.get("menu_tab") == page["relative_path"]:
            main_pages[page["relative_path"]] = page

    # Second pass: put every other page under the main tab it names.
    sub_pages: dict[str, list[dict]] = {path: [] for path in main_pages}
    for page in page_list:
        path = page["relative_path"]
        tab_path = page.get("menu_tab")
        if tab_path is None:
            raise ValueError(
                f"Page {path} has no menu_tab. Add menu_tab=<path of its main "
                "tab> to its dash.register_page call."
            )
        if tab_path not in main_pages:
            raise ValueError(
                f"Page {path} names menu_tab {tab_path}, which is not a main "
                "tab. A main tab is a page whose menu_tab is its own path."
            )
        if path != tab_path:
            sub_pages[tab_path].append(page)

    groups = []
    for main_page in sorted(main_pages.values(), key=_page_order):
        sorted_subs = sorted(sub_pages[main_page["relative_path"]], key=_page_order)
        groups.append((main_page, sorted_subs))
    return groups


def _trim_slashes(address: str) -> str:
    """Remove slashes from both ends of an address.

    Dash's page router compares addresses this way, so `/transfers/` and
    `/transfers` are the same page, and `/` becomes an empty string.
    """
    return address.strip("/")


def page_at(address: str | None, pages: Iterable[dict]) -> dict | None:
    """Find the page showing at an address.

    Args:
        address: The browser's current path, or None before it is known.
        pages: Page dicts with `relative_path`.

    Returns:
        The page, or None if no page matches (for example `/nothing`, where
        Dash shows its "not found" page).
    """
    if address is None:
        return None
    wanted = _trim_slashes(address)
    for page in pages:
        if _trim_slashes(page["relative_path"]) == wanted:
            return page
    return None


def hides_date_bar(address: str | None, pages: Iterable[dict]) -> bool:
    """Say whether the date, person and currency bar is out of place here.

    Args:
        address: The browser's current path.
        pages: Page dicts with `relative_path` and `menu_tab`.

    Returns:
        True on Overview and Investments, where every chart has its own dates, on
        the pages in `PAGES_WITHOUT_DATE_BAR`, where the bar does nothing to show,
        and on the Data Management pages and Settings, which are about files and
        settings rather than a stretch of time.
    """
    page = page_at(address, pages)
    if page is not None and page["relative_path"] in PAGES_WITHOUT_DATE_BAR:
        return True
    return main_tab_for_address(address, pages) in TABS_WITHOUT_DATE_BAR


def main_tab_for_address(address: str | None, pages: Iterable[dict]) -> str | None:
    """Find which main tab the page at an address belongs to.

    Args:
        address: The browser's current path, or None before it is known.
        pages: Page dicts with `relative_path` and `menu_tab`.

    Returns:
        The `menu_tab` path of the matching page, or None if no page matches.
    """
    page = page_at(address, pages)
    return None if page is None else page.get("menu_tab")


def _build_tab(main_page: dict) -> dbc.NavItem:
    """Build one tab of the top bar: a link to the tab's own page."""
    path = main_page["relative_path"]
    link = dbc.NavLink(
        main_page["name"],
        href=path,
        id={"type": MENU_TAB_NAME_TYPE, "path": path},
    )
    return dbc.NavItem(
        link, id={"type": MENU_TAB_TYPE, "path": path}, className=theme.TAB_CLASS
    )


def _build_gear() -> dcc.Link:
    """Build the gear that opens the Settings page.

    The drawing says nothing to a screen reader, so the link also holds its name
    as hidden words.
    """
    return dcc.Link(
        [
            _icon(GEAR_ICON),
            html.Span(GEAR_NAME, className="visually-hidden"),
            html.Span(id=GEAR_CURRENT_ID, className="visually-hidden"),
        ],
        href=SETTINGS_PATH,
        id=GEAR_ID,
        className=theme.GEAR_CLASS,
        title=GEAR_NAME,
    )


def gear_look(address: str | None, pages: Iterable[dict]) -> tuple[str, str]:
    """Work out the gear's look and its hidden words.

    Args:
        address: The browser's current path, or None.
        pages: Page dicts with `relative_path` and `menu_tab`.

    Returns:
        The gear's `className` and "(current page)" while Settings is open, else
        its plain look and no words.
    """
    if main_tab_for_address(address, pages) == SETTINGS_PATH:
        return theme.CURRENT_GEAR_CLASS, CURRENT_PAGE_TEXT
    return theme.GEAR_CLASS, ""


def _build_brand() -> dbc.NavbarBrand:
    """Show the app's name as a picture: the logo, or its first letter.

    Both pictures are there, and the style sheet hides one of them, depending on the
    window's width. A hidden picture is not read by a screen reader either, so the name
    is never read twice.
    """
    pictures = [
        html.Img(
            src=theme.BRAND_FOLDER_URL + file_name, alt=APP_TITLE, className=class_name
        )
        for file_name, class_name in (
            (theme.LOGO_FILE, theme.LOGO_CLASS),
            (theme.INITIAL_FILE, theme.INITIAL_CLASS),
        )
    ]
    return dbc.NavbarBrand(pictures)


def build_top_bar(pages: Iterable[dict]) -> dbc.Navbar:
    """Build the bar: the logo, one tab per main page, "Synced" and the gear.

    Args:
        pages: Page dicts with `name`, `relative_path`, `order`, `menu_tab` and
            the optional `in_top_bar`.

    Returns:
        The top bar. The "Synced" text is empty until the callback fills it.

    Raises:
        ValueError: If a page has no valid `menu_tab` (see
            `group_pages_into_tabs`).
    """
    tabs = []
    for main_page, _subs in group_pages_into_tabs(pages):
        if main_page.get("in_top_bar", True):
            tabs.append(_build_tab(main_page))

    # The Collapse is the part that hides on a narrow window; the toggler is
    # the menu button that opens it (only visible on a narrow window).
    collapse = dbc.Collapse(
        dbc.Nav(tabs, navbar=True),
        id=COLLAPSE_ID,
        is_open=False,
        navbar=True,
    )
    return dbc.Navbar(
        dbc.Container(
            [
                # A dcc.Location is a Dash component that reports the address
                # in the browser's bar. It shows nothing; the callback below
                # reads it.
                dcc.Location(id=MENU_LOCATION_ID),
                _build_brand(),
                dbc.NavbarToggler(id=TOGGLER_ID, n_clicks=0),
                collapse,
                # Outside the Collapse, so both stay in view on a narrow window.
                html.Div(
                    [
                        html.Div(id=SYNCED_ID, className=theme.SYNCED_CLASS),
                        _build_gear(),
                    ],
                    className=theme.BAR_END_CLASS,
                ),
            ],
            fluid=True,
        ),
        # No Bootstrap background class; `fern.css` colors the bar.
        color=theme.TOP_BAR_COLOR,
        expand=EXPAND_FROM,
        className=theme.TOP_BAR_CLASS,
    )


def menu_tabs(navbar: dbc.Navbar) -> list:
    """Return the tab items inside a bar built by `build_top_bar`.

    Tests use this so they do not depend on how the bar is nested.
    """
    collapse = navbar.children.children[3]
    return collapse.children.children


def _icon(icon_name: str) -> html.Span:
    """Show one entry's drawing, colored like the text beside it."""
    address = f"url({theme.ICON_FOLDER_URL}{icon_name}.svg)"
    return html.Span(
        className=theme.SIDE_ICON_CLASS,
        style={"maskImage": address, "WebkitMaskImage": address},
        **{"aria-hidden": "true"},
    )


def _waiting_marks(path: str, attention: attention_reader.Attention) -> list:
    """Build an entry's count and yellow dot, if something is waiting there.

    Args:
        path: The entry's page path.
        attention: What `finance.attention.read` returned.

    Returns:
        The pieces to add to the entry; empty when nothing is waiting.
    """
    count = getattr(attention, COUNTED_PAGES[path]) if path in COUNTED_PAGES else 0
    is_waiting = count > 0 or (path == SYNC_PAGE_PATH and attention.data_needs_you)
    if not is_waiting:
        return []

    marks = [
        html.Span(className=theme.SIDE_DOT_CLASS, **{"aria-hidden": "true"}),
    ]
    if count > 0:
        marks.append(html.Span(str(count), className=theme.SIDE_COUNT_CLASS))
    else:
        # The dot says nothing to a screen reader, so words do.
        marks.append(html.Span(WAITING_TEXT, className="visually-hidden"))
    return marks


def _build_entry(
    page: dict, is_current: bool, attention: attention_reader.Attention
) -> dcc.Link:
    """Build one side bar entry: icon, name, and any waiting marks."""
    path = page["relative_path"]
    label = page.get("menu_label", page.get("name"))
    children = [
        _icon(page.get("menu_icon", "all")),
        html.Span(label, className=theme.SIDE_LABEL_CLASS),
        *_waiting_marks(path, attention),
    ]
    if is_current:
        children.append(html.Span(CURRENT_PAGE_TEXT, className="visually-hidden"))
    css_class = theme.CURRENT_SIDE_ENTRY_CLASS if is_current else theme.SIDE_ENTRY_CLASS
    return dcc.Link(
        children,
        href=path,
        id={"type": MENU_ENTRY_TYPE, "path": path},
        className=css_class,
        # The browser's own tooltip names the icon while the bar is closed.
        title=label,
    )


def build_side_bar(
    address: str | None,
    pages: Iterable[dict],
    attention: attention_reader.Attention,
) -> html.Nav | None:
    """Build the side bar for the page at an address.

    Args:
        address: The browser's current path, or None before it is known.
        pages: Page dicts with `name`, `relative_path`, `order`, `menu_tab` and
            the optional `menu_label`, `menu_icon`, `menu_entry`.
        attention: The counts and the warning flag.

    Returns:
        The side bar, or None for a tab without listed subpages (Overview,
        Investments) and for an address that is no page.
    """
    page_list = list(pages)
    current = page_at(address, page_list)
    if current is None:
        return None

    for main_page, sub_pages in group_pages_into_tabs(page_list):
        if main_page["relative_path"] != current["menu_tab"]:
            continue
        # A hidden page is left out before asking whether the tab has subpages.
        sub_pages = [p for p in sub_pages if p.get("in_side_bar", True)]
        if not sub_pages:
            return None
        current_entry = current.get("menu_entry", current["relative_path"])
        entries = []
        # A page that names another entry as its own is not listed.
        for page in [main_page, *sub_pages]:
            path = page["relative_path"]
            if page.get("menu_entry", path) == path:
                entries.append(_build_entry(page, path == current_entry, attention))
        return html.Nav(
            entries,
            className=theme.SIDE_BAR_CLASS,
            **{"aria-label": "Pages in this section"},
        )
    return None


def synced_text(last_sync_day: datetime.date | None, today: datetime.date) -> str:
    """Write the top bar's line about the last sync that worked.

    Args:
        last_sync_day: Its local date, or None if no sync ever worked.
        today: Today's date.

    Returns:
        "Synced today", "Synced yesterday", "Synced 20 Dec", or "".
    """
    if last_sync_day is None:
        return ""
    if last_sync_day == today:
        return "Synced today"
    if last_sync_day == today - datetime.timedelta(days=1):
        return "Synced yesterday"
    return f"Synced {last_sync_day.day} {last_sync_day:%b}"


def tab_classes(
    address: str | None, tab_paths: list[str], pages: Iterable[dict]
) -> list[str]:
    """Work out the look of every tab: the current page's tab is highlighted.

    Args:
        address: The browser's current path, or None.
        tab_paths: The tabs' paths, in the order of the components.
        pages: Page dicts with `relative_path` and `menu_tab`.

    Returns:
        One `className` per tab.
    """
    current_tab_path = main_tab_for_address(address, pages)
    return [
        theme.ACTIVE_TAB_CLASS if path == current_tab_path else theme.TAB_CLASS
        for path in tab_paths
    ]


@dash.callback(
    dash.Output(COLLAPSE_ID, "is_open"),
    dash.Input(TOGGLER_ID, "n_clicks"),
    dash.State(COLLAPSE_ID, "is_open"),
    prevent_initial_call=True,
)
def toggle_navbar(_clicks: int | None, is_open: bool) -> bool:
    """Open the list of tabs if it is closed, and close it if it is open.

    Args:
        _clicks: The menu button's click count (only used as the trigger).
        is_open: Whether the list is showing now.

    Returns:
        The opposite of `is_open`.
    """
    return not is_open


@dash.callback(
    dash.Output({"type": MENU_TAB_TYPE, "path": dash.ALL}, "className"),
    dash.Output(SIDE_BAR_HOLDER_ID, "children"),
    dash.Output(SYNCED_ID, "children"),
    dash.Output(GEAR_ID, "className"),
    dash.Output(GEAR_CURRENT_ID, "children"),
    dash.Input(MENU_LOCATION_ID, "pathname"),
)
def draw_menu(address: str | None) -> tuple[list[str], html.Nav | None, str, str, str]:
    """Highlight the current tab and draw the side bar for the current page.

    It runs on first load and each time the address changes, so the waiting
    counts are fresh on every page change (not while you stay on a page).
    `dash.ALL` in an id means "every component whose id has this type";
    `dash.ctx.outputs_list` lists them in the order Dash expects the answers.

    Args:
        address: The browser's current path (the Location's `pathname`).

    Returns:
        One `className` per tab, the side bar (or None), the "Synced" text, and
        the gear's `className` and hidden words.
    """
    tab_paths = [output["id"]["path"] for output in dash.ctx.outputs_list[0]]
    pages = list(dash.page_registry.values())
    with open_connection() as connection:
        attention = attention_reader.read(connection, daily_job.is_installed())
    return (
        tab_classes(address, tab_paths, pages),
        build_side_bar(address, pages, attention),
        synced_text(attention.last_sync_day, datetime.date.today()),
        *gear_look(address, pages),
    )


@dash.callback(
    dash.Output(SIDE_BAR_HOLDER_ID, "children", allow_duplicate=True),
    dash.Output(SYNCED_ID, "children", allow_duplicate=True),
    # Only Sync & upload has this block; on other pages this never runs.
    dash.Input(sync_area.SYNC_STATUS_ID, "children"),
    dash.State(MENU_LOCATION_ID, "pathname"),
    prevent_initial_call=True,
)
def redraw_menu_after_sync(
    _status: object, address: str | None
) -> tuple[html.Nav | None, str]:
    """Draw the side bar again after a sync or an upload on the current page.

    The yellow dot must show exactly when the page's yellow box does, and the
    box changes without the address changing.

    Args:
        _status: The status card's pieces (only used as the trigger).
        address: The browser's current path.

    Returns:
        The side bar and the "Synced" text.
    """
    with open_connection() as connection:
        attention = attention_reader.read(connection, daily_job.is_installed())
    return (
        build_side_bar(address, list(dash.page_registry.values()), attention),
        synced_text(attention.last_sync_day, datetime.date.today()),
    )


@dash.callback(
    dash.Output(SIDE_BAR_HOLDER_ID, "children", allow_duplicate=True),
    # Only the Duplicates page has this box; on other pages this never runs.
    dash.Input(duplicates_view.MESSAGE_ID, "children"),
    dash.State(MENU_LOCATION_ID, "pathname"),
    prevent_initial_call=True,
)
def redraw_menu_after_duplicates(
    _message: object, address: str | None
) -> html.Nav | None:
    """Draw the side bar again after a pair is decided or undone.

    Its count of waiting pairs must follow the choice, and the address does not
    change.

    Args:
        _message: The page's message (only used as the trigger).
        address: The browser's current path.

    Returns:
        The side bar.
    """
    with open_connection() as connection:
        attention = attention_reader.read(connection, daily_job.is_installed())
    return build_side_bar(address, list(dash.page_registry.values()), attention)


@dash.callback(
    dash.Output(SIDE_BAR_HOLDER_ID, "children", allow_duplicate=True),
    # Only the list on Review has this heading; on other pages this never runs.
    dash.Input(review_view.HEADING_ID, "children"),
    dash.State(MENU_LOCATION_ID, "pathname"),
    prevent_initial_call=True,
)
def redraw_menu_after_review(_heading: object, address: str | None) -> html.Nav | None:
    """Draw the side bar again after a choice on Review.

    The heading says how many rows wait, and the side bar's number must agree. The
    address does not change after a choice, or on the way back from Review Mode.

    Args:
        _heading: The page's heading (only used as the trigger).
        address: The browser's current path.

    Returns:
        The side bar.
    """
    with open_connection() as connection:
        attention = attention_reader.read(connection, daily_job.is_installed())
    return build_side_bar(address, list(dash.page_registry.values()), attention)


@dash.callback(
    dash.Output(FILTER_BAR_ID, "hidden"),
    dash.Input(MENU_LOCATION_ID, "pathname"),
)
def show_date_bar(address: str | None) -> bool:
    """Hide or show the date bar each time the address changes.

    The bar is only hidden, never removed, so the chosen dates, person and
    currency are still there on the next page.

    Args:
        address: The browser's current path.

    Returns:
        The bar's `hidden` property.
    """
    return hides_date_bar(address, list(dash.page_registry.values()))
