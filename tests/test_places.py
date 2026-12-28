"""Tests for `finance/places.py`: adding places and stays. Invented data only."""

import datetime
import sqlite3

import pytest
from household import THREE_IDS, add_set, start_people

from finance import people, places, records

JAN_1 = datetime.date(2026, 1, 1)
JAN_10 = datetime.date(2026, 1, 10)
JAN_5 = datetime.date(2026, 1, 5)
FEB_1 = datetime.date(2026, 2, 1)


def count_rows(connection: sqlite3.Connection, table: str) -> int:
    """Count the rows in one of the two tables these tests use."""
    query = {
        "places": "SELECT COUNT(*) FROM places",
        "stays": "SELECT COUNT(*) FROM stays",
    }
    return connection.execute(query[table]).fetchone()[0]


@pytest.fixture
def place_id(connection: sqlite3.Connection) -> int:
    """An invented top-level place."""
    return places.add_place(connection, "Testland", 10.0, 20.0)


def test_add_place_returns_ids_and_allows_a_city(connection: sqlite3.Connection):
    """Places get ids, names are trimmed, and a city can sit under a country."""
    country = places.add_place(connection, "  Testland ", 10.0, 20.0)
    city = places.add_place(connection, "Testville", -33.5, -70.5, parent_id=country)
    assert city != country
    name = connection.execute(
        "SELECT name FROM places WHERE place_id = ?", (country,)
    ).fetchone()[0]
    assert name == "Testland"


@pytest.mark.parametrize(
    "name, latitude, longitude",
    [
        ("", 0, 0),
        ("   ", 0, 0),
        ("X", 91, 0),
        ("X", -91, 0),
        ("X", 0, 181),
        ("X", 0, -181),
    ],
)
def test_add_place_refuses_bad_fields(
    connection: sqlite3.Connection, name: str, latitude: float, longitude: float
):
    """Empty names and out-of-range coordinates are refused and store nothing."""
    with pytest.raises(places.PlaceError):
        places.add_place(connection, name, latitude, longitude)
    assert count_rows(connection, "places") == 0


def test_add_place_refuses_duplicate_name_ignoring_capitals(
    connection: sqlite3.Connection, place_id: int
):
    """A name that differs only by capitals counts as a duplicate."""
    with pytest.raises(places.PlaceError):
        places.add_place(connection, "TESTLAND", 1.0, 1.0)
    assert count_rows(connection, "places") == 1


def test_add_place_refuses_bad_parents(connection: sqlite3.Connection, place_id: int):
    """An unknown parent, or a parent that has its own parent, is refused."""
    city = places.add_place(connection, "Testville", 1.0, 1.0, parent_id=place_id)
    with pytest.raises(places.PlaceError):
        places.add_place(connection, "Ghost", 1.0, 1.0, parent_id=9999)
    with pytest.raises(places.PlaceError):
        places.add_place(connection, "Suburb", 1.0, 1.0, parent_id=city)
    assert count_rows(connection, "places") == 2


def test_add_stay_saves_without_warning(connection: sqlite3.Connection, place_id: int):
    """A stay with nothing overlapping saves with no warning."""
    result = places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    assert result.warning is None
    assert count_rows(connection, "stays") == 1


def test_add_stay_refuses_bad_fields(connection: sqlite3.Connection, place_id: int):
    """End before start, unknown place, and unknown person are refused."""
    with pytest.raises(places.PlaceError):
        places.add_stay(connection, place_id, "p1", JAN_10, JAN_1)
    with pytest.raises(places.PlaceError):
        places.add_stay(connection, 9999, "p1", JAN_1, JAN_10)
    with pytest.raises(places.PlaceError):
        places.add_stay(connection, place_id, "X", JAN_1, JAN_10)
    assert count_rows(connection, "stays") == 0


def test_overlap_warns_but_still_saves(connection: sqlite3.Connection, place_id: int):
    """An overlap for the same person warns, and the stay is still stored."""
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    result = places.add_stay(connection, place_id, "p1", JAN_5, FEB_1)
    assert result.warning is not None
    assert count_rows(connection, "stays") == 2


def test_open_stay_overlaps_a_later_stay(connection: sqlite3.Connection, place_id: int):
    """A stay with no end date overlaps anything that starts later."""
    places.add_stay(connection, place_id, "p2", JAN_1)
    result = places.add_stay(connection, place_id, "p2", FEB_1, None)
    assert result.warning is not None


