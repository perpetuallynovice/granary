"""Tests for changing the people: add, rename, order, color, moved out, remove.

Two kinds of tests:

- the rules, on a small household of the test's own;
- the figures: every figure of an invented household is asked for before and after a
  change, and none may differ. `whole_answers.py` builds the households.

Colors and names here are invented. "Ana" to "Ida" are nobody.
"""

import datetime
import json
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import household
import pytest
import whole_answers
from conftest import copy_of

from finance import db, flights, people, places, records

DAY = datetime.date(2026, 1, 1)
# The tables a change on the People card may write to: the people, their sets,
# and who everybody was from which transaction on.
PEOPLE_TABLES = ("people", "person_sets", "person_set_members", "everybody_since")
MORE_NAMES = ("Ana", "Ben", "Cem", "Dora", "Emil", "Fay", "Gus", "Ida")


@pytest.fixture
def empty(new_app_template: sqlite3.Connection, tmp_path: Path) -> Iterator:
    """A database without accounts, for a household of the test's own."""
    opened = copy_of(new_app_template, tmp_path / "people.db")
    yield opened
    opened.close()


@pytest.fixture
def two(empty: sqlite3.Connection) -> sqlite3.Connection:
    """Two people: green Kira and pink Lennox."""
    household.start_people(empty)
    return empty


@pytest.fixture
def three(two: sqlite3.Connection) -> sqlite3.Connection:
    """A third one too, who is indigo and has the id p3."""
    people.add_person(two, "Cem", "indigo")
    return two


