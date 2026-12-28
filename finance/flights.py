"""Airports, flights, and the ticket rows that paid for them.

A FLIGHT goes from one airport to another on a departure date. It is either
one way, or a round trip with a return date (a round trip is drawn as a
double line). `travelers` says who flew: the id of a set of people.

The flight's COST is never stored. It is worked out when the Map is drawn
from the bank rows linked to the flight ("tickets"), by
`queries.get_map_data`. A flight can also hold a typed-in "manual cost" for
a ticket with no bank row (points, a gift); it only counts when no row is
linked, so nothing is counted twice.

How it fits the app: the Places & flights page calls these functions.
The database constraints (`schema.sql`) are the final guarantee; the Python
checks here run first so each refusal has a message written for the screen.

Ideas a beginner needs:

- A "row reference" is `(transaction_id, split_id)`; `split_id` is None for a
  whole bank row and the piece's id for one piece of a split receipt.
- Linking a ticket only adds a row to `flight_links`. It never changes the
  bank row, and deleting a flight deletes only its links.
- This module may import `queries`; `queries` must never import this module,
  or Python would find a circular import.
"""

import datetime
import re
import sqlite3
from collections.abc import Collection

import pandas as pd

from finance import db, deleted_guards, people, queries, refund_guards
from finance.records import is_in_confirmed_pair

ONE_WAY = "one_way"
ROUND_TRIP = "round_trip"
FLIGHT_KINDS = (ONE_WAY, ROUND_TRIP)

MAX_LATITUDE = 90
MAX_LONGITUDE = 180
AIRPORT_CODE_LENGTH = 3
AIRPORT_CODE_PATTERN = re.compile(r"[A-Z]{3}")
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")

ALREADY_ON_A_FLIGHT_MESSAGE = (
    "That row is already on a flight. If it paid for a round trip, record one "
    "round-trip flight and link the row to it. If it covers two flights, use "
    "Break Up to split it into one piece for each."
)
TRANSFER_MESSAGE = (
    "A row in a transfer cannot be linked to a flight. Undo the transfer first."
)
WHOLE_RECEIPT_MESSAGE = (
    "That receipt is broken up. Link one of its pieces instead of the whole receipt."
)

_FLIGHT_LIST_COLUMNS = [
    "flight_id",
    "origin_code",
    "destination_code",
    "kind",
    "depart_date",
    "return_date",
    "travelers",
    "manual_cost_cents",
    "manual_cost_currency",
]
_FLIGHT_LIST_DTYPES = {"flight_id": "int64", "manual_cost_cents": "Int64"}


class FlightError(ValueError):
    """An airport, flight, or ticket link was refused; nothing was stored."""


# ---------------------------------------------------------------------------
# Airports
# ---------------------------------------------------------------------------


def _clean_airport_code(code: str) -> str:
    """Tidy an airport code and check it is three capital letters.

    Args:
        code: The code as typed, such as `akl ` or `AKL`.

    Returns:
        The code in capitals with no surrounding spaces.

    Raises:
        FlightError: If it is not exactly three letters.
    """
    clean_code = code.strip().upper()
    if AIRPORT_CODE_PATTERN.fullmatch(clean_code) is None:
        raise FlightError("An airport code is three letters, such as AKL.")
    return clean_code


def save_airport(
    connection: sqlite3.Connection,
    code: str,
    name: str,
    latitude: float,
    longitude: float,
) -> None:
    """Add an airport, or correct one that is already stored.

    Coordinates are map positions, not money, so floats are fine here.

    Args:
        connection: An open connection from `db.connect()`.
        code: Three letters, such as `AKL` (capitals are added if needed).
        name: The airport's name.
        latitude: Degrees north, -90 to 90.
        longitude: Degrees east, -180 to 180.

    Raises:
        FlightError: If the code, name, or coordinates are refused.
    """
    clean_code = _clean_airport_code(code)
    clean_name = name.strip()
    if clean_name == "":
        raise FlightError("Enter a name for the airport.")
    if not -MAX_LATITUDE <= latitude <= MAX_LATITUDE:
        raise FlightError("Latitude must be between -90 and 90.")
    if not -MAX_LONGITUDE <= longitude <= MAX_LONGITUDE:
        raise FlightError("Longitude must be between -180 and 180.")

    # "Upsert": insert the airport, or update it when the code exists already.
    with db.write_transaction(connection):
        connection.execute(
            "INSERT INTO airports (code, name, latitude, longitude)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (code) DO UPDATE SET"
            " name = excluded.name, latitude = excluded.latitude,"
            " longitude = excluded.longitude",
            (clean_code, clean_name, latitude, longitude),
        )


