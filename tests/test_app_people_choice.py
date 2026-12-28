"""Tests for choosing people for a stay and a flight: a menu, or tick boxes.

The callbacks are called directly, as Dash would. All names and places are invented.
"""

import datetime
import sys

import dash
import pytest
from household import NAMES, of

from app.components import flights_view, locations_view, people_choice
from app.components.filter_bar import default_settings
from app.database import open_connection
from finance import flights, people, places

SETTINGS = default_settings([2026], datetime.date(2026, 3, 6))
EIGHT_IDS = tuple("ABCDEFGH")
EIGHT = people.Household(
    tuple(people.Person(one, f"Name{one}", "grey") for one in EIGHT_IDS),
    {one: (one,) for one in EIGHT_IDS},
)


@pytest.fixture
def page(data_page: object) -> object:
    """The Places & flights page module, on its own database with two people."""
    return sys.modules[dash.page_registry["pages.locations"]["module"]]


@pytest.fixture
def three(page: object) -> object:
    """The same page with a third person, who joined later: Tarek (p3)."""
    change(people.add_person, NAMES[2], "lime")
    return page


# --- Helpers ---------------------------------------------------------------------


def change(function: object, *arguments: object) -> object:
    """Helper: call a function of `finance/`, as another window would."""
    with open_connection() as connection:
        return function(connection, *arguments)


def stored(sql: str) -> list[tuple]:
    """Helper: rows of the page's database."""
    with open_connection() as connection:
        return [tuple(row) for row in connection.execute(sql)]


def edited(row: dict, column: str, value: object) -> list[dict]:
    """Helper: what the grid sends after one cell was changed."""
    return [{"colId": column, "value": value, "data": {**row, column: value}}]


def sets() -> list[str]:
    """Helper: the ids of all stored sets of people."""
    return sorted(set_id for (set_id,) in stored("SELECT set_id FROM person_sets"))


def walk(component: object) -> list:
    """Helper: a component, or a list of them, and everything inside."""
    if isinstance(component, list | tuple):
        return [part for one in component for part in walk(one)]
    children = getattr(component, "children", None)
    return [component] if children is None else [component, *walk(children)]


def with_id(component: object, wanted: str) -> object | None:
    """Helper: the part with this id, or None."""
    found = [part for part in walk(component) if getattr(part, "id", None) == wanted]
    return found[0] if found else None


def add_place() -> None:
    """Helper: one place and two airports."""
    change(places.add_place, "Porto", 41.1, -8.6)
    change(flights.save_airport, "AAA", "Testville", 1.0, 2.0)
    change(flights.save_airport, "BBB", "Sampleton", 3.0, 4.0)


def add_stay(page: object, who: object, start: str = "2026-03-06") -> tuple:
    """Helper: press Add stay."""
    return page.add_stay_from_form(1, "Porto", who, start, None)


def add_flight(page: object, who: object) -> tuple:
    """Helper: press Add flight, with two airports that are stored."""
    nothing = (None, None, None)
    return page.add_flight_from_form(
        1,
        *("AAA", *nothing),
        *("BBB", *nothing),
        flights.ONE_WAY,
        "2026-03-06",
        None,
        who,
        None,
        None,
        SETTINGS,
    )


# --- The menu and the boxes ------------------------------------------------------


@pytest.mark.parametrize(("size", "boxes"), [(1, False), (2, False), (3, True)])
def test_boxes_come_with_the_third_person(size: int, boxes: bool) -> None:
    """Check: boxes come with the third person."""
    household = of(*NAMES[:size])
    choice = people_choice.build("who", household, [], household.starting_ids)
    assert people.can_tick_people(household) is boxes
    assert type(choice).__name__ == ("Checklist" if boxes else "Select")


def test_eight_people_have_a_box_each_in_their_order() -> None:
    """Check: eight people have a box each in their order."""
    choice = people_choice.build("who", EIGHT, [], ("C", "A"))
    assert [one["value"] for one in choice.options] == list(EIGHT_IDS)
    assert [one["label"] for one in choice.options][:2] == ["NameA", "NameB"]
    assert choice.value == ["A", "C"]


def test_either_answer_becomes_people() -> None:
    """Check: a menu gives the id of a set, the boxes give people."""
    two = of(*NAMES[:2])
    assert people_choice.chosen_people(two, "p1+p2") == ["p1", "p2"]
    assert people_choice.chosen_people(two, "p2") == ["p2"]
    assert people_choice.chosen_people(EIGHT, ["H", "A"]) == ["H", "A"]
    assert people_choice.chosen_people(two, "nobody") == ["nobody"]
    for nothing in (None, "", []):
        assert people_choice.chosen_people(two, nothing) == []


