"""Tests for who "everybody" was, and from which cost on.

Most costs are for everybody. When somebody joins or moves out, old costs stay for those
who were there. The table `everybody_since` remembers it.

All people, shops and amounts here are invented.
"""

import datetime
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import household
import pytest
import whole_answers
from conftest import copy_of

from finance import db, deleted, people, records, splits

DAY = datetime.date(2026, 5, 4)
LINES_SQL = "SELECT first_transaction_id, set_id FROM everybody_since ORDER BY 1"


def lines(connection: sqlite3.Connection) -> list[tuple[int, str]]:
    """Helper: the table as it is stored."""
    return [tuple(row) for row in connection.execute(LINES_SQL)]


def for_whom_each(connection: sqlite3.Connection) -> dict[int, str]:
    """Helper: whom each row counts for, as the view says it."""
    rows = connection.execute(
        "SELECT transaction_id, for_people FROM v_effective_transactions"
        " WHERE split_id IS NULL"
    )
    return {row["transaction_id"]: row["for_people"] for row in rows}


def everything_in(connection: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Helper: every row of every table."""
    names = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall()
    # A table's name cannot be a `?`. These come from the database itself.
    return {
        name: [tuple(row) for row in connection.execute(f'SELECT * FROM "{name}"')]
        for (name,) in names
    }


def buy(connection: sqlite3.Connection, cents: int = -1001) -> int:
    """Helper: a purchase on the first account."""
    return records.add_transaction(connection, 1, DAY, cents, "USD", "SAMPLE GROCER")


def test_a_new_database_starts_with_its_one_person(
    new_app_template: sqlite3.Connection,
) -> None:
    """Check: the edge case. Nobody typed a name yet."""
    assert lines(new_app_template) == [(1, "p1")]


def test_the_set_of_everybody_cannot_change(connection: sqlite3.Connection) -> None:
    """Check: of the people, for the three new places too."""
    records.add_account(connection, "Checking", "Bank", "p1", "USD")
    assert lines(connection) == [(1, "p1+p2")]
    delete = "DELETE FROM person_set_members WHERE set_id = ?"
    with pytest.raises(sqlite3.IntegrityError, match="set in use"):
        connection.execute(delete, ("p1+p2",))

    row = buy(connection)
    connection.execute("INSERT INTO people VALUES ('p3', 'Tarek', 'lime', 3)")
    pair = household.add_set(connection, "p1", "p3")
    connection.execute(
        "INSERT INTO overrides (transaction_id, for_people) VALUES (?, ?)", (row, pair)
    )
    with pytest.raises(sqlite3.IntegrityError, match="set in use"):
        connection.execute(delete, (pair,))


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO everybody_since VALUES (0, 'p1')",
        "INSERT INTO everybody_since VALUES (5, 'nobody')",
        "INSERT INTO everybody_since VALUES (5, NULL)",
        "INSERT INTO carried_since VALUES (1, '2026-13-01')",
        "INSERT INTO carried_since VALUES (1, 'soon')",
        "INSERT INTO carried_since VALUES (1, NULL)",
        "INSERT INTO carried_since VALUES (2, '2026-01-01')",
        "INSERT INTO overrides (transaction_id, for_people) VALUES (1, 'nobody')",
    ],
)
def test_the_database_refuses_what_cannot_be(
    connection: sqlite3.Connection, add_txn: object, statement: str
) -> None:
    """Check: one starting day, a real one, and sets that exist."""
    assert add_txn(-500) == 1
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(statement)


# --- Somebody joins or leaves -----------------------------------------------------


@pytest.fixture
def home(connection: sqlite3.Connection) -> sqlite3.Connection:
    """Two people, a checking account, and one purchase."""
    records.add_account(connection, "Checking", "Bank", "p1", "USD")
    assert buy(connection) == 1
    return connection


def test_who_joins_has_no_part_of_the_old_costs(home: sqlite3.Connection) -> None:
    """Check: who joins has no part of the old costs."""
    people.add_person(home, "Cem", "lime")
    second = buy(home)
    assert lines(home) == [(1, "p1+p2"), (2, "p1+p2+p3")]
    assert for_whom_each(home) == {1: "p1+p2", second: "p1+p2+p3"}


def test_moving_out_and_back_changes_only_later_costs(home: sqlite3.Connection) -> None:
    """Check: the mark, and then any color or a whole form that is saved."""
    people.mark_moved_out(home, "p2")
    second = buy(home)
    people.choose_color(home, "p2", "grey")
    third = buy(home)
    people.mark_moved_out(home, "p2")
    fourth = buy(home)
    # A name alone does not take the mark away, so it starts nothing.
    people.save_person(home, "p2", "Mira", None)
    assert lines(home)[-1] == (fourth, "p1")
    people.save_person(home, "p2", "Mira", "pink")
    fifth = buy(home)
    wanted = {1: "p1+p2", second: "p1", third: "p1+p2", fourth: "p1", fifth: "p1+p2"}
    assert for_whom_each(home) == wanted


def test_other_changes_of_a_person_start_nothing(home: sqlite3.Connection) -> None:
    """Check: a name, the order and a color say nothing about who is there."""
    people.rename_person(home, "p1", "Ana")
    people.move_person(home, "p2", -1)
    people.choose_color(home, "p1", "pink")
    assert lines(home) == [(1, "p1+p2")]


def test_two_changes_without_a_cost_in_between(home: sqlite3.Connection) -> None:
    """Check: one line for one number, and none that repeats the line before it."""
    people.add_person(home, "Cem", "lime")
    people.add_person(home, "Dora", "coral")
    assert lines(home) == [(1, "p1+p2"), (2, "p1+p2+p3+p4")]
    people.mark_moved_out(home, "p4")
    people.mark_moved_out(home, "p3")
    assert lines(home) == [(1, "p1+p2")]


def test_somebody_added_by_mistake_leaves_no_trace(home: sqlite3.Connection) -> None:
    """Check: without costs in between and with two of them."""
    people.add_person(home, "Cem", "lime")
    assert people.remove_person(home, "p3") == 0
    assert lines(home) == [(1, "p1+p2")]

    people.add_person(home, "Cem", "lime")
    buy(home)
    records.add_transaction(home, 1, DAY, 5000, "USD", "SAMPLE PAY")
    last = buy(home)
    deleted.delete(home, [buy(home)])
    assert for_whom_each(home)[last] == "p1+p2+p3"
    # Two purchases; pay is no cost, and the deleted purchase counts nowhere.
    assert people.remove_person(home, "p3") == 2
    assert lines(home) == [(1, "p1+p2")]
    assert set(for_whom_each(home).values()) == {"p1+p2"}


def test_somebody_from_the_middle_is_taken_out_of_every_line(
    home: sqlite3.Connection,
) -> None:
    """Check: the edge case. The others share a set that did not exist before."""
    people.add_person(home, "Cem", "lime")
    second = buy(home)
    people.add_person(home, "Dora", "coral")
    third = buy(home)
    people.remove_person(home, "p3")
    assert lines(home) == [(1, "p1+p2"), (third, "p1+p2+p4")]
    assert for_whom_each(home) == {1: "p1+p2", second: "p1+p2", third: "p1+p2+p4"}


def test_a_line_of_somebody_alone_goes_with_them(
    empty_home: sqlite3.Connection,
) -> None:
    """Check: the only one who was there is removed, once somebody else is."""
    people.add_person(empty_home, "Cem", "lime")
    people.mark_moved_out(empty_home, "p1")
    people.remove_person(empty_home, "p1")
    assert lines(empty_home) == [(1, "p2")]


@pytest.fixture
def empty_home(
    new_app_template: sqlite3.Connection, tmp_path: Path
) -> Iterator[sqlite3.Connection]:
    """A brand-new database with one person."""
    opened = copy_of(new_app_template, tmp_path / "new.db")
    yield opened
    opened.close()


def test_a_new_household_starts_again(empty_home: sqlite3.Connection) -> None:
    """Check: the first start, where the names are typed."""
    household.start_people(empty_home, household.THREE_IDS)
    assert lines(empty_home) == [(1, "p1+p2+p3")]
    household.start_people(empty_home, ("solo",))
    assert lines(empty_home) == [(1, "solo")]


def test_a_restored_cost_is_for_whom_it_was(home: sqlite3.Connection) -> None:
    """Check: a deleted cost keeps its number, and counts when a new line starts."""
    second = buy(home)
    deleted.delete(home, [second])
    people.add_person(home, "Cem", "lime")
    assert lines(home)[-1] == (second + 1, "p1+p2+p3")
    deleted.restore(home, [second])
    assert for_whom_each(home) == {1: "p1+p2", second: "p1+p2"}


@pytest.mark.parametrize("place", ["overrides", "transaction_splits"])
def test_who_is_in_a_chosen_for_cannot_be_removed(
    home: sqlite3.Connection, place: str
) -> None:
    """Check: for a transaction and for a piece, and the card can say why."""
    people.add_person(home, "Cem", "lime")
    with db.write_transaction(home):
        chosen = people.ensure_set(home, ["p1", "p3"])
    splits.split_transaction(home, 1, [splits.SplitPiece(-1000), splits.SplitPiece(-1)])
    statements = {
        "overrides": "INSERT INTO overrides (transaction_id, for_people) VALUES (1, ?)",
        "transaction_splits": "UPDATE transaction_splits SET for_people = ?",
    }
    home.execute(statements[place], (chosen,))
    before = everything_in(home)
    # Two pieces of one transaction count once.
    assert people.read_belongings(home, "p3") == people.Belongings(0, 0, 0, 1)
    with pytest.raises(people.PeopleError, match="belongs to this person"):
        people.remove_person(home, "p3")
    assert everything_in(home) == before


@pytest.mark.parametrize("size", ["one", "two", "three", "eight"])
def test_old_costs_stay_for_whom_they_were(tmp_path: Path, size: str) -> None:
    """Check: for every size of household and each change after the other."""
    connection = whole_answers.build_of_size(tmp_path / "home.db", size)
    before = for_whom_each(connection)
    first = people.read_household(connection).starting_ids[0]
    newcomer = people.add_person(connection, "Zoe", "grey").person_id
    assert for_whom_each(connection) == before
    people.mark_moved_out(connection, first)
    assert for_whom_each(connection) == before
    people.choose_color(connection, first, "grey")
    assert for_whom_each(connection) == before
    people.remove_person(connection, newcomer)
    assert for_whom_each(connection) == before
    connection.close()
