"""An invented two-year household, for trying the queries and screens.

EVERYTHING here is invented (constitution, PRIVACY): "Sample Bank", made-up
merchants, made-up amounts. It never touches real data, and it refuses to run
on a database that already holds any accounts or transactions, so real and
invented data can never mix.

The expected totals stand in `tests/test_sample_data.py`, worked out by hand from the
tables below. To change an amount or a date here, work the figures out by hand again and
change that file first, so that a mistake here cannot confirm itself.

Run it from the repository root:

    python -m finance.sample_data data/sample.db

The command adds a second layer for the redesigned pages
(`sample_redesign.py`), dated from today or from `--as-of YYYY-MM-DD`.

Every row of THIS module is fixed data written below: no randomness and no
"today", so two runs always give identical databases. All its rows are manual entries
(typed in, not uploaded), made through the same `records` functions the app uses.
"""

import argparse
import datetime
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from finance import (
    categories,
    category_jobs,
    db,
    flights,
    items,
    map_corrections,
    people,
    places,
    real_database,
    records,
    rules,
    sample_redesign,
    splits,
    transfers,
)

SAMPLE_BANK = "Sample Bank"

# The two invented people: (name, color family). Their ids can be given to
# `create_sample_household`, because nothing may depend on what an id looks like.
SAMPLE_PEOPLE = [("Kira", "green"), ("Lennox", "pink")]
SAMPLE_PERSON_IDS = ("p1", "p2")

# Who a row of the tables below belongs to: a place in `Household.owner_ids`, which
# lists the people and then everybody together. So no table names an id.
FIRST, SECOND, TOGETHER = 0, 1, 2

# Recurring rows repeat every month for 18 months: January 2025 to June 2026.
FIRST_SAMPLE_MONTH = (2025, 1)
SAMPLE_MONTH_COUNT = 18

MONTHS_PER_YEAR = 12

# The category list the sample starts with: (category, group).
# An ordinary list with a few groups, so that every page has something to group by.
SAMPLE_CATEGORIES = [
    ("Phone", "Subscriptions"),
    ("Insurance", "Subscriptions"),
    ("Digital", "Subscriptions"),
    ("Groceries", "Food"),
    ("Eating Out", "Food"),
    ("Gas", "Getting around"),
    ("Transportation", "Getting around"),
    ("Flights", "Travel"),
    ("Lodging", "Travel"),
    ("Fun", "Fun"),
    ("Fitness", "Fun"),
    ("Other shopping", "Stuff"),
    ("Health", "Life admin"),
    ("Admin & Fees", "Life admin"),
    ("Cash", "Life admin"),
    ("Rent", "Housing"),
    ("Utilities", "Housing"),
    ("Van", "One-offs"),
    ("Moving", "One-offs"),
    ("Business", "Business"),
    ("Gifts", "Gifts"),
    ("Salary", categories.INCOME_GROUP),
]

# The sample's two rules: (text, category, needs review). The first names the
# monthly phone bill, which is NOT given a category by hand: it is found as a
# monthly charge and the rule names it (Subscriptions > Phone). The second
# asks for review, so the superstore receipt waits on the Review page.
SAMPLE_RULES = [
    ("SAMPLE MOBILE AND INTERNET", "Phone", False),
    ("SAMPLE SUPERSTORE", "Groceries", True),
]


@dataclass(frozen=True)
class SampleAccount:
    """One invented account.

    Attributes:
        name: The account name (unique).
        owner: `FIRST` or `SECOND`.
        currency: Three capital letters.
        export_format: A format key (used here only to test the type
            suggestion), or None for a manual-only account.
        account_type: An explicit type, or None to let the format decide.
    """

    name: str
    owner: int
    currency: str
    export_format: str | None
    account_type: str | None


@dataclass(frozen=True)
class RecurringRow:
    """A row that repeats every month.

    Attributes:
        day: Day of the month.
        account: The account's name.
        cents: Whole cents; money out is negative.
        description: The bank-style description text.
        category: The category to store, or None to leave it to a rule.
    """

    day: int
    account: str
    cents: int
    description: str
    category: str | None


@dataclass(frozen=True)
class OneOffRow:
    """A single event.

    Attributes:
        label: The row's short name in this file ("O1" to "O22").
        date: The transaction date.
        account: The account's name.
        cents: Whole cents; money out is negative.
        description: The bank-style description text.
        category: The category to store, or None for none.
        money_in_kind: `refund` or `income` to change the default, or None.
    """

    label: str
    date: datetime.date
    account: str
    cents: int
    description: str
    category: str | None = None
    money_in_kind: str | None = None


