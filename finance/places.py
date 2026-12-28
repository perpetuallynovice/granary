"""Places and stays: where the household was, and when (for the Map page).

A PLACE is a named spot with coordinates, either a top-level place (usually a
country) or a city under one. A STAY says who (one person, or several together)
was at a place from a start date to an end date; an end date of None means
the stay is still going.

Stays may overlap, because real life is messy, so an overlap is only a
warning: the stay is saved and a `SaveResult` carries the warning text. The
database constraints (`schema.sql`) remain the final guarantee; the Python
checks here run first so the messages are written for the screen. Messages
never repeat what was typed.
"""

import datetime
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from finance import db, people

MAX_LATITUDE = 90
MAX_LONGITUDE = 180


STAY_PERSON_MESSAGE = "Choose who the stay is for."


class PlaceError(ValueError):
    """A place or stay was refused; nothing was stored."""


@dataclass(frozen=True)
class SaveResult:
    """The outcome of saving a stay.

    Attributes:
        id: The id of the saved row.
        warning: Text to show when the stay overlaps another one, else None.
    """

    id: int
    warning: str | None


def _check_place_fields(
    connection: sqlite3.Connection,
    name: str,
    latitude: float,
    longitude: float,
    parent_id: int | None,
    place_id: int | None = None,
) -> str:
    """Check a place's fields and return the cleaned name.

    Args:
        connection: An open connection from `db.connect()`.
        name: The place name as typed.
        latitude: Degrees north (negative is south).
        longitude: Degrees east (negative is west).
        parent_id: The country this place sits under, or None.
        place_id: The place being edited, or None when adding a new one. It is
            left out of the duplicate-name check so a place can keep its name.

    Returns:
        The name with surrounding spaces removed.

    Raises:
        PlaceError: If the name is empty or taken, the coordinates are out
            of range, or the parent is unknown or itself has a parent.
    """
    clean_name = name.strip()
    if clean_name == "":
        raise PlaceError("Enter a name for the place.")

    # Names are unique ignoring capitals, matching the database's index.
    # `IS NOT` (unlike `<>`) also works when place_id is None.
    taken = connection.execute(
        "SELECT 1 FROM places WHERE lower(name) = lower(?) AND place_id IS NOT ?",
        (clean_name, place_id),
    ).fetchone()
    if taken is not None:
        raise PlaceError("A place with that name already exists.")

    if not -MAX_LATITUDE <= latitude <= MAX_LATITUDE:
        raise PlaceError("Latitude must be between -90 and 90.")
    if not -MAX_LONGITUDE <= longitude <= MAX_LONGITUDE:
        raise PlaceError("Longitude must be between -180 and 180.")

    _check_parent(connection, parent_id, place_id)
    return clean_name


def _check_parent(
    connection: sqlite3.Connection,
    parent_id: int | None,
    place_id: int | None = None,
) -> None:
    """Refuse a parent that does not exist or would break the two levels.

    Args:
        connection: An open connection from `db.connect()`.
        parent_id: The proposed parent, or None for no parent.
        place_id: The place being edited, or None when adding a new one.

    Raises:
        PlaceError: If the parent is unknown, already has a parent, is the
            place itself, or the place already has places under it.
    """
    if parent_id is None:
        return
    if parent_id == place_id:
        raise PlaceError("A place cannot sit under itself.")
    parent = connection.execute(
        "SELECT parent_id FROM places WHERE place_id = ?", (parent_id,)
    ).fetchone()
    if parent is None:
        raise PlaceError("That parent place does not exist.")
    if parent["parent_id"] is not None:
        raise PlaceError("A place can only sit under a top-level place.")
    if place_id is not None and _count_children(connection, place_id) > 0:
        raise PlaceError("A place with places under it cannot be given a parent.")


def _count_children(connection: sqlite3.Connection, place_id: int) -> int:
    """Count the places that sit directly under a place.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The parent place.

    Returns:
        How many places have this one as their parent.
    """
    row = connection.execute(
        "SELECT COUNT(*) FROM places WHERE parent_id = ?", (place_id,)
    ).fetchone()
    return int(row[0])


def add_place(
    connection: sqlite3.Connection,
    name: str,
    latitude: float,
    longitude: float,
    parent_id: int | None = None,
) -> int:
    """Add a place.

    Coordinates are map positions, not money, so floats are fine here.

    Args:
        connection: An open connection from `db.connect()`.
        name: The place name; must be unique ignoring capitals.
        latitude: Degrees north, -90 to 90.
        longitude: Degrees east, -180 to 180.
        parent_id: The top-level place this one sits under, or None.

    Returns:
        The new `place_id`.

    Raises:
        PlaceError: If any field is refused. Nothing is stored.
    """
    with db.write_transaction(connection):
        clean_name = _check_place_fields(
            connection, name, latitude, longitude, parent_id
        )
        cursor = connection.execute(
            "INSERT INTO places (name, latitude, longitude, parent_id)"
            " VALUES (?, ?, ?, ?)",
            (clean_name, latitude, longitude, parent_id),
        )
    return int(cursor.lastrowid)