# --- What a new stay and flight start with ---------------------------------------


def start_of(page: object, component_id: str) -> object:
    """Helper: what a control of the freshly opened page holds."""
    return with_id(page.layout(), component_id).value


@pytest.mark.parametrize("left", [None, "p1", "p2"])
def test_with_two_people_the_menu_starts_on_whoever_is_there(
    page: object, left: str | None
) -> None:
    """Check: both, and who has left, can still be chosen and saved."""
    add_place()
    if left:
        change(people.mark_moved_out, left)
    expected = {None: "p1+p2", "p1": "p2", "p2": "p1"}[left]
    for component_id in (locations_view.STAY_PERSON_ID, "flight-travelers"):
        menu = with_id(page.layout(), component_id)
        assert menu.value == expected
        assert {one["value"] for one in menu.options} == {"p1", "p2", "p1+p2"}
    for who in ("p1", "p2", "p1+p2"):
        add_stay(page, who)
        add_flight(page, who)
    assert [one for (one,) in stored("SELECT person FROM stays")] == [
        "p1",
        "p2",
        "p1+p2",
    ]
    assert stored("SELECT travelers FROM flights") == [("p1",), ("p2",), ("p1+p2",)]


@pytest.mark.parametrize(
    ("left", "ticked"),
    [([], ["p1", "p2", "p3"]), (["p1"], ["p2", "p3"]), (["p1", "p2"], ["p3"])],
)
def test_with_three_people_who_has_left_starts_with_an_empty_box(
    three: object, left: list[str], ticked: list[str]
) -> None:
    """Check: the empty box can be ticked and saved."""
    add_place()
    for person_id in left:
        change(people.mark_moved_out, person_id)
    for component_id in (locations_view.STAY_PERSON_ID, "flight-travelers"):
        boxes = with_id(three.layout(), component_id)
        assert sorted(boxes.value) == ticked
        assert len(boxes.options) == 3
    everybody = ["p3", "p1", "p2"]
    add_stay(three, everybody)
    add_flight(three, everybody)
    household = change(people.read_household)
    assert stored("SELECT person FROM stays") == [(household.everyone_id,)]
    assert stored("SELECT travelers FROM flights") == [(household.everyone_id,)]


def test_plain_grey_counts_as_being_here(three: object) -> None:
    """Check: only the mark matters, not the color."""
    change(people.choose_color, "p1", "grey")
    assert start_of(three, "flight-travelers") == ["p1", "p2", "p3"]


# --- Adding ----------------------------------------------------------------------


def test_some_of_three_people_get_a_set_with_their_stay(three: object) -> None:
    """Check: the set is made only when the stay is stored."""
    add_place()
    before = sets()
    message, *_rest = add_stay(three, ["p2", "p3"], start="not a day")
    assert message.color == "danger"
    assert sets() == before
    message, *_rest = add_stay(three, ["p2", "p3"])
    assert message.children == locations_view.STAY_ADDED_MESSAGE
    assert stored("SELECT person FROM stays") == [("p2+p3",)]
    assert sets() == sorted([*before, "p2+p3"])


@pytest.mark.parametrize("who", [None, []])
def test_nobody_ticked_is_refused(three: object, who: object) -> None:
    """Check: the sentence of the boxes."""
    add_place()
    stay_message, *_rest = add_stay(three, who)
    flight_message, _rows = add_flight(three, who)
    assert stay_message.children == "Tick at least one person."
    assert flight_message.children == "Tick at least one person."
    assert stored("SELECT * FROM stays") == stored("SELECT * FROM flights") == []


def test_an_unknown_person_is_refused(three: object) -> None:
    """Check: somebody who was removed in another window. Nothing is left behind."""
    add_place()
    before = sets()
    assert add_stay(three, ["p1", "p9"])[0].color == "danger"
    assert add_flight(three, ["p1", "p9"])[0].color == "danger"
    assert sets() == before
    assert stored("SELECT * FROM stays") == stored("SELECT * FROM flights") == []


def test_the_overlap_warning_stays(three: object) -> None:
    """Check: it is given for a new set too, and the stay is saved."""
    add_place()
    add_stay(three, ["p2"])
    message, *_rest = add_stay(three, ["p2", "p3"])
    assert "overlaps" in message.children
    assert len(stored("SELECT * FROM stays")) == 2


# --- Changing the people of a row ------------------------------------------------


