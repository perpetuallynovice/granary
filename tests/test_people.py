"""Tests for `finance/people.py`: who the household is."""

import datetime
import sqlite3

import household
import other_households
import pytest
from conftest import copy_of

from finance import people, places, records


def test_a_new_database_has_one_person_called_me(
    new_app_template: sqlite3.Connection,
) -> None:
    """Check: a new database has one person called "Me"."""
    found = people.read_household(new_app_template)
    assert found.people == (people.Person("p1", "Me", "green"),)
    assert found.everyone_id == "p1"
    assert found.shared_id is None
    assert found.owner_ids == ("p1",)


@pytest.fixture
def empty(new_app_template: sqlite3.Connection, tmp_path) -> sqlite3.Connection:
    """A database without accounts, for a household of the test's own."""
    opened = copy_of(new_app_template, tmp_path / "people.db")
    yield opened
    opened.close()


def test_two_people(empty: sqlite3.Connection) -> None:
    """Check: everything a household of two answers."""
    two = household.start_people(empty)
    assert people.read_household(empty) == two
    assert two.person_ids == ("p1", "p2")
    assert two.everyone_id == two.shared_id == "p1+p2"
    assert two.owner_ids == ("p1", "p2", "p1+p2")
    assert two.members_of("p1+p2") == ("p1", "p2")
    assert two.members_of("p2") == ("p2",)
    assert two.is_person("p1") and not two.is_person("p1+p2")
    assert two.name_of("p1+p2") == "Kira and Lennox"
    assert [two.color_family_of(one) for one in two.owner_ids] == [
        "green",
        "pink",
        people.SHARED_FAMILY,
    ]


def test_three_people(empty: sqlite3.Connection) -> None:
    """Check: the set of everybody holds all three, in their order."""
    three = household.start_people(empty, household.THREE_IDS)
    assert three.everyone_id == "p1+p2+p3"
    assert three.name_of("p1+p2+p3") == "Kira, Lennox and Tarek"


def test_people_get_an_id_when_none_is_given(empty: sqlite3.Connection) -> None:
    """Check: p1, p2 and so on."""
    found = people.start_household(
        empty, [people.Newcomer("Ana", "green"), people.Newcomer("Ben", "pink")]
    )
    assert found.person_ids == ("p1", "p2")
    assert found.everyone_id == "p1+p2"


def test_what_no_set_has_is_not_known() -> None:
    """Check: anything the browser may send is answered, not raised."""
    for strange in ("X", "", "q", "p2+p1", None, 3, ["p1"], {"p1": 1}, "p1" * 9999):
        assert not household.TWO.knows(strange)
        assert not household.TWO.is_person(strange)
    assert household.TWO.name_of("somebody") == "somebody"


def test_people_in_common() -> None:
    """Check: a pair among three shares a person only with its members."""
    three = household.THREE
    assert three.have_someone_in_common("p1+p2", "p2+p3")
    assert three.have_someone_in_common("p1", "p1+p2+p3")
    assert not three.have_someone_in_common("p3", "p1+p2")
    assert not three.have_someone_in_common("p1", "p2")


def test_the_order_is_people_first_then_larger_sets() -> None:
    """Check: `place_of` as a sort key, an unknown set last."""
    mixed = ["zz", "p1+p2+p3", "p3", "p2+p3", "p1+p2", "p2", "p1"]
    in_order = ["p1", "p2", "p3", "p1+p2", "p1+p2+p3", "p2+p3", "zz"]
    assert sorted(mixed, key=household.THREE.place_of) == in_order


def test_a_household_cannot_be_changed_by_accident() -> None:
    """Check: the sets are read-only, like the rest of it."""
    with pytest.raises(TypeError):
        household.TWO.members["X"] = ("X",)


# --- Storing -------------------------------------------------------------------


REFUSED = [
    [],
    [people.Newcomer("", "green")],
    [people.Newcomer("   ", "green")],
    [people.Newcomer("Ana", "green"), people.Newcomer("ana", "pink")],
    [people.Newcomer("Änne", "green"), people.Newcomer("änne", "pink")],
    [people.Newcomer("Ana", "purple")],
    [people.Newcomer("Ana", people.SHARED_FAMILY)],
    [people.Newcomer("Ana", "green", "a+b")],
    [people.Newcomer("Ana", "green", "")],
    [people.Newcomer("Ana", "green", "x"), people.Newcomer("Ben", "pink", "x")],
]


@pytest.mark.parametrize("newcomers", REFUSED)
def test_a_household_that_makes_no_sense_is_refused(
    empty: sqlite3.Connection, newcomers: list[people.Newcomer]
) -> None:
    """Check: nothing is stored then."""
    before = people.read_household(empty)
    with pytest.raises(people.PeopleError):
        people.start_household(empty, newcomers)
    assert people.read_household(empty) == before


def _add_account(connection: sqlite3.Connection) -> None:
    records.add_account(connection, "Any", "Bank", "p1", "USD")


def _add_stay(connection: sqlite3.Connection) -> None:
    place = places.add_place(connection, "Somewhere", 10.0, 20.0)
    places.add_stay(connection, place, "p1", datetime.date(2026, 1, 1))


def _add_flight(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'A', 1, 1), ('BBB', 'B', 2, 2)"
    )
    connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " travelers) VALUES ('AAA', 'BBB', 'one_way', '2026-01-01', 'p1')"
    )