def _check_stay_fields(
    connection: sqlite3.Connection,
    place_id: int,
    person: str,
    start_date: datetime.date,
    end_date: datetime.date | None,
) -> None:
    """Refuse a stay with an unknown place or person, or an end before the start.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place stayed at.
        person: The id of the set of people it is for.
        start_date: The first day.
        end_date: The last day, or None while the stay is still going.

    Raises:
        PlaceError: If a field is refused.
    """
    if not people.read_household(connection).knows(person):
        raise PlaceError(STAY_PERSON_MESSAGE)
    known = connection.execute(
        "SELECT 1 FROM places WHERE place_id = ?", (place_id,)
    ).fetchone()
    if known is None:
        raise PlaceError("That place does not exist.")
    if end_date is not None and end_date < start_date:
        raise PlaceError("The end date cannot be before the start date.")


def _find_overlap_warning(
    connection: sqlite3.Connection,
    person: str,
    start_date: datetime.date,
    end_date: datetime.date | None,
    ignore_stay_id: int | None = None,
) -> str | None:
    """Look for an existing stay that shares a day with the new one.

    Two stays can only overlap when at least one person is in both of them.

    Two date ranges overlap when each starts on or before the other ends. An
    open stay (no end date) never ends, so it is treated as ending far in the
    future. ISO date text sorts in date order, so text comparison is safe.

    Args:
        connection: An open connection from `db.connect()`.
        person: Who the new stay is for.
        start_date: The new stay's first day.
        end_date: The new stay's last day, or None for open.
        ignore_stay_id: A stay being edited, which must not overlap itself,
            or None when adding a new stay.

    Returns:
        Warning text, or None when nothing overlaps.
    """
    household = people.read_household(connection)
    sets = [
        set_id
        for set_id in household.members
        if household.have_someone_in_common(set_id, person)
    ]
    marks = ", ".join("?" for _ in sets)
    # The placeholders are only question marks, so no typed text enters the SQL.
    overlap = connection.execute(
        "SELECT 1 FROM stays WHERE person IN (" + marks + ")"
        " AND start_date <= COALESCE(?, '9999-12-31')"
        " AND COALESCE(end_date, '9999-12-31') >= ?"
        " AND stay_id IS NOT ? LIMIT 1",
        (*sets, _iso_or_none(end_date), start_date.isoformat(), ignore_stay_id),
    ).fetchone()
    if overlap is None:
        return None
    return "This stay overlaps another stay for the same person. It was saved."


def _iso_or_none(day: datetime.date | None) -> str | None:
    """Write a date as `YYYY-MM-DD` text, passing None through.

    Args:
        day: A date or None.

    Returns:
        The ISO text, or None.
    """
    return None if day is None else day.isoformat()


def _set_of_people(connection: sqlite3.Connection, person_ids: Collection[str]) -> str:
    """Give the set with these people, made inside the caller's transaction.

    Args:
        connection: A connection with an open transaction.
        person_ids: Who the stay is for. In a household of one it may be empty: it is
            that person.

    Returns:
        The id of the set.

    Raises:
        PlaceError: If nobody is named, or somebody who is not in the household.
    """
    household = people.read_household(connection)
    person_ids = people.people_or_only_one(household, person_ids)
    if not person_ids:
        raise PlaceError(people.choose_somebody_text(household, STAY_PERSON_MESSAGE))
    try:
        return people.ensure_set(connection, person_ids)
    except people.PeopleError as error:
        raise PlaceError(str(error)) from error


