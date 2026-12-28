"""Compare a whole database, and every figure of the app, before and after a change.

Deleting a transaction promises that nothing is different while nothing is deleted, and
that Restore gives everything back. Two collections prove that:

- `tables`: the contents of every table;
- `figures`: every figure the app works out, for everybody and for each person. Most of
  them come from `whole_answers.py`; the lists that do not hang on dates are added here.

`build_every_kind` makes a small household with one row of each kind that deleting
treats differently. It is small so that all figures
can be collected quickly. Everything here is invented.
"""

import dataclasses
import datetime
import sqlite3
from dataclasses import dataclass

import whole_answers
from conftest import FIXED_UPLOAD_TIME, add_brokerage_row, capital_one_card_file

from finance import (
    categories,
    category_jobs,
    claude_suggestions,
    duplicate_pairs,
    duplicates,
    extra_categories,
    flights,
    items,
    manual_entries,
    map_corrections,
    past_values,
    places,
    queries,
    records,
    refund_choice,
    refund_links,
    splits,
    transfers,
    uploads,
)

AS_OF = whole_answers.AS_OF
NOW = datetime.datetime(2026, 12, 26, 12, 0)
ALL_DATES = queries.Filters(datetime.date(1990, 1, 1), datetime.date(2027, 12, 31))

# The jobs write these again on every run: a new number, and the time of the run.
_WRITTEN_AGAIN = {
    "category_suggestions": ("suggestion_id",),
    "category_job_runs": ("finished_at",),
}