@dataclass(frozen=True)
class SampleSummary:
    """How much the sample created.

    Attributes:
        accounts: Number of accounts.
        transactions: Number of bank rows (a split parent counts once).
        split_pieces: Number of split pieces.
        items: Number of items.
        item_links: Number of transactions linked to items.
        places: Number of places (countries and cities).
        stays: Number of stays.
        airports: Number of airports.
        flights: Number of flights.
        flight_links: Number of ticket rows linked to flights.
        transfer_pairs: Number of transfer pairs found (step 6).
    """

    accounts: int
    transactions: int
    split_pieces: int
    items: int
    item_links: int
    places: int
    stays: int
    airports: int
    flights: int
    flight_links: int
    transfer_pairs: int


@dataclass(frozen=True)
class SampleAirport:
    """One invented airport.

    Attributes:
        code: Three capital letters.
        name: The airport's name.
        latitude: Degrees north.
        longitude: Degrees east.
    """

    code: str
    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class SampleFlight:
    """One invented flight.

    Attributes:
        label: The flight's short name in this file, such as "F1".
        origin: Departure airport code.
        destination: Arrival airport code.
        kind: `one_way` or `round_trip`.
        depart: Departure date.
        return_date: Return date for a round trip, else None.
        travelers: `FIRST`, `SECOND` or `TOGETHER`.
        ticket_labels: One-off row labels linked as its tickets.
        manual_cost_cents: A typed-in cost in cents, or None (USD).
    """

    label: str
    origin: str
    destination: str
    kind: str
    depart: datetime.date
    return_date: datetime.date | None
    travelers: int
    ticket_labels: tuple[str, ...]
    manual_cost_cents: int | None = None


@dataclass(frozen=True)
class SamplePlace:
    """One invented place for the Map.

    Attributes:
        name: The place name (unique, ignoring capitals).
        latitude: Degrees north; a rough map position, not an address.
        longitude: Degrees east.
        parent: The name of the country this city sits under, or None.
    """

    name: str
    latitude: float
    longitude: float
    parent: str | None


@dataclass(frozen=True)
class SampleStay:
    """One invented stay: who was at a place, and when.

    Attributes:
        place: The place's name.
        person: `FIRST`, `SECOND` or `TOGETHER`.
        start: The first day.
        end: The last day, or None for a stay that is still going.
    """

    place: str
    person: int
    start: datetime.date
    end: datetime.date | None


SAMPLE_ACCOUNTS = [
    SampleAccount("K Checking", FIRST, "USD", "capital_one_360_checking", None),
    SampleAccount("K Card", FIRST, "USD", "capital_one_card", None),
    SampleAccount("K Savings", FIRST, "USD", "capital_one_360_checking", "savings"),
    SampleAccount("L Checking", SECOND, "USD", "schwab_checking", None),
    SampleAccount("L Card", SECOND, "USD", "capital_one_card", None),
    SampleAccount("L NZ Account", SECOND, "NZD", None, None),
]

# A believable month for two people: 9,000.00 of pay and 3,610.00 of regular
# spending. Each card is paid off in full on the 25th, so each card payment
# equals that card's spending for the month (K Card: eating out 280 + gas 160;
# L Card: groceries 650 + phone 140) and card balances stay at zero.
RECURRING_ROWS = [
    RecurringRow(1, "L Checking", 420000, "SAMPLE EMPLOYER L PAYROLL", "Salary"),
    RecurringRow(1, "K Checking", -220000, "SAMPLE PROPERTY RENT", "Rent"),
    RecurringRow(3, "K Checking", -18000, "SAMPLE POWER AND WATER", "Utilities"),
    RecurringRow(5, "L Card", -14000, "SAMPLE MOBILE AND INTERNET", None),
    RecurringRow(8, "L Card", -65000, "SAMPLE GROCER", "Groceries"),
    RecurringRow(12, "K Card", -28000, "SAMPLE DINER", "Eating Out"),
    RecurringRow(15, "K Checking", 480000, "SAMPLE EMPLOYER K PAYROLL", "Salary"),
    RecurringRow(18, "K Card", -16000, "SAMPLE FUEL STOP", "Gas"),
    RecurringRow(20, "K Checking", -100000, "TRANSFER TO SAVINGS", "transfer"),
    RecurringRow(20, "K Savings", 100000, "TRANSFER FROM CHECKING", "transfer"),
    RecurringRow(25, "K Checking", -44000, "CARD PAYMENT", "transfer"),
    RecurringRow(25, "K Card", 44000, "PAYMENT THANK YOU", "transfer"),
    RecurringRow(25, "L Checking", -79000, "CARD PAYMENT", "transfer"),
    RecurringRow(25, "L Card", 79000, "PAYMENT THANK YOU", "transfer"),
]

