"""Tests for the visuals of Overview against the database.

They run on the invented household with its refund examples.
"""

import dataclasses
import datetime
import itertools
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import compared_households
import pandas as pd
import pytest
from dash import dcc, html
from geopy import geocoders
from household import PERSON_CHOICES
from test_visuals import parts_of

from app import database, theme
from app.components.overview_visuals import OLD_ADDRESSES, OVERVIEW_VISUALS
from app.visuals import catalog, page, where_money_went
from app.visuals.visual import (
    FULL_ONLY,
    HALF_OR_FULL,
    PlacedVisual,
    PlaceSettings,
)
from finance import date_choices, db, queries, records, web
from finance import settings as household_settings
from finance.money import format_money
from tools import screenshots

YEAR = queries.Filters(datetime.date(2026, 1, 1), datetime.date(2026, 12, 31))


@pytest.fixture(scope="module")
def sample_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the invented household once for this file.

    It gets a starting day, so that "Who carried what" shows like the other visuals.
    """
    today = datetime.date.today()
    path = screenshots.build_sample(tmp_path_factory.mktemp("overview"), today)
    connection = db.connect(path)
    household_settings.set_starting_day(
        connection, today.replace(month=1, day=1), today
    )
    connection.close()
    return path


@pytest.fixture
def sample(sample_file: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the app at the invented household for one test."""
    monkeypatch.setattr(database, "_database_path", sample_file)
    yield sample_file


@pytest.fixture
def one_person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the app at a household of one, which is what a new database holds."""
    path = tmp_path / "alone.db"
    connection = db.connect(path)
    db.create_schema(connection)
    connection.close()
    monkeypatch.setattr(database, "_database_path", path)


WHOLE_RANGE = {"start": datetime.date(2024, 1, 1), "end": datetime.date(2027, 12, 31)}


@pytest.mark.parametrize("refunds", ["with_purchase", "on_arrival"])
@pytest.mark.parametrize("choice", date_choices.DATE_CHOICES)
def test_the_list_adds_up_to_the_total(sample: Path, choice: str, refunds: str) -> None:
    """The groups, the total and the monthly figures of `queries` agree to the cent."""
    today = datetime.date.today()
    dates = WHOLE_RANGE if choice == date_choices.CUSTOM else {}
    settings = PlaceSettings(dates=choice, **dates)
    filters = settings.filters(where_money_went.VISUAL, today, refunds)
    data = page.reading.read_visual(where_money_went.VISUAL, filters, {})

    connection = db.connect(sample)
    try:
        months = queries.get_monthly_figures(connection, filters)
    finally:
        connection.close()
    spent = int(months["spent_cents"].sum())
    assert sum(line.cents for line in data.groups) == data.summary.out_cents == spent
    assert data.summary.in_cents == int(months["earned_cents"].sum())
    amounts = [line.cents for line in data.groups]
    assert amounts == sorted(amounts, reverse=True)


# --- The page and its list -------------------------------------------------------

ALL_KEYS = [visual.key for visual in catalog.CATALOG]
ANSWERED = ("drawn", "empty")


def state_of(drawn: object) -> str:
    """Give a drawn body's state."""
    return getattr(drawn, "data-state")


def draw_all(placed_visuals: list[PlacedVisual]) -> dict[str, str]:
    """Build a page from a list, draw each place, and give their states."""
    page.build(placed_visuals)
    states = {}
    for placed in placed_visuals:
        visual = catalog.find(placed.visual)
        settings = PlaceSettings.usual(visual)
        drawn = page.draw_visual(visual, placed.place, settings, "with_purchase")
        states[placed.place] = state_of(drawn)
    return states


def test_overview_shows_visuals_of_the_catalog() -> None:
    """No key stands for two visuals, and every line of the page's list is known."""
    assert len(ALL_KEYS) == len(set(ALL_KEYS))
    assert {placed.visual for placed in OVERVIEW_VISUALS} <= set(ALL_KEYS)


