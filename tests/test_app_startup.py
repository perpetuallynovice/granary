"""Tests for starting the app: database, navigation bar, command line, layout.

`dash.page_registry` is shared by the whole Python process, so `create_app` is
called ONCE per test run, in the session fixture `dash_app` (in conftest.py,
so other app test files can share it). No test file may call `create_app`
itself.
"""

import contextlib
import datetime
import socket
import sqlite3
import sys
import urllib.request
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path

import dash
import pytest
from conftest import capital_one_card_file, load_sample_brokerage
from dash import dcc
from household import TWO, start_people

from app import database, main, theme
from app.components import (
    savings_view,
)
from app.components.filter_bar import default_settings
from app.components.grid import grid_height_for_rows
from app.components.navbar import (
    MENU_LOCATION_ID,
    build_side_bar,
    build_top_bar,
    group_pages_into_tabs,
    main_tab_for_address,
    menu_tabs,
)
from app.database import DEFAULT_DATABASE_PATH, open_connection, prepare_database
from finance import app_name, attention, items, migrations, records, uploads


def test_prepare_database_creates_folder_file_and_empty_tables(
    tmp_path: Path,
) -> None:
    """Check: prepare database creates folder file and empty tables."""
    database_path = tmp_path / "new" / "test.db"

    prepare_database(database_path)

    connection = sqlite3.connect(database_path)
    # The newest layout.
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == migrations.LATEST_LAYOUT
    for table in ("accounts", "transactions"):
        assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    connection.close()


def test_prepare_database_twice_keeps_rows(tmp_path: Path) -> None:
    """Check: prepare database twice keeps rows."""
    database_path = tmp_path / "test.db"
    prepare_database(database_path)
    with open_connection() as connection:
        start_people(connection)
        connection.execute(
            "INSERT INTO accounts (name, bank, owner, currency)"
            " VALUES ('Test', 'Test Bank', 'p1', 'USD')"
        )

    prepare_database(database_path)

    with open_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1


def test_open_connection_uses_wal_and_closes(tmp_path: Path) -> None:
    """Check: open connection uses wal and closes."""
    prepare_database(tmp_path / "test.db")

    with open_connection() as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    assert mode == "wal"
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_open_connection_needs_prepare_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check: open connection needs prepare first."""
    monkeypatch.setattr(database, "_database_path", None)

    with pytest.raises(RuntimeError, match="prepare_database must run"):
        with open_connection():
            pass


def test_host_is_local_only() -> None:
    """Check: host is local only."""
    assert main.HOST == "127.0.0.1"


def test_parse_arguments_defaults() -> None:
    """Check: parse arguments defaults."""
    arguments = main.parse_arguments([])

    assert arguments.database == DEFAULT_DATABASE_PATH
    assert arguments.port == 8050
    assert arguments.debug is False


def test_parse_arguments_reads_each_option() -> None:
    """Check: parse arguments reads each option."""
    arguments = main.parse_arguments(
        ["--database", "x.db", "--port", "8051", "--debug"]
    )

    assert arguments.database == Path("x.db")
    assert arguments.port == 8051
    assert arguments.debug is True


def test_layout_function_returns_a_component(dash_app: dash.Dash) -> None:
    """Check: layout function returns a component."""
    layout = dash_app.layout()

    assert hasattr(layout, "to_plotly_json")


def test_the_pages_are_registered_in_order(dash_app: dash.Dash) -> None:
    """Check: eighteen pages; Map and People are sections; Settings has no tab."""
    pages = sorted(dash.page_registry.values(), key=lambda page: page["order"])

    assert len(pages) == 18
    assert "/settings" in [page["path"] for page in pages]
    assert "pages.map" not in dash.page_registry
    assert "pages.people" not in dash.page_registry
    assert pages[0]["path"] == "/"
    assert pages[0]["name"] == "Overview"
    assert pages[0]["order"] == 0

    tabs = menu_tabs(build_top_bar(dash.page_registry.values()))
    assert [(tab.children.children, tab.children.href) for tab in tabs] == [
        ("Overview", "/"),
        ("Transactions", "/transactions"),
        ("Investments", "/investments"),
        ("Data Management", "/data"),
    ]


def test_the_real_menu_has_four_tabs_and_their_side_bars(dash_app: dash.Dash) -> None:
    """Check: every side bar lists its pages in the agreed order."""
    pages = list(dash.page_registry.values())
    nothing_waiting = attention.Attention(0, 0, False, None)

    def entries(address: str) -> list[tuple[str, str]]:
        side_bar = build_side_bar(address, pages, nothing_waiting)
        return [(link.title, link.href) for link in side_bar.children]

    assert build_side_bar("/", pages, nothing_waiting) is None
    assert build_side_bar("/settings", pages, nothing_waiting) is None
    assert entries("/transactions") == [
        ("All", "/transactions"),
        ("Review", "/review"),
        ("Duplicates", "/possible-duplicates"),
        ("Transfers", "/transfers"),
        ("Items", "/items"),
        ("Places & flights", "/locations"),
    ]
    # Savings projections is hidden, so Investments has one page and no side bar.
    assert build_side_bar("/investments", pages, nothing_waiting) is None
    assert build_side_bar("/savings", pages, nothing_waiting) is None
    assert entries("/data") == [
        ("Sync & upload", "/data"),
        ("Categories & rules", "/categories"),
        ("Accounts", "/data/accounts"),
        ("Connections", "/data/connections"),
    ]


@pytest.mark.parametrize(
    ("address", "entry"),
    [("/rules", "Categories & rules"), ("/cash-entry", "All"), ("/deleted", "All")],
)
def test_pages_without_an_entry_mark_the_one_they_belong_to(
    dash_app: dash.Dash, address: str, entry: str
) -> None:
    """Check: a page reached from another highlights that page's entry."""
    pages = list(dash.page_registry.values())
    side_bar = build_side_bar(address, pages, attention.Attention(0, 0, False, None))
    current = [
        link.title
        for link in side_bar.children
        if theme.CURRENT_SIDE_ENTRY_CLASS in link.className
    ]

    assert current == [entry]