def test_with_two_people_the_table_keeps_its_menu(page: object) -> None:
    """Check: as today, and no place for boxes."""
    layout = page.layout()
    assert with_id(layout, locations_view.STAY_PEOPLE.area_id) is None
    assert with_id(layout, flights_view.FLIGHT_PEOPLE.area_id) is None
    two = change(people.read_household)
    columns = locations_view.stays_grid_columns([], two)
    assert columns[1]["cellEditor"] == "agSelectCellEditor"


def test_with_three_people_the_cell_is_not_edited(three: object) -> None:
    """Check: it shows the names, also of a set that is only just made."""
    add_place()
    add_stay(three, ["p2", "p3"])
    household = change(people.read_household)
    for column in (
        locations_view.stays_grid_columns([], household)[1],
        flights_view.flights_grid_columns(household)[5],
    ):
        assert "editable" not in column
    [row] = with_id(three.layout(), locations_view.STAYS_GRID_ID).rowData
    assert row["person_names"] == "Lennox and Tarek"


def test_the_boxes_of_a_selected_stay_change_only_its_people(three: object) -> None:
    """Check: the boxes of a selected stay change only its people."""
    add_place()
    add_stay(three, ["p1", "p2"])
    [before] = stored("SELECT stay_id, place_id, start_date, end_date FROM stays")
    boxes = three.show_stay_people([{"stay_id": before[0]}])
    assert "Who was there" in walk(boxes)
    assert with_id(boxes, "stay-people-choice").value == ["p1", "p2"]
    assert with_id(boxes, "stay-people-row").value == str(before[0])

    message, _p, _pc, rows, *_rest = three.save_stay_people(
        1, str(before[0]), ["p3", "p1"]
    )
    assert message.children == "People saved."
    assert rows[0]["person_names"] == "Kira and Tarek"
    assert stored("SELECT person FROM stays") == [("p1+p3",)]
    after = stored("SELECT stay_id, place_id, start_date, end_date FROM stays")
    assert after == [before]


def test_the_boxes_of_a_selected_flight_change_only_its_people(three: object) -> None:
    """Check: the boxes of a selected flight change only its people."""
    add_place()
    add_flight(three, ["p1"])
    other = "SELECT flight_id, origin_code, destination_code, kind, depart_date"
    [before] = stored(f"{other} FROM flights")
    boxes = three.show_flight_people([{"flight_id": before[0]}])
    assert with_id(boxes, "flight-people-choice").value == ["p1"]
    message, rows = three.save_flight_people(1, str(before[0]), ["p2", "p3"], SETTINGS)
    assert message.children == "People saved."
    assert rows[0]["travelers_label"] == "Lennox and Tarek"
    assert stored("SELECT travelers FROM flights") == [("p2+p3",)]
    assert stored(f"{other} FROM flights") == [before]


def test_without_a_selected_row_there_are_no_boxes(three: object) -> None:
    """Check: also for a row that was deleted in another window."""
    for rows in (None, []):
        assert three.show_stay_people(rows) == []
        assert three.show_flight_people(rows) == []
    assert three.show_stay_people([{"stay_id": 99}]) == []
    assert three.show_flight_people([{"flight_id": 99}]) == []


def test_a_refused_change_of_people_keeps_the_row(three: object) -> None:
    """Check: nobody, an unknown person, a row that is gone."""
    add_place()
    add_stay(three, ["p1"])
    add_flight(three, ["p1"])
    before = sets()
    for row_id, ticked in (("1", []), ("1", ["p1", "p9"]), ("99", ["p2", "p3"])):
        assert three.save_stay_people(1, row_id, ticked)[0].color == "danger"
        refused, _rows = three.save_flight_people(1, row_id, ticked, SETTINGS)
        assert refused.color == "danger"
    assert sets() == before
    assert stored("SELECT person FROM stays") == [("p1",)]
    assert stored("SELECT travelers FROM flights") == [("p1",)]


def test_a_save_button_that_is_only_drawn_does_nothing(three: object) -> None:
    """Check: Dash calls a callback also when its button appears."""
    assert three.save_stay_people(None, "1", ["p1"])[0] is dash.no_update
    nothing = (dash.no_update, dash.no_update)
    assert three.save_flight_people(None, "1", ["p1"], SETTINGS) == nothing