# The time recorded on the transfer pairs the sample finds. A fixed value (the
# day after the last sample month) keeps two runs identical; using the real
# clock would make every sample database slightly different.
SAMPLE_PAIRS_FOUND_AT = datetime.datetime(2026, 7, 1, 9, 0)


def _date(year: int, month: int, day: int) -> datetime.date:
    """Shorten `datetime.date(...)` so the table below stays readable."""
    return datetime.date(year, month, day)


ONE_OFF_ROWS = [
    OneOffRow(
        "O1", _date(2025, 3, 10), "K Checking", -900000, "SAMPLE MOTORS VAN", "Van"
    ),
    OneOffRow("O2", _date(2025, 4, 5), "L Card", -12000, "SAMPLE SUPERSTORE"),
    OneOffRow(
        "O3",
        _date(2025, 4, 15),
        "K Checking",
        -100000,
        "SAMPLE TAX OFFICE",
        "Admin & Fees",
    ),
    OneOffRow(
        "O4", _date(2025, 5, 14), "K Card", -4000, "SAMPLE OUTFITTERS", "Other shopping"
    ),
    OneOffRow(
        "O5",
        _date(2025, 5, 20),
        "K Card",
        4000,
        "SAMPLE OUTFITTERS RETURN",
        "Other shopping",
    ),
    OneOffRow("O6", _date(2025, 7, 2), "K Card", -65000, "SAMPLE GARAGE REPAIR", "Van"),
    OneOffRow(
        "O7", _date(2025, 7, 30), "L Checking", -62000, "INTL TRANSFER OUT", "transfer"
    ),
    OneOffRow(
        "O8", _date(2025, 7, 30), "L NZ Account", 100000, "INTL TRANSFER IN", "transfer"
    ),
    OneOffRow(
        "O9",
        _date(2025, 8, 3),
        "L NZ Account",
        -8550,
        "SAMPLE CAFE QUEENSTOWN",
        "Eating Out",
    ),
    OneOffRow(
        "O10",
        _date(2025, 8, 4),
        "L NZ Account",
        -23025,
        "SAMPLE MARKET WANAKA",
        "Groceries",
    ),
    OneOffRow("O11", _date(2025, 9, 12), "L Checking", 7500, "MOBILE DEPOSIT"),
    OneOffRow("O12", _date(2025, 10, 18), "K Card", -45000, "SAMPLE BIKE SHOP", "Fun"),
    OneOffRow(
        "O13",
        _date(2025, 11, 5),
        "L Card",
        -30000,
        "SAMPLE FURNITURE CO",
        "Other shopping",
    ),
    OneOffRow(
        "O14",
        _date(2025, 12, 28),
        "K Card",
        -20000,
        "SAMPLE ELECTRONICS",
        "Other shopping",
    ),
    OneOffRow(
        "O15",
        _date(2026, 1, 6),
        "K Card",
        20000,
        "SAMPLE ELECTRONICS RETURN",
        "Other shopping",
    ),
    OneOffRow(
        "O16",
        _date(2026, 1, 15),
        "K Checking",
        -12000,
        "SAMPLE REGISTRATION FEE",
        "Van",
    ),
    OneOffRow("O17", _date(2026, 2, 8), "L Checking", 42000, "SAMPLE MARKETPLACE SALE"),
    OneOffRow(
        "O18",
        _date(2026, 4, 10),
        "K Checking",
        60000,
        "SAMPLE TAX OFFICE REFUND",
        "Admin & Fees",
        money_in_kind=records.REFUND,
    ),
    OneOffRow(
        "O19",
        _date(2026, 4, 15),
        "K Checking",
        -80000,
        "SAMPLE TAX OFFICE",
        "Admin & Fees",
    ),
    OneOffRow("O20", _date(2026, 4, 20), "K Checking", 750000, "SAMPLE VAN BUYER"),
    # A security deposit and its refund, dated before the recurring months so
    # no 2025 or 2026 figure moves. The Map step sets both to "No location".
    OneOffRow(
        "O21",
        _date(2024, 12, 5),
        "K Checking",
        -150000,
        "SAMPLE LANDLORD SECURITY DEPOSIT",
        "Moving",
    ),
    OneOffRow(
        "O22",
        _date(2024, 12, 20),
        "K Checking",
        150000,
        "SAMPLE LANDLORD DEPOSIT REFUND",
    ),
    # Airline tickets, also dated before the recurring months. The flights
    # they paid for depart in 2025 (see SAMPLE_FLIGHTS).
    OneOffRow(
        "O23",
        _date(2024, 12, 12),
        "K Card",
        -30000,
        "SAMPLE AIRLINE AKL SYD",
        "Flights",
    ),
    OneOffRow(
        "O24",
        _date(2024, 12, 14),
        "L Card",
        -25000,
        "SAMPLE AIRLINE AKL SYD",
        "Flights",
    ),
    OneOffRow(
        "O25",
        _date(2024, 12, 18),
        "K Card",
        -84001,
        "SAMPLE AIRLINE PDX AKL RETURN",
        "Flights",
    ),
    OneOffRow(
        "O26",
        _date(2024, 12, 22),
        "L Card",
        -61500,
        "SAMPLE AIRLINE AKL LAX",
        "Flights",
    ),
]