def test_a_failed_place_search_shows_a_message_and_keeps_the_boxes(
    dash_app: dash.Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: LookupUnavailable becomes a message; no box or option is touched."""
    from app.components import locations_view
    from finance import geocoding

    def unavailable(_name: str) -> None:
        raise geocoding.LookupUnavailable("The place lookup is not available.")

    monkeypatch.setattr(geocoding, "search_places", unavailable)
    module = sys.modules[dash.page_registry["pages.locations"]["module"]]

    options, message = module.search_for_place(1, "Auckland")

    assert options is dash.no_update
    assert message.children == "The place lookup is not available."
    # The page also builds with nothing stored, and the boxes are in it.
    assert locations_view.PLACE_LATITUDE_ID in str(module.layout())


def test_search_with_an_empty_name_makes_no_lookup(
    dash_app: dash.Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: an empty name asks for one, without calling the service."""
    from finance import geocoding

    def fail(_name: str) -> None:
        raise AssertionError("no lookup for an empty name")

    monkeypatch.setattr(geocoding, "search_places", fail)
    module = sys.modules[dash.page_registry["pages.locations"]["module"]]

    options, message = module.search_for_place(1, "  ")

    assert options == []
    assert "Type a place name" in message.children


def test_a_map_category_edit_saves_from_a_real_grid_event(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a drop-down edit shaped as the browser sends it is saved.

    dash-ag-grid puts the new value under `value`. The page read `newValue`
    (the documented name) and raised `KeyError` on every edit.
    """
    from app.components import locations_view

    monkeypatch.setattr(database, "_database_path", database._database_path)
    prepare_database(tmp_path / "map_modes.db")
    with open_connection() as connection:
        start_people(connection)
    module = sys.modules[dash.page_registry["pages.locations"]["module"]]
    change = {
        "rowIndex": 0,
        "rowId": "groceries",
        "colId": "map_mode_label",
        "oldValue": locations_view.MAP_MODE_LABELS["always"],
        "value": locations_view.MAP_MODE_LABELS["never"],
        "data": {"category": "groceries"},
        "timestamp": 1700000000000,
    }

    _rows, message = module.save_map_mode([change])

    assert message.children == locations_view.MAP_MODE_SAVED_MESSAGE
    with open_connection() as connection:
        stored = connection.execute(
            "SELECT map_mode FROM category_map_settings WHERE category = ?",
            ("groceries",),
        ).fetchone()
    assert stored["map_mode"] == "never"


# ---------- the Review page ----------


@pytest.fixture
def review_page(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> object:
    """Give a test the Review page module, on its own empty database."""
    monkeypatch.setattr(database, "_database_path", database._database_path)
    prepare_database(tmp_path / "review.db")
    with open_connection() as connection:
        start_people(connection)
    return sys.modules[dash.page_registry["pages.review"]["module"]]


def _find_component(component: object, component_id: str) -> list[tuple]:
    """List `(component, inside_a_loading_spinner)` for every match of an ID."""
    found = []

    def walk(node: object, inside_loading: bool) -> None:
        if getattr(node, "id", None) == component_id:
            found.append((node, inside_loading))
        children = getattr(node, "children", None)
        if children is None or isinstance(children, str):
            return
        if not isinstance(children, list | tuple):
            children = [children]
        for child in children:
            walk(child, inside_loading or isinstance(node, dcc.Loading))

    walk(component, False)
    return found


def _review_body(page: object, own: bool = False) -> object:
    """Helper: the Review page's list, as `draw_page` gives it to a browser tab."""
    from app.components.review_view import ReviewView

    return page.draw_page("invented tab", asdict(ReviewView(with_own=own)))


def _run_again(page: object) -> tuple:
    """Helper: press "Run shop memory again"; the refusal, the line and the warnings."""
    from app.components.review_view import ReviewView

    answer = page.run_memory_again(1, asdict(ReviewView()), "invented tab")
    return answer[4], answer[-2], answer[-1]


def test_the_review_page_has_run_again_inside_a_spinner(review_page: object) -> None:
    """Check: the list has "Run shop memory again" inside a dcc.Loading."""
    from app.components import review_view

    matches = _find_component(_review_body(review_page), review_view.RUN_AGAIN_ID)

    assert len(matches) == 1
    button, inside_loading = matches[0]
    assert button.children == "Run shop memory again"
    assert inside_loading is True
    line = _find_component(_review_body(review_page), review_view.MEMORY_LINE_ID)
    assert line[0][0].children == review_view.MEMORY_NOT_RUN_MESSAGE


def _fail(_connection: sqlite3.Connection) -> int:
    """Stand in for a category job that breaks."""
    raise sqlite3.OperationalError("invented failure text")


def test_run_again_says_what_failed_and_keeps_the_list(
    review_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing job gives a message and a warning; the other still runs."""
    from app.components import review_view

    monkeypatch.setattr(review_page.category_jobs, "refresh_shop_memory", _fail)

    message, line, warning_box = _run_again(review_page)

    assert review_view.RUN_FAILED_MESSAGE in str(message)
    assert line.endswith("and failed.")
    assert "Shop memory failed the last time it ran." in str(warning_box)
    assert "monthly" not in str(warning_box)
    assert "invented failure text" not in str((message, line, warning_box))


def test_run_again_clears_the_warning_once_it_works(
    review_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A good run after a failed one empties the warning box."""
    with monkeypatch.context() as patch:
        patch.setattr(review_page.category_jobs, "refresh_shop_memory", _fail)
        _run_again(review_page)

    message, line, warning_box = _run_again(review_page)

    assert message is None
    assert warning_box is None
    assert line.endswith("0 rows remembered, 0 monthly charges found.")


def _add_claude_suggestion_for_a_waiting_row() -> int:
    """Add an invented waiting row with a saved Claude suggestion; return its id."""
    from finance import claude_suggestions

    with open_connection() as connection:
        connection.execute(
            "INSERT INTO categories (name, group_name) VALUES ('dining', 'Test')"
        )
        account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
        row_id = records.add_transaction(
            connection, account, datetime.date(2025, 6, 1), -999, "USD", "ODD SHOP"
        )
        claude_suggestions.save_claude_suggestion(
            connection,
            str(row_id),
            "dining",
            "Invented shop",
            False,
            "name",
            "Invented reason",
        )
    return row_id


def test_review_page_starts_with_and_without_claude_suggestions(
    review_page: object,
) -> None:
    """Check: the page builds with and without Claude's rows, in both looks."""
    for has_suggestion in (False, True):
        if has_suggestion:
            _add_claude_suggestion_for_a_waiting_row()
        for asked in ({}, {"own": "1"}, {"show": "claude"}, {"view": "cards"}):
            assert review_page.layout(**asked) is not None
        assert _review_body(review_page) is not None
        assert _review_body(review_page, own=True) is not None


# ---------- the Savings projections page ----------

HORIZON = savings_view.DEFAULT_HORIZON_MONTHS


@pytest.fixture
def savings_page(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> object:
    """Give a test the Savings page module, on its own empty database.

    `monkeypatch` remembers which database was in use and puts it back afterward,
    so other tests in this file aren't left pointing at this one.
    """
    monkeypatch.setattr(database, "_database_path", database._database_path)
    prepare_database(tmp_path / "savings.db")
    with open_connection() as connection:
        start_people(connection)
    return sys.modules[dash.page_registry["pages.savings"]["module"]]


def _add_invented_saving_history() -> None:
    """Add three months in which the household saves exactly 1,000.00 a month."""
    with open_connection() as connection:
        account = records.add_account(
            connection,
            "Checking",
            "Test Bank",
            "p1",
            "USD",
            account_type="checking",
        )
        for month in (1, 2, 3):
            records.add_transaction(
                connection,
                account,
                datetime.date(2025, month, 10),
                100000,
                "USD",
                "TEST ROW",
            )


def test_the_savings_page_builds_with_no_data(savings_page: object) -> None:
    """Check: the layout and the drawing work on an empty database."""
    settings = default_settings([], datetime.date(2025, 6, 1))

    assert savings_page.layout() is not None
    result = savings_page.show_projection(settings, HORIZON, 0, 0, "", False, None)

    assert len(result[0].data) == 0
    assert result[1] == savings_view.NO_HISTORY_TEXT


def test_savings_reset_returns_to_the_baseline(savings_page: object) -> None:
    """Check: a plain call gives zeros, blank text, and the switch off."""
    assert savings_page.reset_to_baseline(1) == (0, 0, "", False)


def test_savings_what_if_redraws_beside_the_baseline(savings_page: object) -> None:
    """Check: a spending change adds a What-if line and a matching label."""
    _add_invented_saving_history()
    settings = default_settings([], datetime.date(2025, 6, 1))

    result = savings_page.show_projection(settings, HORIZON, 0, 200, "", False, None)

    names = [trace.name for trace in result[0].data]
    assert names == ["History", "Baseline", "What-if"]
    assert "What-if ends at" in result[4]
    assert result[7] == "Monthly spending: 200.00 USD (up 200.00)"


def test_savings_slider_limits_follow_the_baseline(savings_page: object) -> None:
    """Check: 1,000.00 of income gives -1000 to 1000, and a far value moves in."""
    _add_invented_saving_history()
    settings = default_settings([], datetime.date(2025, 6, 1))

    result = savings_page.show_slider_limits(settings, 5000, -5000)

    income_low, income_high, _, income_value = result[:4]
    spending_low, spending_high, _, spending_value = result[4:]
    assert (income_low, income_high, income_value) == (-1000, 1000, 1000)
    assert (spending_low, spending_high, spending_value) == (0, 1000, 0)


def test_savings_float_from_a_slider_fails_loudly(savings_page: object) -> None:
    """Check: a float raises rather than entering the money math."""
    settings = default_settings([], datetime.date(2025, 6, 1))

    with pytest.raises(TypeError):
        savings_page.show_projection(settings, HORIZON, 200.0, 0, "", False, None)


def test_savings_ignores_the_stores_dates(savings_page: object) -> None:
    """Check: only the Store's dates change, and nothing on the page does."""
    _add_invented_saving_history()
    first = default_settings([], datetime.date(2025, 6, 1))
    second = {**first, "start_date": "2019-01-01", "end_date": "2019-03-31"}

    first_result = savings_page.show_projection(
        first, HORIZON, 100, 50, "", False, None
    )
    second_result = savings_page.show_projection(
        second, HORIZON, 100, 50, "", False, None
    )

    assert first_result[0].to_json() == second_result[0].to_json()
    assert first_result[1] == second_result[1]
    assert first_result[4] == second_result[4]


def test_savings_longer_horizon_keeps_the_monthly_saving(savings_page: object) -> None:
    """Check: independent test, 5 years reaches 60 months, the saving unchanged."""
    _add_invented_saving_history()
    settings = default_settings([], datetime.date(2025, 6, 1))

    one_year = savings_page.show_projection(settings, 12, 0, 0, "", False, None)
    five_years = savings_page.show_projection(settings, 60, 0, 0, "", False, None)

    baseline = next(t for t in five_years[0].data if t.name == "Baseline")
    assert len(baseline.x) == 61  # the joining month, then 60 projected months
    assert baseline.x[-1] == "2030-03"
    assert one_year[1] == five_years[1]


def _resale_grid_rows(savings_page: object, settings: dict) -> list[dict]:
    """Fill the resale grid, then type an override into its only row."""
    rows = savings_page.fill_resale_grid(settings)
    assert len(rows) == 1
    return [{**rows[0], "override_text": "3,000.00"}]


def test_savings_resale_switch_adds_exactly_the_amount(savings_page: object) -> None:
    """Check: on and off differ by exactly the included amount."""
    _add_invented_saving_history()
    with open_connection() as connection:
        items.add_item(connection, "Bike")
    settings = default_settings([], datetime.date(2025, 6, 1))
    rows = _resale_grid_rows(savings_page, settings)

    switched_on = savings_page.show_projection(settings, HORIZON, 0, 0, "", True, rows)
    switched_off = savings_page.show_projection(
        settings, HORIZON, 0, 0, "", False, rows
    )

    on_line = next(t for t in switched_on[0].data if t.name == "With resale")
    baseline = next(t for t in switched_on[0].data if t.name == "Baseline")
    assert on_line.y[-1] - baseline.y[-1] == 3000
    assert "Bike 3,000.00 USD" in switched_on[9]
    assert "With resale" not in [t.name for t in switched_off[0].data]
    assert switched_off[9] == ""


def test_savings_resale_with_no_grid_rows_yet(savings_page: object) -> None:
    """Check: the grid can report None before it is filled, with no error."""
    settings = default_settings([], datetime.date(2025, 6, 1))

    result = savings_page.show_projection(settings, HORIZON, 0, 0, "", True, None)

    assert result[9] == savings_view.NO_HELD_ITEMS_TEXT


def test_savings_section_opens_with_the_switch(savings_page: object) -> None:
    """Check: the resale section follows the switch."""
    assert savings_page.toggle_resale_section(True) is True
    assert savings_page.toggle_resale_section(False) is False


def test_savings_page_writes_nothing(savings_page: object) -> None:
    """Check: reading and drawing leave the database exactly as it was."""
    _add_invented_saving_history()
    settings = default_settings([], datetime.date(2025, 6, 1))
    with open_connection() as connection:
        before = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]

    savings_page.show_slider_limits(settings, 0, 0)
    savings_page.fill_resale_grid(settings)
    savings_page.show_projection(settings, HORIZON, 50, 50, "100", True, [])

    with open_connection() as connection:
        after = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert after == before


def test_savings_warns_about_an_account_with_out_of_date_data(
    savings_page: object,
) -> None:
    """Check: the warning reaches the page when one account stops early."""
    _add_invented_saving_history()
    with open_connection() as connection:
        card = records.add_account(
            connection,
            "Late card",
            "Test Bank",
            "p1",
            "USD",
            export_format="capital_one_card",
        )
        uploads.load_upload(
            connection,
            card,
            "card.csv",
            capital_one_card_file([("2025-01-20", "Test Shop", "5.00", "")]),
        )
    settings = default_settings([], datetime.date(2025, 6, 1))

    result = savings_page.show_projection(settings, HORIZON, 0, 0, "", False, None)

    assert "Late card (through 2025-01-20)" in str(result[3])


# ---------- the Investments page ----------


@pytest.fixture
def investments_page(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> object:
    """Give a test the Investments page module, on its own empty database."""
    monkeypatch.setattr(database, "_database_path", database._database_path)
    prepare_database(tmp_path / "investments.db")
    with open_connection() as connection:
        start_people(connection)
    return sys.modules[dash.page_registry["pages.investments"]["module"]]


def _table_counts() -> list[int]:
    """Count the rows in the tables the Investments page could touch."""
    tables = ("investment_activity", "transactions", "uploads", "fx_rates")
    with open_connection() as connection:
        return [
            connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in tables
        ]


def _draw_every_view(page: object) -> list[str]:
    """Open the page and draw each visual in each of its views, as a visit would."""
    from drawn_visual import EVER, draw, words_in

    from app.components.investment_visuals import INVESTMENT_VISUALS
    from app.visuals import catalog

    assert page.layout() is not None
    words = []
    with open_connection() as connection:
        for placed in INVESTMENT_VISUALS:
            visual = catalog.find(placed.visual)
            views = [{}]
            for control in visual.controls:
                views = [{control.key: key} for key, _words in control.options]
            words += [words_in(draw(visual, connection, EVER, view)) for view in views]
    return words


def test_the_investments_page_without_an_account(investments_page: object) -> None:
    """It says where to add one, and there is no visual."""
    layout = investments_page.layout()

    [link] = [part for part in _walk(layout) if isinstance(part, dcc.Link)]
    assert (link.children, link.href) == (
        "Add one on Data Management.",
        "/data/accounts",
    )
    assert "No investment accounts yet. " in _walk(layout)


def test_the_investments_page_writes_nothing(investments_page: object) -> None:
    """Drawing the page changes no table."""
    with open_connection() as connection:
        load_sample_brokerage(connection)
    before = _table_counts()
    assert len(_draw_every_view(investments_page)) == 6
    assert _table_counts() == before


def test_opening_the_investments_page_makes_no_outside_request(
    investments_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drawing every view reaches no network code."""

    def fail(*_arguments: object, **_keywords: object) -> None:
        raise AssertionError("the Investments page must not contact the internet")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(socket.socket, "connect", fail)
    with open_connection() as connection:
        load_sample_brokerage(connection)

    assert _draw_every_view(investments_page)


REAL_ADDRESS_TABS = [
    ("/", "/"),
    ("/transactions", "/transactions"),
    ("/transfers", "/transactions"),
    ("/items", "/transactions"),
    ("/locations", "/transactions"),
    ("/investments", "/investments"),
    ("/savings", "/investments"),
    ("/data", "/data"),
    ("/rules", "/data"),
    ("/cash-entry", "/transactions"),
    ("/deleted", "/transactions"),
    ("/settings", "/settings"),
]


@pytest.mark.parametrize(("address", "tab_path"), REAL_ADDRESS_TABS)
def test_each_real_address_highlights_its_main_tab(
    dash_app: dash.Dash, address: str, tab_path: str
) -> None:
    """Check: each address leads to its own main tab."""
    pages = dash.page_registry.values()

    assert main_tab_for_address(address, pages) == tab_path


def test_the_top_bar_holds_the_location_the_menu_callback_reads(
    dash_app: dash.Dash,
) -> None:
    """Check: the bar contains a dcc.Location with the menu's id."""
    bar = build_top_bar(dash.page_registry.values())

    locations = [
        child for child in bar.children.children if isinstance(child, dcc.Location)
    ]
    assert [location.id for location in locations] == [MENU_LOCATION_ID]


def test_the_old_upload_addresses_redirect_to_the_data_page(
    dash_app: dash.Dash,
) -> None:
    """Check: /upload and /upload/ end on /data."""
    client = dash_app.server.test_client()

    for old_address in ("/upload", "/upload/"):
        response = client.get(old_address)
        assert response.status_code == 301
        assert response.headers["Location"].endswith("/data")
    assert client.get("/data").status_code == 200


def test_the_renamed_pages_and_the_menu_names(dash_app: dash.Dash) -> None:
    """Check: the tab names and the new names of the renamed pages."""
    registry = dash.page_registry
    assert registry["pages.upload"]["name"] == "Data Management"
    assert registry["pages.upload"]["path"] == "/data"
    assert registry["pages.locations"]["name"] == "Places & flights"
    assert registry["pages.duplicates"]["name"] == "Duplicates"

    groups = group_pages_into_tabs(registry.values())
    assert [main_page["name"] for main_page, _subs in groups] == [
        "Overview",
        "Transactions",
        "Investments",
        "Data Management",
        "Settings",
    ]


def test_the_duplicates_page_is_registered_after_review(dash_app: dash.Dash) -> None:
    """Check: the page sits under Transactions right after Review."""
    page = dash.page_registry["pages.duplicates"]

    assert page["path"] == "/possible-duplicates"
    assert page["menu_tab"] == "/transactions"
    assert dash.page_registry["pages.review"]["order"] < page["order"]
    assert page["order"] < dash.page_registry["pages.transfers"]["order"]


# ---------- Overview, and the charts of the other pages ----------


def _dashboard_module() -> object:
    """Give a test the Dashboard page module (the app must already exist)."""
    return sys.modules[dash.page_registry["pages.dashboard"]["module"]]


def _walk(component: object) -> list[object]:
    """List every component in a tree, parents before children."""
    found: list[object] = []
    if isinstance(component, (list, tuple)):
        for part in component:
            found.extend(_walk(part))
        return found
    if component is None or isinstance(component, (str, int, float)):
        return found
    found.append(component)
    found.extend(_walk(getattr(component, "children", None)))
    return found


def _fold_writers(dash_app: dash.Dash, kind: str) -> list[str]:
    """List the callbacks that write the `hidden` of fold bodies of one kind."""
    return [
        key
        for key in dash_app.callback_map
        if "fold-body" in key and ".hidden" in key and f'"kind":"{kind}"' in key
    ]


def test_only_one_callback_writes_the_chart_folds(dash_app: dash.Dash) -> None:
    """Check: one MATCH writer reading only chart buttons."""
    dash_app.server.test_client().get("/")

    writers = _fold_writers(dash_app, "chart")
    assert len(writers) == 1
    assert "MATCH" in writers[0]
    callback = dash_app.callback_map[writers[0]]
    inputs = [(item["id"], item["property"]) for item in callback["inputs"]]
    assert len(inputs) == 1
    assert '"fold-button"' in inputs[0][0].replace(" ", "")
    assert inputs[0][1] == "n_clicks"
    assert '"kind":"section"' not in str(callback["inputs"]).replace(" ", "")


def _all_page_layouts(dash_app: dash.Dash) -> list[object]:
    """Build the layout of every page whose charts stand in foldable cards."""
    layouts = []
    for page_name in ("pages.transactions", "pages.savings", "pages.investments"):
        module = sys.modules.get(page_name) or __import__(page_name, fromlist=["x"])
        layouts.append(module.layout())
    return layouts


def test_every_chart_card_sits_in_an_open_fold(dash_app: dash.Dash) -> None:
    """Check: each chart card has a button and an open body."""
    parts = []
    for layout in _all_page_layouts(dash_app):
        parts.extend(_walk(layout))
    graphs = [part for part in parts if isinstance(part, dcc.Graph)]
    bodies = {
        part.id["name"]: part
        for part in parts
        if isinstance(getattr(part, "id", None), dict)
        and part.id.get("type") == "fold-body"
        and part.id.get("kind") == "chart"
    }
    buttons = {
        part.id["name"]: part
        for part in parts
        if isinstance(getattr(part, "id", None), dict)
        and part.id.get("type") == "fold-button"
        and part.id.get("kind") == "chart"
    }

    graph_ids = sorted(graph.id for graph in graphs)
    assert len(graph_ids) == len(set(graph_ids)) == 1
    assert sorted(bodies) == graph_ids
    assert sorted(buttons) == graph_ids
    for name, body in bodies.items():
        assert body.hidden is False, name
        assert buttons[name].to_plotly_json()["props"]["aria-expanded"] == "true"


def test_the_old_map_and_people_addresses_redirect_to_their_sections(
    dash_app: dash.Dash,
) -> None:
    """Check: each old address answers 301 to its section."""
    client = dash_app.server.test_client()

    for old_address, section in [
        ("/map", "map"),
        ("/map/", "map"),
        ("/people", "people"),
        ("/people/", "people"),
    ]:
        response = client.get(old_address)
        assert response.status_code == 301
        assert response.headers["Location"].endswith(f"/#{section}")


def test_income_has_no_old_address_to_redirect(dash_app: dash.Dash) -> None:
    """Check: /income is not redirected (it was never a page)."""
    response = dash_app.server.test_client().get("/income")
    assert response.status_code != 301


def _items_module() -> object:
    """Give a test the Items page module (the app must already exist)."""
    return sys.modules[dash.page_registry["pages.items"]["module"]]


def test_item_grid_starts_short_and_with_fixed_row_sizes(dash_app: dash.Dash) -> None:
    """Check: the item list starts at the 0-row height."""
    parts = _walk(_items_module().layout())
    grids = {part.id: part for part in parts if type(part).__name__ == "AgGrid"}

    item_grid = grids["items-grid"]
    assert item_grid.style["height"] == _item_list_height(0)
    assert item_grid.dashGridOptions["rowHeight"] == theme.ITEMS_ROW_HEIGHT_PX
    assert grids["items-rows-grid"].style["height"] == theme.PAGE_LIST_HEIGHT
    assert "rowHeight" not in grids["items-rows-grid"].dashGridOptions


def _item_list_height(row_count: int) -> str:
    """The Items list: one heading row and two-line rows."""
    return grid_height_for_rows(
        row_count,
        theme.ITEMS_GRID_ROW_LIMIT,
        row_height_px=theme.ITEMS_ROW_HEIGHT_PX,
        heading_rows=1,
    )


def test_size_item_grid_follows_the_row_count(dash_app: dash.Dash) -> None:
    """Check: the callback is wired and gives the rule's height."""
    dash_app.server.test_client().get("/")
    keys = [key for key in dash_app.callback_map if key == "items-grid.style"]
    assert len(keys) == 1
    inputs = dash_app.callback_map[keys[0]]["inputs"]
    assert [(item["id"], item["property"]) for item in inputs] == [
        ("items-grid", "rowData")
    ]

    size_item_grid = _items_module().size_item_grid
    limit = theme.ITEMS_GRID_ROW_LIMIT
    for row_count in (0, 3, limit + 1):
        rows = [{"name": f"Invented {number}"} for number in range(row_count)]
        assert size_item_grid(rows) == {"height": _item_list_height(row_count)}
    assert size_item_grid(None) == {"height": _item_list_height(0)}


# --- The Transactions page's Show choice -------------------------------------


def _transactions_module() -> object:
    """Give a test the Transactions page module (the app must already exist)."""
    return sys.modules[dash.page_registry["pages.transactions"]["module"]]


def _show_radio(layout: object) -> object:
    """Find the Show radio in a built Transactions layout."""
    from app.components.transactions_grid import SHOW_ID

    matches = [part for part in _walk(layout) if getattr(part, "id", None) == SHOW_ID]
    assert len(matches) == 1
    return matches[0]


def test_show_radio_starts_from_the_address(dash_app: dash.Dash) -> None:
    """Check: `?show=money-in` starts on Money in; no or bad value starts on All."""
    page = _transactions_module()
    assert _show_radio(page.layout(show="money-in")).value == "money-in"
    assert _show_radio(page.layout()).value == "all"
    assert _show_radio(page.layout(show="nonsense")).value == "all"


def test_show_radio_options_are_in_menu_order(dash_app: dash.Dash) -> None:
    """Check: the radio offers All, Money out, Money in, in that order."""
    options = _show_radio(_transactions_module().layout()).options
    assert [option["label"] for option in options] == ["All", "Money out", "Money in"]
    assert [option["value"] for option in options] == ["all", "money-out", "money-in"]


def _callbacks_writing(dash_app: dash.Dash, output_id: str, prop: str) -> list[dict]:
    """List the callback entries that write one component property."""
    dash_app.server.test_client().get("/")
    marker = f"{output_id}.{prop}"
    return [entry for key, entry in dash_app.callback_map.items() if marker in key]


def test_every_grid_reload_reads_the_show_choice(dash_app: dash.Dash) -> None:
    """Check: each callback writing the grid's rows reads the Show radio."""
    from app.components.transactions_grid import GRID_ID, SHOW_ID

    writers = _callbacks_writing(dash_app, GRID_ID, "rowData")
    assert len(writers) >= 8
    for entry in writers:
        read_ids = [item["id"] for item in entry["inputs"] + entry["state"]]
        assert SHOW_ID in read_ids, entry


def test_money_in_total_sits_above_the_grid_inside_a_holder(
    dash_app: dash.Dash,
) -> None:
    """Check: the total line comes before the holder, and the grid is inside it."""
    from app.components.transactions_grid import (
        GRID_HOLDER_ID,
        GRID_ID,
        MONEY_IN_TOTAL_ID,
    )

    parts = _walk(_transactions_module().layout())
    ids = [getattr(part, "id", None) for part in parts]
    assert ids.index(MONEY_IN_TOTAL_ID) < ids.index(GRID_HOLDER_ID)
    holder = parts[ids.index(GRID_HOLDER_ID)]
    inside = [getattr(part, "id", None) for part in _walk(holder.children)]
    assert GRID_ID in inside


def test_the_grid_greys_rows_that_are_not_counted_as_income(
    dash_app: dash.Dash,
) -> None:
    """Check: the grid's row class rule points at the row's `income_note`."""
    from app.components.transactions_grid import GRID_ID

    grid_component = next(
        part
        for part in _walk(_transactions_module().layout())
        if getattr(part, "id", None) == GRID_ID
    )
    assert grid_component.dashGridOptions["rowClassRules"] == {
        theme.NOT_COUNTED_ROW_CLASS: "params.data.income_note"
    }


def test_the_money_in_total_callback_is_wired_to_the_grid(
    dash_app: dash.Dash,
) -> None:
    """Check: it listens to rowData and rowTransaction, reads the three settings."""
    from app.components.transactions_grid import (
        GRID_HOLDER_ID,
        GRID_ID,
        MONEY_IN_TOTAL_ID,
        SHOW_ID,
    )

    writers = _callbacks_writing(dash_app, MONEY_IN_TOTAL_ID, "children")
    assert len(writers) == 1
    entry = writers[0]
    assert f"{GRID_HOLDER_ID}.hidden" in str(entry["output"])
    inputs = {(item["id"], item["property"]) for item in entry["inputs"]}
    assert inputs == {(GRID_ID, "rowData"), (GRID_ID, "rowTransaction")}
    state_ids = {item["id"] for item in entry["state"]}
    assert state_ids == {
        "filter-settings",
        "transactions-search",
        SHOW_ID,
        "transactions-narrowing",
        "transactions-group",
    }


# --- Dashboard bar drill-down -------------------------------------------------

SETTINGS_2026 = {
    "start_date": "2026-01-01",
    "end_date": "2026-12-31",
    "person": "everyone",
    "currency": "USD",
}


def _single_callback(dash_app: dash.Dash, output_id: str, prop: str) -> dict:
    """Helper: the one callback entry writing a component property."""
    writers = _callbacks_writing(dash_app, output_id, prop)
    assert len(writers) == 1, writers
    return writers[0]


def _inputs(entry: dict) -> set[tuple[str, str]]:
    """Helper: a callback's Inputs as (id, property) pairs."""
    return {(item["id"], item["property"]) for item in entry["inputs"]}


def _states(entry: dict) -> set[tuple[str, str]]:
    """Helper: a callback's States as (id, property) pairs."""
    return {(item["id"], item["property"]) for item in entry["state"]}


def _forbid_connections(monkeypatch: pytest.MonkeyPatch, module: object) -> None:
    """Helper: make any database connection in a page module fail the test."""

    def refuse() -> None:
        raise AssertionError("a click must not open a database connection")

    monkeypatch.setattr(module, "open_connection", refuse)


def test_the_dashboard_has_the_go_to_rows_location(
    dash_app: dash.Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the Dashboard carries the navigating Location."""
    from app.components.drill_down import GO_TO_ROWS_ID
    from finance import queries

    # This app's database is empty, and Overview would show its first steps.
    monkeypatch.setattr(queries, "can_show_start", lambda _connection: False)
    parts = _walk(_dashboard_module().layout())
    matches = [p for p in parts if getattr(p, "id", None) == GO_TO_ROWS_ID]
    assert len(matches) == 1
    assert matches[0].refresh == "callback-nav"


def test_the_total_callback_reads_the_narrowing(dash_app: dash.Dash) -> None:
    """Check: the callback writing the total line and grid holder reads the Store."""
    from app.components.transactions_grid import (
        MONEY_IN_TOTAL_ID,
        NARROWING_ID,
    )

    entry = _single_callback(dash_app, MONEY_IN_TOTAL_ID, "children")
    assert (NARROWING_ID, "data") in _states(entry)


def _transactions_layout(**address: str) -> object:
    """Helper: build the Transactions layout for an address."""
    return _transactions_module().layout(**address)


def _by_id(layout: object, component_id: str) -> object:
    """Helper: find one component by id in a layout."""
    matches = [p for p in _walk(layout) if getattr(p, "id", None) == component_id]
    assert len(matches) == 1, component_id
    return matches[0]


def _transactions_layout(**address: str) -> object:
    """Helper: build the Transactions layout for an address."""
    return _transactions_module().layout(**address)


def _by_id(layout: object, component_id: str) -> object:
    """Helper: find one component by id in a layout."""
    matches = [p for p in _walk(layout) if getattr(p, "id", None) == component_id]
    assert len(matches) == 1, component_id
    return matches[0]


NARROWED_ADDRESS = {
    "kind": "spending",
    "category": "rent",
    "start": "2026-01-01",
    "end": "2026-12-31",
}


def test_a_narrowed_address_fills_the_stores_and_locks_show(
    dash_app: dash.Dash,
) -> None:
    """Check: the narrowing reaches both Stores; Show is All and locked."""
    from app.components import drill_down
    from app.components.transactions_grid import (
        ADDRESS_DATES_ID,
        NARROWING_BAR_ID,
        NARROWING_ID,
        NARROWING_TEXT_ID,
        SHOW_EVERYTHING_ID,
    )

    layout = _transactions_layout(**NARROWED_ADDRESS)
    expected = drill_down.narrowing_from_address(NARROWED_ADDRESS, TWO).as_store()
    assert _by_id(layout, NARROWING_ID).data == expected
    assert _by_id(layout, ADDRESS_DATES_ID).data == expected

    radio = _show_radio(layout)
    assert radio.value == "all"
    assert all(option["disabled"] for option in radio.options)

    bar = _by_id(layout, NARROWING_BAR_ID)
    assert bar.hidden is True
    assert _by_id(layout, NARROWING_TEXT_ID) is not None
    button = _by_id(layout, SHOW_EVERYTHING_ID)
    assert button.children == drill_down.SHOW_EVERYTHING_LABEL


def test_the_narrowing_bar_sits_above_the_search_box(dash_app: dash.Dash) -> None:
    """Check: the top line comes before the search box in the page."""
    from app.components.transactions_grid import NARROWING_BAR_ID

    ids = [getattr(part, "id", None) for part in _walk(_transactions_layout())]
    assert ids.index(NARROWING_BAR_ID) < ids.index("transactions-search")


def test_an_income_address_opens_money_in_locked(dash_app: dash.Dash) -> None:
    """Check: an income narrowing sets Show to Money in and locks it."""
    layout = _transactions_layout(
        kind="income", month="2026-04", start="2026-01-01", end="2026-12-31"
    )
    radio = _show_radio(layout)
    assert radio.value == "money-in"
    assert all(option["disabled"] for option in radio.options)


def test_a_plain_address_leaves_everything_as_before(dash_app: dash.Dash) -> None:
    """Check: no narrowing means empty Stores, an unlocked Show and an empty search."""
    from app.components.transactions_grid import ADDRESS_DATES_ID, NARROWING_ID

    for layout in (_transactions_layout(), _transactions_layout(show="money-in")):
        assert _by_id(layout, NARROWING_ID).data is None
        assert _by_id(layout, ADDRESS_DATES_ID).data is None
        assert not any(option["disabled"] for option in _show_radio(layout).options)
        assert getattr(_by_id(layout, "transactions-search"), "value", None) is None
    assert _show_radio(_transactions_layout(show="money-in")).value == "money-in"


def test_a_narrowed_address_ignores_the_show_parameter(dash_app: dash.Dash) -> None:
    """Check: `show=money-out` cannot override a narrowing's own Show choice."""
    layout = _transactions_layout(show="money-out", **NARROWED_ADDRESS)
    assert _show_radio(layout).value == "all"


def test_every_grid_reload_reads_the_narrowing(dash_app: dash.Dash) -> None:
    """Check: each callback writing the grid's rows reads the narrowing Store."""
    from app.components.transactions_grid import GRID_ID, NARROWING_ID

    writers = _callbacks_writing(dash_app, GRID_ID, "rowData")
    assert len(writers) >= 8
    for entry in writers:
        read_ids = [item["id"] for item in entry["inputs"] + entry["state"]]
        assert NARROWING_ID in read_ids, entry


def test_the_narrowing_bar_callback_reads_only_the_two_stores(
    dash_app: dash.Dash,
) -> None:
    """Check: the top line follows the narrowing and the settings, nothing else."""
    from app.components.transactions_grid import (
        NARROWING_BAR_ID,
        NARROWING_ID,
        NARROWING_TEXT_ID,
    )

    entry = _single_callback(dash_app, NARROWING_BAR_ID, "hidden")
    assert NARROWING_TEXT_ID in str(entry["output"])
    assert _inputs(entry) == {(NARROWING_ID, "data"), ("filter-settings", "data")}
    assert entry["state"] == []


def test_the_narrowing_bar_callback_shows_and_hides(dash_app: dash.Dash) -> None:
    """Check: the line shows for a matching narrowing and hides otherwise."""
    function = _transactions_module().show_narrowing_bar
    store = {"kind": "spending", "category": "rent", **_dates("2026")}
    assert function(store, SETTINGS_2026) == (False, "Showing: rent, 2026")
    assert function(None, SETTINGS_2026) == (True, "")
    other_dates = {**SETTINGS_2026, "start_date": "2025-01-01"}
    assert function(store, other_dates) == (True, "")


def _dates(year: str) -> dict[str, str]:
    """Helper: the `start` and `end` parts of a whole-year narrowing."""
    return {"start": f"{year}-01-01", "end": f"{year}-12-31"}


def test_clear_narrowing_is_wired_without_a_search_output(dash_app: dash.Dash) -> None:
    """Check: the clearing callback's inputs, state and outputs."""
    from app.components.transactions_grid import (
        NARROWING_ID,
        SHOW_EVERYTHING_ID,
        SHOW_ID,
    )

    entry = _single_callback(dash_app, NARROWING_ID, "data")
    assert _inputs(entry) == {
        (SHOW_EVERYTHING_ID, "n_clicks"),
        ("filter-settings", "data"),
    }
    assert _states(entry) == {(NARROWING_ID, "data")}
    outputs = str(entry["output"])
    assert f"{SHOW_ID}.value" in outputs
    assert f"{SHOW_ID}.options" in outputs
    assert "transactions-search" not in outputs


def test_clear_narrowing_answers(dash_app: dash.Dash) -> None:
    """Check: the button and a date change clear; a person change does not."""
    from dash.exceptions import PreventUpdate

    from app.components import drill_down

    module = _transactions_module()
    function = module.clear_narrowing
    store = {"kind": "spending", "category": "rent", **_dates("2026")}
    cleared = (None, "all", drill_down.show_options(locked=False))

    with TriggeredBy("transactions-show-everything"):
        assert function(1, SETTINGS_2026, store) == cleared
    other_dates = {**SETTINGS_2026, "start_date": "2025-01-01"}
    with TriggeredBy("filter-settings"):
        assert function(None, other_dates, store) == cleared
        with pytest.raises(PreventUpdate):
            function(None, {**SETTINGS_2026, "person": "p1"}, store)


def test_restoring_the_bar_is_wired_to_the_address_store(
    dash_app: dash.Dash,
) -> None:
    """Check: it starts from the layout-written Store, never from the narrowing."""
    from app.components.filter_bar import END_DATE_ID, START_DATE_ID
    from app.components.transactions_grid import ADDRESS_DATES_ID, NARROWING_ID

    restoring_entries = [
        item
        for item in _callbacks_writing(dash_app, START_DATE_ID, "value")
        if (ADDRESS_DATES_ID, "data") in _inputs(item)
    ]
    assert len(restoring_entries) == 1
    restoring = restoring_entries[0]
    assert (NARROWING_ID, "data") not in _inputs(restoring)
    assert _states(restoring) == {("filter-settings", "data")}
    assert END_DATE_ID in str(restoring["output"])


def test_restoring_the_bar_answers(dash_app: dash.Dash) -> None:
    """Check: other dates are restored; the same dates change nothing."""
    from dash.exceptions import PreventUpdate

    function = _transactions_module().restore_filter_bar
    store = {"kind": "spending", "category": "rent", **_dates("2026")}
    other = {**SETTINGS_2026, "start_date": "2025-01-01", "end_date": "2025-12-31"}
    boxes = ("2026", "2026-01-01", "2026-12-31", "everyone", "USD")
    assert function(store, other) == (*boxes, SETTINGS_2026)
    with pytest.raises(PreventUpdate):
        function(store, SETTINGS_2026)
    with pytest.raises(PreventUpdate):
        function(None, other)


def test_opening_a_chart_in_another_currency_fetches_nothing(
    dash_app: dash.Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the box follows the link, and no rate is asked for (PRIVACY)."""
    from dash.exceptions import PreventUpdate

    from app.components import filter_bar

    def fail(*_arguments: object) -> None:
        raise AssertionError("opening a page must not fetch rates")

    monkeypatch.setattr(filter_bar.fx, "fetch_missing_rates", fail)
    with TriggeredBy(filter_bar.CURRENCY_ID), pytest.raises(PreventUpdate):
        filter_bar.choose_currency("USD", None, SETTINGS_2026)


def test_a_clientside_callback_forgets_the_narrowed_address(
    dash_app: dash.Dash,
) -> None:
    """Check: a clientside callback reads the narrowing and the script exists."""
    from app.components.transactions_grid import NARROWING_ID

    dash_app.server.test_client().get("/")
    clientside = [
        item
        for item in dash_app._callback_list
        if (item.get("clientside_function") or {}).get("function_name")
        == "forgetNarrowedAddress"
    ]
    assert len(clientside) == 1
    assert {"id": NARROWING_ID, "property": "data"} in clientside[0]["inputs"]
    assert clientside[0]["prevent_initial_call"] is True
    script = (ASSETS_DIR / "drill_down.js").read_text(encoding="utf-8")
    assert "forgetNarrowedAddress" in script
    assert "http" not in script


ASSETS_DIR = Path(__file__).resolve().parent.parent / "app" / "assets"


@contextlib.contextmanager
def TriggeredBy(component_id: str) -> Iterator[None]:  # noqa: N802
    """Helper: pretend a Dash callback was triggered by one component id.

    Dash only answers `ctx.triggered_id` inside a real callback, so the tests
    that call a callback function directly set the same context by hand.

    Args:
        component_id: The id of the component that "triggered" the callback.

    Yields:
        Nothing; the context is set while the `with` block runs.
    """
    context = dash._callback_context.context_value
    token = context.set(
        dash._callback_context.AttributeDict(
            {"triggered_inputs": [{"prop_id": f"{component_id}.x"}]}
        )
    )
    try:
        yield
    finally:
        context.reset(token)


# --- People points: the click and the page it opens (drill-down) ---------------

PEOPLE_ADDRESS = {
    "kind": "spending",
    "month": "2026-03",
    "counted_person": "p1",
    "start": "2026-01-01",
    "end": "2026-12-31",
}


def test_a_people_address_fills_the_stores_and_locks_show(dash_app: dash.Dash) -> None:
    """Check: the narrowing reaches both Stores; Show is All and locked."""
    from app.components import drill_down
    from app.components.transactions_grid import ADDRESS_DATES_ID, NARROWING_ID

    layout = _transactions_layout(**PEOPLE_ADDRESS)
    expected = drill_down.narrowing_from_address(PEOPLE_ADDRESS, TWO).as_store()
    assert _by_id(layout, NARROWING_ID).data == expected
    assert _by_id(layout, ADDRESS_DATES_ID).data == expected
    radio = _show_radio(layout)
    assert radio.value == "all"
    assert all(option["disabled"] for option in radio.options)


# --- Map bubbles: the click and the page it opens (drill-down) -----------------

MAP_ADDRESS = {
    "kind": "net",
    "place_id": "2",
    "level": "city",
    "start": "2025-01-01",
    "end": "2025-12-31",
}
SETTINGS_2025 = {**SETTINGS_2026, "start_date": "2025-01-01", "end_date": "2025-12-31"}


@pytest.fixture
def drill_database(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point the app at a fresh, empty database for one test."""
    monkeypatch.setattr(database, "_database_path", database._database_path)
    prepare_database(tmp_path / "drill.db")
    with open_connection() as connection:
        start_people(connection)


def _narrowing_store(address: dict) -> dict:
    """Helper: the narrowing Store's data for an address."""
    from app.components import drill_down

    return drill_down.narrowing_from_address(address, TWO).as_store()


def test_a_map_address_fills_the_stores_with_a_number_and_locks_show(
    dash_app: dash.Dash,
) -> None:
    """Check: `place_id` becomes a number in both Stores; Show is All and locked."""
    from app.components.transactions_grid import ADDRESS_DATES_ID, NARROWING_ID

    layout = _transactions_layout(**MAP_ADDRESS)
    store = _by_id(layout, NARROWING_ID).data
    assert store["place_id"] == 2
    assert type(store["place_id"]) is int
    assert _by_id(layout, ADDRESS_DATES_ID).data == store

    radio = _show_radio(layout)
    assert radio.value == "all"
    assert all(option["disabled"] for option in radio.options)


def test_the_top_line_names_the_places_current_name(
    drill_database: None,
) -> None:
    """Check: the name is read when the line is drawn; a missing place says so."""
    from finance import places

    with open_connection() as connection:
        place_id = places.add_place(connection, "Portland", 45.5, -122.6)
    page = _transactions_module()
    address = {**MAP_ADDRESS, "place_id": str(place_id)}

    hidden, text = page.show_narrowing_bar(_narrowing_store(address), SETTINGS_2025)
    assert hidden is False
    assert text == "Showing: net spend in Portland, 2025"

    gone = {**MAP_ADDRESS, "place_id": str(place_id + 50)}
    _hidden, gone_text = page.show_narrowing_bar(_narrowing_store(gone), SETTINGS_2025)
    assert gone_text == "Showing: net spend in a place that no longer exists, 2025"


def test_the_top_line_opens_no_connection_without_a_place(
    dash_app: dash.Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a bar or a People point is written from the Store alone."""
    page = _transactions_module()
    _forbid_connections(monkeypatch, page)

    _hidden, rent_text = page.show_narrowing_bar(
        _narrowing_store(NARROWED_ADDRESS), SETTINGS_2026
    )
    assert rent_text == "Showing: rent, 2026"
    _hidden, point_text = page.show_narrowing_bar(
        _narrowing_store(PEOPLE_ADDRESS), SETTINGS_2026
    )
    assert point_text == "Showing: paid by Kira, March 2026"
    hidden, text = page.show_narrowing_bar(None, SETTINGS_2026)
    assert (hidden, text) == (True, "")


def test_the_total_line_for_a_net_bubble(drill_database: None) -> None:
    """Check: the net line shows above the list; an empty list hides the grid."""
    from finance import places

    page = _transactions_module()
    with open_connection() as connection:
        place_id = places.add_place(connection, "Portland", 45.5, -122.6)
        places.add_stay(
            connection,
            place_id,
            "p1",
            datetime.date(2025, 1, 1),
            datetime.date(2025, 12, 31),
        )
        account = records.add_account(
            connection, "Checking", "Test Bank", "p1", "USD", account_type="checking"
        )
        spend = records.add_transaction(
            connection, account, datetime.date(2025, 3, 5), -4000, "USD", "TEST ROW"
        )
        records.set_override(connection, spend, category="misc")
        deposit = records.add_transaction(
            connection, account, datetime.date(2025, 3, 6), 10000, "USD", "TEST ROW"
        )
        records.set_override(connection, deposit, category="salary")

    address = {**MAP_ADDRESS, "place_id": str(place_id)}
    line, hide_grid = page.show_total_line(
        None, None, SETTINGS_2025, None, "all", _narrowing_store(address)
    )
    assert line == (
        "Net spend: -60.00 USD (net gain). That is spending 40.00 USD minus "
        "income 100.00 USD; transfers are never counted."
    )
    assert hide_grid is False

    nothing = {**MAP_ADDRESS, "place_id": str(place_id + 50)}
    empty_line, empty_hide = page.show_total_line(
        None, None, SETTINGS_2025, None, "all", _narrowing_store(nothing)
    )
    assert "Nothing matches the bubble" in empty_line
    assert empty_hide is True


# --- Way out and edits work for People and Map views as for bars ---------------

OTHER_VIEWS = [
    pytest.param(PEOPLE_ADDRESS, SETTINGS_2026, id="people"),
    pytest.param(MAP_ADDRESS, SETTINGS_2025, id="map"),
]


@pytest.mark.parametrize(("address", "settings"), OTHER_VIEWS)
def test_show_everything_and_a_date_change_clear_these_views_too(
    dash_app: dash.Dash, address: dict, settings: dict
) -> None:
    """Check: the button and a date change clear; a person change does not."""
    from dash.exceptions import PreventUpdate

    from app.components import drill_down

    function = _transactions_module().clear_narrowing
    store = _narrowing_store(address)
    cleared = (None, "all", drill_down.show_options(locked=False))

    with TriggeredBy("transactions-show-everything"):
        assert function(1, settings, store) == cleared
    other_dates = {**settings, "start_date": "2024-02-01"}
    with TriggeredBy("filter-settings"):
        assert function(None, other_dates, store) == cleared
        with pytest.raises(PreventUpdate):
            function(None, {**settings, "person": "p1"}, store)


@pytest.mark.parametrize(("address", "settings"), OTHER_VIEWS)
def test_these_views_restore_their_dates_after_a_reload(
    dash_app: dash.Dash, address: dict, settings: dict
) -> None:
    """Check: the bar goes back to the dates the view was made under."""
    from dash.exceptions import PreventUpdate

    function = _transactions_module().restore_filter_bar
    store = _narrowing_store(address)
    elsewhere = {**settings, "start_date": "2020-01-01", "end_date": "2020-12-31"}
    assert function(store, elsewhere)[1:3] == (address["start"], address["end"])
    assert function(store, elsewhere)[-1] == settings
    with pytest.raises(PreventUpdate):
        function(store, settings)


@pytest.mark.parametrize(("address", "settings"), OTHER_VIEWS)
def test_the_menu_link_opens_the_page_unnarrowed_after_these_views(
    dash_app: dash.Dash, address: dict, settings: dict
) -> None:
    """Check: a plain address builds empty Stores, an open Show and no top line."""
    from app.components.transactions_grid import ADDRESS_DATES_ID, NARROWING_ID

    narrowed = _transactions_layout(**address)
    assert _by_id(narrowed, NARROWING_ID).data is not None

    plain = _transactions_layout()
    assert _by_id(plain, NARROWING_ID).data is None
    assert _by_id(plain, ADDRESS_DATES_ID).data is None
    assert not any(option["disabled"] for option in _show_radio(plain).options)


def test_the_grid_reloads_after_the_edits_that_move_a_row_between_lists(
    dash_app: dash.Dash,
) -> None:
    """Check: funder and place reload the whole list."""
    from app.components import transactions_grid

    reload_fields = transactions_grid.RELOAD_AFTER_EDIT
    assert "funded_by" in reload_fields
    assert transactions_grid.PLACE_COLUMN in reload_fields
    assert "category" in transactions_grid.NARROWED_RELOAD_FIELDS


# --- bank sync on Data Management and at start-up -------------------------------


def _link_two_fake_accounts() -> tuple[int, int]:
    """Create and link two invented accounts in the app's database."""
    from fake_provider import link_two_accounts

    with open_connection() as connection:
        return link_two_accounts(connection)


def _page_text(component: object) -> str:
    """Everything inside a page or a component, as one string."""
    return str(component.to_plotly_json())


def test_the_data_page_has_the_status_card_above_the_upload_card(
    data_page: object,
) -> None:
    """Check: heading, result box, status, upload; with no links Sync is off."""
    from app.components import sync_area

    layout = data_page.layout()

    _heading, _result, status_card, upload_card = layout.children
    assert "No accounts linked" in _page_text(status_card)
    assert "Upload a CSV" in _page_text(upload_card)
    [(button, _)] = _find_component(layout, sync_area.SYNC_BUTTON_ID)
    assert button.disabled is True
    assert button.children == "Sync now"


def test_the_address_can_unfold_the_account_list(data_page: object) -> None:
    """Check: `?open=accounts`; any other value is ignored."""
    _link_two_fake_accounts()

    def is_open(layout: object) -> bool:
        [fold] = [part for part in _walk(layout) if type(part).__name__ == "Details"]
        return fold.open

    assert is_open(data_page.layout()) is False
    assert is_open(data_page.layout(open="accounts")) is True
    assert is_open(data_page.layout(open="nonsense")) is False


def test_sync_now_refreshes_the_headline_and_the_account_list(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: through the registry's provider."""
    from fake_provider import fake_provider, fake_row, use_transport

    from finance.sync import registry

    _link_two_fake_accounts()
    rows = {
        "fake-1": [fake_row("p-1", datetime.date(2026, 12, 10), -450, "Shop")],
        "fake-2": [],
    }
    provider, transport = fake_provider(rows)
    monkeypatch.setitem(registry.PROVIDERS, "simplefin", provider)
    use_transport(monkeypatch, transport)

    result, status_card, options = data_page.sync_now(1)

    assert result is None
    text = str(status_card)
    assert "1 new transaction" in text
    # The fake service sends no balances, so both accounts say exactly that.
    assert "Fake card one" in text and "Fake card two" in text
    assert "Balance not saved" in text
    assert len(options) == 2


def test_sync_now_in_debug_mode_does_not_sync(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: debug mode gives the message and never calls `run_sync`."""
    from app import run_mode
    from app.components import sync_area

    def refuse(*arguments: object, **keywords: object) -> None:
        raise AssertionError("run_sync must not be called in debug mode")

    monkeypatch.setattr(data_page.runner, "run_sync", refuse)
    monkeypatch.setattr(run_mode, "_debug_on", True)
    _link_two_fake_accounts()

    result, status_card, _options = data_page.sync_now(1)

    assert sync_area.DEBUG_MESSAGE in _page_text(result)
    assert status_card is dash.no_update
    layout = data_page.layout()
    [(button, _)] = _find_component(layout, sync_area.SYNC_BUTTON_ID)
    assert button.disabled is True
    assert sync_area.DEBUG_MESSAGE in _page_text(layout)


def test_a_refused_sync_now_says_who_is_already_running(
    data_page: object,
) -> None:
    """Check: on Sync & upload, the 'already running' sentence shows."""
    from finance.sync import records as sync_records

    _link_two_fake_accounts()
    with open_connection() as connection:
        now = datetime.datetime.now().astimezone()
        sync_records.start_run(connection, "daily", now)

    result, *_ = data_page.sync_now(1)

    assert "A sync is already running (started by daily job," in _page_text(result)
    assert "Syncing now" in _page_text(data_page.layout())


def test_the_daily_warning_shows_on_the_page_when_the_job_is_installed(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: an installed job with no run shows its warning."""
    _link_two_fake_accounts()
    monkeypatch.setattr(data_page.daily_job, "is_installed", lambda: True)

    text = _page_text(data_page.layout())

    assert "The daily sync has never run." in text
    assert "1 thing needs you" in text


def test_only_a_real_click_in_the_yellow_box_presses_sync_now(
    data_page: object,
) -> None:
    """Check: drawing the box again must not start another sync."""
    assert data_page.press_top_button([None, None], 3) is dash.no_update
    assert data_page.press_top_button([], None) is dash.no_update
    assert data_page.press_top_button([None, 1], 3) == 4
    assert data_page.press_top_button([1], None) == 1


def test_upload_csv_chooses_the_account(data_page: object) -> None:
    """Check: upload CSV chooses the account."""
    clicked = {"type": "problem-upload", "line": 0, "account": 7}
    assert data_page.chosen_account(clicked, [1]) == "7"
    assert data_page.chosen_account(clicked, [None]) is dash.no_update
    assert data_page.chosen_account(None, []) is dash.no_update


def test_opening_the_data_management_pages_makes_no_outside_request(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: opening the data management pages makes no outside request."""
    from finance import web

    def fail(*_arguments: object, **_keywords: object) -> None:
        raise AssertionError("opening a page must not contact the internet")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(web, "send_service_request", fail)
    _link_two_fake_accounts()

    for name in ("upload", "data_accounts", "connections", "categories", "rules"):
        page = sys.modules[dash.page_registry[f"pages.{name}"]["module"]]
        assert page.layout() is not None


def test_the_linked_accounts_table_has_a_switch_and_it_saves(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the switch callback stores one link's setting."""
    from types import SimpleNamespace

    from app.components import sync_area
    from finance.sync import links

    _link_two_fake_accounts()
    with open_connection() as connection:
        first_link, second_link = links.list_links(connection)
    layout = connections_page.layout()
    switch_id = {"type": sync_area.AUTO_SYNC_SWITCH_TYPE, "link": first_link.link_id}
    [(switch, _)] = _find_component_by_dict_id(layout, switch_id)
    assert switch.value is True

    fake_context = SimpleNamespace(
        triggered_id=switch_id, triggered=[{"prop_id": "x.value", "value": False}]
    )
    monkeypatch.setattr(dash, "ctx", fake_context)
    connections_page.switch_automatic_sync([False, True])
    fake_context.triggered[0]["value"] = True
    fake_context.triggered_id = {**switch_id, "link": second_link.link_id}
    connections_page.switch_automatic_sync([False, True])

    with open_connection() as connection:
        saved = {
            link.link_id: link.automatic_sync for link in links.list_links(connection)
        }
    assert saved == {first_link.link_id: False, second_link.link_id: True}


def _find_component_by_dict_id(component: object, wanted: dict) -> list[tuple]:
    """List `(component, False)` for every component whose id equals a dictionary."""
    return [
        (match, False)
        for match in _walk(component)
        if getattr(match, "id", None) == wanted
    ]


def _walk(component: object) -> list:
    """Every component under (and including) `component`."""
    found = [component]
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str):
        return found
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        found.extend(_walk(child))
    return found


class _FakeDashApp:
    """Stands in for the Dash app so `main.main` never starts a server."""

    def __init__(self) -> None:
        """Start with no run recorded."""
        self.run_arguments: dict | None = None

    def run(self, **arguments: object) -> None:
        """Remember how the server would have been started."""
        self.run_arguments = arguments


@pytest.fixture
def fake_main(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Replace `create_app` and the background sync so `main.main` is safe."""
    from app import run_mode

    monkeypatch.setattr(run_mode, "_debug_on", False)
    fake_app = _FakeDashApp()
    started: list[tuple] = []
    monkeypatch.setattr(main, "create_app", lambda database_path: fake_app)
    monkeypatch.setattr(
        main.background,
        "start_in_background",
        lambda path, started_by, providers=None: started.append((path, started_by)),
    )
    return {"app": fake_app, "started": started}


def test_main_starts_the_background_sync_unless_debug(fake_main: dict) -> None:
    """Check: a start-up sync without --debug, none with it."""
    from app import run_mode

    main.main(["--database", "x.db"])
    assert fake_main["started"] == [(Path("x.db"), "startup")]
    assert run_mode.is_debug() is False

    fake_main["started"].clear()
    main.main(["--database", "x.db", "--debug"])
    assert fake_main["started"] == []
    assert run_mode.is_debug() is True


# --- A category job that stopped shows on three pages ----------------------------


def _warning_texts(layout: object) -> list[str]:
    """List the text of every yellow box in a page."""
    return [
        str(part.children)
        for part in _walk(layout)
        if getattr(part, "color", None) == "warning"
    ]


def _check_warning_comes_and_goes(page: object, monkeypatch) -> None:
    """Check one page: no warning, then one after a failure, then none again."""
    from finance import category_jobs

    sentence = "Shop memory failed the last time it ran."
    assert sentence not in str(_warning_texts(page.layout()))

    with monkeypatch.context() as patch, open_connection() as connection:
        patch.setattr(category_jobs, "refresh_shop_memory", _fail)
        category_jobs.run_jobs(connection)
    assert sentence in str(_warning_texts(page.layout()))

    with open_connection() as connection:
        category_jobs.run_jobs(connection)
    assert sentence not in str(_warning_texts(page.layout()))


@pytest.mark.parametrize("name", ["pages.dashboard", "pages.review"])
def test_a_failed_job_shows_on_the_page_until_it_works(
    drill_database: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The warning is there, and a good run takes it away."""
    page = sys.modules[dash.page_registry[name]["module"]]
    _check_warning_comes_and_goes(page, monkeypatch)


def test_a_failed_job_shows_in_the_yellow_box_until_it_works(
    data_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same job warning, as a line of Sync & upload's yellow box."""
    from finance import category_jobs

    assert "Shop memory failed" not in _page_text(data_page.layout())

    with monkeypatch.context() as patch, open_connection() as connection:
        patch.setattr(category_jobs, "refresh_shop_memory", _fail)
        category_jobs.run_jobs(connection)
    assert "Shop memory failed the last time it ran." in _page_text(data_page.layout())

    with open_connection() as connection:
        category_jobs.run_jobs(connection)
    assert "Shop memory failed" not in _page_text(data_page.layout())


def test_the_duplicates_count_is_redrawn_after_a_choice(dash_app: object) -> None:
    """Check: a callback redraws the side bar when the page says what it did."""
    dash_app.server.test_client().get("/")
    listening = [
        key
        for key, callback in dash_app.callback_map.items()
        if "side-bar-holder.children" in key
        and "duplicates-message" in str(callback["inputs"])
    ]

    assert len(listening) == 1


def test_the_page_has_the_title_and_the_icons(dash_app: dash.Dash) -> None:
    """Check: the page names the title, both icons and the manifest, all served."""
    client = dash_app.server.test_client()
    page = client.get("/").get_data(as_text=True)

    assert dash_app.title == app_name.APP_TITLE
    assert f"<title>{app_name.APP_TITLE}</title>" in page
    assert "favicon.ico" in page
    touch_icon = theme.BRAND_FOLDER_URL + theme.TOUCH_ICON_FILE
    manifest = theme.BRAND_FOLDER_URL + theme.MANIFEST_FILE
    assert f'<link rel="apple-touch-icon" href="{touch_icon}">' in page
    assert f'<link rel="manifest" href="{manifest}">' in page

    [icon] = client.get(manifest).get_json()["icons"]
    for address in (
        "/assets/favicon.ico",
        touch_icon,
        theme.BRAND_FOLDER_URL + icon["src"],
    ):
        assert client.get(address).status_code == 200
