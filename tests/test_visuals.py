"""Tests for the visuals system: places, settings, drawing, the frame.

Most use one invented visual, `tests/invented_visual.py`, which is also the example in
`docs/ADDING_A_VISUAL.md`. All data is invented.
"""

import dataclasses
import datetime
import itertools
import json
from collections.abc import Iterator
from pathlib import Path

import dash_bootstrap_components as dbc
import invented_visual
import pytest
from dash import html
from dash.exceptions import PreventUpdate
from household import TWO, of

from app import database, theme
from app.components.investment_visuals import INVESTMENT_VISUALS
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.visuals import catalog, frame, page
from app.visuals.visual import (
    FULL_ONLY,
    HALF_OR_FULL,
    Control,
    PlacedVisual,
    PlaceSettings,
    Visual,
)
from finance import date_choices, db, queries, records
from finance import settings as household_settings
from finance.people import can_compare_people
from tools import screenshots

TODAY = datetime.date(2026, 12, 24)
INVENTED = invented_visual.VISUAL
SWITCHED = dataclasses.replace(
    INVENTED,
    key="switched",
    controls=(Control("level", "Show", (("a", "A"), ("b", "B")), "a"),),
)


@pytest.fixture(scope="module")
def sample_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the invented household once for this file.

    It gets a starting day, so that "Who carried what" has something to draw.
    """
    today = datetime.date.today()
    path = screenshots.build_sample(tmp_path_factory.mktemp("visuals"), today)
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
def invented_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Add the invented visuals to the catalog, as a new module would be."""
    monkeypatch.setattr(catalog, "CATALOG", (*catalog.CATALOG, INVENTED, SWITCHED))


def parts_of(component: object, wanted: type) -> list:
    """Find every component of one kind inside another, in order."""
    found = [component] if isinstance(component, wanted) else []
    children = getattr(component, "children", None)
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        if hasattr(child, "to_plotly_json"):
            found += parts_of(child, wanted)
    return found


def all_ids(component: object) -> list[str]:
    """Write every id inside a component as text."""
    ids = []
    for part in parts_of(component, object):
        if getattr(part, "id", None) is not None:
            ids.append(json.dumps(part.id, sort_keys=True))
    return ids


# --- The page list ---------------------------------------------------------------


def test_a_place_used_twice_is_refused(sample: Path, invented_catalog: None) -> None:
    """Two places with one key would share their dates and ids."""
    twice = [PlacedVisual("one", "largest-groups")] * 2
    with pytest.raises(ValueError, match="'one' is on this page twice"):
        page.build(twice)


def test_an_unknown_visual_is_refused(sample: Path) -> None:
    """A typing mistake in a page's list is named at once."""
    with pytest.raises(ValueError, match="no visual 'nothing'"):
        page.build([PlacedVisual("one", "nothing")])


@pytest.mark.parametrize("key", ["", "Ring", "a b", "-a", "a--b", 'a"'])
def test_a_place_key_that_cannot_be_an_id_is_refused(key: str) -> None:
    """Only small letters, digits and single dashes."""
    with pytest.raises(ValueError):
        PlacedVisual(key, "largest-groups")


def test_one_visual_twice_has_different_ids(
    sample: Path, invented_catalog: None
) -> None:
    """Every id on the page is there once, so two copies never clash."""
    built = page.build(
        [PlacedVisual("one", "switched"), PlacedVisual("two", "switched")]
    )
    ids = all_ids(built)
    assert len(ids) == len(set(ids))
    assert len(parts_of(built, html.Section)) == 2


