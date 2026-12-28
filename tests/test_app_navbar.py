"""Tests for the menu: the top bar, the side bar and the "Synced" text.

Hand-made pages are used, so these tests do not depend on the real app. The real
pages are checked in tests/test_app_startup.py.
"""

import datetime
from pathlib import Path

import dash
import pytest
from dash import dcc

from app import theme
from app.components import navbar
from finance import app_name, attention

ASSETS_FOLDER = Path(navbar.__file__).parent.parent / "assets"
TODAY = datetime.date(2026, 12, 22)


def page(path: str, order: float, tab: str, **extra: str) -> dict:
    """Helper: an invented page as the registry would describe it."""
    name = path.strip("/") or "home"
    values = {
        "name": name,
        "relative_path": path,
        "order": order,
        "menu_tab": tab,
        "menu_label": name.title(),
    }
    return {**values, **extra}


PAGES = [
    page("/review", 2, "/transactions", menu_icon="review"),
    page("/transactions", 1, "/transactions", menu_icon="all"),
    page("/", 0, "/"),
    page("/possible-duplicates", 3, "/transactions"),
    page("/cash-entry", 4, "/transactions", menu_entry="/transactions"),
    page("/data", 5, "/data"),
    page("/rules", 6, "/data"),
]
NOTHING_WAITING = attention.Attention(0, 0, False, None)


def text_of(component: object) -> str:
    """Helper: everything inside a component, as one string."""
    return str(component.to_plotly_json())


def walk(component: object) -> list:
    """Helper: a component and everything inside it."""
    parts = [component]
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str):
        return parts
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        parts.extend(walk(child))
    return parts


def entry(side_bar: object, href: str) -> object:
    """Helper: the one side bar entry that leads to `href`."""
    [found] = [link for link in side_bar.children if link.href == href]
    return found


def pieces_with_class(component: object, css_class: str) -> list:
    """Helper: every piece inside a component that has this class."""
    return [
        part
        for part in walk(component)
        if getattr(part, "className", None) == css_class
    ]


def test_pages_are_grouped_into_tabs_in_order() -> None:
    """Check: main tabs and their subpages are sorted by `order`."""
    groups = navbar.group_pages_into_tabs(PAGES)

    assert [main["relative_path"] for main, _subs in groups] == [
        "/",
        "/transactions",
        "/data",
    ]
    assert [sub["relative_path"] for sub in groups[1][1]] == [
        "/review",
        "/possible-duplicates",
        "/cash-entry",
    ]


@pytest.mark.parametrize("tab", [None, "/nope"])
def test_a_page_without_a_valid_tab_raises_and_names_its_path(tab: str) -> None:
    """Check: a page can never quietly vanish from the menu."""
    lost = page("/lost", 9, tab)

    with pytest.raises(ValueError, match="/lost"):
        navbar.build_top_bar([*PAGES, lost])


def test_the_top_bar_has_a_tab_per_main_page_and_the_synced_holder() -> None:
    """Check: the tabs link to their pages; the address reader is there."""
    bar = navbar.build_top_bar(PAGES)

    tabs = navbar.menu_tabs(bar)
    assert [tab.children.href for tab in tabs] == ["/", "/transactions", "/data"]
    assert [tab.className for tab in tabs] == [theme.TAB_CLASS] * 3
    ids = [getattr(part, "id", None) for part in walk(bar)]
    assert navbar.MENU_LOCATION_ID in ids
    assert navbar.SYNCED_ID in ids
    assert any(isinstance(part, dcc.Location) for part in walk(bar))


@pytest.mark.parametrize(
    ("address", "tab"),
    [
        ("/review", "/transactions"),
        ("/review/", "/transactions"),
        ("/cash-entry", "/transactions"),
        ("/", "/"),
        ("/nothing", None),
        (None, None),
    ],
)
def test_the_current_tab_is_the_one_highlighted(address: str, tab: str) -> None:
    """Check: a slash at the end does not matter; unknown addresses mark nothing."""
    classes = navbar.tab_classes(address, ["/", "/transactions", "/data"], PAGES)

    assert navbar.main_tab_for_address(address, PAGES) == tab
    expected = [
        theme.ACTIVE_TAB_CLASS if path == tab else theme.TAB_CLASS
        for path in ["/", "/transactions", "/data"]
    ]
    assert classes == expected


@pytest.mark.parametrize("address", ["/", "/nothing", None])
def test_there_is_no_side_bar_without_subpages(address: str) -> None:
    """Check: Overview and unknown addresses have none."""
    assert navbar.build_side_bar(address, PAGES, NOTHING_WAITING) is None


def test_the_side_bar_lists_the_tab_and_marks_the_current_page() -> None:
    """Check: entries in order; a page that borrows an entry is not listed."""
    side_bar = navbar.build_side_bar("/review", PAGES, NOTHING_WAITING)

    assert [link.href for link in side_bar.children] == [
        "/transactions",
        "/review",
        "/possible-duplicates",
    ]
    assert [link.className for link in side_bar.children] == [
        theme.SIDE_ENTRY_CLASS,
        theme.CURRENT_SIDE_ENTRY_CLASS,
        theme.SIDE_ENTRY_CLASS,
    ]
    assert "current page" in text_of(entry(side_bar, "/review"))
    assert entry(side_bar, "/review").title == "Review"
    assert "/assets/icons/review.svg" in text_of(entry(side_bar, "/review"))


def test_a_page_with_a_borrowed_entry_highlights_that_entry() -> None:
    """Check: on /cash-entry, "All" stays highlighted."""
    side_bar = navbar.build_side_bar("/cash-entry", PAGES, NOTHING_WAITING)

    link = entry(side_bar, "/transactions")
    assert link.className == theme.CURRENT_SIDE_ENTRY_CLASS