@pytest.mark.parametrize("key", ALL_KEYS)
def test_a_visual_can_be_hidden_moved_and_shown_twice(sample: Path, key: str) -> None:
    """Only the page's list changes, and every other visual still draws."""
    this = PlacedVisual("tested", key)
    others = [placed for placed in OVERVIEW_VISUALS if placed.visual != key]
    for changed in (
        others,
        [*others, this],
        [this, *others],
        [this, *others, PlacedVisual("second-copy", key)],
    ):
        states = draw_all(changed)
        assert len(states) == len(changed)
        assert set(states.values()) <= set(ANSWERED), states


def titles(built: html.Div, kind: type) -> list[str]:
    """List the words of the page's headings of one kind, in order."""
    return [heading.children for heading in parts_of(built, kind)]


@pytest.mark.parametrize("key", ALL_KEYS)
def test_whichever_visual_is_first_heads_the_page(sample: Path, key: str) -> None:
    """One h1 with its title, which its card does not repeat; the others have an h2."""
    others = [placed for placed in OVERVIEW_VISUALS if placed.visual != key]
    built = page.build([PlacedVisual("tested", key), *others], "Overview")
    assert titles(built, html.H1) == [catalog.find(key).title]
    other_titles = [catalog.find(placed.visual).title for placed in others]
    assert titles(built, html.H2) == other_titles
    assert catalog.find(key).title not in other_titles
    assert "Overview" not in titles(built, html.H1) + titles(built, html.H2)


@pytest.mark.parametrize("key", ALL_KEYS)
def test_being_first_changes_only_the_title(sample: Path, key: str) -> None:
    """The date menu, switches, quiet lines, size and classes are the same anywhere."""
    this, other = PlacedVisual("tested", key), PlacedVisual("other", ALL_KEYS[0])
    first = parts_of(page.build([this, other]), html.Section)[0]
    second = parts_of(page.build([other, this]), html.Section)[1]
    title = parts_of(second, html.H2)[0]
    assert first.className == second.className
    assert str(second).replace(f"{title}, ", "").replace(str(title), "") == str(first)


def rows_of(built: html.Div) -> list[list[str]]:
    """Lay a page's cards out as `fern.css` does in a wide window.

    A half takes one of a row's two columns, any other card both.
    """
    rows, free = [], 0
    for card in parts_of(built, html.Section):
        needed = 1 if theme.VISUAL_HALF_CLASS in card.className.split() else 2
        if needed > free:
            rows.append([])
            free = 2
        rows[-1].append("half" if needed == 1 else "full")
        free -= needed
    return rows


def test_the_style_sheet_knows_a_half() -> None:
    """The class Python gives a half is the one `fern.css` makes one column wide."""
    styles = Path(theme.__file__).parent / "assets" / "fern.css"
    rule = f".fern-visuals > .{theme.VISUAL_HALF_CLASS} {{ grid-column: span 1; }}"
    assert rule in styles.read_text()


def test_no_order_of_the_catalog_leaves_a_hole(sample: Path) -> None:
    """Every order that can matter: each way to place the half-width ones.

    Two visuals with the same widths are the same for the layout, so it is enough to
    try every choice of positions for the ones made for half a row, not all 362,880
    orders of nine visuals.
    """
    half = [v.key for v in catalog.CATALOG if v.widths == HALF_OR_FULL]
    full = [v.key for v in catalog.CATALOG if v.widths == FULL_ONLY]
    assert half and full
    for positions in itertools.combinations(range(len(ALL_KEYS)), len(half)):
        halves, others = iter(half), iter(full)
        order = [
            next(halves) if number in positions else next(others)
            for number in range(len(ALL_KEYS))
        ]
        placed = [PlacedVisual(key, key) for key in order]
        built = page.build(placed)
        for row in rows_of(built):
            assert row in (["full"], ["half", "half"]), order
        # The cards stand in the order of the list.
        cards = parts_of(built, html.Section)
        assert [getattr(card, "data-visual") for card in cards] == order


def test_a_hidden_first_visual_passes_the_heading_on(one_person: None) -> None:
    """A household of one: the comparing visual on top is gone, the next one leads."""
    placed = [
        PlacedVisual("one", "person-totals"),
        PlacedVisual("two", "map-places"),
        PlacedVisual("three", "money-flow"),
    ]
    built = page.build(placed, "Overview")
    assert titles(built, html.H1) == [catalog.find("map-places").title]
    assert titles(built, html.H2) == [catalog.find("money-flow").title]


