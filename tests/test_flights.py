"""Tests for `finance/flights.py`: airports, flights, and ticket links.

All data is invented. A "row reference" is `(transaction_id, split_id)`, with
`split_id` None for a whole bank row.
"""

import datetime
import re
import sqlite3

import pytest
from household import NAMES, THREE_IDS, start_people

from finance import flights, people, records
from finance.flights import FlightError
from finance.splits import SplitPiece, split_transaction

DEPART = datetime.date(2026, 3, 14)
RETURN = datetime.date(2026, 4, 2)


@pytest.fixture
def world(connection: sqlite3.Connection) -> dict[str, int]:
    """One account and two stored airports, shared by the tests."""
    flights.save_airport(connection, "AAA", "Airport A", 10.0, 20.0)
    flights.save_airport(connection, "BBB", "Airport B", -30.0, 150.0)
    return {
        "account": records.add_account(
            connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
        )
    }


def add_row(connection: sqlite3.Connection, world: dict[str, int], cents: int) -> int:
    """Add one invented row on the account."""
    return records.add_transaction(
        connection, world["account"], DEPART, cents, "USD", "Invented airline"
    )


def add_one_way(connection: sqlite3.Connection) -> int:
    """Add a simple one-way flight and return its id."""
    return flights.add_flight(connection, "AAA", "BBB", flights.ONE_WAY, DEPART)


def link_count(connection: sqlite3.Connection) -> int:
    """Count the rows in `flight_links`."""
    return connection.execute("SELECT COUNT(*) FROM flight_links").fetchone()[0]


# --- Airports ---------------------------------------------------------------


def test_save_airport_adds_then_corrects(connection, world) -> None:
    """Saving a stored code again changes its name and coordinates."""
    flights.save_airport(connection, "ccc", "First name", 1.0, 2.0)
    assert flights.get_airport(connection, "CCC")["name"] == "First name"

    flights.save_airport(connection, "CCC", "Better name", 3.0, 4.0)
    airport = flights.get_airport(connection, "ccc")
    assert (airport["name"], airport["latitude"], airport["longitude"]) == (
        "Better name",
        3.0,
        4.0,
    )
    count = connection.execute("SELECT COUNT(*) FROM airports").fetchone()[0]
    assert count == 3


@pytest.mark.parametrize(
    ("code", "name", "latitude", "longitude"),
    [
        ("AK", "Short code", 1.0, 1.0),
        ("AKLX", "Long code", 1.0, 1.0),
        ("A1C", "Digit in code", 1.0, 1.0),
        ("CCC", "", 1.0, 1.0),
        ("CCC", "Bad latitude", 91.0, 1.0),
        ("CCC", "Bad longitude", 1.0, -181.0),
    ],
)
def test_save_airport_refuses_bad_values(
    connection, world, code, name, latitude, longitude
) -> None:
    """A bad code, name, or coordinate is refused and nothing is stored."""
    with pytest.raises(FlightError):
        flights.save_airport(connection, code, name, latitude, longitude)
    count = connection.execute("SELECT COUNT(*) FROM airports").fetchone()[0]
    assert count == 2


def test_get_airport_returns_none_for_an_unknown_code(connection, world) -> None:
    """An airport that was never stored is None, not an error."""
    assert flights.get_airport(connection, "ZZZ") is None


# --- Flights ----------------------------------------------------------------


def test_add_flight_defaults_to_both_travelers(connection, world) -> None:
    """With nobody chosen, the flight is for p1+p2."""
    flight_id = add_one_way(connection)
    stored = flights.list_flights(connection).iloc[0]
    assert stored["flight_id"] == flight_id
    assert stored["travelers"] == "p1+p2"
    assert stored["kind"] == "one_way"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"origin": "AAA", "destination": "ZZZ"},
        {"origin": "ZZZ", "destination": "BBB"},
        {"origin": "AAA", "destination": "AAA"},
        {"kind": "round_trip"},
        {"kind": "round_trip", "return_date": datetime.date(2026, 3, 1)},
        {"kind": "one_way", "return_date": RETURN},
        {"kind": "sideways"},
        {"travelers": "X"},
        {"manual_cost_cents": 5000},
        {"manual_cost_currency": "USD"},
        {"manual_cost_cents": -1, "manual_cost_currency": "USD"},
        {"manual_cost_cents": 100, "manual_cost_currency": "usd"},
    ],
)
def test_add_flight_refuses_bad_fields(connection, world, kwargs) -> None:
    """Each bad combination raises FlightError and stores nothing."""
    fields = {
        "origin": "AAA",
        "destination": "BBB",
        "kind": "one_way",
        "depart_date": DEPART,
    }
    fields.update(kwargs)
    with pytest.raises(FlightError):
        flights.add_flight(connection, **fields)
    assert flights.list_flights(connection).empty