def tables(connection: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Read the contents of every table, in an order that does not depend on chance.

    Args:
        connection: The database.

    Returns:
        Table name -> its rows, without the columns the jobs write again on every run.
    """
    names = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    found = {}
    for (name,) in names:
        left_out = _WRITTEN_AGAIN.get(name, ())
        # A table's name cannot be a `?`. These names come from the database itself.
        rows = [dict(row) for row in connection.execute(f'SELECT * FROM "{name}"')]
        kept = [
            tuple(value for column, value in row.items() if column not in left_out)
            for row in rows
        ]
        found[name] = sorted(kept, key=repr)
    return found


def figures(
    connection: sqlite3.Connection, ids: tuple[str, str] = whole_answers.IDS_IN_ANSWERS
) -> dict[str, str]:
    """Collect every figure, as text.

    Args:
        connection: The household's database.
        ids: The two people's ids.

    Returns:
        What it is -> the answer.
    """
    found = whole_answers.collect_figures(connection, ids)
    return _as_texts(found | _lists(connection))


def _lists(connection: sqlite3.Connection) -> dict[str, object]:
    """Collect the lists that `whole_answers.py` does not have."""
    all_kinds = (duplicates.WAITING, duplicates.CONFIRMED, duplicates.KEPT_BOTH)
    return {
        "categories": categories.list_categories(connection),
        "duplicates waiting": duplicates.count_waiting(connection),
        "duplicate pairs": duplicate_pairs.list_pairs(connection, all_kinds),
        "transfer pairs": transfers.list_pairs(connection, ALL_DATES),
        "transfer choices": transfers.list_choices(connection),
        "Claude's rows": claude_suggestions.list_waiting_rows(connection),
        "items to choose": items.list_item_choices(connection),
    }


def _as_texts(found: dict[str, object]) -> dict[str, str]:
    """Write each answer as text."""
    return {name: whole_answers.as_text(value) for name, value in found.items()}


@dataclass(frozen=True)
class Household:
    """The numbers of the rows `build_every_kind` made.

    Attributes:
        plain: An ordinary card purchase with nothing on it.
        decorated: One with a category, extras, a note, people and a place, all by hand.
        sent: The money-out half of a transfer from one person to the other.
        received: Its money-in half.
        invested: The bank half of a transfer to a brokerage account.
        purchase: A purchase of 100.00 in March with a refund.
        refund: Its refund of 40.00, which arrived in April.
        receipt: A receipt in three pieces; one belongs to an item, one to a flight, and
            one has a refund.
        piece_refund: The refund of that third piece.
        item_cost: A purchase that belongs to the same item.
        ticket: A purchase that belongs to the same flight.
        typed: A row typed in by hand, on the account that only has such rows.
        monthly: One of the charges of a monthly subscription.
        known_shop: The only row that teaches the app a shop's category.
        item: The item.
        flight: The flight.
        place: The place of `decorated`.
        card: The card account.
    """

    plain: int
    decorated: int
    sent: int
    received: int
    invested: int
    purchase: int
    refund: int
    receipt: int
    piece_refund: int
    item_cost: int
    ticket: int
    typed: int
    monthly: int
    known_shop: int
    item: int
    flight: int
    place: int
    card: int


# `(date, text, money out, money in)`, as a card file has them.
_CARD_ROWS = [
    ("2026-03-02", "CORNER BAKERY", "84.20", ""),
    ("2026-03-05", "LANTERN HALL", "61.07", ""),
    ("2026-03-28", "BOOT ROOM", "100.00", ""),
    ("2026-04-09", "BOOT ROOM REFUND", "", "40.00"),
    ("2026-05-04", "GENERAL STORE", "90.01", ""),
    ("2026-05-20", "GENERAL STORE REFUND", "", "10.00"),
    ("2026-06-01", "DESK MAKER", "250.00", ""),
    ("2026-06-11", "SAMPLE AIR", "420.50", ""),
    ("2026-07-15", "TILE WORKSHOP", "33.00", ""),
    ("2026-08-15", "TILE WORKSHOP", "35.00", ""),
    *[(f"2026-{month:02d}-10", "STREAM BOX", "12.99", "") for month in range(3, 9)],
]


def _account(connection: sqlite3.Connection, name: str, owner: str, **more: str) -> int:
    """Add an invented account in dollars."""
    return records.add_account(connection, name, "Test Bank", owner, "USD", **more)


def _row_of(connection: sqlite3.Connection, text: str) -> int:
    """Give the first row with this text."""
    return connection.execute(
        "SELECT MIN(transaction_id) FROM transactions WHERE description = ?", (text,)
    ).fetchone()[0]


def _add_transfers(connection: sqlite3.Connection, ids: tuple[str, str]) -> None:
    """Add one transfer between the two people, and one to a brokerage account."""
    first = _account(connection, "First Checking", ids[0], account_type="checking")
    second = _account(connection, "Second Checking", ids[1], account_type="checking")
    broker = _account(
        connection, "First Brokerage", ids[0], export_format="schwab_brokerage"
    )
    march = datetime.date(2026, 3, 1)
    for account, day, cents, text in (
        (first, march, 500000, "WAGES"),
        (first, march, -30000, "SENT TO SECOND"),
        (second, march + datetime.timedelta(days=2), 30000, "FROM FIRST"),
        (first, datetime.date(2026, 4, 1), -70000, "TO THE BROKER"),
    ):
        records.add_transaction(connection, account, day, cents, "USD", text)
    add_brokerage_row(connection, broker, "2026-04-02", "Funds Received", 70000)
    found = transfers.detect_transfers(connection, NOW)
    assert found.pairs_added == 2
    # A known balance, so this account's past balances are worked out from its rows.
    past_values.add_past_value(
        connection, first, datetime.date(2026, 12, 1), "1500.00", AS_OF, NOW
    )


def _break_up(connection: sqlite3.Connection, receipt: int, refund: int) -> list[int]:
    """Break the receipt up, and link the refund to its third piece."""
    pieces = splits.split_transaction(
        connection,
        receipt,
        [
            splits.SplitPiece(-4000, "household", notes="the first piece"),
            splits.SplitPiece(-3001, "transport"),
            splits.SplitPiece(-2000, "snacks"),
        ],
        NOW,
    )
    refund_links.link(connection, (refund, None), (receipt, pieces[2]), NOW)
    return pieces


def _decorate(connection: sqlite3.Connection, row: int, person: str) -> int:
    """Put everything on one row that can be chosen by hand, and give its place."""
    place = places.add_place(connection, "Lantern Hall", 47.5, 9.7)
    extra_categories.save_categories(
        connection, row, None, "gifts", ["dining", "misc"], False
    )
    records.save_correction(connection, row, None, "notes", "for the party")
    records.save_correction(connection, row, None, "paid_by", person)
    map_corrections.set_place(connection, row, None, place)
    return place


def build_every_kind(
    connection: sqlite3.Connection, ids: tuple[str, str] = whole_answers.IDS_IN_ANSWERS
) -> Household:
    """Fill an empty database with one row of every kind.

    Args:
        connection: A database with two people and `conftest`'s categories.
        ids: The two people's ids.

    Returns:
        The numbers of what was made.
    """
    card = _account(connection, "First Card", ids[0], export_format="capital_one_card")
    uploads.load_upload(
        connection,
        card,
        "card.csv",
        capital_one_card_file(_CARD_ROWS),
        FIXED_UPLOAD_TIME,
    )
    _add_transfers(connection, ids)
    cash = _account(connection, "Second Cash", ids[1])
    problems = manual_entries.add_manual_entry_from_form(
        connection, "2026-05-02", cash, "out", "19.99", "FLEA MARKET", "shopping"
    )
    assert problems == []

    rows = {text: _row_of(connection, text) for _, text, _, _ in _CARD_ROWS}
    purchase, refund = rows["BOOT ROOM"], rows["BOOT ROOM REFUND"]
    records.save_correction(connection, purchase, None, "category", "shopping")
    records.save_correction(connection, refund, None, "category", "misc")
    refund_links.link(connection, (refund, None), (purchase, None), NOW)

    receipt, piece_refund = rows["GENERAL STORE"], rows["GENERAL STORE REFUND"]
    pieces = _break_up(connection, receipt, piece_refund)
    item = items.add_item(connection, "Desk")
    items.link_transaction(connection, rows["DESK MAKER"], item, "purchase")
    items.link_transaction(connection, receipt, item, "cost", pieces[0])
    flights.save_airport(connection, "AKL", "Auckland", -37.0, 174.8)
    flights.save_airport(connection, "PDX", "Portland", 45.6, -122.6)
    flight = flights.add_flight(
        connection, "AKL", "PDX", "one_way", datetime.date(2026, 7, 1), None, ids[0]
    )
    flights.link_ticket(connection, flight, rows["SAMPLE AIR"])
    flights.link_ticket(connection, flight, receipt, pieces[1])
    # The shop's other row takes its category from this one (shop memory).
    records.save_correction(
        connection, rows["TILE WORKSHOP"], None, "category", "household"
    )
    place = _decorate(connection, rows["LANTERN HALL"], ids[1])
    category_jobs.run_jobs(connection, NOW)
    return Household(
        plain=rows["CORNER BAKERY"],
        decorated=rows["LANTERN HALL"],
        sent=_row_of(connection, "SENT TO SECOND"),
        received=_row_of(connection, "FROM FIRST"),
        invested=_row_of(connection, "TO THE BROKER"),
        purchase=purchase,
        refund=refund,
        receipt=receipt,
        piece_refund=piece_refund,
        item_cost=rows["DESK MAKER"],
        ticket=rows["SAMPLE AIR"],
        typed=_row_of(connection, "FLEA MARKET"),
        monthly=rows["STREAM BOX"],
        known_shop=rows["TILE WORKSHOP"],
        item=item,
        flight=flight,
        place=place,
        card=card,
    )


def main_figures(
    connection: sqlite3.Connection, ids: tuple[str, ...] = whole_answers.IDS_IN_ANSWERS
) -> dict[str, str]:
    """Collect every kind of figure once, in dollars and over all dates.

    `figures` asks the same questions again for other periods and in euros, which takes
    several times as long.

    Args:
        connection: The household's database.
        ids: The people to ask for one by one.

    Returns:
        As `figures`.
    """
    found = whole_answers._whole_household(connection) | _lists(connection)
    found |= whole_answers._balances(connection) | whole_answers._refunds(connection)
    read_rows = whole_answers.shared_reader()
    # Everybody with both ways of counting refunds, and each person with one of them.
    choices = [(queries.EVERYONE, refunds) for refunds in refund_choice.REFUND_CHOICES]
    choices += [(person, queries.WITH_PURCHASE) for person in ids]
    for person, refunds in choices:
        filters = dataclasses.replace(ALL_DATES, person=person, refunds=refunds)
        answers = whole_answers._filtered_figures(connection, filters, read_rows)
        for name, value in answers.items():
            found[f"{name}: {person}, {refunds}"] = value
    return _as_texts(found)


def remove_for_real(connection: sqlite3.Connection, transaction_ids: list[int]) -> None:
    """Take rows out of a database as if they had never arrived. For a test's copy only.

    The app never does this. It is the yardstick for deleting: a deleted row must count
    exactly as much as a row that was never there.

    Args:
        connection: The copy.
        transaction_ids: The rows to remove, with everything that hangs on them.
    """
    triggers = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
    ).fetchall()
    for (name,) in triggers:
        connection.execute(f'DROP TRIGGER "{name}"')
    connection.execute("PRAGMA foreign_keys = OFF")
    for table, column in (
        ("refund_links", "refund_transaction_id"),
        ("refund_links", "purchase_transaction_id"),
        ("transfer_pairs", "out_transaction_id"),
        ("transfer_pairs", "in_transaction_id"),
        ("item_links", "transaction_id"),
        ("flight_links", "transaction_id"),
        ("extra_categories", "transaction_id"),
        ("category_suggestions", "transaction_id"),
        ("monthly_charges", "transaction_id"),
        ("overrides", "transaction_id"),
        ("transaction_splits", "parent_transaction_id"),
        ("transactions", "transaction_id"),
    ):
        for transaction_id in transaction_ids:
            connection.execute(
                f"DELETE FROM {table} WHERE {column} = ?", (transaction_id,)
            )
    connection.execute("PRAGMA foreign_keys = ON")
    category_jobs.run_jobs(connection, NOW)


def differences(before: dict, after: dict) -> list[str]:
    """Name the answers or tables that are not the same.

    Args:
        before: From `tables` or `figures`.
        after: The same, later.

    Returns:
        Their names, in order; empty when nothing changed.
    """
    names = sorted(set(before) | set(after))
    return [name for name in names if before.get(name) != after.get(name)]