@pytest.mark.parametrize("key", ALL_KEYS)
@pytest.mark.parametrize("day", ["2001-01-01", "2026-02-01"])
def test_every_visual_survives_empty_dates(sample: Path, key: str, day: str) -> None:
    """One day long ago, and one day with hardly anything."""
    visual = catalog.find(key)
    date = datetime.date.fromisoformat(day)
    controls = PlaceSettings.usual(visual).controls
    settings = PlaceSettings("custom", date, date, controls=controls)
    drawn = page.draw_visual(visual, "one", settings, "on_arrival")
    assert state_of(drawn) in ANSWERED


@pytest.mark.parametrize("key", ALL_KEYS)
def test_every_switch_of_every_visual_works(sample: Path, key: str) -> None:
    """Each value of each switch, and each person, draws."""
    visual = catalog.find(key)
    usual = PlaceSettings.usual(visual)
    choices = [queries.EVERYONE]
    if visual.has_person:
        choices += database.read_household().person_ids
    for person in choices:
        settings = PlaceSettings(person=person, controls=usual.controls)
        drawn = page.draw_visual(visual, "one", settings, "with_purchase")
        assert state_of(drawn) == "drawn"
    for control in visual.controls:
        for value in control.values():
            chosen = {**usual.controls, control.key: value}
            settings = PlaceSettings(controls=chosen)
            drawn = page.draw_visual(visual, "one", settings, "with_purchase")
            assert state_of(drawn) == "drawn"


def test_a_household_of_one_has_no_comparing_visuals(one_person: None) -> None:
    """The three visuals about two people leave no gap."""
    words = str(page.build(OVERVIEW_VISUALS))
    for title in ("Earned and paid", "Paid so far", "Transfers between you"):
        assert title not in words
    # The others are still there, whichever the page shows.
    assert catalog.find("where-money-went").title in words


# --- One person -------------------------------------------------------------------


@pytest.fixture
def everything_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the app at one person who has every kind of row."""
    path = tmp_path / "everything.db"
    connection = db.connect(path)
    db.create_schema(connection)
    compared_households.one_with_everything(connection)
    connection.close()
    monkeypatch.setattr(database, "_database_path", path)
    return path


@pytest.mark.parametrize("has_day", [True, False])
def test_the_charts_of_one_person(everything_alone: Path, has_day: bool) -> None:
    """Check: with and without a starting day; and what stands side by side."""
    if not has_day:
        connection = db.connect(everything_alone)
        household_settings.set_starting_day(connection, None, datetime.date.today())
        connection.close()
    built = page.build(OVERVIEW_VISUALS)
    places = [card.id["place"] for card in parts_of(built, html.Section)]
    assert places == [
        "overview-accounts",
        "overview-ring",
        "overview-flow",
        "overview-income",
        "overview-map",
    ]
    assert rows_of(built) == [["full"], ["full"], ["full"], ["half", "half"]]


def last_twelve_months(key: str) -> str:
    """Helper: draw a visual on its usual dates, as text."""
    visual = catalog.find(key)
    usual = PlaceSettings.usual(visual)
    return str(page.draw_visual(visual, "one", usual, "with_purchase"))


def test_the_uncategorized_warning_stands_under_income_by_month(
    everything_alone: Path,
) -> None:
    """Check: the count and amount of the query, and no name."""
    settings = PlaceSettings.usual(catalog.find("income-by-month"))
    start, end = settings.date_range(datetime.date.today())
    connection = db.connect(everything_alone)
    found = queries.get_uncategorized_income(connection, queries.Filters(start, end))
    connection.close()
    line = found.iloc[0]
    amount = format_money(int(line["amount_cents"]), "USD")
    assert (len(found), line["row_count"]) == (1, 2)
    text = last_twelve_months("income-by-month")
    assert f"2 rows ({amount}) of money into a checking account have no" in text
    assert "/review" in text
    assert compared_households.ONLY_NAME not in text


def test_a_missing_rate_is_in_the_warning(everything_alone: Path) -> None:
    """Check: a row without a rate is counted, and adds no money."""
    connection = db.connect(everything_alone)
    account = connection.execute(
        "SELECT account_id FROM accounts WHERE name = 'Spare Checking'"
    ).fetchone()[0]
    day = datetime.date.today() - datetime.timedelta(days=3)
    records.add_transaction(connection, account, day, 5_000, "SEK", "IN CROWNS")
    connection.close()
    text = last_twelve_months("income-by-month")
    assert "3 rows (" in text
    assert "USD, 1 with no exchange rate)" in text


def test_without_such_rows_or_with_two_people_there_is_no_warning(
    everything_alone: Path, sample_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: never an empty warning, and never two of them."""
    connection = db.connect(everything_alone)
    rows = connection.execute(
        "SELECT transaction_id FROM transactions"
        " WHERE description IN ('WHO KNOWS', 'WAGES')"
    ).fetchall()
    for (row,) in rows:
        records.set_override(connection, row, category="salary")
    connection.close()
    assert "category and count" not in last_twelve_months("income-by-month")
    monkeypatch.setattr(database, "_database_path", sample_file)
    assert "category and count" not in last_twelve_months("income-by-month")