# The one receipt that is split into pieces (whole cents, same sign as the
# parent): 100.00 Groceries chosen by hand, and 20.00 with no category of its
# own, so the superstore rule decides it (Groceries) and, because that rule
# asks for review, the piece waits on the Review page.
SPLIT_LABEL = "O2"
SPLIT_PIECES = [(-10000, "Groceries"), (-2000, None)]

# (name, status). Every item starts held; sold ones are marked afterwards.
SAMPLE_ITEMS = [
    ("Van", items.SOLD),
    ("Couch", items.SOLD),
    ("Bike", items.HELD),
]

# (item name, one-off row label, role).
ITEM_LINKS = [
    ("Van", "O1", items.PURCHASE),
    ("Van", "O6", items.COST),
    ("Van", "O16", items.FEE),
    ("Van", "O20", items.SALE),
    ("Couch", "O13", items.PURCHASE),
    ("Couch", "O17", items.SALE),
    ("Bike", "O12", items.PURCHASE),
]

# Places for the Map. Countries come before the
# cities under them, so a city's parent already exists when it is added.
SAMPLE_PLACES = [
    SamplePlace("United States", 39.8, -98.6, None),
    SamplePlace("Portland", 45.52, -122.68, "United States"),
    SamplePlace("Austin", 30.27, -97.74, "United States"),
    SamplePlace("New Zealand", -41.0, 174.0, None),
    SamplePlace("Queenstown", -45.03, 168.66, "New Zealand"),
    SamplePlace("Wanaka", -44.70, 169.14, "New Zealand"),
    # No parent and no cities: its own bubble at both levels.
    SamplePlace("Lisbon", 38.72, -9.14, None),
]

# The stays, by starting day except the last. The one in Lisbon is open (no end date).
SAMPLE_STAYS = [
    SampleStay("Portland", TOGETHER, _date(2025, 1, 1), _date(2025, 3, 31)),
    SampleStay("Austin", FIRST, _date(2025, 4, 1), _date(2025, 6, 30)),
    SampleStay("Portland", SECOND, _date(2025, 4, 1), _date(2025, 4, 30)),
    SampleStay("Austin", SECOND, _date(2025, 5, 1), _date(2025, 6, 30)),
    SampleStay("Queenstown", TOGETHER, _date(2025, 8, 1), _date(2025, 8, 3)),
    SampleStay("Wanaka", TOGETHER, _date(2025, 8, 4), _date(2025, 8, 10)),
    SampleStay("Portland", TOGETHER, _date(2025, 9, 1), _date(2025, 11, 30)),
    SampleStay("Lisbon", FIRST, _date(2025, 12, 1), None),
    # S9 holds the dates of the deposit (O21) and its refund (O22).
    SampleStay("Portland", FIRST, _date(2024, 12, 1), _date(2024, 12, 31)),
]