def test_add_round_trip_with_a_manual_cost(connection, world) -> None:
    """A round trip keeps its return date and manual cost."""
    flights.add_flight(
        connection,
        "aaa",
        "bbb",
        flights.ROUND_TRIP,
        DEPART,
        return_date=RETURN,
        travelers="p2",
        manual_cost_cents=84000,
        manual_cost_currency="NZD",
    )
    stored = flights.list_flights(connection).iloc[0]
    assert stored["return_date"] == "2026-04-02"
    assert stored["travelers"] == "p2"
    assert (stored["manual_cost_cents"], stored["manual_cost_currency"]) == (
        84000,
        "NZD",
    )


def test_update_flight_has_the_same_refusals(connection, world) -> None:
    """An update that breaks a rule changes nothing."""
    flight_id = add_one_way(connection)
    with pytest.raises(FlightError):
        flights.update_flight(
            connection, flight_id, "AAA", "AAA", flights.ONE_WAY, DEPART
        )
    with pytest.raises(FlightError):
        flights.update_flight(
            connection, flight_id + 99, "AAA", "BBB", flights.ONE_WAY, DEPART
        )
    assert flights.list_flights(connection).iloc[0]["destination_code"] == "BBB"

    flights.update_flight(
        connection, flight_id, "BBB", "AAA", flights.ONE_WAY, RETURN, travelers="p1"
    )
    stored = flights.list_flights(connection).iloc[0]
    assert (stored["origin_code"], stored["depart_date"], stored["travelers"]) == (
        "BBB",
        "2026-04-02",
        "p1",
    )


def test_delete_flight_removes_links_but_never_rows(connection, world) -> None:
    """The ticket rows return to the bubbles; the bank rows are untouched."""
    flight_id = add_one_way(connection)
    ticket = add_row(connection, world, -84000)
    flights.link_ticket(connection, flight_id, ticket)

    flights.delete_flight(connection, flight_id)
    assert flights.list_flights(connection).empty
    assert link_count(connection) == 0
    row = connection.execute(
        "SELECT flight_id, amount_cents FROM v_effective_transactions"
        " WHERE transaction_id = ?",
        (ticket,),
    ).fetchone()
    assert (row["flight_id"], row["amount_cents"]) == (None, -84000)


def test_delete_flight_refuses_an_unknown_flight(connection, world) -> None:
    """Deleting twice gives a plain message."""
    with pytest.raises(FlightError):
        flights.delete_flight(connection, 12345)


# --- Ticket links -----------------------------------------------------------


def test_link_ticket_links_rows_and_pieces(connection, world) -> None:
    """A whole row and one piece of a split receipt can both be tickets."""
    flight_id = add_one_way(connection)
    whole = add_row(connection, world, -30000)
    receipt = add_row(connection, world, -10000)
    first, second = split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )

    flights.link_ticket(connection, flight_id, whole)
    flights.link_ticket(connection, flight_id, receipt, first)

    rows = flights.list_flight_rows(connection, flight_id, "USD")
    assert sorted(rows["amount_cents"]) == [-30000, -6000]
    assert second not in set(rows["split_id"].dropna())


def test_a_second_link_is_refused_and_names_the_choices(connection, world) -> None:
    """The message points to the round-trip choice and to Break Up."""
    first_flight = add_one_way(connection)
    second_flight = add_one_way(connection)
    ticket = add_row(connection, world, -50000)
    flights.link_ticket(connection, first_flight, ticket)

    with pytest.raises(FlightError) as caught:
        flights.link_ticket(connection, second_flight, ticket)
    assert "round-trip" in str(caught.value)
    assert "Break Up" in str(caught.value)
    assert link_count(connection) == 1