def test_kept_choices_about_people_change_nothing_for_one(
    everything_alone: Path,
) -> None:
    """Check: every chart with every kept choice."""
    for placed in OVERVIEW_VISUALS:
        visual = catalog.find(placed.visual)
        usual = PlaceSettings.usual(visual)
        plain = str(page.draw_visual(visual, "one", usual, "with_purchase"))
        for control in visual.controls:
            if control.can_show(database.read_household()):
                continue
            for value in control.values():
                kept = PlaceSettings(
                    usual.dates,
                    person=compared_households.ONLY_ID,
                    controls={**usual.controls, control.key: value},
                )
                again = str(page.draw_visual(visual, "one", kept, "with_purchase"))
                assert again == plain, (visual.key, value)


def test_the_old_addresses_lead_to_a_visual() -> None:
    """Each name behind a "#" is the anchor of a place on the page."""
    anchors = {placed.anchor for placed in OVERVIEW_VISUALS}
    for address in OLD_ADDRESSES.values():
        assert address.removeprefix("/#") in anchors


# --- What the old page's charts showed ------------------------------------------


def drawn_text(key: str, **choices: str) -> str:
    """Draw a visual for this year with some switches set, as text."""
    visual = catalog.find(key)
    controls = {**PlaceSettings.usual(visual).controls, **choices}
    settings = PlaceSettings(controls=controls)
    return str(page.draw_visual(visual, "one", settings, "with_purchase"))


def graph_of(component: object) -> dcc.Graph:
    """Find the one Plotly chart inside a drawn visual."""
    if isinstance(component, dcc.Graph):
        return component
    children = getattr(component, "children", None)
    for child in children if isinstance(children, (list, tuple)) else [children]:
        if hasattr(child, "to_plotly_json"):
            found = graph_of(child)
            if found is not None:
                return found
    return None


def drawn_graph(key: str, **choices: str) -> dcc.Graph:
    """Draw a visual for this year and give its chart."""
    visual = catalog.find(key)
    controls = {**PlaceSettings.usual(visual).controls, **choices}
    settings = PlaceSettings(controls=controls)
    return graph_of(page.draw_visual(visual, "one", settings, "with_purchase"))


def test_the_group_switch_changes_the_streams(sample: Path) -> None:
    """Categories by default; groups instead, with the same amount in the middle."""
    by_category = drawn_text("money-flow")
    by_group = drawn_text("money-flow", spending="group")
    assert '"category":' in by_category and '"category":' not in by_group
    assert by_category != by_group


def test_only_charts_with_months_can_be_zoomed(sample: Path) -> None:
    """The figure, the class and the button agree."""
    zoomable = {visual.key for visual in catalog.CATALOG if visual.time_zoom}
    assert zoomable == {"income-by-month", "value-over-time", "who-paid"}
    for key in zoomable:
        graph = drawn_graph(key)
        assert theme.TIME_ZOOM_CHART_CLASS in graph.className.split()
        assert graph.figure.layout.xaxis.fixedrange is not True

    # The Map is not a Plotly chart: it has its own zoom, so nothing
    # it draws may carry the class that switches the month zoom on.
    assert drawn_graph("map-places") is None
    assert theme.TIME_ZOOM_CHART_CLASS not in drawn_text("map-places")


