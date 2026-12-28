"""Invented households of every size to try: nobody's rows, one, two, three, eight.

People are added on Settings, where their colors are chosen and somebody can be marked
as moved out. So nothing may count on there being exactly two.
"""

import datetime
import sqlite3
from pathlib import Path

from household import THREE_IDS, add_set, start_people
from investment_stand_in import add_brokerage, save_day

from finance import db, flights, people, places, records, transfers

TODAY = datetime.date.today()
# Far enough back that no row lies in the future, near enough for every usual date.
START = TODAY - datetime.timedelta(days=40)
HOME = ("AKL", "Auckland", -37.0, 174.8)
AWAY = ("LIS", "Lisbon", 38.8, -9.1)


def _add_money(connection: sqlite3.Connection, owner: str) -> int:
    """Give an owner a checking account with a salary and a purchase."""
    account = records.add_account(
        connection, f"Checking {owner}", "Bank", owner, "USD", account_type="checking"
    )
    for cents, text, category in (
        (300_000, "SALARY", "salary"),
        (-4_550, "SHOP", "food"),
        (-1_000, "SOMETHING", None),
    ):
        row = records.add_transaction(connection, account, START, cents, "USD", text)
        if category:
            records.set_override(connection, row, category)
    return account


def _add_life(connection: sqlite3.Connection, owners: list[str]) -> None:
    """Give each owner money, savings, a stay and a flight."""
    for airport in (HOME, AWAY):
        flights.save_airport(connection, *airport)
    place = places.add_place(connection, "Lisbon", 38.7, -9.1)
    accounts = [_add_money(connection, owner) for owner in owners]
    for number, owner in enumerate(owners):
        savings = add_brokerage(connection, f"Funds {owner}", owner)
        save_day(connection, savings, START.isoformat(), 500_000 + number)
        day = START + datetime.timedelta(days=number)
        places.add_stay(connection, place, owner, day, day)
        flights.add_flight(
            connection, "AKL", "LIS", "one_way", day, None, owner, 50_000, "USD"
        )
    # Every owner sends the next one money, so with three it goes around in a ring.
    for number, account in enumerate(accounts[: len(owners)]):
        receiver = accounts[(number + 1) % len(accounts)]
        if receiver == account:
            continue
        cents = 10_000 + number
        records.add_transaction(connection, account, START, -cents, "USD", "TO")
        records.add_transaction(connection, receiver, START, cents, "USD", "FROM")
    transfers.detect_transfers(connection)


def _nobody(connection: sqlite3.Connection) -> None:
    """A new database: one person called "Me", and no rows."""


def _one(connection: sqlite3.Connection) -> None:
    """One person with rows."""
    start_people(connection, ("solo",), ("Ondine",))
    _add_life(connection, ["solo"])


def _three(connection: sqlite3.Connection) -> None:
    """Three people with rows, two of them also together, and all three."""
    household = start_people(connection, THREE_IDS)
    pair = add_set(connection, *THREE_IDS[:2])
    _add_life(connection, [*THREE_IDS, pair, household.everyone_id])


def _two(connection: sqlite3.Connection) -> None:
    """Two people with rows, alone and together; one of them has moved out."""
    household = start_people(connection)
    _add_life(connection, [*household.person_ids, household.everyone_id])
    people.mark_moved_out(connection, household.person_ids[0])


def _eight(connection: sqlite3.Connection) -> None:
    """Eight people with rows: every color, two with grey, one who has moved out."""
    start_people(connection)
    for number in range(3, 9):
        color = people.free_color(people.read_household(connection))
        people.add_person(connection, f"Person {number}", color)
    household = people.read_household(connection)
    some = add_set(connection, *household.person_ids[2:5])
    _add_life(connection, [*household.person_ids, some, household.everyone_id])
    people.choose_color(connection, household.person_ids[3], "grey")
    people.mark_moved_out(connection, household.person_ids[4])


HOUSEHOLDS = {
    "new": _nobody,
    "one": _one,
    "two": _two,
    "three": _three,
    "eight": _eight,
}


def make(path: Path, size: str) -> None:
    """Store one of the households in a new database.

    Args:
        path: Where the file goes.
        size: A key of `HOUSEHOLDS`.
    """
    connection = db.connect(path)
    db.create_schema(connection)
    HOUSEHOLDS[size](connection)
    connection.close()