def dump(connection: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Helper: every row of every table, in a fixed order."""
    names = connection.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"
    ).fetchall()
    found = {}
    for (name,) in names:
        # A table's name cannot be a `?`. These come from the database itself.
        rows = connection.execute("SELECT * FROM " + name).fetchall()
        found[name] = sorted((tuple(row) for row in rows), key=repr)
    return found


def colors(connection: sqlite3.Connection) -> dict[str, str]:
    """Helper: person id -> color family."""
    found = people.read_household(connection).people
    return {person.person_id: person.color_family for person in found}


def add_account(connection: sqlite3.Connection, owner: str = "p3") -> None:
    """Helper: an account of somebody."""
    records.add_account(connection, f"Of {owner}", "Bank", owner, "USD")


def add_stay(connection: sqlite3.Connection, who: str = "p3") -> None:
    """Helper: a stay of somebody."""
    place = places.add_place(connection, f"Place of {who}", 10.0, 20.0)
    places.add_stay(connection, place, who, DAY)


def add_flight(connection: sqlite3.Connection, who: str = "p3") -> None:
    """Helper: a flight of somebody."""
    flights.save_airport(connection, "AKL", "Auckland", -37.0, 174.8)
    flights.save_airport(connection, "LIS", "Lisbon", 38.8, -9.1)
    flights.add_flight(connection, "AKL", "LIS", "one_way", DAY, None, who)


def add_correction(connection: sqlite3.Connection, field: str, who: str) -> None:
    """Helper: a row of the first person that somebody paid for or funded."""
    records.add_account(connection, "Checking", "Bank", "p1", "USD")
    row = records.add_transaction(connection, 1, DAY, -100, "USD", "SHOP")
    records.save_correction(connection, row, None, field, who)


def add_paid_by(connection: sqlite3.Connection, who: str = "p3") -> None:
    """Helper: a row that somebody paid."""
    add_correction(connection, "paid_by", who)


def add_funded_by(connection: sqlite3.Connection, who: str = "p3") -> None:
    """Helper: a row that somebody funded."""
    add_correction(connection, "funded_by", who)


BELONGINGS = [add_account, add_stay, add_flight, add_paid_by, add_funded_by]


# --- Adding ----------------------------------------------------------------------


def test_somebody_is_added_last_with_a_set_of_everybody(two) -> None:
    """Check: the set of the first two stays."""
    added = people.add_person(two, "  Cem  Can ", "indigo")

    found = people.read_household(two)
    assert added == people.Added("p3", None)
    assert found.person_ids == ("p1", "p2", "p3")
    assert found.people[-1] == people.Person("p3", "Cem Can", "indigo")
    assert found.members_of("p1+p2") == ("p1", "p2")
    assert found.everyone_id == "p1+p2+p3"
    assert len(found.members) == 5


def test_a_new_id_is_above_all_others(empty) -> None:
    """Check: the numbers go on after the highest, also when one in between is free."""
    people.add_person(empty, "Ana", "indigo")
    people.add_person(empty, "Ben", "lilac")
    people.remove_person(empty, "p2")
    assert people.add_person(empty, "Cem", "lime").person_id == "p4"


def test_the_ids_of_an_upgraded_household_go_on_with_its_size(two) -> None:
    """Check: two old codes count as two people, so the next one is p3."""
    assert people.add_person(two, "Cem", "grey").person_id == "p3"
    assert people.add_person(two, "Dora", "grey").person_id == "p4"


@pytest.mark.parametrize(
    ("name", "color"),
    [
        ("", "indigo"),
        (" \n ", "indigo"),
        ("lennox", "indigo"),
        ("x" * 61, "indigo"),
        ("Cem", "purple"),
        ("Cem", people.SHARED_FAMILY),
        ("Cem", people.MOVED_OUT_FAMILY),
        ("Cem", None),
    ],
)
def test_a_wrong_newcomer_is_refused(two, name: str, color: str | None) -> None:
    """Check: nothing is stored."""
    before = dump(two)
    with pytest.raises(people.PeopleError):
        people.add_person(two, name, color)
    assert dump(two) == before


@pytest.mark.parametrize("name", ["x" * 60, "<b>Cem</b>", "C\"e'm", "Cem 🌿"])
def test_unusual_names_are_kept_as_typed(two, name: str) -> None:
    """Check: 60 letters, a tag, quotes and a picture sign."""
    people.add_person(two, name, "indigo")
    assert people.read_household(two).name_of("p3") == name


def test_a_change_writes_only_to_the_tables_of_people(two) -> None:
    """Check: for every change there is."""
    for owner in ("p1", "p2", "p1+p2"):
        add_account(two, owner)
    before = dump(two)
    people.add_person(two, "Cem", "pink")
    people.rename_person(two, "p1", "Ana")
    people.move_person(two, "p3", -1)
    people.choose_color(two, "p1", "coral")
    people.mark_moved_out(two, "p2")
    people.add_person(two, "Dora", "lime")
    people.remove_person(two, "p3")
    after = dump(two)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == set(PEOPLE_TABLES)


# --- Sets of people --------------------------------------------------------------


def test_a_set_is_made_once_and_found_by_its_members(three) -> None:
    """Check: whatever the order they are named in; the id is in the fixed order."""
    with db.write_transaction(three):
        first = people.ensure_set(three, ["p3", "p1"])
        again = people.ensure_set(three, ["p1", "p3", "p1"])
    assert first == again == "p1+p3"
    assert people.read_household(three).members_of("p1+p3") == ("p1", "p3")


def test_one_person_and_everybody_have_a_set_already(three) -> None:
    """Check: nothing is written then."""
    before = dump(three)
    with db.write_transaction(three):
        assert people.ensure_set(three, ["p3"]) == "p3"
        assert people.ensure_set(three, ["p2", "p3", "p1"]) == "p1+p2+p3"
    assert dump(three) == before


@pytest.mark.parametrize("who", [[], ["X"], ["p1", "X"], ["p1+p2"], [None]])
def test_nobody_and_strangers_have_no_set(three, who: list) -> None:
    """Check: also the id of a larger set is not a person."""
    before = dump(three)
    with pytest.raises(people.PeopleError), db.write_transaction(three):
        people.ensure_set(three, who)
    assert dump(three) == before


def test_the_set_is_not_kept_when_the_callers_change_fails(three) -> None:
    """Check: completely or not at all."""
    before = dump(three)
    with pytest.raises(sqlite3.IntegrityError), db.write_transaction(three):
        owner = people.ensure_set(three, ["p2", "p3"])
        three.execute(
            "INSERT INTO accounts (name, bank, owner, currency)"
            " VALUES ('', 'Bank', ?, 'USD')",
            (owner,),
        )
    assert dump(three) == before


def test_the_fixed_order_does_not_follow_the_shown_one(empty) -> None:
    """Check: shorter ids first, then by letters, so p10 comes after p9."""
    for number in range(10):
        people.add_person(empty, f"Person {number}", "grey")
    people.move_person(empty, "p11", -1)
    people.move_person(empty, "p2", -1)
    found = people.read_household(empty)
    everybody = found.everyone_id
    assert found.members_of(everybody)[:2] == ("p2", "p1")
    in_order = tuple(f"p{number}" for number in range(1, 12))
    assert found.members_in_fixed_order(everybody) == in_order
    assert everybody == "+".join(in_order)


def test_names_of_people_without_a_set(three) -> None:
    """Check: one phrase, in the shown order."""
    found = people.read_household(three)
    assert found.names_of(["p3", "p1"]) == "Kira and Cem"
    assert found.names_of(["p3"]) == "Cem"
    assert found.names_of(["p3", "p1", "p2"]) == "Kira, Lennox and Cem"


# --- What belongs to somebody -----------------------------------------------------


def test_what_belongs_to_somebody_is_counted_with_others_too(three) -> None:
    """Check: the numbers in the sentence."""
    assert not people.read_belongings(three, "p3")
    for who in ("p3", "p1+p2+p3", "p1+p2"):
        add_account(three, who)
        add_stay(three, who)
        add_flight(three, who)
    # Both fields of one row name the person, and it is still one row.
    add_correction(three, "paid_by", "p3")
    records.save_correction(three, 1, None, "funded_by", "p3")

    assert people.read_belongings(three, "p3") == people.Belongings(2, 2, 2, 1)
    # Lennox is in the last two of each.
    assert people.read_belongings(three, "p2") == people.Belongings(2, 2, 2, 0)


def test_what_exactly_these_people_share(three) -> None:
    """Check: only things of just those two, not of all three or of one."""
    for who in ("p1", "p1+p2", "p1+p2+p3"):
        add_account(three, who)
        add_stay(three, who)
    shared = people.read_shared_by(three, ["p2", "p1"])
    assert shared == people.Belongings(1, 1, 0, 0)
    assert not people.read_shared_by(three, ["p1", "p3"])


# --- Colors ----------------------------------------------------------------------


def of(*families: str) -> people.Household:
    """Helper: a household of p1, p2 and so on with these colors."""
    persons = tuple(
        people.Person(f"p{number}", MORE_NAMES[number - 1], family)
        for number, family in enumerate(families, start=1)
    )
    return people.Household(
        persons, {one.person_id: (one.person_id,) for one in persons}
    )


def test_the_first_free_color_is_suggested() -> None:
    """Check: the whole order, then grey."""
    found = []
    while len(found) < 9:
        found.append(people.free_color(of(*found)))
    wanted = ["indigo", "lilac", "lime", "coral", "aqua", "green", "pink"]
    assert found == [*wanted, "grey", "grey"]


@pytest.mark.parametrize(
    ("families", "taker", "wanted", "moved"),
    [
        # Two people swap.
        (("green", "pink"), "p1", "pink", ("p2", "green")),
        # Somebody new takes one: the other gets the first free one.
        (("green", "pink"), None, "pink", ("p2", "indigo")),
        (("green", "pink", "indigo"), None, "pink", ("p2", "lilac")),
        # The taker is grey, so the other is grey afterwards.
        (("green", "pink", "grey"), "p3", "pink", ("p2", "grey")),
        # The taker has moved out: the mark is never passed on.
        (("green", "pink", "moved_out"), "p3", "pink", ("p2", "indigo")),
        # Nothing is free.
        (tuple(people.SUGGESTED_COLORS), None, "pink", ("p7", "grey")),
        # Free colors, grey and one's own change nobody else.
        (("green", "pink"), "p1", "lime", None),
        (("green", "pink"), None, "lime", None),
        (("green", "grey"), "p1", "grey", None),
        (("green", "grey"), None, "grey", None),
        (("green", "pink"), "p1", "green", None),
        # Somebody who has moved out does not hold grey.
        (("green", "moved_out"), "p1", "grey", None),
    ],
)
def test_who_gets_another_color(
    families: tuple[str, ...], taker: str | None, wanted: str, moved: tuple | None
) -> None:
    """Check: before anything is saved."""
    expected = people.ColorMove(*moved) if moved else None
    assert people.color_after(of(*families), taker, wanted) == expected


def test_saving_does_what_the_sentence_said(two) -> None:
    """Check: adding and choosing use the same rule."""
    added = people.add_person(two, "Cem", "pink")
    assert added == people.Added("p3", people.ColorMove("p2", "indigo"))
    assert colors(two) == {"p1": "green", "p2": "indigo", "p3": "pink"}

    assert people.choose_color(two, "p1", "pink") == people.ColorMove("p3", "green")
    assert colors(two) == {"p1": "pink", "p2": "indigo", "p3": "green"}

    assert people.choose_color(two, "p1", "grey") is None
    assert people.choose_color(two, "p2", "grey") is None
    assert colors(two) == {"p1": "grey", "p2": "grey", "p3": "green"}


@pytest.mark.parametrize(
    ("person", "color"),
    [
        ("p1", "purple"),
        ("p1", "moved_out"),
        ("p1", "shared"),
        ("X", "lime"),
        ("p1+p2", "lime"),
    ],
)
def test_a_wrong_color_or_person_is_refused(two, person: str, color: str) -> None:
    """Check: a wrong color or person is refused."""
    before = dump(two)
    with pytest.raises(people.PeopleError):
        people.choose_color(two, person, color)
    assert dump(two) == before


# --- Names and order ---------------------------------------------------------------


def test_a_long_name_is_refused_for_somebody_who_is_there(two) -> None:
    """Check: a long name is refused for somebody who is there."""
    people.rename_person(two, "p1", "x" * 60)
    with pytest.raises(people.PeopleError):
        people.rename_person(two, "p1", "x" * 61)
    assert people.read_household(two).name_of("p1") == "x" * 60


def test_a_name_and_a_color_are_saved_together_or_not_at_all(two) -> None:
    """Check: the form of a person."""
    before = dump(two)
    for name, color in (("Ana", "purple"), ("Lennox", "lime"), ("", None)):
        with pytest.raises(people.PeopleError):
            people.save_person(two, "p1", name, color)
    assert dump(two) == before

    move = people.save_person(two, "p1", "Ana", "pink")
    assert move == people.ColorMove("p2", "green")
    assert people.read_household(two).name_of("p1") == "Ana"
    assert colors(two) == {"p1": "pink", "p2": "green"}
    # Without a color the mark of somebody who has moved out stays.
    people.mark_moved_out(two, "p1")
    assert people.save_person(two, "p1", "Anna", None) is None
    assert colors(two)["p1"] == people.MOVED_OUT_FAMILY


def test_people_move_up_and_down(three) -> None:
    """Check: nothing happens at the ends."""
    steps = [
        ("p3", -1, ("p1", "p3", "p2")),
        ("p3", -1, ("p3", "p1", "p2")),
        ("p3", -1, ("p3", "p1", "p2")),
        ("p1", 1, ("p3", "p2", "p1")),
        ("p1", 1, ("p3", "p2", "p1")),
    ]
    for person, step, wanted in steps:
        people.move_person(three, person, step)
        assert people.read_household(three).person_ids == wanted
    assert people.read_household(three).everyone_id == "p1+p2+p3"


def test_only_somebody_who_is_there_moves(two) -> None:
    """Check: only somebody who is there moves."""
    with pytest.raises(people.PeopleError):
        people.move_person(two, "X", 1)
    with pytest.raises(ValueError):
        people.move_person(two, "p1", 2)


# --- Moved out -------------------------------------------------------------------


def test_moving_out_frees_the_color_and_goes_to_the_end(three) -> None:
    """Check: moving out frees the color and goes to the end."""
    people.mark_moved_out(three, "p2")
    found = people.read_household(three)
    assert found.person_ids == ("p1", "p3", "p2")
    assert found.has_moved_out("p2") and not found.has_moved_out("p1")
    assert found.starting_ids == ("p1", "p3")
    assert found.name_of("p2") == "Lennox"
    # Pink can be taken now, and nobody changes for it.
    assert people.color_after(found, "p1", "pink") is None


def test_any_color_undoes_it_and_a_name_does_not(three) -> None:
    """Check: grey is a color like any other here."""
    people.mark_moved_out(three, "p2")
    people.rename_person(three, "p2", "Mira")
    assert people.read_household(three).has_moved_out("p2")
    people.choose_color(three, "p2", "grey")
    found = people.read_household(three)
    assert not found.has_moved_out("p2")
    assert found.person_ids == ("p1", "p3", "p2")
    assert found.starting_ids == ("p1", "p3", "p2")


def test_somebody_new_comes_after_who_has_moved_out(three) -> None:
    """Check: the edge case, and that Up works then."""
    people.mark_moved_out(three, "p2")
    people.add_person(three, "Dora", "lime")
    assert people.read_household(three).person_ids == ("p1", "p3", "p2", "p4")
    people.move_person(three, "p4", -1)
    assert people.read_household(three).person_ids == ("p1", "p3", "p4", "p2")


def test_two_people_moved_out_stand_in_the_order_they_left(three) -> None:
    """Check: that somebody marked is not marked again."""
    people.mark_moved_out(three, "p3")
    people.mark_moved_out(three, "p1")
    assert people.read_household(three).person_ids == ("p2", "p3", "p1")
    with pytest.raises(people.PeopleError):
        people.mark_moved_out(three, "p3")
    assert people.read_household(three).person_ids == ("p2", "p3", "p1")


def test_the_last_one_can_neither_be_marked_nor_removed(three) -> None:
    """Check: also when both windows were opened before."""
    people.mark_moved_out(three, "p1")
    people.mark_moved_out(three, "p2")
    before = dump(three)
    assert not people.read_household(three).may_leave("p3")
    for change in (people.mark_moved_out, people.remove_person):
        with pytest.raises(people.PeopleError):
            change(three, "p3")
    assert dump(three) == before
    # Somebody who has moved out may be removed.
    assert people.read_household(three).may_leave("p1")
    people.remove_person(three, "p1")
    assert people.read_household(three).person_ids == ("p3", "p2")


# --- Removing --------------------------------------------------------------------


@pytest.mark.parametrize("who", ["p3", "p2+p3"])
@pytest.mark.parametrize("add", BELONGINGS)
def test_somebody_with_something_cannot_be_removed(
    three, add: Callable, who: str
) -> None:
    """Check: alone and with others, for each thing that can be somebody's."""
    with db.write_transaction(three):
        people.ensure_set(three, who.split("+"))
    add_name = add.__name__
    if "+" in who and add_name in ("add_paid_by", "add_funded_by"):
        # No screen gives a row to several people, but old rows may hold it.
        add(three, "p2")
        field = add_name.removeprefix("add_")
        columns = {
            "paid_by": "UPDATE overrides SET paid_by = ?",
            "funded_by": "UPDATE overrides SET funded_by = ?",
        }
        three.execute(columns[field], (who,))
    else:
        add(three, who)
    before = dump(three)

    assert people.read_belongings(three, "p3")
    with pytest.raises(people.PeopleError):
        people.remove_person(three, "p3")
    assert dump(three) == before


def test_the_only_person_and_a_stranger_cannot_be_removed(empty) -> None:
    """Check: the only person and a stranger cannot be removed."""
    for person in ("p1", "X"):
        with pytest.raises(people.PeopleError):
            people.remove_person(empty, person)
    assert people.read_household(empty).person_ids == ("p1",)


@pytest.mark.parametrize("color", ["indigo", "grey"])
def test_adding_and_removing_leaves_every_table_as_it_was(two, color: str) -> None:
    """Check: adding and removing leaves every table as it was."""
    add_account(two, "p1+p2")
    before = dump(two)
    people.add_person(two, "Cem", color)
    people.remove_person(two, "p3")
    assert dump(two) == before


def test_after_a_taken_color_only_that_color_differs(two) -> None:
    """Check: after a taken color only that color differs."""
    before = dump(two)
    people.add_person(two, "Cem", "pink")
    people.remove_person(two, "p3")
    after = dump(two)
    assert colors(two) == {"p1": "green", "p2": "indigo"}
    assert {name for name in after if after[name] != before[name]} == {"people"}


def test_everybody_exists_when_somebody_from_the_middle_goes(three) -> None:
    """Check: the edge case. The first and the last shared nothing yet."""
    people.remove_person(three, "p2")
    found = people.read_household(three)
    assert found.person_ids == ("p1", "p3")
    assert found.everyone_id == found.shared_id == "p1+p3"
    assert set(found.members) == {"p1", "p3", "p1+p3"}


# --- Figures ---------------------------------------------------------------------

# All rows once. Euros too for the household with odd cents.
PERIODS = ("all dates",)
CURRENCIES = {"odd flight": ("USD", "EUR")}


def figures_of(connection: sqlite3.Connection, name: str) -> dict[str, object]:
    """Helper: every figure for the people who were there from the start."""
    ids = household.THREE_IDS if name == "three" else household.IDS
    found = whole_answers.collect_figures(
        connection, ids, PERIODS, CURRENCIES.get(name, ("USD",))
    )
    return {key: whole_answers.plain(value) for key, value in found.items()}


@pytest.fixture(scope="module")
def patch() -> Iterator[pytest.MonkeyPatch]:
    """A `monkeypatch` that lasts for this whole file."""
    with pytest.MonkeyPatch.context() as context:
        yield context


@pytest.fixture(scope="module")
def kept(tmp_path_factory: pytest.TempPathFactory, patch: pytest.MonkeyPatch) -> dict:
    """The households and their figures before a change, each made once when needed."""
    folder, made = tmp_path_factory.mktemp("figures"), {}
    whole_answers.fix_date_of_figures(patch)

    def get(name: str) -> tuple[sqlite3.Connection, dict[str, object]]:
        if name not in made:
            path = folder / f"{name}.db"
            connection = whole_answers.HOUSEHOLDS[name](path)
            made[name] = (connection, figures_of(connection, name))
        return made[name]

    yield get
    for connection, _figures in made.values():
        connection.close()


def without_order(value: object) -> object:
    """Helper: sort every list, because a change of the order may reorder lists."""
    if isinstance(value, dict):
        return {key: without_order(one) for key, one in value.items()}
    if isinstance(value, list):
        return sorted((without_order(one) for one in value), key=json.dumps)
    return value


def is_nothing(value: object) -> bool:
    """Helper: whether an answer about somebody holds no amount and no row."""
    if isinstance(value, dict):
        return all(is_nothing(one) for one in value.values())
    if isinstance(value, list):
        return all(is_nothing(one) for one in value)
    return value in (0, None, "")


def without_newcomers(value: object, ids: set[str]) -> object:
    """Helper: take the lines about somebody new out, after checking they are empty."""
    if isinstance(value, list):
        kept = []
        for one in value:
            if isinstance(one, dict) and one.get("person") in ids:
                words = ("person", "currency")
                assert is_nothing([one[key] for key in one if key not in words])
                continue
            # A plain list of who there is, such as the payers of a chart.
            if isinstance(one, str) and one in ids:
                continue
            kept.append(without_newcomers(one, ids))
        return kept
    if not isinstance(value, dict):
        return value
    assert all(is_nothing(value[key]) for key in ids & value.keys())
    return {
        key: without_newcomers(one, ids) for key, one in value.items() if key not in ids
    }


def compare(before: dict[str, object], after: dict[str, object]) -> list[str]:
    """Helper: the names of the figures that differ."""
    assert set(before) == set(after)
    assert len(before) > 200
    return [
        name
        for name in before
        if without_order(before[name]) != without_order(after[name])
    ]


def join(connection: sqlite3.Connection) -> None:
    """Change: one person joins, with a color that somebody has."""
    people.add_person(connection, "Ana", "pink")


def join_six(connection: sqlite3.Connection) -> None:
    """Change: six people join, one after the other."""
    for name in MORE_NAMES[:6]:
        color = people.free_color(people.read_household(connection))
        people.add_person(connection, name, color)


def reorder(connection: sqlite3.Connection) -> None:
    """Change: the last person becomes the first, and the first has another name."""
    ids = people.read_household(connection).person_ids
    for _place in ids:
        people.move_person(connection, ids[-1], -1)
    people.rename_person(connection, ids[0], "Zoe")
    assert people.read_household(connection).person_ids[0] == ids[-1]


def recolor(connection: sqlite3.Connection) -> None:
    """Change: two people swap colors, and one becomes grey."""
    people.choose_color(connection, "p1", "pink")
    people.choose_color(connection, "p2", "grey")


def move_out(connection: sqlite3.Connection) -> None:
    """Change: the first person moves out, so the order changes too."""
    people.mark_moved_out(connection, "p1")


def move_out_and_back(connection: sqlite3.Connection) -> None:
    """Change: the first person moves out, and that is undone."""
    people.mark_moved_out(connection, "p1")
    people.choose_color(connection, "p1", "green")


@pytest.mark.parametrize(
    ("name", "change"),
    [
        pytest.param(name, change, marks=pytest.mark.xdist_group(f"figures {name}"))
        for name, changes in {
            "sample": (join, recolor),
            "odd flight": (join, reorder, move_out),
            "three": (join, join_six, reorder, recolor, move_out, move_out_and_back),
        }.items()
        for change in changes
    ],
)
def test_no_figure_changes(
    kept: Callable, tmp_path: Path, name: str, change: Callable
) -> None:
    """Check: nobody's cents move, odd ones included."""
    original, before = kept(name)
    connection = copy_of(original, tmp_path / "changed.db")
    old_ids = set(people.read_household(connection).person_ids)
    old_names = {one.name for one in people.read_household(connection).people}
    try:
        change(connection)
        after = figures_of(connection, name)
        found = people.read_household(connection)
    finally:
        connection.close()
    new_ids = set(found.person_ids) - old_ids
    assert (len(new_ids) > 0) == change.__name__.startswith("join")
    assert old_names <= {one.name for one in found.people} | {"Kira"}
    after = {key: without_newcomers(value, new_ids) for key, value in after.items()}
    assert compare(before, after) == []


@pytest.mark.xdist_group("figures odd flight")
def test_the_comparison_notices_one_cent(kept: Callable, tmp_path: Path) -> None:
    """A comparison that finds nothing must be able to find something."""
    original, before = kept("odd flight")
    connection = copy_of(original, tmp_path / "changed.db")
    connection.execute(
        "UPDATE flights SET manual_cost_cents = 10002 WHERE manual_cost_cents = 10001"
    )
    after = figures_of(connection, "odd flight")
    connection.close()
    assert compare(before, after)


# --- What the old Terminal command could do ---------------------------------------


def test_two_people_can_swap_their_names(two) -> None:
    """Check: two may not have one name even for a moment, so this needs a step more."""
    people.rename_people(two, {"p1": "Lennox", "p2": "Kira"})
    household = people.read_household(two)
    assert (household.name_of("p1"), household.name_of("p2")) == ("Lennox", "Kira")
    # One wrong name, and no name is stored.
    with pytest.raises(people.PeopleError):
        people.rename_people(two, {"p1": "Ana", "p2": " "})
    assert people.read_household(two) == household


def test_somebody_can_join_one_person_who_has_an_account(empty) -> None:
    """Check: the old command refused this. The account stays with its owner."""
    [first] = people.read_household(empty).person_ids
    records.add_account(empty, "Card", "Bank", first, "USD")
    people.add_person(empty, "Tarek", "lime")
    assert len(people.read_household(empty).person_ids) == 2
    assert [row["owner"] for row in empty.execute("SELECT owner FROM accounts")] == [
        first
    ]