def test_no_chart_has_a_toolbar_or_goes_online(sample: Path) -> None:
    """No Plotly button shows, and no chart offers to send itself anywhere."""
    for visual in catalog.CATALOG:
        graph = drawn_graph(visual.key)
        if graph is None:
            continue
        assert graph.config["displayModeBar"] is False
        assert graph.config["showSendToCloud"] is False
        assert graph.config["plotlyServerURL"] == ""


def test_opening_the_map_asks_no_outside_service(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No exchange rate and no place name is looked up."""

    def fail(*_arguments: object, **_keywords: object) -> None:
        raise AssertionError("the Map must not contact an outside service")

    # The two ways `finance/web.py` sends a request: public information and banks.
    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(web, "_build_opener", fail)
    # Without this, an answer kept by another test would be drawn without reading.
    monkeypatch.setattr(database, "_kept", None)
    monkeypatch.setattr(geocoders, "Nominatim", fail)
    assert "data-map" in drawn_text("map-places")


def test_the_notes_of_the_old_page_are_still_there(sample: Path) -> None:
    """The refunds above spending, the Map's lines, the Review link."""
    assert "Refunds above" in drawn_text("money-flow")
    assert "have no place" in drawn_text("map-places")
    people = drawn_text("person-totals")
    assert "Paid is what each person spent" in people
    assert "href='/review'" in people


def test_see_the_rows_opens_the_income_of_the_same_dates(sample: Path) -> None:
    """The link carries what the chart was drawn with."""
    start, _end = date_choices.dates_of("last_12_months", datetime.date.today())
    words = drawn_text("income-by-month")
    assert "See the rows" in words
    assert f"/transactions?kind=income&start={start.isoformat()}" in words


def test_the_hand_cursor_has_one_name_everywhere() -> None:
    """The style and the script use the class `theme.py` names."""
    assets = Path(page.__file__).resolve().parent.parent / "assets"
    for name in ("clickable_charts.css", "visuals.js"):
        assert theme.POINTER_OVER_POINT_CLASS in (assets / name).read_text("utf-8")


# --- The refund switch -------------------------------------------------------------


def monthly_figures(path: Path, refunds: str, person: str) -> pd.DataFrame:
    """Read each month's figures over all years of the sample."""
    filters = queries.Filters(
        WHOLE_RANGE["start"], WHOLE_RANGE["end"], person=person, refunds=refunds
    )
    connection = db.connect(path)
    try:
        return queries.get_monthly_figures(connection, filters).set_index("month")
    finally:
        connection.close()


@pytest.mark.parametrize("person", PERSON_CHOICES)
def test_the_switch_moves_refunds_between_months_only(
    sample: Path, person: str
) -> None:
    """The same income each month, and the same spending over all dates."""
    usual = monthly_figures(sample, "with_purchase", person)
    other = monthly_figures(sample, "on_arrival", person)
    assert list(usual["earned_cents"]) == list(other["earned_cents"])
    assert usual["spent_cents"].sum() == other["spent_cents"].sum()
    if person == queries.EVERYONE:
        assert list(usual["spent_cents"]) != list(other["spent_cents"])


def hidden_with(start: str, end: str) -> bool:
    """Ask whether the switch hides when every visual shows these dates.

    Without "Who carried what", which has a day of its own and no such dates.
    """
    kept = {"dates": "custom", "start": start, "end": end}
    keys = [placed.visual for placed in OVERVIEW_VISUALS]
    keys = [key for key in keys if catalog.find(key).first_day is None]
    return page.hide_refund_switch([kept] * len(keys), keys)


def test_the_switch_shows_only_where_it_changes_something(sample: Path) -> None:
    """A refund's day or its purchase's day is in some chart's dates."""
    assert hidden_with("2001-01-01", "2001-12-31") is True
    assert hidden_with("2024-01-01", "2027-12-31") is False
    # A chart that does not follow the switch cannot bring it back.
    everything = {"dates": "custom", "start": "2024-01-01", "end": "2027-12-31"}
    assert page.hide_refund_switch([everything], ["value-over-time"]) is True


def test_a_hidden_switch_has_no_effect_on_links() -> None:
    """A choice nobody can see is not named on the Transactions page."""
    assert page._refunds_in_use("on_arrival", True) == "with_purchase"
    assert page._refunds_in_use("on_arrival", False) == "on_arrival"


# --- Kept results ------------------------------------------------------------------


def count_reads(monkeypatch: pytest.MonkeyPatch) -> list:
    """Note every real reading of rows from now on."""
    reads = []
    real = queries.read_converted_rows

    def counting(*arguments: object) -> list:
        reads.append(arguments)
        return real(*arguments)

    monkeypatch.setattr(queries, "read_converted_rows", counting)
    return reads


def test_a_second_visit_reads_no_rows(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page is drawn from memory while nothing has changed."""
    first = draw_all(list(OVERVIEW_VISUALS))
    reads = count_reads(monkeypatch)
    assert draw_all(list(OVERVIEW_VISUALS)) == first
    assert reads == []


ADD_A_ROW = """
import datetime, sys
from finance import db, records
connection = db.connect(sys.argv[1])
account = connection.execute(
    "SELECT account_id FROM accounts WHERE name = 'K Card'"
).fetchone()[0]
records.add_transaction(
    connection, account, datetime.date.today(), -12345, "USD", "SAMPLE LATE ROW"
)
connection.close()
"""


def test_a_change_by_another_program_shows_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daily sync is another program; its row is in the next drawing."""
    path = screenshots.build_sample(tmp_path, datetime.date.today())
    monkeypatch.setattr(database, "_database_path", path)
    visual = where_money_went.VISUAL
    filters = PlaceSettings.usual(visual).filters(
        visual, datetime.date.today(), "with_purchase"
    )
    before = page.reading.read_visual(visual, filters, {}).summary.out_cents
    command = [sys.executable, "-c", ADD_A_ROW, str(path)]
    subprocess.run(command, check=True, cwd=Path(page.__file__).parents[2])
    after = page.reading.read_visual(visual, filters, {}).summary.out_cents
    assert after == before + 12345


# --- Income by month with a focus -------------------------------------------------


def focused_text(group: str, **choices: str) -> str:
    """Draw Income by month focused on a group, as text."""
    visual = catalog.find("income-by-month")
    controls = {**PlaceSettings.usual(visual).controls, **choices}
    settings = dataclasses.replace(PlaceSettings.usual(visual), controls=controls)
    focus = queries.ChartTarget("spending", category_group=group)
    return str(page.draw_visual(visual, "one", settings, "with_purchase", focus=focus))


@pytest.mark.parametrize("view", ["both", "person"])
def test_a_focus_shows_only_the_groups_spending(sample: Path, view: str) -> None:
    """Check: income is hidden, whichever view it was on."""
    words = focused_text("Food", view=view)
    assert "Food, by month" in words
    assert "'name': 'Income'" not in words and '"name": "Kira"' not in words
    assert theme.FOCUSED_CLASS in words
    assert "See the rows" not in words


def test_a_part_without_spending_leaves_the_chart_as_it_is(sample: Path) -> None:
    """Check: a part without spending leaves the chart as it is."""
    words = focused_text("No such group")
    assert "by month" not in words
    assert words == drawn_text_of_last_twelve_months()


def drawn_text_of_last_twelve_months() -> str:
    """Draw Income by month with its usual settings, as text."""
    visual = catalog.find("income-by-month")
    settings = PlaceSettings.usual(visual)
    return str(page.draw_visual(visual, "one", settings, "with_purchase"))


def test_income_by_person_says_when_it_is_the_income_that_is_missing(
    sample: Path,
) -> None:
    """Check: spending alone does not say there is no spending."""
    visual = catalog.find("income-by-month")
    day = datetime.date(2001, 1, 1)
    with database.open_connection() as connection:
        records.add_transaction(connection, 1, day, -100, "USD", "SAMPLE")
    settings = PlaceSettings("custom", day, day, controls={"view": "person"})
    words = str(page.draw_visual(visual, "one", settings, "with_purchase"))
    assert "No income in these dates." in words