def test_nothing_waiting_shows_no_dot_and_no_count() -> None:
    """Check: an empty database marks nothing."""
    side_bar = navbar.build_side_bar("/review", PAGES, NOTHING_WAITING)

    assert pieces_with_class(side_bar, theme.SIDE_DOT_CLASS) == []
    assert pieces_with_class(side_bar, theme.SIDE_COUNT_CLASS) == []


def test_waiting_rows_show_their_count_and_a_dot() -> None:
    """Check: Review and Duplicates show a count, large ones included."""
    waiting = attention.Attention(123, 4, False, None)

    side_bar = navbar.build_side_bar("/transactions", PAGES, waiting)

    for href, count in [("/review", "123"), ("/possible-duplicates", "4")]:
        link = entry(side_bar, href)
        [shown] = pieces_with_class(link, theme.SIDE_COUNT_CLASS)
        assert shown.children == count
        assert len(pieces_with_class(link, theme.SIDE_DOT_CLASS)) == 1
    everything = entry(side_bar, "/transactions")
    assert pieces_with_class(everything, theme.SIDE_DOT_CLASS) == []


def test_a_sync_warning_puts_a_dot_and_words_on_sync_and_upload() -> None:
    """Check: a dot and no number; a screen reader gets words."""
    needs_you = attention.Attention(0, 0, True, None)

    side_bar = navbar.build_side_bar("/rules", PAGES, needs_you)

    link = entry(side_bar, "/data")
    assert len(pieces_with_class(link, theme.SIDE_DOT_CLASS)) == 1
    assert pieces_with_class(link, theme.SIDE_COUNT_CLASS) == []
    assert navbar.WAITING_TEXT in text_of(link)


@pytest.mark.parametrize(
    ("day", "words"),
    [
        (None, ""),
        (TODAY, "Synced today"),
        (TODAY - datetime.timedelta(days=1), "Synced yesterday"),
        (datetime.date(2026, 12, 3), "Synced 3 Dec"),
    ],
)
def test_the_synced_text(day: datetime.date | None, words: str) -> None:
    """Check: today, yesterday, an older day, and nothing."""
    assert navbar.synced_text(day, TODAY) == words


def test_the_menu_button_opens_and_closes_the_tabs() -> None:
    """Check: the narrow-window button flips the list."""
    assert navbar.toggle_navbar(1, False) is True
    assert navbar.toggle_navbar(2, True) is False


@pytest.mark.parametrize(
    ("address", "hidden"),
    [
        ("/", True),
        ("/transactions", False),
        ("/cash-entry", True),
        ("/deleted", True),
        ("/locations", True),
        ("/items", False),
        ("/investments", True),
        ("/investments/money", True),
        ("/savings", True),
        ("/data", True),
        ("/categories", True),
        ("/rules", True),
        ("/data/accounts", True),
        ("/data/connections", True),
        ("/settings", True),
    ],
)
def test_which_pages_hide_the_date_bar(
    dash_app: object, address: str, hidden: bool
) -> None:
    """Check: Overview's charts have their own dates; Data Management needs none."""
    pages = list(dash.page_registry.values())

    assert navbar.hides_date_bar(address, pages) is hidden


# --- The gear ----------------------------------------------------------------------

SETTINGS_PAGE = {**page("/settings", 7, "/settings"), "in_top_bar": False}


def test_the_gear_is_outside_the_folding_menu() -> None:
    """Check: it stays when the tabs are folded."""
    bar = navbar.build_top_bar([*PAGES, SETTINGS_PAGE])

    [folding] = [
        part for part in walk(bar) if getattr(part, "id", None) == navbar.COLLAPSE_ID
    ]
    [gear] = [part for part in walk(bar) if getattr(part, "id", None) == navbar.GEAR_ID]
    assert gear not in walk(folding)
    assert (gear.href, gear.title) == ("/settings", "Settings")
    # A screen reader reads hidden words, since the drawing itself says nothing.
    assert "Settings" in [getattr(part, "children", None) for part in walk(gear)]


def test_a_page_kept_out_of_the_bar_gets_no_tab() -> None:
    """Check: Settings adds the gear only; the tabs stay the same."""
    tabs = navbar.menu_tabs(navbar.build_top_bar([*PAGES, SETTINGS_PAGE]))

    assert [tab.children.href for tab in tabs] == ["/", "/transactions", "/data"]


def test_on_settings_the_gear_is_marked_and_no_tab_is() -> None:
    """Check: also with a slash at the end; no side bar."""
    pages = [*PAGES, SETTINGS_PAGE]
    for address in ("/settings", "/settings/"):
        look, words = navbar.gear_look(address, pages)
        assert look == theme.CURRENT_GEAR_CLASS
        assert "current page" in words
        assert navbar.build_side_bar(address, pages, NOTHING_WAITING) is None
        classes = navbar.tab_classes(address, ["/", "/transactions", "/data"], pages)
        assert classes == [theme.TAB_CLASS] * 3

    assert navbar.gear_look("/data", pages) == (theme.GEAR_CLASS, "")


def test_the_logo_is_one_item_with_the_name_as_its_text() -> None:
    """Check: a wide and a narrow picture, both with the app's name, both there."""
    brand = navbar.build_top_bar(PAGES).children.children[1]

    assert [picture.className for picture in brand.children] == [
        theme.LOGO_CLASS,
        theme.INITIAL_CLASS,
    ]
    for picture in brand.children:
        assert picture.alt == app_name.APP_TITLE
        assert (ASSETS_FOLDER / picture.src.removeprefix("/assets/")).is_file()
