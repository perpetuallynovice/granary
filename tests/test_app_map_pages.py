"""Tests for the Map section, page order, notices, and messages.

Page files are read with `ast` (not imported), because `dash.register_page`
needs a running app and only the startup tests may create one. The check that
opening the Map contacts no outside service is in `test_app_startup.py`, next
to the app it needs.
"""

import ast
import datetime
import sqlite3
from pathlib import Path

import pandas as pd
import pytest
from household import TWO, of

from app.components import flights_view, locations_view, map_view, people_choice
from app.components.chart_card import DEFAULT_GRAPH_CONFIG, chart_card
from finance import queries, records

PAGES_FOLDER = Path(__file__).resolve().parent.parent / "app" / "pages"


def _page_settings(page_file: Path) -> dict:
    """Read the keyword arguments of a page file's `register_page` call.

    A keyword whose value is computed (such as the Dashboard's
    `menu_sections`) is skipped: only fixed values can be read from source.
    """
    tree = ast.parse(page_file.read_text())
    for node in ast.walk(tree):
        is_call = isinstance(node, ast.Call)
        if is_call and getattr(node.func, "attr", "") == "register_page":
            settings = {}
            for keyword in node.keywords:
                try:
                    settings[keyword.arg] = ast.literal_eval(keyword.value)
                except ValueError:
                    continue
            return settings
    return {}


def _ids_in(component: object) -> list[object]:
    """Collect every `id` in a component tree, in order."""
    found: list[object] = []
    if isinstance(component, (list, tuple)):
        for part in component:
            found.extend(_ids_in(part))
        return found
    if component is None or isinstance(component, (str, int, float)):
        return found
    if getattr(component, "id", None) is not None:
        found.append(component.id)
    found.extend(_ids_in(getattr(component, "children", None)))
    return found


def test_page_order_follows_the_navigation_plan() -> None:
    """Check: the pages left after Map and People moved keep the menu order."""
    orders = {}
    for page_file in PAGES_FOLDER.glob("*.py"):
        orders[page_file.stem] = _page_settings(page_file).get("order")

    ranked = sorted(orders, key=lambda stem: orders[stem])
    assert ranked == [
        "dashboard",
        "transactions",
        "review",
        "duplicates",
        "transfers",
        "items",
        "locations",
        "cash_entry",
        "deleted",
        "investments",
        "brokerage_money",
        "savings",
        "upload",
        "categories",
        "rules",
        "data_accounts",
        "connections",
        "settings",
    ]
    # The numbers are not renumbered after Map and People left (gaps at 1 and
    # 2 are harmless), so the check is only that they strictly increase.
    ordered_numbers = [orders[stem] for stem in ranked]
    assert ordered_numbers == sorted(set(ordered_numbers))


def test_net_text_marks_gains_only() -> None:
    """Check: a negative net reads (net gain); a cost and zero do not."""
    assert map_view.net_text(-120000, "USD") == "-1,200.00 USD (net gain)"
    assert map_view.net_text(120000, "USD") == "1,200.00 USD"
    assert map_view.net_text(0, "USD") == "0.00 USD"


def test_chart_card_merges_graph_config_over_the_default() -> None:
    """Check: given settings win, and the default ones stay."""
    card = chart_card(
        "Title", "g", graph_config={"topojsonURL": "/x/", "displayModeBar": True}
    )
    graph = card.children[1].children.children

    assert graph.config == {
        **DEFAULT_GRAPH_CONFIG,
        "displayModeBar": True,
        "topojsonURL": "/x/",
    }


def test_chart_card_without_graph_config_keeps_the_default() -> None:
    """Check: no graph_config leaves the original settings."""
    graph = chart_card("Title", "g").children[1].children.children

    assert graph.config == DEFAULT_GRAPH_CONFIG


def test_default_graph_config_never_offers_to_send_a_chart_online() -> None:
    """Check: the "Share chart..." button (plotly.com upload) is switched off."""
    config = chart_card("Title", "g").children[1].children.children.config

    assert config["showSendToCloud"] is False
    assert "sendDataToCloud" in config["modeBarButtonsToRemove"]
    assert config["plotlyServerURL"] == ""