def test_joint_stay_overlaps_both_people(connection: sqlite3.Connection, place_id: int):
    """A p1+p2 stay overlaps p1 and p2 stays, and the other way round."""
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    places.add_stay(connection, place_id, "p2", JAN_1, JAN_10)
    assert places.add_stay(connection, place_id, "p1+p2", JAN_5, JAN_10).warning
    # And a single person's stay overlaps an existing joint stay.
    assert places.add_stay(connection, place_id, "p2", JAN_5, JAN_10).warning


def test_different_person_or_dates_give_no_warning(
    connection: sqlite3.Connection, place_id: int
):
    """Another person, or non-overlapping dates, gives no warning."""
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    assert places.add_stay(connection, place_id, "p2", JAN_5, JAN_10).warning is None
    assert places.add_stay(connection, place_id, "p1", FEB_1, None).warning is None


# ---------------------------------------------------------------------------
# Editing, deleting, and listing
# ---------------------------------------------------------------------------


def test_update_place_changes_every_field(connection: sqlite3.Connection):
    """update_place rewrites the name, coordinates, and parent."""
    country = places.add_place(connection, "Testland", 10.0, 20.0)
    city = places.add_place(connection, "Testville", 1.0, 2.0)
    places.update_place(connection, city, " Newville ", 5.5, -6.5, country)
    row = connection.execute(
        "SELECT name, latitude, longitude, parent_id FROM places WHERE place_id = ?",
        (city,),
    ).fetchone()
    assert tuple(row) == ("Newville", 5.5, -6.5, country)


def test_update_place_may_keep_its_own_name(
    connection: sqlite3.Connection, place_id: int
):
    """Saving a place under its own name, even in other capitals, is allowed."""
    places.update_place(connection, place_id, "TESTLAND", 1.0, 1.0, None)
    name = connection.execute("SELECT name FROM places").fetchone()[0]
    assert name == "TESTLAND"


def test_update_place_refuses_what_add_place_refuses(
    connection: sqlite3.Connection, place_id: int
):
    """Same refusals as add_place, and nothing changes."""
    other = places.add_place(connection, "Otherland", 1.0, 1.0)
    city = places.add_place(connection, "Testville", 1.0, 1.0, parent_id=place_id)
    bad_calls = [
        (other, "", 0, 0, None),
        (other, "testland", 0, 0, None),
        (other, "X", 91, 0, None),
        (other, "X", 0, -181, None),
        (other, "X", 0, 0, 9999),
        (other, "X", 0, 0, city),
        (other, "X", 0, 0, other),
        (9999, "X", 0, 0, None),
    ]
    for target, name, latitude, longitude, parent in bad_calls:
        with pytest.raises(places.PlaceError):
            places.update_place(connection, target, name, latitude, longitude, parent)
    unchanged = connection.execute(
        "SELECT name FROM places WHERE place_id = ?", (other,)
    ).fetchone()[0]
    assert unchanged == "Otherland"


def test_place_with_children_cannot_get_a_parent(connection: sqlite3.Connection):
    """A country that has a city under it cannot be moved under another place."""
    country = places.add_place(connection, "Testland", 10.0, 20.0)
    places.add_place(connection, "Testville", 1.0, 1.0, parent_id=country)
    other = places.add_place(connection, "Otherland", 1.0, 1.0)
    with pytest.raises(places.PlaceError):
        places.update_place(connection, country, "Testland", 10.0, 20.0, other)


def test_delete_unused_place(connection: sqlite3.Connection, place_id: int):
    """A place nothing uses is deleted."""
    places.delete_place(connection, place_id)
    assert count_rows(connection, "places") == 0


def test_delete_unknown_place_is_refused(connection: sqlite3.Connection):
    """Deleting a place that is not there raises PlaceError."""
    with pytest.raises(places.PlaceError):
        places.delete_place(connection, 9999)


def test_delete_place_refused_while_a_stay_uses_it(
    connection: sqlite3.Connection, place_id: int
):
    """The message says a stay uses the place, and the place stays."""
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    with pytest.raises(places.PlaceError, match="stay"):
        places.delete_place(connection, place_id)
    assert count_rows(connection, "places") == 1


def test_delete_place_refused_while_a_child_uses_it(
    connection: sqlite3.Connection, place_id: int
):
    """A country with a city under it cannot be deleted."""
    places.add_place(connection, "Testville", 1.0, 1.0, parent_id=place_id)
    with pytest.raises(places.PlaceError, match="under it"):
        places.delete_place(connection, place_id)