def add_stay(
    connection: sqlite3.Connection,
    place_id: int,
    person: str | None,
    start_date: datetime.date,
    end_date: datetime.date | None = None,
    person_ids: Collection[str] | None = None,
) -> SaveResult:
    """Add a stay. An overlap is saved too, with a warning.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place stayed at.
        person: The id of the set of people it is for; None when `person_ids` says it.
        start_date: The first day.
        end_date: The last day, or None while the stay is still going.
        person_ids: The single people it is for. Their set is made if it is missing.

    Returns:
        A `SaveResult` with the new `stay_id` and a warning or None.

    Raises:
        PlaceError: If a field is refused. Nothing is stored.
    """
    with db.write_transaction(connection):
        if person_ids is not None:
            person = _set_of_people(connection, person_ids)
        _check_stay_fields(connection, place_id, person, start_date, end_date)

        # Look for overlaps BEFORE inserting, so the new stay does not match itself.
        warning = _find_overlap_warning(connection, person, start_date, end_date)
        cursor = connection.execute(
            "INSERT INTO stays (place_id, person, start_date, end_date)"
            " VALUES (?, ?, ?, ?)",
            (place_id, person, start_date.isoformat(), _iso_or_none(end_date)),
        )
    return SaveResult(id=int(cursor.lastrowid), warning=warning)


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    """Write a count with the right form of a word, such as "2 stays".

    Args:
        count: How many.
        singular: The word for exactly one.
        plural: The word for other counts; defaults to `singular` plus "s".

    Returns:
        Text like "1 stay" or "2 stays".
    """
    word = singular if count == 1 else (plural or singular + "s")
    return str(count) + " " + word


def update_place(
    connection: sqlite3.Connection,
    place_id: int,
    name: str,
    latitude: float,
    longitude: float,
    parent_id: int | None,
) -> None:
    """Change a place's name, coordinates, and parent.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place to change.
        name: The new name; unique ignoring capitals (its own old name is fine).
        latitude: Degrees north, -90 to 90.
        longitude: Degrees east, -180 to 180.
        parent_id: The top-level place it sits under, or None. A place that
            has places under it cannot be given a parent.

    Raises:
        PlaceError: If the place is unknown or any field is refused. Nothing
            is stored.
    """
    with db.write_transaction(connection):
        _check_place_exists(connection, place_id)
        clean_name = _check_place_fields(
            connection, name, latitude, longitude, parent_id, place_id
        )
        connection.execute(
            "UPDATE places SET name = ?, latitude = ?, longitude = ?, parent_id = ?"
            " WHERE place_id = ?",
            (clean_name, latitude, longitude, parent_id, place_id),
        )


def _check_place_exists(connection: sqlite3.Connection, place_id: int) -> None:
    """Refuse a place id that is not in the database.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The id to look up.

    Raises:
        PlaceError: If there is no such place.
    """
    found = connection.execute(
        "SELECT 1 FROM places WHERE place_id = ?", (place_id,)
    ).fetchone()
    if found is None:
        raise PlaceError("That place does not exist.")


def _describe_place_users(connection: sqlite3.Connection, place_id: int) -> list[str]:
    """List what still uses a place, such as ["2 stays", "1 rule"].

    The database's foreign keys would also refuse the delete; counting here
    only lets the message say WHAT uses the place.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place to check.

    Returns:
        One phrase per kind of use that has at least one row.
    """
    # Each kind of use: its label and a fixed query that counts it.
    kinds = [
        ("stay", "SELECT COUNT(*) FROM stays WHERE place_id = ?"),
        ("row correction", "SELECT COUNT(*) FROM overrides WHERE place_id = ?"),
        (
            "piece correction",
            "SELECT COUNT(*) FROM transaction_splits WHERE place_id = ?",
        ),
        ("rule", "SELECT COUNT(*) FROM rules WHERE place_id = ?"),
    ]
    users = []
    for label, query in kinds:
        count = int(connection.execute(query, (place_id,)).fetchone()[0])
        if count > 0:
            users.append(_plural(count, label))

    children = _count_children(connection, place_id)
    if children > 0:
        users.append(_plural(children, "place", "places") + " under it")
    return users


def delete_place(connection: sqlite3.Connection, place_id: int) -> None:
    """Delete a place that nothing uses.

    Args:
        connection: An open connection from `db.connect()`.
        place_id: The place to delete.

    Raises:
        PlaceError: If the place is unknown, or a stay, row correction, piece
            correction, rule, or place under it uses it. The message says
            what uses it, and nothing is deleted.
    """
    with db.write_transaction(connection):
        _check_place_exists(connection, place_id)
        users = _describe_place_users(connection, place_id)
        if users:
            raise PlaceError(
                "This place cannot be deleted because it is used by "
                + ", ".join(users)
                + "."
            )
        connection.execute("DELETE FROM places WHERE place_id = ?", (place_id,))