def test_the_toolbar_is_off_for_every_chart_by_default() -> None:
    """Check: no pop-up toolbar, a double click resets, months cannot be dragged."""
    config = chart_card("Title", "g").children[1].children.children.config

    assert config["displayModeBar"] is False
    assert config["doubleClick"] == "reset"
    assert config["showAxisDragHandles"] is False


def test_locations_is_registered_at_locations_with_order_six() -> None:
    """Check: the page is at /locations, order 6, last sub-tab under Transactions."""
    settings = _page_settings(PAGES_FOLDER / "locations.py")

    assert settings == {
        "path": "/locations",
        "name": "Places & flights",
        "order": 6,
        "menu_tab": "/transactions",
        "menu_label": "Places & flights",
        "menu_icon": "places",
    }


def _calls_geocoding(function: ast.FunctionDef) -> bool:
    """Say whether a function's body uses the `geocoding` module."""
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and node.id == "geocoding":
            return True
    return False


def _decorator_keywords(function: ast.FunctionDef) -> dict[str, object]:
    """Collect the keyword arguments of a function's callback decorator."""
    keywords = {}
    for decorator in function.decorator_list:
        if isinstance(decorator, ast.Call):
            for keyword in decorator.keywords:
                keywords[keyword.arg] = ast.unparse(keyword.value)
    return keywords


def test_only_button_callbacks_call_geocoding() -> None:
    """Check: a lookup runs only from a button's callback.

    Every function that uses `geocoding` must be a callback whose Input is a
    button's `n_clicks` and that has `prevent_initial_call=True`. No lookup
    may sit at module level or in `layout`.
    """
    tree = ast.parse((PAGES_FOLDER / "locations.py").read_text())
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    users = [function for function in functions if _calls_geocoding(function)]

    assert users, "expected the Search callback to use geocoding"
    for function in users:
        decorator_text = ast.unparse(function.decorator_list[0])
        assert "dash.callback" in decorator_text, function.name
        assert "'n_clicks'" in decorator_text, function.name
        assert _decorator_keywords(function)["prevent_initial_call"] == "True"
    # Nothing outside functions (such as a module-level lookup) uses it either.
    other_statements = [n for n in tree.body if not isinstance(n, ast.FunctionDef)]
    assert not any(
        isinstance(node, ast.Name) and node.id == "geocoding"
        for statement in other_statements
        if not isinstance(statement, ast.ImportFrom)
        for node in ast.walk(statement)
    )


# The only callbacks allowed to run when the page opens. They read the stored
# flights from the database and never call an outside service.
RUNS_WHEN_THE_PAGE_OPENS = {"fill_flights_grid"}


def test_every_callback_on_the_locations_page_skips_the_first_call() -> None:
    """Check: no callback runs just because the page opened, except the list."""
    tree = ast.parse((PAGES_FOLDER / "locations.py").read_text())
    for function in tree.body:
        if not isinstance(function, ast.FunctionDef) or not function.decorator_list:
            continue
        if function.name in RUNS_WHEN_THE_PAGE_OPENS:
            assert not _calls_geocoding(function)
            continue
        assert _decorator_keywords(function)["prevent_initial_call"] == "True"


def test_the_airport_lookup_callbacks_exist_and_wait_for_their_buttons() -> None:
    """Both Look up callbacks are button-only."""
    tree = ast.parse((PAGES_FOLDER / "locations.py").read_text())
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for name in ("look_up_origin", "look_up_destination"):
        function = functions[name]
        assert _calls_geocoding(function)
        assert "'n_clicks'" in ast.unparse(function.decorator_list[0])
        assert _decorator_keywords(function)["prevent_initial_call"] == "True"