# The airports and the four flights.
SAMPLE_AIRPORTS = [
    SampleAirport("AKL", "Auckland Airport", -37.01, 174.79),
    SampleAirport("SYD", "Sydney Airport", -33.94, 151.18),
    SampleAirport("LAX", "Los Angeles Airport", 33.94, -118.41),
    SampleAirport("PDX", "Portland Airport", 45.59, -122.60),
    SampleAirport("LIS", "Lisbon Airport", 38.77, -9.13),
]
SAMPLE_FLIGHTS = [
    SampleFlight(
        "F1",
        "AKL",
        "SYD",
        "one_way",
        _date(2025, 2, 10),
        None,
        TOGETHER,
        ("O23", "O24"),
    ),
    SampleFlight(
        "F2",
        "PDX",
        "AKL",
        "round_trip",
        _date(2025, 6, 5),
        _date(2025, 6, 25),
        TOGETHER,
        ("O25",),
    ),
    SampleFlight(
        "F3", "AKL", "LAX", "one_way", _date(2025, 9, 15), None, SECOND, ("O26",)
    ),
    # No bank row: points or a gifted ticket, so it has a manual cost (USD).
    SampleFlight(
        "F4", "PDX", "LIS", "one_way", _date(2025, 11, 28), None, FIRST, (), 45000
    ),
]

# The deposit and refund that have no location, by their short names.
NO_LOCATION_ROWS = ("O21", "O22")

# Category map settings: (category, map mode). Van spending is a big one-off,
# so the Map counts it in the net view only.
SAMPLE_MAP_MODES = [("Van", "net_only")]


def _refuse_if_not_empty(connection: sqlite3.Connection) -> None:
    """Stop if the database already holds any account or transaction.

    Args:
        connection: An open connection from `db.connect()`.

    Raises:
        ValueError: If there is any account or transaction. Real and invented
            data must never be mixed.
    """
    accounts = connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    transactions = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    if accounts > 0 or transactions > 0:
        raise ValueError(
            "this database already has accounts or transactions; real and "
            "invented data must never mix. Use a new, empty file."
        )


def _sample_months() -> list[tuple[int, int]]:
    """List the (year, month) pairs the recurring rows cover.

    Returns:
        18 pairs, from January 2025 to June 2026. Built from month numbers
        only, so no day arithmetic can shift anything.
    """
    first_year, first_month = FIRST_SAMPLE_MONTH
    months = []
    for index in range(SAMPLE_MONTH_COUNT):
        month_number = (first_month - 1) + index
        year = first_year + month_number // MONTHS_PER_YEAR
        months.append((year, month_number % MONTHS_PER_YEAR + 1))
    return months


def _currency_of(account_name: str) -> str:
    """Find a sample account's currency by its name.

    Args:
        account_name: One of the names in `SAMPLE_ACCOUNTS`.

    Returns:
        The account's currency code.
    """
    for account in SAMPLE_ACCOUNTS:
        if account.name == account_name:
            return account.currency
    raise ValueError(f"no sample account named {account_name!r}")


def _add_people(connection: sqlite3.Connection, person_ids: tuple[str, str]) -> None:
    """Make the two invented people the household.

    Args:
        connection: An open connection from `db.connect()`.
        person_ids: Their ids.
    """
    newcomers = [
        people.Newcomer(name, color_family, person_id)
        for (name, color_family), person_id in zip(
            SAMPLE_PEOPLE, person_ids, strict=True
        )
    ]
    people.start_household(connection, newcomers)


def _add_accounts(connection: sqlite3.Connection) -> dict[str, int]:
    """Create the sample accounts.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A dict from account name to `account_id`.
    """
    owner_ids = people.read_household(connection).owner_ids
    account_ids = {}
    for account in SAMPLE_ACCOUNTS:
        account_ids[account.name] = records.add_account(
            connection,
            account.name,
            SAMPLE_BANK,
            owner_ids[account.owner],
            account.currency,
            export_format=account.export_format,
            account_type=account.account_type,
        )
    return account_ids


def _add_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    currency: str,
    description: str,
    category: str | None,
) -> int:
    """Add one manual transaction, with its category as an override.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account it belongs to.
        when: The transaction date.
        cents: Whole cents; money out is negative.
        currency: The currency code.
        description: The description text.
        category: The category, or None for none.

    Returns:
        The new `transaction_id`.
    """
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, description
    )
    # The category is an override (a correction stored beside the raw row),
    # exactly as the app will store it when the user categorizes a row.
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    return transaction_id