def update_stay(
    connection: sqlite3.Connection,
    stay_id: int,
    place_id: int,
    person: str | None,
    start_date: datetime.date,
    end_date: datetime.date | None,
) -> SaveResult:
    """Change a stay. An overlap with another stay is saved too, with a warning.

    Args:
        connection: An open connection from `db.connect()`.
        stay_id: The stay to change.
        place_id: The place stayed at.
        person: The id of the set of people it is for, or None to keep them.
        start_date: The first day.
        end_date: The last day, or None while the stay is still going.

    Returns:
        A `SaveResult` with the same `stay_id` and a warning or None.

    Raises:
        PlaceError: If the stay is unknown or a field is refused. Nothing is
            stored.
    """
    with db.write_transaction(connection):
        _check_stay_exists(connection, stay_id)
        if person is None:
            [person] = connection.execute(
                "SELECT person FROM stays WHERE stay_id = ?", (stay_id,)
            ).fetchone()
        _check_stay_fields(connection, place_id, person, start_date, end_date)

        # The stay being edited is left out so it does not warn about itself.
        warning = _find_overlap_warning(
            connection, person, start_date, end_date, ignore_stay_id=stay_id
        )
        connection.execute(
            "UPDATE stays SET place_id = ?, person = ?, start_date = ?, end_date = ?"
            " WHERE stay_id = ?",
            (place_id, person, start_date.isoformat(), _iso_or_none(end_date), stay_id),
        )
    return SaveResult(id=stay_id, warning=warning)


def change_stay_people(
    connection: sqlite3.Connection, stay_id: int, person_ids: Collection[str]
) -> SaveResult:
    """Change only who was there. An overlap is saved too, with a warning.

    Args:
        connection: An open connection from `db.connect()`.
        stay_id: The stay to change.
        person_ids: The single people it is for. Their set is made if it is missing.

    Returns:
        A `SaveResult` with the same `stay_id` and a warning or None.

    Raises:
        PlaceError: If the stay is unknown, or nobody or an unknown person is named.
            Nothing is stored.
    """
    with db.write_transaction(connection):
        _check_stay_exists(connection, stay_id)
        person = _set_of_people(connection, person_ids)
        stay = connection.execute(
            "SELECT start_date, end_date FROM stays WHERE stay_id = ?", (stay_id,)
        ).fetchone()
        end_text = stay["end_date"]
        warning = _find_overlap_warning(
            connection,
            person,
            datetime.date.fromisoformat(stay["start_date"]),
            None if end_text is None else datetime.date.fromisoformat(end_text),
            ignore_stay_id=stay_id,
        )
        connection.execute(
            "UPDATE stays SET person = ? WHERE stay_id = ?", (person, stay_id)
        )
    return SaveResult(id=stay_id, warning=warning)


def _check_stay_exists(connection: sqlite3.Connection, stay_id: int) -> None:
    """Refuse a stay id that is not in the database.

    Args:
        connection: An open connection from `db.connect()`.
        stay_id: The id to look up.

    Raises:
        PlaceError: If there is no such stay.
    """
    found = connection.execute(
        "SELECT 1 FROM stays WHERE stay_id = ?", (stay_id,)
    ).fetchone()
    if found is None:
        raise PlaceError("That stay does not exist.")


def delete_stay(connection: sqlite3.Connection, stay_id: int) -> None:
    """Delete a stay. Rows that took their place from it end up with no place.

    Nothing is stored on those rows (the view works their place out each
    time), so no other change is needed.

    Args:
        connection: An open connection from `db.connect()`.
        stay_id: The stay to delete.

    Raises:
        PlaceError: If there is no such stay.
    """
    with db.write_transaction(connection):
        _check_stay_exists(connection, stay_id)
        connection.execute("DELETE FROM stays WHERE stay_id = ?", (stay_id,))


def list_places(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """List every place, ignoring the date filter, in name order.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Rows with `place_id`, `name`, `latitude`, `longitude`, `parent_id`.
    """
    return connection.execute(
        "SELECT place_id, name, latitude, longitude, parent_id FROM places"
        " ORDER BY lower(name)"
    ).fetchall()


def list_stays(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """List every stay, ignoring the date filter, oldest first.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Rows with `stay_id`, `place_id`, `place_name`, `person`,
        `start_date`, and `end_date` (None while the stay is open).
    """
    return connection.execute(
        "SELECT s.stay_id, s.place_id, p.name AS place_name, s.person,"
        " s.start_date, s.end_date"
        " FROM stays AS s JOIN places AS p ON p.place_id = s.place_id"
        " ORDER BY s.start_date, s.stay_id"
    ).fetchall()


def find_place_id(connection: sqlite3.Connection, name: str) -> int | None:
    """Find a place by name, ignoring capitals and surrounding spaces.

    The grid's drop-down gives names, not ids, so screens use this to turn
    a chosen name back into an id.

    Args:
        connection: An open connection from `db.connect()`.
        name: The place name.

    Returns:
        The `place_id`, or None when no place has that name.
    """
    row = connection.execute(
        "SELECT place_id FROM places WHERE lower(name) = lower(?)", (name.strip(),)
    ).fetchone()
    return None if row is None else int(row["place_id"])