def test_a_stored_airport_shows_with_no_lookup() -> None:
    """A stored code fills the boxes from the database alone."""
    from app.components import flights_view

    stored = {
        "code": "AKL",
        "name": "Auckland Airport",
        "latitude": -37.0,
        "longitude": 174.8,
    }
    assert flights_view.stored_airport_values(stored)[:3] == (
        "Auckland Airport",
        "-37.0",
        "174.8",
    )
    assert flights_view.stored_airport_values(None)[:3] == ("", "", "")


def test_look_up_airport_handles_a_match_no_match_and_an_outage() -> None:
    """A lookup fills the boxes only for a match; failures leave them alone."""
    from app.components import flights_view
    from finance.geocoding import LookupUnavailable, PlaceMatch

    values, info = flights_view.look_up_airport(
        "AKL", lambda code: [PlaceMatch("Auckland Airport", -37.0, 174.8)]
    )
    assert values == ("Auckland Airport", "-37.0", "174.8")
    assert "Auckland Airport" in info

    assert flights_view.look_up_airport("AKL", lambda code: [])[0] is None
    assert flights_view.look_up_airport("AK", lambda code: [])[0] is None

    def down(code: str) -> list:
        raise LookupUnavailable("not available")

    values, info = flights_view.look_up_airport("AKL", down)
    assert values is None and info == "not available"


def test_flight_form_helpers_read_money_exactly() -> None:
    """Manual cost is read with parse_cents (never float); halves of labels map."""
    from app.components import flights_view, people_names

    assert flights_view.parse_manual_cost("840.01", "usd") == (84001, "USD")
    assert flights_view.parse_manual_cost("", "") == (None, None)
    for bad in (("840", ""), ("", "USD"), ("abc", "USD")):
        with pytest.raises(ValueError):
            flights_view.parse_manual_cost(*bad)
    assert people_names.traveler_from_label(TWO, "Just Lennox") == "p2"
    assert flights_view.kind_from_label("Round trip") == "round_trip"


PLACES = [
    {
        "place_id": 1,
        "name": "Aotearoa",
        "latitude": -41.0,
        "longitude": 174.0,
        "parent_id": None,
    },
    {
        "place_id": 2,
        "name": "Auckland",
        "latitude": -36.85,
        "longitude": 174.76,
        "parent_id": 1,
    },
]
STAYS = [
    {
        "stay_id": 7,
        "place_id": 2,
        "place_name": "Auckland",
        "person": "p1+p2",
        "start_date": "2025-03-01",
        "end_date": None,
    },
]


def test_place_rows_name_the_parent_and_keep_everything() -> None:
    """Check: parents show by name; a place with none shows (none)."""
    rows = locations_view.place_rows(PLACES)

    assert [row["parent_name"] for row in rows] == ["(none)", "Aotearoa"]
    assert [row["row_key"] for row in rows] == ["1", "2"]
    assert rows[1]["place_id"] == 2


def test_stay_rows_show_an_open_stay_with_an_empty_end() -> None:
    """Check: an end date of None becomes empty text, keeping the id."""
    row = locations_view.stay_rows(STAYS, TWO)[0]

    assert row["end_date"] == ""
    assert row["stay_id"] == 7
    assert row["row_key"] == "7"


def test_only_places_without_a_parent_can_be_parents() -> None:
    """Check: the parent drop-down offers (none) and top-level places."""
    assert locations_view.parent_choices(PLACES) == ["(none)", "Aotearoa"]
    assert locations_view.place_names(PLACES) == ["Aotearoa", "Auckland"]


def test_a_picked_match_fills_name_and_coordinates() -> None:
    """Check: a match survives the round trip through the drop-down value."""
    from finance.geocoding import PlaceMatch

    options = locations_view.match_options([PlaceMatch("Auckland, NZ", -36.85, 174.76)])

    assert options[0]["label"] == "Auckland, NZ"
    assert locations_view.read_match(options[0]["value"]) == (
        "Auckland, NZ",
        "-36.85",
        "174.76",
    )
    assert locations_view.read_match(None) is None