def _add_recurring_rows(
    connection: sqlite3.Connection, account_ids: dict[str, int]
) -> None:
    """Add the 11 recurring rows for each of the 18 months.

    Args:
        connection: An open connection from `db.connect()`.
        account_ids: Account name to `account_id`.
    """
    for year, month in _sample_months():
        for row in RECURRING_ROWS:
            _add_row(
                connection,
                account_ids[row.account],
                _date(year, month, row.day),
                row.cents,
                _currency_of(row.account),
                row.description,
                row.category,
            )


def _add_one_off_rows(
    connection: sqlite3.Connection, account_ids: dict[str, int]
) -> dict[str, int]:
    """Add the 26 one-off rows.

    Args:
        connection: An open connection from `db.connect()`.
        account_ids: Account name to `account_id`.

    Returns:
        A dict from the row's label ("O1" and so on) to its `transaction_id`.
    """
    transaction_ids = {}
    for row in ONE_OFF_ROWS:
        transaction_id = _add_row(
            connection,
            account_ids[row.account],
            row.date,
            row.cents,
            _currency_of(row.account),
            row.description,
            row.category,
        )
        transaction_ids[row.label] = transaction_id
        if row.money_in_kind is not None:
            records.set_money_in_kind(connection, transaction_id, row.money_in_kind)
    return transaction_ids


def _add_items(connection: sqlite3.Connection, transaction_ids: dict[str, int]) -> None:
    """Create the items, mark the sold ones, and link their rows.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_ids: One-off row label to `transaction_id`.
    """
    item_ids = {}
    for name, status in SAMPLE_ITEMS:
        item_ids[name] = items.add_item(connection, name)
        items.set_item_status(connection, item_ids[name], status)

    for name, label, role in ITEM_LINKS:
        items.link_transaction(connection, transaction_ids[label], item_ids[name], role)


def _add_categories_and_rules(connection: sqlite3.Connection) -> None:
    """Store the sample's category list and its two rules.

    The functions used here each open their own database transaction, so this
    runs after the main write has finished (like `_split_the_receipt`).

    Args:
        connection: An open connection from `db.connect()`.
    """
    for name, group_name in SAMPLE_CATEGORIES:
        categories.add_category(connection, name, group_name)
    for text, category, needs_review in SAMPLE_RULES:
        rules.add_rule(connection, text, category, needs_review=needs_review)


def _split_the_receipt(
    connection: sqlite3.Connection, transaction_ids: dict[str, int]
) -> None:
    """Split row O2 into its pieces.

    `splits.split_transaction` opens its own database transaction, and
    `db.write_transaction` cannot be nested, so this runs after the main
    write has finished.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_ids: One-off row label to `transaction_id`.

    Raises:
        RuntimeError: If the split fails. The O2 row is stored whole.
    """
    pieces = []
    for cents, category in SPLIT_PIECES:
        pieces.append(splits.SplitPiece(cents, category))

    try:
        splits.split_transaction(connection, transaction_ids[SPLIT_LABEL], pieces)
    except (ValueError, sqlite3.Error) as error:
        raise RuntimeError(
            "sample row O2, SAMPLE SUPERSTORE 2025-04-05, was stored whole but "
            "could not be split; delete the file and recreate it"
        ) from error


def _add_places_and_stays(connection: sqlite3.Connection) -> None:
    """Add the invented places and stays for the Map.

    `places.add_place` and `places.add_stay` each open their own database
    transaction, and `db.write_transaction` cannot be nested, so this runs
    after the main write has finished (like `_split_the_receipt`).

    Args:
        connection: An open connection from `db.connect()`.

    Raises:
        RuntimeError: If a place or stay is refused. The rest of the sample
            is already stored.
    """
    owner_ids = people.read_household(connection).owner_ids
    place_ids = {}
    try:
        for place in SAMPLE_PLACES:
            parent_id = None if place.parent is None else place_ids[place.parent]
            place_ids[place.name] = places.add_place(
                connection, place.name, place.latitude, place.longitude, parent_id
            )
        for stay in SAMPLE_STAYS:
            places.add_stay(
                connection,
                place_ids[stay.place],
                owner_ids[stay.person],
                stay.start,
                stay.end,
            )
    except places.PlaceError as error:
        raise RuntimeError(
            "the sample places and stays could not be stored; delete the file "
            "and recreate it"
        ) from error