def get_airport(connection: sqlite3.Connection, code: str) -> dict | None:
    """Read a stored airport.

    Args:
        connection: An open connection from `db.connect()`.
        code: The airport code (capitals are added if needed).

    Returns:
        A dict with `code`, `name`, `latitude`, and `longitude`, or None when
        the airport is not stored (or the code is not three letters).
    """
    clean_code = code.strip().upper()
    row = connection.execute(
        "SELECT code, name, latitude, longitude FROM airports WHERE code = ?",
        (clean_code,),
    ).fetchone()
    return None if row is None else dict(row)


# ---------------------------------------------------------------------------
# Flights
# ---------------------------------------------------------------------------


def _check_flight_fields(
    connection: sqlite3.Connection,
    origin: str,
    destination: str,
    kind: str,
    depart_date: datetime.date,
    return_date: datetime.date | None,
    travelers: str,
    manual_cost_cents: int | None,
    manual_cost_currency: str | None,
) -> tuple[str, str]:
    """Check a flight's fields and return the cleaned airport codes.

    Args:
        connection: An open connection from `db.connect()`.
        origin: The departure airport code.
        destination: The arrival airport code.
        kind: `ONE_WAY` or `ROUND_TRIP`.
        depart_date: The day it leaves.
        return_date: The return day (round trips only), else None.
        travelers: The id of a set of people.
        manual_cost_cents: A typed-in cost in cents, or None.
        manual_cost_currency: Its currency, or None.

    Returns:
        `(origin_code, destination_code)` in capitals.

    Raises:
        FlightError: Naming the first problem found.
    """
    origin_code = _clean_airport_code(origin)
    destination_code = _clean_airport_code(destination)
    for code in (origin_code, destination_code):
        if get_airport(connection, code) is None:
            raise FlightError(f"Airport {code} is not stored yet. Look it up first.")
    if origin_code == destination_code:
        raise FlightError("A flight needs two different airports.")

    _check_dates_and_kind(kind, depart_date, return_date)
    household = people.read_household(connection)
    if not household.knows(travelers):
        menu_text = _choose_travelers_message(household)
        raise FlightError(people.choose_somebody_text(household, menu_text))
    _check_manual_cost(manual_cost_cents, manual_cost_currency)
    return origin_code, destination_code


def _choose_travelers_message(household: people.Household) -> str:
    """Say what the menu "Who flew" offers, for a household of one or two.

    Args:
        household: The people.

    Returns:
        For two people `Choose who flew: both, just Ana, or just Ben.`
    """
    if household.shared_id is None:
        return "Choose who flew."
    *first, last = [f"just {person.name}" for person in household.people]
    return f"Choose who flew: {', '.join(['both', *first])}, or {last}."


def _set_of_travelers(
    connection: sqlite3.Connection, person_ids: Collection[str]
) -> str:
    """Give the set with these people, made inside the caller's transaction.

    Args:
        connection: A connection with an open transaction.
        person_ids: Who flew. In a household of one it may be empty: it is that person.

    Returns:
        The id of the set.

    Raises:
        FlightError: If nobody is named, or somebody who is not in the household.
    """
    household = people.read_household(connection)
    person_ids = people.people_or_only_one(household, person_ids)
    if not person_ids:
        menu_text = _choose_travelers_message(household)
        raise FlightError(people.choose_somebody_text(household, menu_text))
    try:
        return people.ensure_set(connection, person_ids)
    except people.PeopleError as error:
        raise FlightError(str(error)) from error


