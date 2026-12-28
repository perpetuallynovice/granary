"""Tests for when the app counts as empty and shows its first steps.

One forgotten kind of row would hide somebody's money behind the start page, so each
kind is tried alone. All data is invented.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import add_brokerage_row
from investment_stand_in import add_brokerage

from finance import (
    deleted,
    flights,
    past_values,
    places,
    queries,
    records,
)

DAY = datetime.date(2026, 3, 1)


def account(connection: sqlite3.Connection) -> int:
    """Add an account, which draws no chart by itself."""
    return records.add_account(connection, "Everyday", "Bank", "p1", "USD")


def add_row(connection: sqlite3.Connection) -> int:
    """Add one transaction."""
    return records.add_transaction(
        connection, account(connection), DAY, -1_234, "USD", "SHOP"
    )


def add_deleted_row(connection: sqlite3.Connection) -> None:
    """Add one transaction and delete it."""
    deleted.delete(connection, [add_row(connection)])


def add_activity(connection: sqlite3.Connection) -> None:
    """Add one row of a brokerage account."""
    broker = add_brokerage(connection, "Funds", "p1")
    add_brokerage_row(connection, broker, DAY.isoformat(), "Wire Sent", -5_000)


def add_past_value(connection: sqlite3.Connection) -> None:
    """Type one past balance."""
    past_values.add_past_value(
        connection, account(connection), DAY, "10.00", datetime.date(2026, 6, 1)
    )


def add_balance(connection: sqlite3.Connection) -> None:
    """Store a balance as a bank sync does."""
    connection.execute(
        "INSERT INTO balance_snapshots (account_id, service, as_of_date, fetched_at,"
        " balance_cents, currency, signs_proven)"
        " VALUES (?, 'simplefin', ?, '2026-03-01T10:00:00', 5000, 'USD', 1)",
        (account(connection), DAY.isoformat()),
    )


def add_stay(connection: sqlite3.Connection) -> None:
    """Add a place and a stay there."""
    place = places.add_place(connection, "Testville", 1.0, 2.0)
    places.add_stay(connection, place, "p1", DAY, DAY)


def add_flight(connection: sqlite3.Connection) -> None:
    """Add a flight between two airports."""
    for code in ("AAA", "BBB"):
        flights.save_airport(connection, code, code, 1.0, 2.0)
    flights.add_flight(
        connection, "AAA", "BBB", flights.ONE_WAY, DAY, person_ids=["p1"]
    )


@pytest.mark.parametrize(
    "add",
    [
        add_row,
        add_deleted_row,
        add_activity,
        add_past_value,
        add_balance,
        add_stay,
        add_flight,
    ],
)
def test_each_kind_of_row_alone_ends_the_start(
    connection: sqlite3.Connection, add: Callable[[sqlite3.Connection], object]
) -> None:
    """Check: each kind of row alone ends the start."""
    assert queries.can_show_start(connection)
    add(connection)
    assert not queries.can_show_start(connection)


def test_accounts_and_places_alone_do_not(connection: sqlite3.Connection) -> None:
    """Check: neither of them puts anything on Overview."""
    account(connection)
    places.add_place(connection, "Testville", 1.0, 2.0)
    assert queries.can_show_start(connection)