def test_editing_another_cell_keeps_the_people(three: object) -> None:
    """Check: some of three people stay, whoever has left since."""
    add_place()
    add_stay(three, ["p2", "p3"])
    add_flight(three, ["p2", "p3"])
    change(people.mark_moved_out, "p2")
    [stay] = with_id(three.layout(), locations_view.STAYS_GRID_ID).rowData
    three.save_stay_edit(edited(stay, "end_date", "2026-03-09"))
    [flight] = three.fill_flights_grid(SETTINGS)
    message, _rows = three.save_flight_edit(
        edited(flight, "depart_date", "2026-03-07"), SETTINGS
    )
    assert message == ""
    assert stored("SELECT person, end_date FROM stays") == [("p2+p3", "2026-03-09")]
    flown = stored("SELECT travelers, depart_date FROM flights")
    assert flown == [("p2+p3", "2026-03-07")]


def test_two_people_still_change_who_flew_in_the_table(page: object) -> None:
    """Check: the menu in the cell, as today; an unknown word is refused."""
    add_place()
    add_flight(page, "p1+p2")
    [row] = page.fill_flights_grid(SETTINGS)
    page.save_flight_edit(edited(row, "travelers_label", "Just Kira"), SETTINGS)
    assert stored("SELECT travelers FROM flights") == [("p1",)]
    message, _rows = page.save_flight_edit(
        edited(row, "travelers_label", "Just Nobody"), SETTINGS
    )
    assert message.children == ("Choose who flew: both, just Kira, or just Lennox.")


def test_an_old_page_does_not_undo_who_it_was(page: object) -> None:
    """Check: another window changed the people since the page was drawn."""
    add_place()
    add_stay(page, "p1")
    add_flight(page, "p1")
    [stay] = with_id(page.layout(), locations_view.STAYS_GRID_ID).rowData
    [flight] = page.fill_flights_grid(SETTINGS)
    change(places.change_stay_people, stay["stay_id"], ["p1", "p2"])
    change(flights.change_travelers, flight["flight_id"], ["p1", "p2"])
    page.save_stay_edit(edited(stay, "end_date", "2026-03-09"))
    page.save_flight_edit(edited(flight, "depart_date", "2026-03-07"), SETTINGS)
    assert stored("SELECT person, end_date FROM stays") == [("p1+p2", "2026-03-09")]
    assert stored("SELECT travelers FROM flights") == [("p1+p2",)]


def test_the_menu_of_an_old_page_still_saves(page: object) -> None:
    """Check: somebody joined meanwhile; the choice is saved, or refused aloud."""
    add_place()
    add_flight(page, "p1")
    [row] = page.fill_flights_grid(SETTINGS)
    change(people.add_person, NAMES[2], "lime")
    changed = edited(row, "travelers_label", "Just Lennox")
    assert page.save_flight_edit(changed, SETTINGS)[0] == ""
    assert stored("SELECT travelers FROM flights") == [("p2",)]
    # "Both" no longer means anybody.
    message, _rows = page.save_flight_edit(
        edited(row, "travelers_label", "Both"), SETTINGS
    )
    assert message.children == "Tick at least one person."
    assert stored("SELECT travelers FROM flights") == [("p2",)]


def test_the_boxes_go_away_with_their_row(three: object) -> None:
    """Check: the grid still names a deleted row as selected, but it is not there."""
    add_place()
    add_stay(three, ["p2", "p3"])
    add_flight(three, ["p2", "p3"])
    [stay] = with_id(three.layout(), locations_view.STAYS_GRID_ID).rowData
    [flight] = three.fill_flights_grid(SETTINGS)
    assert three.show_stay_people([stay]) != []
    assert three.show_flight_people([flight]) != []
    change(places.delete_stay, stay["stay_id"])
    change(flights.delete_flight, flight["flight_id"])
    assert three.show_stay_people([stay]) == []
    assert three.show_flight_people([flight]) == []
    assert three.drop_stay_people([], [stay]) == []
    assert three.drop_flight_people([], [flight]) == []
    # Ticks that are not saved yet survive when another cell of the row is saved.
    assert three.drop_stay_people([stay], [stay]) is dash.no_update
    assert three.drop_flight_people([flight], [flight]) is dash.no_update


def test_the_stays_table_saves_who_it_was_with_two_people(page: object) -> None:
    """Check: the menu in the cell, under the column's own name."""
    add_place()
    add_stay(page, "p1+p2")
    grid = with_id(page.layout(), locations_view.STAYS_GRID_ID)
    fields = [column["field"] for column in grid.columnDefs]
    assert locations_view.STAY_PEOPLE_FIELD in fields
    page.save_stay_edit(edited(grid.rowData[0], "person", "p2"))
    assert stored("SELECT person FROM stays") == [("p2",)]