def _check_dates_and_kind(
    kind: str, depart_date: datetime.date, return_date: datetime.date | None
) -> None:
    """Check that the kind and the dates agree.

    Args:
        kind: `ONE_WAY` or `ROUND_TRIP`.
        depart_date: The day it leaves.
        return_date: The return day, or None.

    Raises:
        FlightError: For an unknown kind, a round trip with no return date or
            one before the departure, or a one-way flight with a return date.
    """
    if kind not in FLIGHT_KINDS:
        raise FlightError("Choose one way or round trip.")
    if kind == ONE_WAY and return_date is not None:
        raise FlightError("A one-way flight has no return date.")
    if kind == ROUND_TRIP and return_date is None:
        raise FlightError("A round trip needs a return date.")
    if return_date is not None and return_date < depart_date:
        raise FlightError("The return date cannot be before the departure date.")


def _check_manual_cost(cost_cents: int | None, currency: str | None) -> None:
    """Check the optional typed-in cost.

    Args:
        cost_cents: The cost in cents, or None.
        currency: Its currency, or None.

    Raises:
        FlightError: If only one of the two is given, the cost is negative,
            or the currency is not three capital letters.
    """
    if cost_cents is None and currency is None:
        return
    if cost_cents is None or currency is None:
        raise FlightError("Give both a cost and its currency, or neither.")
    if cost_cents < 0:
        raise FlightError("A manual cost cannot be negative.")
    if CURRENCY_PATTERN.fullmatch(currency) is None:
        raise FlightError("A currency is three capital letters, such as USD.")


def add_flight(
    connection: sqlite3.Connection,
    origin: str,
    destination: str,
    kind: str,
    depart_date: datetime.date,
    return_date: datetime.date | None = None,
    travelers: str | None = None,
    manual_cost_cents: int | None = None,
    manual_cost_currency: str | None = None,
    person_ids: Collection[str] | None = None,
) -> int:
    """Record a flight. Its airports must already be stored.

    Args:
        connection: An open connection from `db.connect()`.
        origin: The departure airport code.
        destination: The arrival airport code.
        kind: `ONE_WAY` or `ROUND_TRIP`.
        depart_date: The day it leaves.
        return_date: The return day (round trips only).
        travelers: The id of a set of people; None when `person_ids` says it.
        manual_cost_cents: A cost for a ticket with no bank row, in cents.
        manual_cost_currency: Its currency.
        person_ids: The single people who flew. Their set is made if it is missing.
            With neither, it is everybody who has not moved out.

    Returns:
        The new `flight_id`.

    Raises:
        FlightError: If any field is refused. Nothing is stored.
    """
    with db.write_transaction(connection):
        if travelers is None:
            if person_ids is None:
                person_ids = people.read_household(connection).starting_ids
            travelers = _set_of_travelers(connection, person_ids)
        origin_code, destination_code = _check_flight_fields(
            connection,
            origin,
            destination,
            kind,
            depart_date,
            return_date,
            travelers,
            manual_cost_cents,
            manual_cost_currency,
        )
        cursor = connection.execute(
            "INSERT INTO flights (origin_code, destination_code, kind,"
            " depart_date, return_date, travelers, manual_cost_cents,"
            " manual_cost_currency) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                origin_code,
                destination_code,
                kind,
                depart_date.isoformat(),
                None if return_date is None else return_date.isoformat(),
                travelers,
                manual_cost_cents,
                manual_cost_currency,
            ),
        )
    return int(cursor.lastrowid)