def test_link_ticket_refuses_a_confirmed_transfer_row(connection, world) -> None:
    """A transfer half can never be a ticket."""
    flight_id = add_one_way(connection)
    out_row = add_row(connection, world, -5000)
    other_account = records.add_account(
        connection, "Savings", "Test Bank", "p1", "USD", account_type="checking"
    )
    in_row = records.add_transaction(
        connection, other_account, DEPART, 5000, "USD", "Invented transfer in"
    )
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_row, in_row),
    )
    with pytest.raises(FlightError, match="transfer"):
        flights.link_ticket(connection, flight_id, out_row)
    assert link_count(connection) == 0


def test_link_ticket_refuses_a_whole_split_receipt(connection, world) -> None:
    """A broken-up receipt is linked through its pieces."""
    flight_id = add_one_way(connection)
    receipt = add_row(connection, world, -10000)
    split_transaction(connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)])
    with pytest.raises(FlightError, match="piece"):
        flights.link_ticket(connection, flight_id, receipt)


def test_link_ticket_refuses_a_piece_of_another_row(connection, world) -> None:
    """The piece must belong to the transaction given."""
    flight_id = add_one_way(connection)
    receipt = add_row(connection, world, -10000)
    other = add_row(connection, world, -2000)
    first, _ = split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    with pytest.raises(FlightError, match="does not belong"):
        flights.link_ticket(connection, flight_id, other, first)


def test_link_ticket_refuses_an_unknown_flight_or_row(connection, world) -> None:
    """Both an unknown flight and an unknown row give plain messages."""
    flight_id = add_one_way(connection)
    ticket = add_row(connection, world, -1000)
    with pytest.raises(FlightError):
        flights.link_ticket(connection, flight_id + 50, ticket)
    with pytest.raises(FlightError):
        flights.link_ticket(connection, flight_id, 99999)


def test_unlink_ticket_takes_a_row_off_its_flight(connection, world) -> None:
    """The row can then be linked to another flight."""
    first_flight = add_one_way(connection)
    second_flight = add_one_way(connection)
    ticket = add_row(connection, world, -1000)
    flights.link_ticket(connection, first_flight, ticket)

    flights.unlink_ticket(connection, ticket)
    assert link_count(connection) == 0
    flights.link_ticket(connection, second_flight, ticket)
    with pytest.raises(FlightError):
        flights.unlink_ticket(connection, add_row(connection, world, -1))


def test_list_flights_ignores_dates(connection, world) -> None:
    """The page lists every flight, oldest departure first."""
    flights.add_flight(connection, "AAA", "BBB", flights.ONE_WAY, RETURN)
    flights.add_flight(connection, "BBB", "AAA", flights.ONE_WAY, DEPART)
    listed = flights.list_flights(connection)
    assert list(listed["depart_date"]) == ["2026-03-14", "2026-04-02"]


def test_list_flights_keeps_its_columns_when_empty(connection, world) -> None:
    """An empty table still has columns."""
    assert "flight_id" in flights.list_flights(connection).columns