@pytest.mark.parametrize("add", [_add_account, _add_stay, _add_flight])
def test_a_household_with_something_in_it_cannot_start_again(
    empty: sqlite3.Connection, add
) -> None:
    """Check: what "shared" means for old rows would be unclear."""
    before = household.start_people(empty)
    add(empty)
    with pytest.raises(people.PeopleError):
        household.start_people(empty, household.THREE_IDS)
    assert people.read_household(empty) == before


def test_a_person_can_be_renamed(empty: sqlite3.Connection) -> None:
    """Check: spaces around the name go; the id and the sets stay."""
    household.start_people(empty)
    people.rename_person(empty, "p1", "  Ana  Maria ")
    found = people.read_household(empty)
    assert found.name_of("p1+p2") == "Ana Maria and Lennox"
    # The same name in other letters is no clash with oneself.
    people.rename_person(empty, "p1", "ANA MARIA")
    assert people.read_household(empty).name_of("p1") == "ANA MARIA"


@pytest.mark.parametrize(
    ("person_id", "name"),
    [("p1", ""), ("p1", " \t"), ("p1", "lennox"), ("X", "Ana"), ("p1+p2", "Ana")],
)
def test_a_wrong_name_is_refused(
    empty: sqlite3.Connection, person_id: str, name: str
) -> None:
    """Check: an empty or used name, and somebody who does not exist."""
    before = household.start_people(empty)
    with pytest.raises(people.PeopleError):
        people.rename_person(empty, person_id, name)
    assert people.read_household(empty) == before


# --- Is there anybody to compare? -------------------------------------------------


@pytest.mark.parametrize(
    ("size", "wanted"),
    [("new", False), ("one", False), ("two", True), ("three", True), ("eight", True)],
)
def test_people_are_compared_from_two_on(
    size: str, wanted: bool, empty: sqlite3.Connection
) -> None:
    """Check: in the household of two, one person has moved out."""
    other_households.HOUSEHOLDS[size](empty)
    found = people.read_household(empty)
    assert people.can_compare_people(found) is wanted


@pytest.mark.parametrize("size", ["one", "two", "three", "eight"])
def test_only_somebody_who_lives_alone_is_filled_in(
    size: str, empty: sqlite3.Connection
) -> None:
    """Check: with more people an empty choice stays empty."""
    other_households.HOUSEHOLDS[size](empty)
    found = people.read_household(empty)
    first = found.person_ids[0]
    filled = people.people_or_only_one(found, [])
    assert filled == ((first,) if size == "one" else ())
    assert people.people_or_only_one(found, [first]) == (first,)
    # Somebody who does not exist is passed on, so that saving refuses it.
    assert people.people_or_only_one(found, ["nobody"]) == ("nobody",)


# --- What the database refuses ---------------------------------------------------


PERSON_COLUMNS = (
    ("accounts", "owner"),
    ("overrides", "paid_by"),
    ("overrides", "funded_by"),
    ("stays", "person"),
    ("flights", "travelers"),
)


@pytest.fixture
def sample(sample_template: sqlite3.Connection, tmp_path) -> sqlite3.Connection:
    """The sample household of two, with rows in every table that names people."""
    opened = copy_of(sample_template, tmp_path / "sample.db")
    yield opened
    opened.close()


@pytest.mark.parametrize(("table", "column"), PERSON_COLUMNS)
def test_an_unknown_set_is_refused(
    sample: sqlite3.Connection, table: str, column: str
) -> None:
    """Check: in all five columns."""
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        sample.execute(f"UPDATE {table} SET {column} = 'X'")


REFUSED_CHANGES = [
    "DELETE FROM person_set_members WHERE set_id = 'p1+p2' AND person_id = 'p2'",
    "UPDATE person_set_members SET person_id = 'p2' WHERE set_id = 'p1'",
    "UPDATE person_set_members SET set_id = 'p1' WHERE set_id = 'p2'",
    "INSERT INTO person_set_members (set_id, person_id) VALUES ('p1', 'p2')",
    "UPDATE people SET person_id = 'X' WHERE person_id = 'p1'",
    "DELETE FROM people WHERE person_id = 'p1'",
    "DELETE FROM person_sets WHERE set_id = 'p1+p2'",
    "UPDATE people SET name = 'kira' WHERE person_id = 'p2'",
    "UPDATE people SET name = '  ' WHERE person_id = 'p2'",
    "INSERT INTO people VALUES ('a+b', 'Ana', 'green', 3)",
]


@pytest.mark.parametrize("sql", REFUSED_CHANGES)
def test_people_in_use_are_protected(sample: sqlite3.Connection, sql: str) -> None:
    """Check: Ids and members stay; nobody in use can be deleted."""
    with pytest.raises(sqlite3.IntegrityError):
        sample.execute(sql)


def test_a_new_person_gets_a_set_of_their_own(
    sample: sqlite3.Connection,
) -> None:
    """Check: the database does it, and a set nobody uses can still change."""
    sample.execute("INSERT INTO people VALUES ('p3', 'Ana', 'green', 3)")
    assert people.read_household(sample).members_of("p3") == ("p3",)
    sample.execute("DELETE FROM person_set_members WHERE set_id = 'p3'")