def test_typed_coordinates_and_dates_are_read_or_refused_plainly() -> None:
    """Check: good text parses; bad text gives a plain ValueError."""
    import datetime

    assert locations_view.parse_coordinate(" -36.85 ", "latitude") == -36.85
    assert locations_view.parse_date("2025-03-01", "start") == datetime.date(2025, 3, 1)
    assert locations_view.parse_optional_date("") is None
    assert locations_view.parse_optional_date(None) is None
    with pytest.raises(ValueError, match="latitude"):
        locations_view.parse_coordinate("north", "latitude")
    with pytest.raises(ValueError, match="start date"):
        locations_view.parse_date(None, "start")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        locations_view.parse_optional_date("1 March")


# --- "What the Map counts" -----------------------------------------------------


def test_map_counts_rows_show_plain_labels_for_each_mode() -> None:
    """Check: a stored "net only" reads as "never" in the grid."""
    categories = pd.DataFrame(
        {
            "category": ["food", "uncategorized", "vehicle"],
            "map_mode": ["always", "never", "net_only"],
        }
    )

    rows = locations_view.map_category_rows(categories)

    assert [row["map_mode_label"] for row in rows] == ["always", "never", "never"]
    assert [row["row_key"] for row in rows] == ["food", "uncategorized", "vehicle"]


def test_map_mode_labels_turn_back_into_stored_modes() -> None:
    """Check: the round trip, and an unknown label gives None."""
    assert locations_view.map_mode_from_label("always") == "always"
    # "net only" is no longer offered.
    assert locations_view.map_mode_from_label("net only") is None
    assert locations_view.map_mode_from_label("never") == "never"
    assert locations_view.map_mode_from_label("sometimes") is None
    assert locations_view.map_mode_from_label(None) is None


def test_map_counts_grid_has_a_read_only_category_and_a_drop_down() -> None:
    """Check: only the treatment is edited, with exactly the two choices."""
    columns = {c["field"]: c for c in locations_view.map_category_columns()}

    assert not columns["category"].get("editable")
    mode = columns["map_mode_label"]
    assert mode["cellEditor"] == "agSelectCellEditor"
    assert mode["cellEditorParams"]["values"] == ["always", "never"]


def test_the_empty_map_counts_section_keeps_its_grid() -> None:
    """Check: no categories gives an empty grid, not an error."""
    empty = pd.DataFrame({"category": [], "map_mode": []})

    section = locations_view.build_map_counts_section(empty)

    grids = [c for c in section.children if getattr(c, "rowData", None) is not None]
    assert grids[0].rowData == []


def test_opening_the_page_does_not_rewrite_a_stored_net_only(
    connection: sqlite3.Connection,
) -> None:
    """Check: showing "never" changes nothing that is stored."""
    account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
    records.add_transaction(
        connection, account, datetime.date(2026, 3, 1), -100, "USD", "Invented"
    )
    connection.execute(
        "INSERT INTO category_map_settings (category, map_mode)"
        " VALUES ('uncategorized', 'net_only')"
    )

    categories = queries.list_map_categories(connection)
    locations_view.build_map_counts_section(categories)

    stored = connection.execute("SELECT map_mode FROM category_map_settings")
    assert [row["map_mode"] for row in stored] == ["net_only"]


def test_one_person_is_not_asked_who_was_there_or_who_flew() -> None:
    """Check: in both forms and both tables; two people are asked."""
    for home, is_asked in ((of("Kira"), False), (TWO, True)):
        stays = locations_view.stays_grid_columns([], home)
        flown = flights_view.flights_grid_columns(home)
        assert ("Person" in [one["headerName"] for one in stays]) == is_asked
        assert ("Who flew" in [one["headerName"] for one in flown]) == is_asked
        look = people_choice.HIDDEN_CLASS
        [stay_box] = [
            one
            for one in locations_view._stay_add_row([], home).children
            if "Person" in str(one)
        ]
        flight_box = flights_view._travelers_select(home)
        for box in (stay_box, flight_box):
            assert (getattr(box, "className", "") == look) != is_asked
            assert hasattr(box.children[1], "value") == is_asked