def _add_map_corrections(
    connection: sqlite3.Connection, transaction_ids: dict[str, int]
) -> None:
    """Set the deposit and refund to "No location", and set the category modes.

    These functions each open their own database transaction, so this runs
    after the main write has finished (like `_split_the_receipt`).

    Args:
        connection: An open connection from `db.connect()`.
        transaction_ids: One-off row label to `transaction_id`.

    Raises:
        RuntimeError: If a correction is refused. The rest of the sample is
            already stored.
    """
    try:
        for label in NO_LOCATION_ROWS:
            map_corrections.set_no_location(connection, transaction_ids[label], None)
        for category, map_mode in SAMPLE_MAP_MODES:
            map_corrections.set_category_map_mode(connection, category, map_mode)
    except map_corrections.MapCorrectionError as error:
        raise RuntimeError(
            "the sample's Map corrections could not be stored; delete the "
            "file and recreate it"
        ) from error


def _add_flights(
    connection: sqlite3.Connection, transaction_ids: dict[str, int]
) -> None:
    """Add the invented airports and flights, and link the ticket rows.

    These functions each open their own database transaction, so this runs
    after the main write has finished (like `_split_the_receipt`).

    Args:
        connection: An open connection from `db.connect()`.
        transaction_ids: One-off row label to `transaction_id`.

    Raises:
        RuntimeError: If an airport, flight, or link is refused. The rest of
            the sample is already stored.
    """
    owner_ids = people.read_household(connection).owner_ids
    try:
        for airport in SAMPLE_AIRPORTS:
            flights.save_airport(
                connection,
                airport.code,
                airport.name,
                airport.latitude,
                airport.longitude,
            )
        for flight in SAMPLE_FLIGHTS:
            flight_id = flights.add_flight(
                connection,
                flight.origin,
                flight.destination,
                flight.kind,
                flight.depart,
                flight.return_date,
                owner_ids[flight.travelers],
                flight.manual_cost_cents,
                None if flight.manual_cost_cents is None else "USD",
            )
            for label in flight.ticket_labels:
                flights.link_ticket(connection, flight_id, transaction_ids[label])
    except flights.FlightError as error:
        raise RuntimeError(
            "the sample's flights could not be stored; delete the file and recreate it"
        ) from error


def _count_rows(connection: sqlite3.Connection) -> SampleSummary:
    """Count what the database now holds.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The counts, read from the tables.
    """

    def count(table_sql: str) -> int:
        return connection.execute(table_sql).fetchone()[0]

    return SampleSummary(
        accounts=count("SELECT COUNT(*) FROM accounts"),
        transactions=count("SELECT COUNT(*) FROM transactions"),
        split_pieces=count("SELECT COUNT(*) FROM transaction_splits"),
        items=count("SELECT COUNT(*) FROM items"),
        item_links=count("SELECT COUNT(*) FROM item_links"),
        places=count("SELECT COUNT(*) FROM places"),
        stays=count("SELECT COUNT(*) FROM stays"),
        airports=count("SELECT COUNT(*) FROM airports"),
        flights=count("SELECT COUNT(*) FROM flights"),
        flight_links=count("SELECT COUNT(*) FROM flight_links"),
        transfer_pairs=count("SELECT COUNT(*) FROM transfer_pairs"),
    )