def update_flight(
    connection: sqlite3.Connection,
    flight_id: int,
    origin: str,
    destination: str,
    kind: str,
    depart_date: datetime.date,
    return_date: datetime.date | None = None,
    travelers: str | None = None,
    manual_cost_cents: int | None = None,
    manual_cost_currency: str | None = None,
) -> None:
    """Change every field of a flight. Its linked tickets stay linked.

    Args:
        connection: An open connection from `db.connect()`.
        flight_id: The flight to change.
        origin: The departure airport code.
        destination: The arrival airport code.
        kind: `ONE_WAY` or `ROUND_TRIP`.
        depart_date: The day it leaves.
        return_date: The return day (round trips only).
        travelers: The id of a set of people; None keeps those the flight has.
        manual_cost_cents: A cost for a ticket with no bank row, in cents.
        manual_cost_currency: Its currency.

    Raises:
        FlightError: If the flight is unknown or any field is refused.
            Nothing is stored.
    """
    with db.write_transaction(connection):
        _require_flight(connection, flight_id)
        if travelers is None:
            travelers = connection.execute(
                "SELECT travelers FROM flights WHERE flight_id = ?", (flight_id,)
            ).fetchone()["travelers"]
        origin_code, destination_code = _check_flight_fields(
            connection,
            origin,
            destination,
            kind,
            depart_date,
            return_date,
            travelers,
            manual_cost_cents,
            manual_cost_currency,
        )
        connection.execute(
            "UPDATE flights SET origin_code = ?, destination_code = ?, kind = ?,"
            " depart_date = ?, return_date = ?, travelers = ?,"
            " manual_cost_cents = ?, manual_cost_currency = ?"
            " WHERE flight_id = ?",
            (
                origin_code,
                destination_code,
                kind,
                depart_date.isoformat(),
                None if return_date is None else return_date.isoformat(),
                travelers,
                manual_cost_cents,
                manual_cost_currency,
                flight_id,
            ),
        )


def change_travelers(
    connection: sqlite3.Connection, flight_id: int, person_ids: Collection[str]
) -> None:
    """Change only who flew.

    Args:
        connection: An open connection from `db.connect()`.
        flight_id: The flight to change.
        person_ids: The single people who flew. Their set is made if it is missing.

    Raises:
        FlightError: If the flight is unknown, or nobody or an unknown person is named.
            Nothing is stored.
    """
    with db.write_transaction(connection):
        _require_flight(connection, flight_id)
        travelers = _set_of_travelers(connection, person_ids)
        connection.execute(
            "UPDATE flights SET travelers = ? WHERE flight_id = ?",
            (travelers, flight_id),
        )


def _require_flight(connection: sqlite3.Connection, flight_id: int) -> None:
    """Refuse a flight id that does not exist.

    Args:
        connection: An open connection.
        flight_id: The flight.

    Raises:
        FlightError: If there is no such flight.
    """
    found = connection.execute(
        "SELECT 1 FROM flights WHERE flight_id = ?", (flight_id,)
    ).fetchone()
    if found is None:
        raise FlightError("That flight no longer exists.")


def delete_flight(connection: sqlite3.Connection, flight_id: int) -> None:
    """Delete a flight and its ticket links. Bank rows are never touched.

    The rows that were linked go back into the Map's bubbles.

    Args:
        connection: An open connection from `db.connect()`.
        flight_id: The flight to delete.

    Raises:
        FlightError: If the flight no longer exists.
    """
    with db.write_transaction(connection):
        _require_flight(connection, flight_id)
        # The links name the flight, so they must go first.
        connection.execute("DELETE FROM flight_links WHERE flight_id = ?", (flight_id,))
        connection.execute("DELETE FROM flights WHERE flight_id = ?", (flight_id,))


# ---------------------------------------------------------------------------
# Ticket links
# ---------------------------------------------------------------------------


