"""Invented households that try what one person sees, and what comes back with a second.

`other_households.py` has small households of every size. The three here hold more:

- **One person with everything**: each kind of row the app knows, so that a page which
  forgot to hide something about people has something to show. The person's name stands
  nowhere else in the database, so a test can simply look for it.
- **Two people, one of whom has moved out**: money of both, and costs with a "For".
- **Three people with all four joint groups** they can have.

All amounts and names are invented.
"""

import datetime
import sqlite3

import other_households
from conftest import add_brokerage_row, seed_test_categories, store_rates
from everything_before import build_every_kind
from household import IDS, THREE_IDS, add_set, start_people
from investment_stand_in import add_brokerage

from finance import (
    brokerage_marks,
    cost_for,
    gift_for,
    outside_estimates,
    people,
    records,
    settings,
    splits,
)

ONLY_ID = "solo"
ONLY_NAME = "Quillonde"
TODAY = other_households.TODAY
START = other_households.START
STARTING_DAY = datetime.date(2026, 1, 1)


def _bank_row(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    text: str,
    category: str | None = None,
) -> int:
    """Add one bank row in dollars, with a category chosen by hand if one is given."""
    row = records.add_transaction(connection, account_id, START, cents, "USD", text)
    if category is not None:
        records.set_override(connection, row, category=category)
    return row


def _add_gifts_and_wires(connection: sqlite3.Connection, owner: str) -> None:
    """Add a gift to a bank account, marked brokerage money and an unmarked wire."""
    checking = records.add_account(
        connection, "Spare Checking", "Bank", owner, "USD", account_type="checking"
    )
    gift = _bank_row(connection, checking, 70_007, "FROM AN AUNT", "gifts")
    gift_for.set_gift(connection, gift, [owner])
    _bank_row(connection, checking, 1_239, "WHO KNOWS")

    broker = add_brokerage(connection, "Spare Funds", owner)
    day = START.isoformat()
    deposit = add_brokerage_row(connection, broker, day, "MoneyLink Deposit", 41_003)
    wire = add_brokerage_row(connection, broker, day, "Wire Sent", -52_009)
    add_brokerage_row(connection, broker, day, "Wire Sent", -63_011)
    gift_mark = brokerage_marks.Choice(brokerage_marks.GIFT, gift_for=[owner])
    sent_mark = brokerage_marks.Choice(brokerage_marks.SENT, sent_to=owner)
    brokerage_marks.mark(connection, deposit, gift_mark)
    brokerage_marks.mark(connection, wire, sent_mark)


def add_estimate(connection: sqlite3.Connection, person_id: str) -> int:
    """Store what somebody spent from an account outside the app; give its number."""
    typed = outside_estimates.Typed(
        person_id, "Old Bank", START, START, 12_345, "USD", [person_id]
    )
    return outside_estimates.save(connection, typed, TODAY)


def one_with_everything(connection: sqlite3.Connection) -> None:
    """Fill a new database with one person who has every kind of row.

    Args:
        connection: A database with the app's tables and nothing else.
    """
    seed_test_categories(connection)
    start_people(connection, (ONLY_ID,), (ONLY_NAME,))
    build_every_kind(connection, (ONLY_ID, ONLY_ID))
    other_households._add_life(connection, [ONLY_ID])
    _add_gifts_and_wires(connection, ONLY_ID)
    store_rates(connection, {(START.isoformat(), "USD"): 1_100_000})
    settings.set_starting_day(connection, STARTING_DAY, TODAY)


def two_one_moved_out(connection: sqlite3.Connection) -> None:
    """Fill a new database with two people; the second one has moved out.

    Args:
        connection: As for `one_with_everything`.
    """
    seed_test_categories(connection)
    household = start_people(connection)
    owners = [*household.person_ids, household.everyone_id]
    other_households._add_life(connection, owners)
    account = connection.execute("SELECT MIN(account_id) FROM accounts").fetchone()[0]
    whole = _bank_row(connection, account, -8_001, "FOR ONE OF THEM", "food")
    cost_for.set_for(connection, (whole, None), [IDS[1]])
    receipt = _bank_row(connection, account, -9_003, "RECEIPT", "food")
    pieces = splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-5_000, "food"), splits.SplitPiece(-4_003, "food")],
    )
    cost_for.set_for(connection, (receipt, pieces[0]), [IDS[0]])
    settings.set_starting_day(connection, STARTING_DAY, TODAY)
    people.mark_moved_out(connection, IDS[1])


def three_with_four_groups(connection: sqlite3.Connection) -> None:
    """Fill a new database with three people and money of every group they can have.

    Args:
        connection: As for `one_with_everything`.
    """
    seed_test_categories(connection)
    household = start_people(connection, THREE_IDS)
    first, second, third = THREE_IDS
    pairs = [
        add_set(connection, *pair)
        for pair in ((first, second), (first, third), (second, third))
    ]
    owners = [*THREE_IDS, *pairs, household.everyone_id]
    other_households._add_life(connection, owners)
    settings.set_starting_day(connection, STARTING_DAY, TODAY)