def create_sample_household(
    connection: sqlite3.Connection, person_ids: tuple[str, str] = SAMPLE_PERSON_IDS
) -> SampleSummary:
    """Create the invented household from the tables above.

    First the two people replace whoever a new database starts with. The rest is
    done in seven steps: (1) in one all-or-nothing database transaction, add the
    accounts, rows, corrections, and items; (2) store the category list and the
    two rules; (3) split the O2 receipt; (4) add the Map's places and stays;
    (5) give no location to the deposit and refund and set the category modes;
    (6) add the airports and flights and link the ticket rows; (7) look for
    transfer pairs and then monthly charges, exactly as an upload or a cash entry
    does, so a fresh sample already shows its pairs and its monthly phone bill.
    Steps 2 to 7 each open their own database transactions, which cannot be
    nested inside step 1's, so they run after it.

    Args:
        connection: An open connection whose schema already exists.
        person_ids: The ids of the two people, in their order.

    Returns:
        How many accounts, rows, split pieces, items, links, places, and
        stays were made.

    Raises:
        ValueError: If the database already has any account or transaction.
            Nothing is written.
        RuntimeError: If the O2 split, the places and stays, the Map
            corrections, or the flights fail. Step 1 is
            kept; delete the file and recreate it.
    """
    _refuse_if_not_empty(connection)
    _add_people(connection, person_ids)
    with db.write_transaction(connection):
        account_ids = _add_accounts(connection)
        _add_recurring_rows(connection, account_ids)
        transaction_ids = _add_one_off_rows(connection, account_ids)
        _add_items(connection, transaction_ids)

    _add_categories_and_rules(connection)
    _split_the_receipt(connection, transaction_ids)
    _add_places_and_stays(connection)
    _add_map_corrections(connection, transaction_ids)
    _add_flights(connection, transaction_ids)

    # Step 7. The rows already carry the "transfer" category, so finding the
    # pairs moves no total; it only fills the Transfers page and People's
    # transfers list. The category jobs come after the pairs, as in an upload,
    # so transfers are left out of them.
    transfers.detect_transfers(connection, now=SAMPLE_PAIRS_FOUND_AT)
    category_jobs.run_jobs(connection)
    return _count_rows(connection)


def main(argv: list[str] | None = None) -> int:
    """Run the command line: create the sample in the file given.

    Args:
        argv: The arguments (without the program name); None uses the real
            command line.

    Returns:
        0 on success, 1 if the file already holds data or the split failed.
    """
    parser = argparse.ArgumentParser(
        description="Create the invented sample household."
    )
    parser.add_argument("database", help="path of the SQLite file, e.g. data/sample.db")
    parser.add_argument(
        "--as-of",
        type=datetime.date.fromisoformat,
        default=datetime.date.today(),
        help="date the recent rows are counted from (YYYY-MM-DD)",
    )
    arguments = parser.parse_args(argv)

    # Refused before the file is opened, so it is never even created here.
    if real_database.is_real_database(arguments.database):
        print(
            "that is the real database; invented data never goes in it", file=sys.stderr
        )
        return 1

    # A file with anything in it is refused before it is opened, because opening it
    # already changes it (its journal mode).
    existing = Path(arguments.database)
    if existing.exists() and existing.stat().st_size > 0:
        print(
            "that file already exists, and invented and real data must never "
            "mix. Delete it or name a new file.",
            file=sys.stderr,
        )
        return 1

    connection = db.open_or_create(existing)
    try:
        summary = create_sample_household(connection)
        extra = sample_redesign.add_redesign_layer(connection, arguments.as_of)
        links = sample_redesign.add_refund_examples(connection, arguments.as_of)
        waiting = sample_redesign.add_review_examples(connection, arguments.as_of)
    except (ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        connection.close()

    print(f"Created the sample household in {arguments.database}:")
    print(f"  accounts:     {summary.accounts}")
    print(f"  transactions: {summary.transactions}")
    print(f"  split pieces: {summary.split_pieces}")
    print(f"  items:        {summary.items}")
    print(f"  item links:   {summary.item_links}")
    print(f"  places:       {summary.places}")
    print(f"  stays:        {summary.stays}")
    print(f"  airports:     {summary.airports}")
    print(f"  flights:      {summary.flights}")
    print(f"  flight links: {summary.flight_links}")
    print(f"  transfer pairs: {summary.transfer_pairs}")
    print(f"Redesign rows, counted from {arguments.as_of}:")
    print(f"  accounts:        {extra.accounts}")
    print(f"  transactions:    {extra.transactions}")
    print(f"  rows to review:  {extra.review_rows}")
    print(f"  Claude notes:    {extra.claude_notes}")
    print(f"  duplicate pairs: {extra.duplicate_pairs}")
    print(f"  flights:         {extra.flights}")
    print(f"  saved balances:  {extra.balances}")
    print(f"  saved holdings:  {extra.holdings}")
    print(f"  typed values:    {extra.past_values}")
    print(f"  linked refunds:  {len(links)}")
    print(f"  more to review:  {waiting}")
    # Most accounts read "no data yet" on the Accounts page because that status
    # only counts rows from bank files (constitution), and most rows are typed in.
    print('Note: accounts whose rows are typed in show "no data yet".')
    return 0


if __name__ == "__main__":
    sys.exit(main())