def test_delete_place_refused_for_corrections_and_rules(
    connection: sqlite3.Connection, place_id: int
):
    """A row correction, a piece correction, and a rule each block the delete."""
    account_id = records.add_account(connection, "Card", "Test Bank", "p1", "NZD")
    transaction_id = records.add_transaction(
        connection, account_id, JAN_1, -1000, "NZD", "Test shop"
    )
    connection.execute(
        "INSERT INTO overrides (transaction_id, place_id) VALUES (?, ?)",
        (transaction_id, place_id),
    )
    with pytest.raises(places.PlaceError, match="row correction"):
        places.delete_place(connection, place_id)
    connection.execute("DELETE FROM overrides")

    connection.execute(
        "INSERT INTO rules (pattern, category, place_id) VALUES (?, ?, ?)",
        ("shop", "food", place_id),
    )
    with pytest.raises(places.PlaceError, match="rule"):
        places.delete_place(connection, place_id)
    connection.execute("DELETE FROM rules")
    places.delete_place(connection, place_id)


def test_delete_place_refused_for_a_piece_correction(
    connection: sqlite3.Connection, place_id: int
):
    """A place correction on a receipt piece blocks the delete."""
    from finance.splits import SplitPiece, split_transaction

    account_id = records.add_account(connection, "Card", "Test Bank", "p1", "NZD")
    transaction_id = records.add_transaction(
        connection, account_id, JAN_1, -1000, "NZD", "Test shop"
    )
    split_transaction(
        connection,
        transaction_id,
        [SplitPiece(-600, "food"), SplitPiece(-400, "home")],
    )
    connection.execute("UPDATE transaction_splits SET place_id = ?", (place_id,))
    with pytest.raises(places.PlaceError, match="piece correction"):
        places.delete_place(connection, place_id)


def test_delete_place_message_counts_each_user(
    connection: sqlite3.Connection, place_id: int
):
    """The message gives a count for each kind of use."""
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    places.add_stay(connection, place_id, "p2", JAN_1, JAN_10)
    connection.execute(
        "INSERT INTO rules (pattern, category, place_id) VALUES (?, ?, ?)",
        ("shop", "food", place_id),
    )
    with pytest.raises(places.PlaceError) as error:
        places.delete_place(connection, place_id)
    assert "2 stays" in str(error.value)
    assert "1 rule" in str(error.value)


def test_update_stay_changes_fields_and_ignores_itself(
    connection: sqlite3.Connection, place_id: int
):
    """Editing a stay does not make it overlap itself."""
    other_place = places.add_place(connection, "Otherland", 1.0, 1.0)
    stay_id = places.add_stay(connection, place_id, "p1", JAN_1, JAN_10).id
    result = places.update_stay(connection, stay_id, other_place, "p2", JAN_1, JAN_5)
    assert result.id == stay_id
    assert result.warning is None
    row = connection.execute("SELECT * FROM stays").fetchone()
    assert (row["place_id"], row["person"], row["end_date"]) == (
        other_place,
        "p2",
        "2026-01-05",
    )


def test_update_stay_warns_about_other_stays(
    connection: sqlite3.Connection, place_id: int
):
    """An edit that now overlaps another stay warns and still saves."""
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    later = places.add_stay(connection, place_id, "p1", FEB_1, None).id
    result = places.update_stay(connection, later, place_id, "p1", JAN_5, None)
    assert result.warning is not None
    saved = connection.execute(
        "SELECT start_date FROM stays WHERE stay_id = ?", (later,)
    ).fetchone()[0]
    assert saved == "2026-01-05"


def test_update_stay_refuses_bad_fields(connection: sqlite3.Connection, place_id: int):
    """Same refusals as add_stay, plus an unknown stay; nothing changes."""
    stay_id = places.add_stay(connection, place_id, "p1", JAN_1, JAN_10).id
    with pytest.raises(places.PlaceError):
        places.update_stay(connection, stay_id, place_id, "p1", JAN_10, JAN_1)
    with pytest.raises(places.PlaceError):
        places.update_stay(connection, stay_id, 9999, "p1", JAN_1, JAN_10)
    with pytest.raises(places.PlaceError):
        places.update_stay(connection, stay_id, place_id, "X", JAN_1, JAN_10)
    with pytest.raises(places.PlaceError):
        places.update_stay(connection, 9999, place_id, "p1", JAN_1, JAN_10)
    end_date = connection.execute("SELECT end_date FROM stays").fetchone()[0]
    assert end_date == "2026-01-10"