def test_re_uploading_the_same_csv_keeps_ticket_links(
    connection, world, make_account
) -> None:
    """A repeat upload adds no rows and removes no flight link."""
    from conftest import FIXED_UPLOAD_TIME, capital_one_card_file

    from finance import uploads

    card_id = make_account("capital_one_card")
    file_bytes = capital_one_card_file(
        [("2026-03-01", "INVENTED AIRLINE", "840.00", "")]
    )
    uploads.load_upload(
        connection, card_id, "card.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    ticket = connection.execute("SELECT transaction_id FROM transactions").fetchone()[0]
    flight_id = add_one_way(connection)
    flights.link_ticket(connection, flight_id, ticket)

    uploads.load_upload(
        connection, card_id, "card.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    rows = flights.list_flight_rows(connection, flight_id, "USD")
    assert list(rows["transaction_id"]) == [ticket]


@pytest.mark.parametrize(
    ("count", "message"),
    [
        (1, "Choose who flew."),
        (2, "Choose who flew: both, just Kira, or just Lennox."),
        # From three people on there are tick boxes, so the words are others.
        (3, "Tick at least one person."),
    ],
)
def test_an_unknown_traveler_is_refused_by_name(
    connection: sqlite3.Connection, count: int, message: str
) -> None:
    """Check: the message fits what this household is offered."""
    start_people(connection, THREE_IDS[:count], NAMES[:count])
    flights.save_airport(connection, "AAA", "Testville", 1.0, 2.0)
    flights.save_airport(connection, "BBB", "Sampleton", 3.0, 4.0)
    with pytest.raises(FlightError, match=f"^{re.escape(message)}$"):
        flights.add_flight(
            connection, "AAA", "BBB", flights.ONE_WAY, DEPART, travelers="somebody"
        )


@pytest.mark.parametrize(
    ("count", "everybody"), [(1, "p1"), (2, "p1+p2"), (3, "p1+p2+p3")]
)
def test_without_travelers_everybody_flew(
    connection: sqlite3.Connection, count: int, everybody: str
) -> None:
    """Check: leaving it out means the whole household, whatever its size."""
    start_people(connection, THREE_IDS[:count], NAMES[:count])
    flights.save_airport(connection, "AAA", "Testville", 1.0, 2.0)
    flights.save_airport(connection, "BBB", "Sampleton", 3.0, 4.0)
    add_one_way(connection)
    stored = connection.execute("SELECT travelers FROM flights").fetchone()
    assert stored["travelers"] == everybody


@pytest.mark.parametrize(
    ("count", "left", "flew"),
    [
        (2, [], "p1+p2"),
        (2, ["p1"], "p2"),
        (2, ["p2"], "p1"),
        (3, [], "p1+p2+p3"),
        (3, ["p1"], "p2+p3"),
        (3, ["p1", "p2"], "p3"),
    ],
)
def test_without_travelers_who_has_moved_out_did_not_fly(
    connection: sqlite3.Connection, count: int, left: list[str], flew: str
) -> None:
    """Check: a missing set is made only when the flight is saved."""
    start_people(connection, THREE_IDS[:count], NAMES[:count])
    flights.save_airport(connection, "AAA", "Testville", 1.0, 2.0)
    for person_id in left:
        people.mark_moved_out(connection, person_id)
    sets = "SELECT set_id FROM person_sets ORDER BY set_id"
    before = [row[0] for row in connection.execute(sets)]
    with pytest.raises(FlightError):
        add_one_way(connection)
    assert [row[0] for row in connection.execute(sets)] == before
    flights.save_airport(connection, "BBB", "Sampleton", 3.0, 4.0)
    add_one_way(connection)
    stored = connection.execute("SELECT travelers FROM flights").fetchone()
    assert stored["travelers"] == flew


def test_a_change_without_travelers_keeps_them(connection, world) -> None:
    """Check: marking and undoing leave a flight as it was."""
    flight_id = flights.add_flight(
        connection, "AAA", "BBB", flights.ONE_WAY, DEPART, travelers="p2"
    )
    read = "SELECT * FROM flights"
    before = tuple(connection.execute(read).fetchone())
    people.mark_moved_out(connection, "p2")
    assert tuple(connection.execute(read).fetchone()) == before
    flights.update_flight(connection, flight_id, "AAA", "BBB", flights.ONE_WAY, RETURN)
    assert connection.execute(read).fetchone()["travelers"] == "p2"


def test_people_of_a_flight_can_be_named_one_by_one(connection, world) -> None:
    """Check: adding and changing."""
    flight_id = flights.add_flight(
        connection, "AAA", "BBB", flights.ONE_WAY, DEPART, person_ids=["p2", "p1"]
    )
    read = "SELECT travelers FROM flights"
    assert connection.execute(read).fetchone()[0] == "p1+p2"
    flights.change_travelers(connection, flight_id, ["p2"])
    assert connection.execute(read).fetchone()[0] == "p2"
    for wrong in ([], ["X"]):
        with pytest.raises(FlightError):
            flights.change_travelers(connection, flight_id, wrong)
    with pytest.raises(FlightError, match="no longer exists"):
        flights.change_travelers(connection, 999, ["p1"])
    assert connection.execute(read).fetchone()[0] == "p2"


def test_a_flight_of_one_person_needs_no_name(connection) -> None:
    """Check: the only person is filled in when it is saved."""
    start_people(connection, ("p1",))
    for code in ("AAA", "BBB"):
        flights.save_airport(connection, code, code, 1.0, 2.0)
    flight = ("AAA", "BBB", flights.ONE_WAY, DEPART)
    flights.add_flight(connection, *flight, person_ids=[])
    assert connection.execute("SELECT travelers FROM flights").fetchone()[0] == "p1"
    people.add_person(connection, "Newcomer", "pink")
    with pytest.raises(FlightError):
        flights.add_flight(connection, *flight, person_ids=[])