def test_a_visual_that_cannot_be_shown_leaves_no_gap(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The others stay, and the next one gives the page its heading."""
    hidden = dataclasses.replace(
        INVENTED, key="hidden", can_show=lambda connection: False
    )
    monkeypatch.setattr(catalog, "CATALOG", (INVENTED, hidden))
    built = page.build(
        [
            PlacedVisual("one", "hidden"),
            PlacedVisual("two", "largest-groups"),
        ]
    )
    assert len(parts_of(built, html.Section)) == 1
    assert [title.children for title in parts_of(built, html.H1)] == [INVENTED.title]
    assert parts_of(built, html.H2) == []


def test_a_window_is_built_once_and_only_when_its_visual_is_shown(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two copies share one window. A hidden visual, or one without, brings none."""

    def window() -> html.Aside:
        """Build an invented window."""
        return html.Aside("an invented window")

    with_window = dataclasses.replace(INVENTED, key="with-window", window=window)
    hidden = dataclasses.replace(
        with_window, key="hidden", can_show=lambda connection: False
    )
    monkeypatch.setattr(catalog, "CATALOG", (INVENTED, with_window, hidden))

    def windows_with(*visuals: str) -> int:
        """Build a page and count its windows."""
        places = [PlacedVisual(f"p{i}", key) for i, key in enumerate(visuals)]
        return len(parts_of(page.build(places), html.Aside))

    assert windows_with("with-window", INVENTED.key, "with-window") == 1
    assert windows_with(INVENTED.key, "hidden") == 0


def test_a_page_without_visuals_shows_its_own_name(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing to show, or an empty list: the page still has one heading."""
    hidden = dataclasses.replace(INVENTED, can_show=lambda connection: False)
    monkeypatch.setattr(catalog, "CATALOG", (hidden,))
    for placed in ([PlacedVisual("one", "largest-groups")], []):
        built = page.build(placed, "Overview")
        assert [title.children for title in parts_of(built, html.H1)] == ["Overview"]
        assert parts_of(built, html.Section) == []


# --- Who shares a row ------------------------------------------------------------

WIDTHS_OF_LETTER = {"h": HALF_OR_FULL, "f": FULL_ONLY}


@pytest.mark.parametrize(
    ("letters", "expected"),
    [
        ("", ""),
        ("h", "-"),
        ("f", "-"),
        ("hh", "22"),
        ("hhh", "22-"),
        ("hhhh", "2222"),
        ("hfh", "---"),
        ("fhhf", "-22-"),
        ("hfhh", "--22"),
        ("hhhfhh", "22--22"),
    ],
)
def test_two_neighbors_share_a_row_and_a_lone_one_fills_it(
    letters: str, expected: str
) -> None:
    """h: half or full, f: full only. 2: shares its row, -: has it alone."""
    visuals = [
        dataclasses.replace(INVENTED, widths=WIDTHS_OF_LETTER[letter])
        for letter in letters
    ]
    assert page.shares_row([(PlacedVisual("one", v.key), v) for v in visuals]) == [
        mark == "2" for mark in expected
    ]


def halves(built: html.Div) -> list[bool]:
    """Say for each card of a page whether it is marked as half a row."""
    cards = parts_of(built, html.Section)
    return [theme.VISUAL_HALF_CLASS in card.className.split() for card in cards]


def test_a_hidden_neighbor_makes_the_other_one_stretch(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only visuals that are really shown count, on either side of a hidden one."""
    hidden = dataclasses.replace(
        INVENTED, key="hidden", can_show=lambda connection: False
    )
    monkeypatch.setattr(catalog, "CATALOG", (INVENTED, SWITCHED, hidden))
    one, two = PlacedVisual("one", "largest-groups"), PlacedVisual("two", "switched")
    gone = PlacedVisual("gone", "hidden")
    assert halves(page.build([one, two])) == [True, True]
    assert halves(page.build([one, gone])) == [False]
    assert halves(page.build([gone, two])) == [False]
    # With the hidden one between them, the two are neighbors.
    assert halves(page.build([one, gone, two])) == [True, True]


def test_building_a_page_reads_no_visual(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page holds outlines only; the data comes later, one visual at a time."""

    def refuse(*_arguments: object) -> None:
        raise AssertionError("read too early")

    monkeypatch.setattr(
        catalog, "CATALOG", (dataclasses.replace(INVENTED, read=refuse),)
    )
    built = page.build([PlacedVisual("one", "largest-groups")])
    states = [getattr(part, "data-state", None) for part in parts_of(built, html.Div)]
    assert states.count("outline") == 1


def test_every_build_of_a_page_has_its_own_key(
    sample: Path, invented_catalog: None
) -> None:
    """A new key makes the browser build a fresh page, not reuse the one it shows."""
    placed = [PlacedVisual("one", "largest-groups")]

    assert page.build(placed).key != page.build(placed).key


# --- Settings of a place ---------------------------------------------------------


def test_damaged_settings_count_as_the_usual_ones() -> None:
    """The browser may send anything, also something of an older version."""
    usual = PlaceSettings.usual(SWITCHED)
    for damaged in (
        None,
        "text",
        [],
        {},
        {"dates": "someday", "person": "X", "controls": {"level": "c"}},
        {"dates": "custom", "start": "2026-02-31", "end": "2026-03-01"},
        {"dates": "custom", "start": "2026-03-02", "end": "2026-03-01"},
        {"dates": ["this_year"], "person": ["p1"], "controls": {"level": ["a"]}},
        {"dates": "this_year", "controls": "a"},
    ):
        assert PlaceSettings.from_store(SWITCHED, damaged, TWO) == usual, damaged


def test_settings_survive_the_browser() -> None:
    """Written and read back, they are the same."""
    day = datetime.date(2026, 11, 3)
    settings = PlaceSettings("custom", day, TODAY, "p1", {"level": "b"})
    assert PlaceSettings.from_store(SWITCHED, settings.as_store(), TWO) == settings


def test_a_person_is_ignored_where_there_is_no_person_choice() -> None:
    """A visual for everyone is never narrowed by a leftover setting."""
    for_everyone = dataclasses.replace(INVENTED, has_person=False)
    settings = PlaceSettings.from_store(for_everyone, {"person": "p1"}, TWO)
    assert settings.person == queries.EVERYONE


def test_the_refund_choice_reaches_only_a_visual_that_follows_it() -> None:
    """Transfers, for example, are no spending."""
    settings = PlaceSettings.usual(INVENTED)
    other = dataclasses.replace(INVENTED, follows_refunds=False)
    assert settings.filters(INVENTED, TODAY, "on_arrival").refunds == "on_arrival"
    assert settings.filters(other, TODAY, "on_arrival").refunds == "with_purchase"


def change(
    kept: PlaceSettings, dates: str, start: object = None, end: object = None
) -> tuple[PlaceSettings, str]:
    """Change the dates of the invented visual."""
    return page.changed_settings(
        INVENTED, kept, dates, (start, end), {"person": "p1"}, TODAY, TWO
    )


def test_custom_range_starts_with_the_dates_shown_before() -> None:
    """Choosing it changes nothing until a date is changed."""
    settings, message = change(PlaceSettings(dates="last_month"), "custom")
    assert settings.start == datetime.date(2026, 11, 1)
    assert settings.end == datetime.date(2026, 11, 30)
    assert message == ""


def test_from_after_to_keeps_the_last_dates() -> None:
    """The chart stays as it was, and a short message says why."""
    kept, _ = change(PlaceSettings(), "custom", "2026-03-01", "2026-03-31")
    settings, message = change(kept, "custom", "2026-04-01", "2026-03-31")
    assert message == "Start date is after end date."
    assert settings == kept


# --- Switches that one person does not see -----------------------------------------

ONE = of("Kira")
HIDING = dataclasses.replace(
    INVENTED,
    key="hiding",
    controls=(
        Control("plain", "Show", (("a", "A"), ("b", "B")), "a"),
        Control(
            "who",
            "By",
            (("person", "Person"), ("source", "Source")),
            "person",
            can_show=can_compare_people,
            when_hidden="source",
        ),
    ),
)


def switches_of(household: object) -> list[str]:
    """Helper: the keys of the switches that a place shows to these people."""
    built = frame.build_place(PlacedVisual("one", "hiding"), HIDING, household)
    radios = parts_of(built, dbc.RadioItems)
    return [one.id["control"] for one in radios if "control" in one.id]


def test_one_person_sees_no_switch_about_people() -> None:
    """Check: one person sees no switch about people."""
    assert switches_of(ONE) == ["plain"]
    assert switches_of(TWO) == ["person", "plain", "who"]


def test_a_hidden_choice_does_not_count_but_is_kept() -> None:
    """Check: from two people to one and back."""
    kept = PlaceSettings(person="p1", controls={"plain": "b", "who": "person"})
    alone = kept.in_effect(HIDING, ONE)
    assert alone.person == queries.EVERYONE
    assert alone.controls == {"plain": "b", "who": "source"}
    # The kept settings are what they were, so with two people they count again.
    assert kept.in_effect(HIDING, TWO) == kept


def test_changing_the_dates_does_not_write_over_a_hidden_choice() -> None:
    """Check: the page sends only the switches that are on it."""
    kept = PlaceSettings(person="p1", controls={"plain": "a", "who": "person"})
    settings, _ = page.changed_settings(
        HIDING, kept, "last_month", (None, None), {"plain": "b"}, TODAY, ONE
    )
    assert (settings.dates, settings.person) == ("last_month", "p1")
    assert settings.controls == {"plain": "b", "who": "person"}


def test_a_person_who_is_gone_counts_as_everyone() -> None:
    """Check: a kept choice of somebody removed gives no error."""
    kept = PlaceSettings(person="p2", controls={"plain": "a", "who": "person"})
    read = PlaceSettings.from_store(HIDING, kept.as_store(), ONE)
    assert read.person == queries.EVERYONE


def test_a_year_that_is_still_being_typed_is_not_used() -> None:
    """To Python "0202" is a year; the chart must not add up 1,800 years."""
    kept, _ = change(PlaceSettings(), "custom", "2026-03-01", "2026-03-31")
    settings, message = change(kept, "custom", "0202-03-01", "2026-03-31")
    assert (settings, message) == (kept, "")


def test_the_date_button_shows_a_custom_range() -> None:
    """Otherwise it shows the name of the choice."""
    settings, _ = change(PlaceSettings(), "custom", "2026-11-03", "2026-12-12")
    assert frame.dates_label(settings, INVENTED) == "Nov 3 to Dec 12, 2026"
    assert frame.dates_label(PlaceSettings(), INVENTED) == "This year"


# --- What a visual may ask of the frame ----------------------------------------------

SIZE = Control(
    "size",
    "One bar per",
    (("week", "Week"), ("month", "Month")),
    "month",
    is_in_date_menu=True,
    button_word="by",
)
TICKED = Control(
    "long_term",
    "Include savings",
    ((False, "Include savings"), (True, "Include savings")),
    False,
    is_tick_box=True,
)
OWN = dataclasses.replace(
    INVENTED,
    key="own-dates",
    date_choices=("last_12_months", "this_year", "custom"),
    usual_dates="last_12_months",
    controls=(TICKED, SIZE),
)


def test_a_visual_may_bring_its_own_date_choices() -> None:
    """It starts with its own usual dates."""
    usual = PlaceSettings.usual(OWN)

    assert usual.dates == "last_12_months"
    assert usual.date_range(TODAY) == (datetime.date(2026, 1, 1), TODAY)


@pytest.mark.parametrize("dates", ["last_month", "last_7_days", "someday", None])
def test_a_choice_that_is_not_offered_counts_as_the_usual_one(dates: object) -> None:
    """Also a choice another visual has."""
    assert (
        PlaceSettings.from_store(OWN, {"dates": dates}, TWO).dates == "last_12_months"
    )


def test_a_tick_box_survives_the_browser() -> None:
    """True stays True, and only True and False count."""
    settings = PlaceSettings.from_store(OWN, {"controls": {"long_term": True}}, TWO)
    assert settings.controls["long_term"] is True
    assert PlaceSettings.from_store(OWN, settings.as_store(), TWO) == settings

    for damaged in (1, "True", None, [True]):
        kept = {"controls": {"long_term": damaged}}
        assert PlaceSettings.from_store(OWN, kept, TWO).controls["long_term"] is False


def test_a_switch_in_the_date_menu_stands_there_and_on_the_button() -> None:
    """The button says "Last 12 months, by month"."""
    usual = PlaceSettings.usual(OWN)
    assert frame.dates_label(usual, OWN) == "Last 12 months, by month"

    weeks = dataclasses.replace(usual, controls={"long_term": False, "size": "week"})
    assert frame.dates_label(weeks, OWN) == "Last 12 months, by week"

    menu = frame.date_menu("one", OWN)
    ids = all_ids(menu)
    assert any('"size"' in one for one in ids)
    assert not any('"long_term"' in one for one in ids)


def test_a_custom_range_on_the_button_also_says_the_step() -> None:
    """The dates, then the step."""
    settings = PlaceSettings.from_store(
        OWN,
        {"dates": "custom", "start": "2026-11-03", "end": "2026-12-12"},
        TWO,
    )
    assert frame.dates_label(settings, OWN) == "Nov 3 to Dec 12, 2026, by month"


def test_the_tick_box_and_switches_stand_above_the_chart() -> None:
    """Everything but the switch of the date menu is in the row of tools."""
    place = frame.build_place(PlacedVisual("one", OWN.key), OWN, TWO)
    boxes = parts_of(place, dbc.Checkbox)

    assert [box.id["control"] for box in boxes] == ["long_term"]
    assert boxes[0].value is False


@pytest.mark.parametrize(
    "change_to",
    [
        {"usual_dates": "last_month"},
        {"date_choices": ("someday",), "usual_dates": "someday"},
        {"date_choices": ()},
    ],
)
def test_a_wrong_list_of_dates_is_refused(change_to: dict) -> None:
    """A mistake in a visual's description shows when the app starts."""
    with pytest.raises(ValueError, match="dates"):
        dataclasses.replace(OWN, **change_to)


@pytest.mark.parametrize(
    "arguments",
    [
        {"is_tick_box": True},
        {"is_tick_box": True, "is_in_date_menu": True},
        {"button_word": "by"},
    ],
)
def test_a_wrong_switch_is_refused(arguments: dict) -> None:
    """A tick box holds False and True; only a switch in the menu names the button."""
    with pytest.raises(ValueError):
        Control("x", "X", (("a", "A"),), "a", **arguments)


def test_every_older_visual_still_has_its_four_date_choices() -> None:
    """Check: every older visual still has its four date choices."""
    # The Map has its own year menu, and the two month charts
    # bring their own choices.
    newer = {"account-totals", "income-by-month", "who-paid", "map-places"}
    # The four of Investments offer "Everything".
    newer |= {placed.visual for placed in INVESTMENT_VISUALS}
    older = [one for one in catalog.CATALOG if one.key not in newer]

    for visual in older:
        assert visual.date_choices == date_choices.DATE_CHOICES
        assert PlaceSettings.usual(visual).dates == "this_year"
        assert frame.dates_label(PlaceSettings.usual(visual), visual) == "This year"


def test_only_a_visual_that_asks_for_it_offers_everything() -> None:
    """No visual of Overview does. The button and the dates fit the choice."""
    shown_on_overview = {placed.visual for placed in OVERVIEW_VISUALS}
    for key in shown_on_overview:
        assert date_choices.EVERYTHING not in catalog.find(key).date_choices

    offering = dataclasses.replace(
        INVENTED,
        usual_dates=date_choices.EVERYTHING,
        date_choices=(date_choices.EVERYTHING, date_choices.CUSTOM),
    )
    settings = PlaceSettings.usual(offering)
    assert frame.dates_label(settings, offering) == "Everything"
    assert settings.date_range(TODAY) == (datetime.date(1990, 1, 1), TODAY)


# --- Drawing ---------------------------------------------------------------------


def draw(visual: Visual, settings: PlaceSettings | None = None) -> html.Div:
    """Draw a visual at a place called "one"."""
    chosen = settings or PlaceSettings.usual(visual)
    return page.draw_visual(visual, "one", chosen, "with_purchase")


def test_the_invented_visual_draws(sample: Path) -> None:
    """Three groups, each with the part it stands for."""
    drawn = draw(INVENTED)
    buttons = parts_of(drawn, html.Button)
    assert getattr(drawn, "data-state") == "drawn"
    assert len(buttons) == 3
    part = json.loads(getattr(buttons[0], "data-part"))
    assert part["kind"] == "spending" and part["category_group"]


def test_places_have_their_own_settings(sample: Path) -> None:
    """One copy shows one person, the other everyone."""
    everyone = str(draw(INVENTED))
    one_person = str(draw(INVENTED, PlaceSettings(person="p2")))
    assert everyone != one_person
    assert str(draw(INVENTED)) == everyone


@pytest.mark.parametrize(
    "checked", [INVENTED, *catalog.CATALOG], ids=lambda visual: visual.key
)
def test_drawing_never_opens_the_database(
    checked: Visual, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only `read` may. Here the opener fails as soon as reading is over."""

    def draw_without_database(rows: list, context: object) -> object:
        def refuse() -> None:
            raise AssertionError("draw opened the database")

        monkeypatch.setattr(database, "open_connection", refuse)
        return checked.draw(rows, context)

    # The colors of the groups are read before drawing starts, by the page.
    visual = dataclasses.replace(checked, draw=draw_without_database)
    assert getattr(draw(visual), "data-state") == "drawn"


def test_an_error_stays_in_its_place_and_names_no_data(
    sample: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The page says it could not be shown; the log names only the error's kind."""

    def fail(*_arguments: object) -> None:
        raise KeyError("SECRET SHOP 12.34")

    for broken in (
        dataclasses.replace(INVENTED, key="broken-read", read=fail),
        dataclasses.replace(INVENTED, key="broken-draw", draw=fail),
    ):
        drawn = draw(broken)
        assert getattr(drawn, "data-state") == "failed"
        assert frame.FAILED_TEXT in str(drawn)
        assert "SECRET" not in str(drawn)
    assert "KeyError" in caplog.text
    assert "SECRET" not in caplog.text
    assert getattr(draw(INVENTED), "data-state") == "drawn"


def test_nothing_to_draw_shows_the_quiet_sentence(sample: Path) -> None:
    """A range long before the first row."""
    day = datetime.date(2001, 1, 1)
    drawn = draw(INVENTED, PlaceSettings("custom", day, day))
    assert getattr(drawn, "data-state") == "empty"
    assert INVENTED.empty_text in str(drawn)


def test_a_switch_with_an_impossible_start_is_refused() -> None:
    """A mistake in a visual's description is found when the module loads."""
    with pytest.raises(ValueError):
        Control("level", "Show", (("a", "A"),), "z")
    with pytest.raises(ValueError):
        dataclasses.replace(
            INVENTED, controls=(Control("person", "Who", (("a", "A"),), "a"),)
        )
    with pytest.raises(ValueError):
        dataclasses.replace(INVENTED, widths="huge")


def test_the_guide_shows_the_code_that_runs() -> None:
    """The example in docs/ADDING_A_VISUAL.md is `invented_visual.py`, to the letter."""
    example = Path(invented_visual.__file__)
    guide = example.parent.parent / "docs" / "ADDING_A_VISUAL.md"
    code = guide.read_text().split("```python\n")[1].split("```")[0]
    assert code == example.read_text()


# --- A row of its own and focus ------------------------------------------------------


def places_of(letters: str) -> list[tuple[PlacedVisual, Visual]]:
    """h: half or full, f: full only, o: half or full with a row of its own."""
    places = []
    for number, letter in enumerate(letters):
        placed = PlacedVisual(f"p{number}", INVENTED.key, own_row=letter == "o")
        widths = FULL_ONLY if letter == "f" else HALF_OR_FULL
        places.append((placed, dataclasses.replace(INVENTED, widths=widths)))
    return places


@pytest.mark.parametrize(
    ("letters", "expected"),
    [
        ("o", "-"),
        ("ohh", "-22"),
        ("hho", "22-"),
        ("hohh", "--22"),
        ("hoh", "---"),
        ("ooh", "---"),
        ("hhohh", "22-22"),
    ],
)
def test_a_place_with_its_own_row_is_never_half_of_a_pair(
    letters: str, expected: str
) -> None:
    """Check: a place with its own row is never half of a pair."""
    assert page.shares_row(places_of(letters)) == [mark == "2" for mark in expected]


def test_no_list_leaves_a_half_alone() -> None:
    """Check: the general rule, over every list of up to six places."""
    for length in range(1, 7):
        for letters in itertools.product("hfo", repeat=length):
            shares = page.shares_row(places_of("".join(letters)))
            # Halves come in neighbors: every run of them has an even length, and
            # no place with a row of its own or full only is among them.
            for letter, is_half in zip(letters, shares, strict=True):
                assert not (is_half and letter != "h")
            runs = "".join("2" if one else "-" for one in shares).split("-")
            assert all(len(run) % 2 == 0 for run in runs)


FOCUSING = dataclasses.replace(
    INVENTED, key="focusing", can_focus=("category_group", "category")
)
FOOD = {"kind": "spending", "category_group": "Food"}


@pytest.mark.parametrize(
    "data",
    [
        None,
        "Food",
        [],
        {"kind": "income"},
        {"kind": "spending"},
        {"kind": "spending", "month": "2026-03"},
        {"kind": "spending", "counted_person": "p1"},
        {"kind": "spending", "category_group": 3},
    ],
)
def test_damaged_focus_counts_as_none(data: object) -> None:
    """Check: what the browser sends is checked."""
    assert page.focus_from_store(FOCUSING, data, TWO) is None


def test_the_focus_is_the_part_without_anything_else() -> None:
    """Check: the month and person of the clicked part are dropped."""
    data = {**FOOD, "category": "rent", "month": "2026-03", "person": "p1"}
    focus = page.focus_from_store(FOCUSING, data, TWO)
    assert focus == queries.ChartTarget(
        "spending", category_group="Food", category="rent"
    )


def test_a_visual_that_cannot_focus_never_does() -> None:
    """Check: a visual that cannot focus never does."""
    assert page.focus_from_store(INVENTED, FOOD, TWO) is None


def test_a_place_says_what_it_can_focus_on_and_holds_the_focus() -> None:
    """Check: the browser script reads the note and writes the Store."""
    built = frame.build_place(PlacedVisual("one", "focusing"), FOCUSING, TWO)
    assert json.loads(getattr(built, "data-can-focus")) == [
        "category_group",
        "category",
    ]
    assert any(frame.FOCUS_TYPE in one for one in all_ids(built))


def test_the_focus_reaches_read_and_draw(sample: Path) -> None:
    """Check: one result per focus, and the usual one is kept apart."""
    seen = []

    def read(source: object, *_others: object) -> object:
        return source.focus

    def draw_focus(data: object, context: object) -> html.Div:
        seen.append((data, context.focus))
        return html.Div()

    visual = dataclasses.replace(FOCUSING, key="seeing", read=read, draw=draw_focus)
    food = queries.ChartTarget("spending", category_group="Food")
    settings = PlaceSettings.usual(visual)
    for focus in (None, food, None):
        page.draw_visual(visual, "one", settings, "with_purchase", focus)

    assert seen == [(None, None), (food, food), (None, None)]


def test_a_place_whose_turn_has_not_come_waits_for_the_focus(
    invented_catalog: None,
) -> None:
    """Check: a focus draws nothing before the loading script has asked."""
    with pytest.raises(PreventUpdate):
        page.draw_place(None, None, "with_purchase", FOOD, "largest-groups")


def test_a_focused_result_is_read_again_after_the_data_changes(sample: Path) -> None:
    """What is kept for a focus is dropped like any other answer."""
    reads = []

    def read(source: object, *_others: object) -> object:
        reads.append(source.focus)
        return source.focus

    visual = dataclasses.replace(FOCUSING, key="counting", read=read)
    food = queries.ChartTarget("spending", category_group="Food")
    settings = PlaceSettings.usual(visual)
    page.draw_visual(visual, "one", settings, "with_purchase", food)
    page.draw_visual(visual, "one", settings, "with_purchase", food)
    assert reads == [food]

    with database.open_connection() as connection:
        records.add_transaction(
            connection, 1, datetime.date(2001, 1, 1), -100, "USD", "SAMPLE"
        )
    page.draw_visual(visual, "one", settings, "with_purchase", food)
    assert reads == [food, food]