def _check_ticket_row(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> None:
    """Run every plain-English check on a row about to be linked as a ticket.

    The database triggers stay the guarantee; these checks give messages that
    say what to fix.

    Args:
        connection: An open connection.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.

    Raises:
        FlightError: Naming the problem.
    """
    exists = connection.execute(
        "SELECT 1 FROM transactions WHERE transaction_id = ?", (transaction_id,)
    ).fetchone()
    if exists is None:
        raise FlightError("That transaction no longer exists.")
    deleted_guards.refuse_deleted(connection, transaction_id, FlightError)

    if split_id is not None:
        is_piece = connection.execute(
            "SELECT 1 FROM transaction_splits"
            " WHERE split_id = ? AND parent_transaction_id = ?",
            (split_id, transaction_id),
        ).fetchone()
        if is_piece is None:
            raise FlightError("That piece does not belong to that transaction.")
    else:
        has_pieces = connection.execute(
            "SELECT 1 FROM transaction_splits WHERE parent_transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if has_pieces is not None:
            raise FlightError(WHOLE_RECEIPT_MESSAGE)

    if is_in_confirmed_pair(connection, transaction_id):
        raise FlightError(TRANSFER_MESSAGE)
    _refuse_if_it_follows_a_purchase(connection, transaction_id, split_id)


def _refuse_if_it_follows_a_purchase(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> None:
    """Refuse to change the flight of a refund that has its purchase's flight.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.

    Raises:
        FlightError: If the refund's link works, saying what to do instead.
    """
    refusal = refund_guards.refusal_for_edit(
        connection, (transaction_id, split_id), "flight"
    )
    if refusal is not None:
        raise FlightError(refusal)


def link_ticket(
    connection: sqlite3.Connection,
    flight_id: int,
    transaction_id: int,
    split_id: int | None = None,
) -> None:
    """Link a bank row (or one piece of a split receipt) to a flight.

    The row leaves the Map's bubbles; every other page still counts it.

    Args:
        connection: An open connection from `db.connect()`.
        flight_id: The flight the row paid for.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.

    Raises:
        FlightError: If the flight is unknown, the row is already on a
            flight, is in a confirmed transfer, is a whole split receipt, or
            the piece belongs to another row. Nothing is stored.
    """
    with db.write_transaction(connection):
        _require_flight(connection, flight_id)
        _check_ticket_row(connection, transaction_id, split_id)
        if _find_link(connection, transaction_id, split_id) is not None:
            raise FlightError(ALREADY_ON_A_FLIGHT_MESSAGE)
        connection.execute(
            "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
            " VALUES (?, ?, ?)",
            (flight_id, transaction_id, split_id),
        )


def _find_link(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> int | None:
    """Find the link holding a row or piece.

    Args:
        connection: An open connection.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.

    Returns:
        The `flight_link_id`, or None when the row is not on a flight.
    """
    if split_id is None:
        found = connection.execute(
            "SELECT flight_link_id FROM flight_links"
            " WHERE transaction_id = ? AND split_id IS NULL",
            (transaction_id,),
        ).fetchone()
    else:
        found = connection.execute(
            "SELECT flight_link_id FROM flight_links WHERE split_id = ?",
            (split_id,),
        ).fetchone()
    return None if found is None else int(found["flight_link_id"])


def unlink_ticket(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None = None
) -> None:
    """Take a row (or piece) off its flight.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.
        split_id: The piece, or None for a whole row.

    Raises:
        FlightError: If the row is not on a flight, or is a refund that is only there
            because its purchase is, or is deleted.
    """
    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id, FlightError)
        _refuse_if_it_follows_a_purchase(connection, transaction_id, split_id)
        link_id = _find_link(connection, transaction_id, split_id)
        if link_id is None:
            raise FlightError("That row is not on a flight.")
        connection.execute(
            "DELETE FROM flight_links WHERE flight_link_id = ?", (link_id,)
        )


# ---------------------------------------------------------------------------
# Reads for the page
# ---------------------------------------------------------------------------


def list_flights(connection: sqlite3.Connection) -> pd.DataFrame:
    """List every flight, whatever the dates or person filters.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A frame with the stored fields of each flight, oldest departure
        first. It keeps its columns when empty.
    """
    rows = connection.execute(
        "SELECT " + ", ".join(_FLIGHT_LIST_COLUMNS) + " FROM flights"
        " ORDER BY depart_date, flight_id"
    ).fetchall()
    return queries.to_frame(
        [dict(row) for row in rows], _FLIGHT_LIST_COLUMNS, _FLIGHT_LIST_DTYPES
    )


def list_flight_rows(
    connection: sqlite3.Connection, flight_id: int, currency: str
) -> pd.DataFrame:
    """List the bank rows (and pieces) linked to one flight.

    Args:
        connection: An open connection from `db.connect()`.
        flight_id: The flight.
        currency: The reporting currency for the amounts.

    Returns:
        A frame with the standard transaction columns, read from the view.
    """
    return queries.get_flight_rows(connection, currency, flight_id)