def test_delete_stay_returns_rows_to_no_place(
    connection: sqlite3.Connection, place_id: int
):
    """A row that took its place from a stay has no place once it is deleted."""
    account_id = records.add_account(connection, "Card", "Test Bank", "p1", "NZD")
    transaction_id = records.add_transaction(
        connection, account_id, JAN_5, -1000, "NZD", "Test shop"
    )
    stay_id = places.add_stay(connection, place_id, "p1", JAN_1, JAN_10).id
    query = "SELECT place_id FROM v_effective_transactions WHERE transaction_id = ?"
    assert connection.execute(query, (transaction_id,)).fetchone()[0] == place_id
    places.delete_stay(connection, stay_id)
    assert connection.execute(query, (transaction_id,)).fetchone()[0] is None
    with pytest.raises(places.PlaceError):
        places.delete_stay(connection, stay_id)


def test_lists_return_everything_whatever_the_dates(
    connection: sqlite3.Connection, place_id: int
):
    """list_places and list_stays ignore any date filter and show all rows."""
    places.add_place(connection, "Aland", 1.0, 1.0)
    places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    places.add_stay(connection, place_id, "p2", datetime.date(2020, 1, 1), None)
    assert [row["name"] for row in places.list_places(connection)] == [
        "Aland",
        "Testland",
    ]
    stays = places.list_stays(connection)
    assert [row["start_date"] for row in stays] == ["2020-01-01", "2026-01-01"]
    assert stays[0]["place_name"] == "Testland"


def test_find_place_id_ignores_capitals(connection: sqlite3.Connection, place_id: int):
    """A name finds its place whatever the capitals; unknown gives None."""
    assert places.find_place_id(connection, "tESTLAND") == place_id
    assert places.find_place_id(connection, "  Testland ") == place_id
    assert places.find_place_id(connection, "Nowhere") is None


@pytest.mark.parametrize(
    ("first", "second", "warns"),
    [
        ("p1", "p3", False),
        ("p1+p2", "p3", False),
        ("p1+p2", "p2", True),
        ("p1+p2", "p2+p3", True),
        ("p1+p2+p3", "p3", True),
    ],
)
def test_overlaps_among_three_people(
    connection: sqlite3.Connection, first: str, second: str, warns: bool
) -> None:
    """Check: two stays overlap when at least one person is in both."""
    start_people(connection, THREE_IDS)
    add_set(connection, "p1", "p2")
    add_set(connection, "p2", "p3")
    place = places.add_place(connection, "Testville", 1.0, 2.0)
    day = datetime.date(2025, 5, 1)
    places.add_stay(connection, place, first, day, day)
    result = places.add_stay(connection, place, second, day, day)
    assert (result.warning is not None) is warns


def test_people_of_a_stay_can_be_named_one_by_one(
    connection: sqlite3.Connection, place_id: int
) -> None:
    """Check: adding and changing warn about an overlap as before."""
    first = places.add_stay(connection, place_id, "p1", JAN_1, JAN_10)
    both = places.add_stay(connection, place_id, None, JAN_5, person_ids=["p2", "p1"])
    assert both.warning is not None
    alone = places.change_stay_people(connection, both.id, ["p2"])
    assert (alone.id, alone.warning) == (both.id, None)
    assert places.change_stay_people(connection, first.id, ["p2"]).warning is not None
    rows = connection.execute("SELECT person, start_date, end_date FROM stays")
    assert [tuple(row) for row in rows] == [
        ("p2", "2026-01-01", "2026-01-10"),
        ("p2", "2026-01-05", None),
    ]
    for wrong in ([], ["X"]):
        with pytest.raises(places.PlaceError):
            places.change_stay_people(connection, first.id, wrong)
        with pytest.raises(places.PlaceError):
            places.add_stay(connection, place_id, None, JAN_1, person_ids=wrong)
    with pytest.raises(places.PlaceError):
        places.change_stay_people(connection, 999, ["p1"])


def test_a_stay_of_one_person_needs_no_name(
    connection: sqlite3.Connection, place_id: int
) -> None:
    """Check: the only person is filled in when it is saved."""
    start_people(connection, ("p1",))
    stay = places.add_stay(connection, place_id, None, JAN_1, JAN_5, person_ids=[])
    places.change_stay_people(connection, stay.id, [])
    assert connection.execute("SELECT person FROM stays").fetchone()[0] == "p1"
    # Somebody joined while the page was open: now it has to be said.
    people.add_person(connection, "Newcomer", "pink")
    with pytest.raises(places.PlaceError):
        places.add_stay(connection, place_id, None, JAN_1, person_ids=[])
