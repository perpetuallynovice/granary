"""Extra invented rows, so the redesigned pages have something to show.

`sample_data.py` builds the small household whose totals the tests check by
hand. This module adds a second layer ON TOP of it: the second person's euro
accounts, two brokerage accounts, months up to today, rows waiting for review, possible
duplicates, upcoming flights, two months of daily balances and holdings, a
bank permission that ends soon, one bank sync with a gap and an unchecked
account, and brokerage values "typed" from old screenshots.
The first layer's rows and main categories are never changed, so its hand-worked
figures stay true (two of its charges and one rule get extra categories, which no
figure uses).

EVERYTHING here is invented (constitution, PRIVACY). Rows are made through the
same functions the app uses (uploads, records, flights, and so on), so invented
data obeys the same rules as real data.

A word for a beginner: every date is counted from one `as_of` date (today,
normally) instead of being written out. That keeps "this month" and "upcoming"
full however old the code gets, and the same `as_of` always gives the same
data.
"""

import csv
import datetime
import io
import sqlite3
from dataclasses import dataclass

from finance import (
    account_splits,
    category_jobs,
    claude_suggestions,
    db,
    deleted,
    duplicates,
    extra_categories,
    fx,
    money,
    money_purpose,
    past_values,
    people,
    places,
    records,
    refund_links,
    rules,
    sample_brokerage,
    schwab_files,
    splits,
    sync_rows,
    transfers,
    uploads,
)
from finance import flights as flight_book
from finance.sync import consents, links, reasons, snapshots
from finance.sync import records as sync_records

SAMPLE_BANK = "Sample Bank"

# The first month after the basic sample's last one (it ends in June 2026).
FIRST_RECENT_MONTH = datetime.date(2026, 7, 1)

# Exchange rates start before the basic sample's oldest row.
FIRST_RATE_DATE = datetime.date(2024, 12, 1)

# Invented rates per euro, in millionths: (starting value, daily wobble step).
SAMPLE_RATES = {"USD": (1_080_000, 700), "NZD": (1_800_000, 900)}

# (name, currency, export format, account type). All belong to the second person.
EURO_ACCOUNTS = [
    ("L Town Giro", "EUR", "sparkasse_checking", None),
    ("L Euro Savings", "EUR", None, "savings"),
    ("L Euro Card", "EUR", "easybank_card", None),
]

# These belong to the first person.
BROKERAGE_ACCOUNTS = ["K Brokerage", "K Roth"]

# (day of month, account, cents, description, category).
MONTHLY_ROWS = [
    (1, "K Checking", -220000, "SAMPLE PROPERTY RENT", "Rent"),
    (1, "L Checking", 420000, "SAMPLE EMPLOYER L PAYROLL", "Salary"),
    (2, "L Town Giro", 260000, "BEISPIEL ARBEITGEBER GEHALT", "Salary"),
    (3, "L Town Giro", -95000, "BEISPIEL MIETE", "Rent"),
    (4, "K Checking", -18000, "SAMPLE POWER AND WATER", "Utilities"),
    (6, "L Euro Card", -21500, "BEISPIEL SUPERMARKT", "Groceries"),
    (8, "L Card", -62000, "SAMPLE GROCER", "Groceries"),
    (9, "L Town Giro", -30000, "UEBERTRAG SPARKONTO", "transfer"),
    (9, "L Euro Savings", 30000, "UEBERTRAG VON GIRO", "transfer"),
    (11, "L Euro Card", -6400, "BEISPIEL CAFE", "Eating Out"),
    (12, "K Card", -28000, "SAMPLE DINER", "Eating Out"),
    (15, "K Checking", 480000, "SAMPLE EMPLOYER K PAYROLL", "Salary"),
    (17, "L Euro Card", -12800, "BEISPIEL BAHN", "Transportation"),
    (18, "K Card", -16000, "SAMPLE FUEL STOP", "Gas"),
    (20, "K Checking", -100000, "TRANSFER TO SAVINGS", "transfer"),
    (20, "K Savings", 100000, "TRANSFER FROM CHECKING", "transfer"),
    (23, "K Card", -9500, "SAMPLE CINEMA", "Fun"),
]

# Rows with no category, so they wait on the Review page. Claude's note is
# added to those that have one; `knows` decides whether it applies by itself.
# (days before as_of, account, cents, description, note).
REVIEW_ROWS = [
    (2, "K Checking", -4250, "SQ *CORNER STAND 4471", ("Eating Out", False)),
    (3, "L Town Giro", -1890, "BEISPIEL LADEN 22", ("Groceries", False)),
    (5, "L Euro Card", -5600, "BEISPIEL APOTHEKE", ("Health", True)),
    (9, "K Checking", -12000, "SAMPLE CLIMBING GYM", ("Fitness", True)),
    (13, "L Card", -3300, "INVENTED HOLDINGS LLC", None),
    (16, "K Card", -780, "SAMPLE KIOSK", None),
]

CLAUDE_NOTES = {
    True: "A shop I know by name; the name decided it.",
    False: "Not a known shop; guessed from rows around the same day.",
}

# Card rows that arrive twice: from a CSV file and from a bank sync.
# (days before as_of, cents, CSV text, sync text, days the sync is later).
DUPLICATE_PAIRS = [
    (9, 1425, "SAMPLE NOODLE BAR", "SAMPLE NOODLE BAR", 0),
    (8, 2310, "SAMPLE HARDWARE CO", "Sample Hardware Co", 1),
    (7, 675, "SAMPLE COFFEE CART", "SAMPLECOFFEE CART PDX", 2),
    (6, 5999, "SAMPLE STREAMING", "SMPL STREAMING SVC", 0),
]

# The one pair (by its amount) already confirmed, so "Decided" is not empty.
DECIDED_PAIR_CENTS = 5999

# A second, unpaired coffee for the same price: the "third identical charge".
THIRD_CHARGE = (5, 675, "SAMPLE COFFEE CART")

CARD_HEADER = [
    "Transaction Date",
    "Posted Date",
    "Card No.",
    "Description",
    "Category",
    "Debit",
    "Credit",
]

# (days before as_of, action, symbol, shares, price, amount).
BROKERAGE_ACTIVITY = {
    "K Brokerage": [
        (400, "Funds Received", "", "", "", "$8,000.00"),
        (395, "Buy", "AAA1", "30", "$100.00", "-$3,000.00"),
        (300, "Buy", "MMF1", "2000", "$1.00", "-$2,000.00"),
        (200, "Cash Dividend", "AAA1", "", "", "$45.00"),
        (110, "Cash Dividend", "AAA1", "", "", "$48.00"),
        (60, "Funds Received", "", "", "", "$1,500.00"),
        (55, "Buy", "BBB1", "20", "$60.00", "-$1,200.00"),
        # An invented merger: one fund swapped for shares of another, and the last
        # part of a share paid in cash. No money was added or taken out.
        (45, "Stock Merger", "FFF1", "-40", "", ""),
        (45, "Stock Merger", "BBB1", "22", "", ""),
        (45, "Cash In Lieu", "BBB1", "", "", "$18.40"),
        (20, "Cash Dividend", "AAA1", "", "", "$51.00"),
    ],
    "K Roth": [
        (380, "Journal", "", "", "", "$6,500.00"),
        (375, "Buy", "DDD1", "120", "$50.00", "-$6,000.00"),
        (90, "Cash Dividend", "DDD1", "", "", "$72.00"),
        (15, "Journal", "", "", "", "$500.00"),
    ],
}

# How many days before `as_of` each invented file runs through. The Roth's file ends
# earlier, so the page has something that is "not sorted yet".
FILES_RUN_THROUGH_DAYS_AGO = {"K Brokerage": 1, "K Roth": 4}

# How the invented brokerage account is divided. The bond fund has no mark on purpose:
# the page then says "Not marked yet".
SAMPLE_MARKS = {
    "K Brokerage": {
        (money_purpose.KIND_SYMBOL, "AAA1"): money_purpose.SAVINGS,
        (money_purpose.KIND_NAME, "INVENTED MONEY FUND"): money_purpose.CURRENT_USE,
    },
}

# (origin, destination, kind, days from as_of to leave, days to return).
RECENT_FLIGHTS = [
    ("AKL", "SYD", "one_way", -300, None),
    ("AKL", "SYD", "one_way", -250, None),
    ("AKL", "SYD", "one_way", -200, None),
    ("AKL", "SYD", "one_way", -150, None),
    ("AKL", "SYD", "one_way", -100, None),
    ("PDX", "AKL", "round_trip", -6, 15),
    ("AKL", "LAX", "one_way", 40, None),
    ("PDX", "LIS", "round_trip", 120, 140),
]


# How many days of saved balances each account gets, ending on `as_of`.
BALANCE_DAYS = 60

# account: (balance on the last day in cents, change per day, signs proven).
# The card owes money, so its balance is negative. "L Card" shows what a balance
# looks like while its sign check is still waiting.
SAMPLE_BALANCES = {
    "K Checking": (642_310, 1_250, True),
    "K Savings": (1_850_000, 3_300, True),
    "K Card": (-48_275, -310, True),
    "L Checking": (538_040, 900, True),
    "L Card": (-61_190, -275, False),
    "L Town Giro": (412_655, 800, True),
    "L Euro Savings": (930_000, 1_000, True),
}

# account: [(symbol, name, shares in hundred-millionths, value on the last day
# in cents, change per day, cost basis)]. A brokerage balance is the sum.
SAMPLE_HOLDINGS = {
    "K Brokerage": [
        ("AAA1", "INVENTED INDEX FUND", 3_000_000_000, 354_750, 420, 300_000),
        ("BBB1", "INVENTED BOND FUND", 2_000_000_000, 114_800, -60, 120_000),
        ("", "INVENTED MONEY FUND", 218_450_000_000, 218_450, 15, None),
        # Still listed, but worth nothing.
        ("EEE1", "INVENTED EMPTY FUND", 500_000_000, 0, 0, 2_500),
    ],
    "K Roth": [
        ("DDD1", "INVENTED RETIREMENT FUND", 12_000_000_000, 675_720, 510, 600_000),
    ],
}

# An invented bank permission that ends soon, so its warning can be seen. Both
# IDs are invented. The second account is covered but not linked.
CONSENT_BANK = "Sample Sparkasse"
CONSENT_COUNTRY = "DE"
CONSENT_GIVEN_DAYS_AGO = 170
CONSENT_DAYS_LEFT = 10
CONSENT_ACCOUNTS = [
    consents.ConsentAccount(
        "invented-giro", "invented-1", "Sample Girokonto", "EUR", "CACC"
    ),
    consents.ConsentAccount(
        "invented-savings", "invented-2", "Sample Tagesgeld", "EUR", "SVGS"
    ),
]
CONSENT_LINKED_ACCOUNT = "L Town Giro"

# One invented sync, so Data Management has a real day to show: an account with
# new rows, one with days the bank cannot reach, and one still waiting for its
# sign check. account -> the service's invented ID for it.
SIMPLEFIN_LINKS = {
    "K Checking": "invented-checking",
    "K Savings": "invented-savings-k",
    "L Card": "invented-l-card",
}
# (cents, description) of the rows that sync brings K Checking.
NEW_SYNCED_ROWS = [
    (-1840, "SAMPLE BAKERY MORNING"),
    (-6420, "SAMPLE PET SUPPLIES"),
]
GAP_DAYS_AGO = 40
UNCHECKED_ROWS_OFFERED = 2
RUN_ACCOUNTS = ("K Checking", "K Savings", "L Card", "L Town Giro")

# Money meant for later. Everything else is not long-term.
LONG_TERM_ACCOUNTS = ("K Roth",)

# Values as if typed from old screenshots, so the balance history has estimates
# before the 60 saved days and Account Totals has a year of bars.
# account: [(days before as_of, value in the account's own cents)]. About 13 months
# back is the earliest. The Roth was empty before its first deposit (380 days
# before), so that change is money moved in, not market movement. L Town Giro gets
# none on purpose: it starts later than the others, and the chart says so. A bank
# account needs a value every few months, or working back through its rows would
# go below zero. No transaction is added, so no total changes.
SAMPLE_PAST_VALUES = {
    "K Checking": [
        (395, 1_120_000),
        (274, 1_045_000),
        (152, 980_000),
        (92, 905_000),
    ],
    "K Savings": [(395, 1_310_000), (274, 1_405_000), (152, 1_530_000)],
    "L Checking": [
        (395, 1_050_000),
        (335, 1_120_000),
        (274, 1_080_000),
        (213, 1_150_000),
        (152, 1_210_000),
        (92, 1_240_000),
    ],
    "L Euro Savings": [(395, 640_000), (274, 690_000), (183, 740_000)],
    "K Brokerage": [(395, 801_240), (274, 785_015), (152, 624_090)],
    "K Roth": [(395, 0), (274, 661_025), (152, 670_280)],
}


@dataclass(frozen=True)
class RedesignSummary:
    """How much the extra layer added.

    Attributes:
        accounts: New accounts.
        transactions: New bank rows.
        review_rows: Rows added with no category.
        claude_notes: Rows Claude left a note on.
        duplicate_pairs: Possible duplicates now waiting.
        flights: New flights.
        balances: Saved balances.
        holdings: Saved holdings, one per holding and day.
        past_values: Values typed as if from old screenshots.
    """

    accounts: int
    transactions: int
    review_rows: int
    claude_notes: int
    duplicate_pairs: int
    flights: int
    balances: int
    holdings: int
    past_values: int


# (description, main category, extras): the first such charge of the newest year.
ROWS_WITH_EXTRAS = (
    ("SAMPLE DINER", "Eating Out", ["Gifts"]),
    ("SAMPLE REGISTRATION FEE", "Van", ["Admin & Fees", "Insurance"]),
)
# A rule of the first layer that sends its rows to Review.
RULE_WITH_EXTRAS = ("SAMPLE SUPERSTORE", "Groceries", ["Health"])


@dataclass(frozen=True)
class RefundExample:
    """One invented purchase and the money that came back for it.

    Attributes:
        shop: The bank's text of all its rows.
        account: The purchase's account.
        pieces: `(cost in cents, category)`; more than one makes a broken-up receipt.
        refunds: `(days before as_of, cents, account)` of each refund.
        is_linked: True to link them; False leaves a likely purchase to suggest.
        days_ago: When it was bought, in days before `as_of`.
        december_day: Instead: bought on this day of last year's December.
    """

    shop: str
    account: str
    pieces: tuple[tuple[int, str], ...]
    refunds: tuple[tuple[int, int, str], ...]
    is_linked: bool
    days_ago: int = 0
    december_day: int | None = None


REFUND_EXAMPLES = [
    # Linked across a year.
    RefundExample(
        "SAMPLE COAT HOUSE",
        "K Card",
        ((18000, "Other shopping"),),
        ((70, 18000, "K Card"),),
        is_linked=True,
        december_day=10,
    ),
    # Two refunds of one purchase.
    RefundExample(
        "SAMPLE SHOE CORNER",
        "K Card",
        ((12000, "Other shopping"),),
        ((50, 4000, "K Card"), (20, 4000, "K Card")),
        is_linked=True,
        days_ago=60,
    ),
    # In euros, on the second person's card.
    RefundExample(
        "BEISPIEL SCHUHHAUS",
        "L Euro Card",
        ((8990, "Other shopping"),),
        ((25, 8990, "L Euro Card"),),
        is_linked=True,
        days_ago=40,
    ),
    # One refund shared over a whole broken-up receipt.
    RefundExample(
        "SAMPLE EVERYTHING STORE",
        "K Card",
        ((6000, "Groceries"), (4000, "Fun")),
        ((30, 3333, "K Card"),),
        is_linked=True,
        days_ago=55,
    ),
    # Not linked yet: the app suggests the purchase. This one is from last year.
    RefundExample(
        "SAMPLE LAMP STUDIO",
        "K Card",
        ((12000, "Other shopping"),),
        ((9, 4000, "K Card"),),
        is_linked=False,
        december_day=28,
    ),
    # A little more came back than was paid.
    RefundExample(
        "SAMPLE BOOK BARN",
        "K Card",
        ((2400, "Fun"),),
        ((8, 2500, "K Card"),),
        is_linked=False,
        days_ago=35,
    ),
    # Of a broken-up receipt: the window asks what came back.
    RefundExample(
        "SAMPLE GARDEN MARKET",
        "K Card",
        ((5000, "Groceries"), (2500, "Fun")),
        ((7, 2500, "K Card"),),
        is_linked=False,
        days_ago=28,
    ),
    # Money back on a checking account is income until it is linked.
    RefundExample(
        "SAMPLE TICKET OFFICE",
        "K Checking",
        ((6500, "Fun"),),
        ((6, 6500, "K Checking"),),
        is_linked=False,
        days_ago=45,
    ),
]


def _noon(day: datetime.date) -> datetime.datetime:
    """Give a fixed time on a day, so stored times never use the clock."""
    return datetime.datetime.combine(day, datetime.time(12, 0))


def _count(connection: sqlite3.Connection, sql: str) -> int:
    """Run a fixed `SELECT COUNT(*)` and give the number."""
    return connection.execute(sql).fetchone()[0]


def _add_accounts(connection: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """Create the new accounts.

    Args:
        connection: A database holding the basic sample.

    Returns:
        Every account's name mapped to `(account_id, currency)`.
    """
    first, second = people.read_household(connection).person_ids
    for name, currency, export_format, account_type in EURO_ACCOUNTS:
        records.add_account(
            connection, name, SAMPLE_BANK, second, currency, export_format, account_type
        )
    for name in BROKERAGE_ACCOUNTS:
        records.add_account(
            connection, name, SAMPLE_BANK, first, "USD", "schwab_brokerage"
        )
    rows = connection.execute("SELECT name, account_id, currency FROM accounts")
    return {row["name"]: (row["account_id"], row["currency"]) for row in rows}


def _month_starts(as_of: datetime.date) -> list[datetime.date]:
    """List the first day of each recent month up to `as_of`."""
    months = []
    month = FIRST_RECENT_MONTH
    while month <= as_of:
        months.append(month)
        # 32 days after the 1st is always in the next month.
        month = (month + datetime.timedelta(days=32)).replace(day=1)
    return months


def _add_row(
    connection: sqlite3.Connection,
    account: tuple[int, str],
    day: datetime.date,
    cents: int,
    description: str,
) -> int:
    """Add one typed-in row in its account's currency; give its id."""
    account_id, currency = account
    return records.add_transaction(
        connection, account_id, day, cents, currency, description
    )


def _add_recent_months(
    connection: sqlite3.Connection,
    accounts: dict[str, tuple[int, str]],
    as_of: datetime.date,
) -> None:
    """Repeat the monthly rows from July 2026 up to `as_of`."""
    for number, month in enumerate(_month_starts(as_of)):
        for day, name, cents, description, category in MONTHLY_ROWS:
            date = month.replace(day=day)
            if date > as_of:
                continue
            # Spending varies a little from month to month so charts are not
            # flat. Pay, rent and transfers stay the same.
            if cents < 0 and category not in ("Rent", "transfer"):
                cents = cents * (100 + (number * 7 + day) % 31 - 15) // 100
            row_id = _add_row(connection, accounts[name], date, cents, description)
            records.set_override(connection, row_id, category=category)


def _add_review_rows(
    connection: sqlite3.Connection,
    accounts: dict[str, tuple[int, str]],
    as_of: datetime.date,
) -> None:
    """Add rows with no category, some with Claude's note."""
    for days_ago, name, cents, description, suggestion in REVIEW_ROWS:
        day = as_of - datetime.timedelta(days=days_ago)
        row_id = _add_row(connection, accounts[name], day, cents, description)
        if suggestion is None:
            continue
        category, knows = suggestion
        claude_suggestions.save_claude_suggestion(
            connection,
            str(row_id),
            category,
            CLAUDE_NOTES[knows],
            knows,
            "name" if knows else "surrounding_rows",
            "Invented for the sample.",
            now=_noon(as_of),
        )
    # These stand for older suggestions, from when Claude only named a
    # clue, so that Review also shows how it words those.
    connection.execute("UPDATE category_suggestions SET how_decided = NULL")


def _card_file(rows: list[tuple[datetime.date, int, str]]) -> bytes:
    """Write an invented card CSV file. Each row is (date, cents, text)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CARD_HEADER)
    for day, cents, description in rows:
        amount = f"{cents // 100}.{cents % 100:02d}"
        writer.writerow([day, day, "0000", description, "Other", amount, ""])
    return buffer.getvalue().encode()


def _add_duplicates(
    connection: sqlite3.Connection, account_id: int, as_of: datetime.date
) -> None:
    """Load card rows from a CSV file, then the same purchases from a sync."""
    csv_rows = []
    synced = []
    for number, pair in enumerate(DUPLICATE_PAIRS):
        days_ago, cents, csv_text, sync_text, later = pair
        day = as_of - datetime.timedelta(days=days_ago)
        csv_rows.append((day, cents, csv_text))
        synced.append(
            sync_rows.SyncedRow(
                transaction_id=f"invented-{number}",
                txn_date=day + datetime.timedelta(days=later),
                amount_cents=-cents,
                currency="USD",
                description=sync_text,
                is_posted=True,
            )
        )
    days_ago, cents, description = THIRD_CHARGE
    csv_rows.append((as_of - datetime.timedelta(days=days_ago), cents, description))

    uploads.load_upload(
        connection, account_id, "invented-card.csv", _card_file(csv_rows), _noon(as_of)
    )
    uploads.load_sync(
        connection, account_id, sync_rows.METHOD_SIMPLEFIN, synced, _noon(as_of)
    )

    # Confirm one pair, as if it had been judged already.
    marks = duplicates.list_marks(connection)
    decided = marks[marks["new_amount_cents"] == -DECIDED_PAIR_CENTS]
    duplicates.confirm_marks(
        connection, [int(mark_id) for mark_id in decided["mark_id"]], _noon(as_of)
    )


def _brokerage_file(activity: list[tuple], as_of: datetime.date) -> bytes:
    """Write an invented brokerage CSV file, newest row first like Schwab."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(sample_brokerage.BROKERAGE_HEADER)
    for days_ago, action, symbol, shares, price, amount in reversed(activity):
        day = as_of - datetime.timedelta(days=days_ago)
        row = sample_brokerage.BrokerageRow(
            activity_date=day,
            as_of_date=None,
            action=action,
            symbol=symbol,
            description=f"INVENTED {symbol or action.upper()}",
            quantity=shares,
            price=price,
            fees="",
            amount=amount,
        )
        writer.writerow(row.cells())
    return buffer.getvalue().encode()


def _add_investments(
    connection: sqlite3.Connection,
    accounts: dict[str, tuple[int, str]],
    as_of: datetime.date,
) -> None:
    """Load both brokerage accounts' history."""
    for name, activity in BROKERAGE_ACTIVITY.items():
        loaded = uploads.load_upload(
            connection,
            accounts[name][0],
            "invented-brokerage.csv",
            _brokerage_file(activity, as_of),
            _noon(as_of),
        )
        runs_through = as_of - datetime.timedelta(FILES_RUN_THROUGH_DAYS_AGO[name])
        schwab_files.set_runs_through(
            connection, loaded.upload_id, runs_through, today=as_of
        )


def _add_rates(connection: sqlite3.Connection, as_of: datetime.date) -> None:
    """Store an invented exchange rate for every day up to `as_of`."""
    day_count = (as_of - FIRST_RATE_DATE).days + 1
    for currency, (start, step) in SAMPLE_RATES.items():
        rates = [
            (FIRST_RATE_DATE + datetime.timedelta(days=i), start + (i % 30) * step)
            for i in range(day_count)
        ]
        fx.store_rates(
            connection, currency, rates, _noon(as_of).isoformat(timespec="seconds")
        )


def _add_flights_and_stay(connection: sqlite3.Connection, as_of: datetime.date) -> None:
    """Add past, repeated and upcoming flights, and where somebody is now."""
    household = people.read_household(connection)
    for origin, destination, kind, leave, come_back in RECENT_FLIGHTS:
        return_date = None
        if come_back is not None:
            return_date = as_of + datetime.timedelta(days=come_back)
        flight_book.add_flight(
            connection,
            origin,
            destination,
            kind,
            as_of + datetime.timedelta(days=leave),
            return_date,
            household.everyone_id,
            90000,
            "USD",
        )

    for place in places.list_places(connection):
        if place["name"] == "Lisbon":
            second = household.person_ids[1]
            places.add_stay(connection, place["place_id"], second, FIRST_RECENT_MONTH)


def _holdings_on(name: str, days_ago: int) -> list[snapshots.HoldingReading]:
    """Give one account's invented holdings on one day.

    Args:
        name: The account's name.
        days_ago: How many days before the last one.

    Returns:
        The holdings; an empty list for an account that has none.
    """
    return [
        snapshots.HoldingReading(
            symbol=symbol,
            description=description,
            shares_hundred_millionths=shares,
            market_value_cents=last_value - daily_change * days_ago,
            cost_basis_cents=cost,
            currency="USD",
        )
        for symbol, description, shares, last_value, daily_change, cost in (
            SAMPLE_HOLDINGS.get(name, [])
        )
    ]


def _add_balances(
    connection: sqlite3.Connection,
    accounts: dict[str, tuple[int, str]],
    as_of: datetime.date,
    run_id: int,
) -> None:
    """Save invented daily balances and holdings, as daily syncs would have.

    `run_id` is None, because no sync really ran.

    Args:
        connection: The database being filled.
        accounts: Account name -> `(account_id, currency)`.
        as_of: The last day to save.
        run_id: The invented sync run that saved the last day's balances of
            the accounts it asked.
    """
    with db.write_transaction(connection):
        for days_ago in range(BALANCE_DAYS):
            day = as_of - datetime.timedelta(days=days_ago)
            for name in (*SAMPLE_BALANCES, *SAMPLE_HOLDINGS):
                account_id, currency = accounts[name]
                holdings = _holdings_on(name, days_ago)
                balance = sum(holding.market_value_cents for holding in holdings)
                is_proven = True
                if name in SAMPLE_BALANCES:
                    last_balance, daily_change, is_proven = SAMPLE_BALANCES[name]
                    balance = last_balance - daily_change * days_ago
                service = sync_rows.METHOD_SIMPLEFIN
                if name == CONSENT_LINKED_ACCOUNT:
                    service = sync_rows.METHOD_ENABLE_BANKING
                found = snapshots.AccountSnapshot(
                    currency, day, balance, None, holdings
                )
                # A real run saves each balance it was given; without this the
                # pages would warn that they were not saved.
                saved_by_run = days_ago == 0 and name in RUN_ACCOUNTS
                snapshots.insert_snapshot(
                    connection,
                    account_id,
                    run_id if saved_by_run else None,
                    service,
                    found,
                    is_proven,
                    _noon(day),
                )


def _add_past_values(
    connection: sqlite3.Connection,
    accounts: dict[str, tuple[int, str]],
    as_of: datetime.date,
) -> None:
    """Type the invented brokerage values through the form's own function.

    Args:
        connection: The database being filled.
        accounts: Account name -> `(account_id, currency)`.
        as_of: The date the days are counted from (also "today" for the check).
    """
    for name, values in SAMPLE_PAST_VALUES.items():
        for days_ago, cents in values:
            past_values.add_past_value(
                connection,
                accounts[name][0],
                as_of - datetime.timedelta(days=days_ago),
                money.format_cents(cents),
                today=as_of,
                now=_noon(as_of),
            )


def _add_bank_permission(
    connection: sqlite3.Connection, account_id: int, as_of: datetime.date
) -> None:
    """Save an invented permission and link one account to it.

    Args:
        connection: The database being filled.
        account_id: The account to link.
        as_of: The date the permission's days are counted from.
    """
    given_at = _noon(as_of - datetime.timedelta(days=CONSENT_GIVEN_DAYS_AGO))
    ends_at = _noon(as_of + datetime.timedelta(days=CONSENT_DAYS_LEFT))
    consents.save_consent(
        connection, CONSENT_BANK, CONSENT_COUNTRY, ends_at, CONSENT_ACCOUNTS, given_at
    )
    link_id = _link_without_syncing(
        connection,
        account_id,
        sync_rows.METHOD_ENABLE_BANKING,
        CONSENT_ACCOUNTS[0].service_account_id,
        given_at,
    )
    links.set_sign_status(connection, link_id, links.SIGN_CONFIRMED, given_at)


def _link_without_syncing(
    connection: sqlite3.Connection,
    account_id: int,
    service: str,
    service_account_id: str,
    linked_at: datetime.datetime,
) -> int:
    """Write an invented link with automatic sync off.

    `links.link_account` would switch it on, and an app opened on the sample
    must never ask a real service about an invented account by itself.

    Returns:
        The new link's id.
    """
    return connection.execute(
        "INSERT INTO account_links (account_id, service, service_account_id,"
        " automatic_sync, linked_at) VALUES (?, ?, ?, 0, ?)",
        (account_id, service, service_account_id, sync_records.sync_time(linked_at)),
    ).lastrowid


def _add_sync_results(
    connection: sqlite3.Connection,
    accounts: dict[str, tuple[int, str]],
    as_of: datetime.date,
) -> int:
    """Record one invented sync run, an hour after noon on `as_of`.

    Args:
        connection: The database being filled.
        accounts: Account name -> `(account_id, currency)`.
        as_of: The day of the run.

    Returns:
        The run's id, for the balances it is to have saved.
    """
    ran_at = _noon(as_of) + datetime.timedelta(hours=1)
    service = sync_rows.METHOD_SIMPLEFIN
    for name, service_account_id in SIMPLEFIN_LINKS.items():
        _link_without_syncing(
            connection, accounts[name][0], service, service_account_id, ran_at
        )

    rows = [
        sync_rows.SyncedRow(
            transaction_id=f"invented-new-{number}",
            txn_date=as_of,
            amount_cents=cents,
            currency="USD",
            description=description,
            is_posted=True,
        )
        for number, (cents, description) in enumerate(NEW_SYNCED_ROWS)
    ]
    # A finished result always names its upload, even one that brought nothing.
    bank = sync_rows.METHOD_ENABLE_BANKING
    finished = [
        ("K Checking", service, rows),
        ("K Savings", service, []),
        (CONSENT_LINKED_ACCOUNT, bank, []),
    ]
    uploaded = {}
    for name, name_service, synced_rows in finished:
        loaded = uploads.load_sync(
            connection, accounts[name][0], name_service, synced_rows, ran_at
        )
        uploaded[name] = (name_service, loaded.upload_id)

    # The new rows count as transfers, so no month's totals move because of them.
    new_rows = connection.execute(
        "SELECT transaction_id FROM transactions WHERE upload_id = ?",
        (uploaded["K Checking"][1],),
    ).fetchall()
    for row in new_rows:
        records.set_override(connection, row["transaction_id"], category="transfer")

    run_id = sync_records.start_run(connection, "button", ran_at)
    gap_start = (as_of - datetime.timedelta(days=GAP_DAYS_AGO)).isoformat()
    for name, (name_service, upload_id) in uploaded.items():
        sync_records.record_result(
            connection,
            run_id,
            accounts[name][0],
            name_service,
            "done",
            upload_id=upload_id,
            now=ran_at,
            needs_csv_before=gap_start if name == "K Savings" else None,
        )
    sync_records.record_result(
        connection,
        run_id,
        accounts["L Card"][0],
        service,
        "stopped",
        reason=reasons.REASON_SIGN_UNCHECKED,
        now=ran_at,
        rows_offered=UNCHECKED_ROWS_OFFERED,
    )
    sync_records.finish_run(connection, run_id, ran_at)
    return run_id


def _set_long_term(
    connection: sqlite3.Connection, accounts: dict[str, tuple[int, str]]
) -> None:
    """Mark the invented Roth as money meant for later.

    Args:
        connection: The database being filled.
        accounts: Account name -> `(account_id, currency)`.
    """
    owner = people.read_household(connection).person_ids[0]
    for name in LONG_TERM_ACCOUNTS:
        records.set_account_settings(connection, accounts[name][0], owner, True)


def _divide_accounts(
    connection: sqlite3.Connection, accounts: dict[str, tuple[int, str]]
) -> None:
    """Mark the holdings of the invented brokerage account, as its window would.

    Args:
        connection: The database being filled, with its balances.
        accounts: Account name -> `(account_id, currency)`.
    """
    for name, marks in SAMPLE_MARKS.items():
        account_splits.save_split(
            connection, accounts[name][0], money_purpose.METHOD_HOLDINGS, "", marks
        )


def _add_extra_categories(connection: sqlite3.Connection) -> None:
    """Give two charges and one rule an extra category or two.

    The main categories stay, so no total of the sample changes.

    Args:
        connection: The sample database.
    """
    for description, primary, extras in ROWS_WITH_EXTRAS:
        row = connection.execute(
            "SELECT transaction_id FROM transactions"
            " WHERE description = ? AND txn_date >= ? ORDER BY txn_date LIMIT 1",
            (description, f"{FIRST_RECENT_MONTH.year}-01-01"),
        ).fetchone()
        extra_categories.save_categories(
            connection, row["transaction_id"], None, primary, extras, keep_primary=True
        )

    text, category, extras = RULE_WITH_EXTRAS
    rule = connection.execute(
        "SELECT rule_id FROM rules WHERE pattern = ?", (text,)
    ).fetchone()
    rules.set_rule_categories(connection, rule["rule_id"], category, extras)


def _add_purchase_and_refunds(
    connection: sqlite3.Connection, example: RefundExample, as_of: datetime.date
) -> tuple[int, list[int]]:
    """Add the rows of one refund example, with nothing linked yet.

    Args:
        connection: The sample database.
        example: What to add.
        as_of: The date everything recent is counted from.

    Returns:
        The purchase's id and the refunds' ids.
    """
    account = connection.execute(
        "SELECT account_id, currency FROM accounts WHERE name = ?", (example.account,)
    ).fetchone()
    # A purchase of "last year" is on a fixed day of December, so that it is in another
    # year than its refund whatever day `as_of` is.
    if example.december_day is not None:
        bought_on = datetime.date(as_of.year - 1, 12, example.december_day)
    else:
        bought_on = as_of - datetime.timedelta(days=example.days_ago)
    place = (account["account_id"], account["currency"])
    cents = -sum(cost for cost, _category in example.pieces)
    purchase = _add_row(connection, place, bought_on, cents, example.shop)
    if len(example.pieces) == 1:
        category = example.pieces[0][1]
        records.set_override(connection, purchase, category=category)
    else:
        parts = [splits.SplitPiece(-cost, name) for cost, name in example.pieces]
        splits.split_transaction(connection, purchase, parts)

    refunds = []
    for days_ago, refund_cents, account_name in example.refunds:
        back = connection.execute(
            "SELECT account_id, currency FROM accounts WHERE name = ?", (account_name,)
        ).fetchone()
        day = as_of - datetime.timedelta(days=days_ago)
        side = (back["account_id"], back["currency"])
        refunds.append(_add_row(connection, side, day, refund_cents, example.shop))
    return purchase, refunds


def add_refund_examples(
    connection: sqlite3.Connection, as_of: datetime.date
) -> list[int]:
    """Add refunds in every state the refund windows know.

    This is not part of `add_redesign_layer`, because links move money between months:
    the tests compare that layer's months with figures saved before links existed.

    Args:
        connection: A database just filled by `add_redesign_layer`.
        as_of: The date everything recent is counted from.

    Returns:
        The ids of the links that were made.
    """
    for example in REFUND_EXAMPLES:
        purchase, refunds = _add_purchase_and_refunds(connection, example, as_of)
        if example.is_linked:
            for refund in refunds:
                refund_links.link_purchase(
                    connection, (refund, None), (purchase, None), _noon(as_of)
                )

    # Money back that belongs to no purchase, and somebody said so.
    card = connection.execute(
        "SELECT account_id, currency FROM accounts WHERE name = 'K Card'"
    ).fetchone()
    day = as_of - datetime.timedelta(days=12)
    side = (card["account_id"], card["currency"])
    cashback = _add_row(connection, side, day, 1500, "SAMPLE CARD CASHBACK")
    refund_links.mark_no_purchase(connection, (cashback, None), _noon(as_of))

    rows = connection.execute("SELECT refund_link_id FROM refund_links").fetchall()
    return [row["refund_link_id"] for row in rows]


@dataclass(frozen=True)
class ReviewExample:
    """One invented row that waits on the Review page.

    Attributes:
        days_ago: Its date, in days before `as_of`.
        account: The account's name.
        cents: The amount; money out is negative.
        description: The bank's text.
        category: Claude's suggestion, or None for a row without one.
        note: What Claude guesses about the shop.
        clue: What decided it (`claude_suggestions.CLUE_LABELS`).
        how: How Claude decided, in its own words.
    """

    days_ago: int
    account: str
    cents: int
    description: str
    category: str | None = None
    note: str | None = None
    clue: str | None = None
    how: str | None = None


# A rule that asks for review, and names another category than Claude does.
REVIEW_RULE = ("SAMPLE DEPOT", "Other shopping")

REVIEW_EXAMPLES = [
    # One shop six times, so filing it twice can offer the rest.
    ReviewExample(
        4,
        "K Card",
        -640,
        "TEA HARBOUR 0117",
        "Eating Out",
        "A tea room.",
        "name",
        "The name says it; I found no shop with exactly this name.",
    ),
    ReviewExample(
        11,
        "K Card",
        -710,
        "TEA HARBOUR 0117",
        "Eating Out",
        "A tea room.",
        "name",
        "The name says it; I found no shop with exactly this name.",
    ),
    ReviewExample(18, "K Card", -585, "TEA HARBOUR 0117"),
    ReviewExample(26, "K Checking", -640, "TEA HARBOUR 0204"),
    ReviewExample(33, "L Euro Card", -720, "TEA HARBOUR 0204"),
    ReviewExample(47, "L Card", -1290, "TEA HARBOUR 0117"),
    # The same first word, but two different shops.
    ReviewExample(
        10,
        "K Card",
        -1150,
        "CAT CAFE",
        "Eating Out",
        "A cafe with cats.",
        "name",
        "The name says it. No other row is from this shop.",
    ),
    ReviewExample(
        12,
        "K Card",
        -8400,
        "CAT HOSPITAL",
        "Health",
        "Probably a vet.",
        "name",
        "An animal hospital by its name. The other shop starting with this word is a"
        " cafe, so I did not go by that one.",
    ),
    # PayPal rows that name no shop: nothing says they belong together.
    ReviewExample(14, "L Town Giro", -1899, "PayPal Europe / INVENTED-REF-0001"),
    ReviewExample(21, "L Town Giro", -2450, "PayPal Europe / INVENTED-REF-0002"),
    # Money in.
    ReviewExample(
        15,
        "K Checking",
        4500,
        "INVENTED FRIEND PAYBACK",
        "Eating Out",
        "Perhaps a shared dinner.",
        "surrounding_rows",
        "I found nothing about this name. A restaurant two days earlier suggests that"
        " a friend paid back a share.",
    ),
    ReviewExample(24, "L Town Giro", 3200, "BEISPIEL GUTSCHRIFT"),
    # The rule above decides this row, and Claude disagrees.
    ReviewExample(
        17,
        "K Card",
        -3975,
        "SAMPLE DEPOT 118",
        "Utilities",
        "Probably light bulbs and tape.",
        "note",
        "Your note on an earlier row from this shop names repairs at home.",
    ),
]


def add_review_examples(connection: sqlite3.Connection, as_of: datetime.date) -> int:
    """Add rows in every state the Review page knows.

    Like the refund examples, this is apart from `add_redesign_layer`, whose months
    are compared with figures saved long before.

    Args:
        connection: A database just filled by `add_redesign_layer`.
        as_of: The date everything recent is counted from.

    Returns:
        How many rows were added.
    """
    pattern, category = REVIEW_RULE
    rules.add_rule(connection, pattern, category, needs_review=True)
    for example in REVIEW_EXAMPLES:
        account = connection.execute(
            "SELECT account_id, currency FROM accounts WHERE name = ?",
            (example.account,),
        ).fetchone()
        day = as_of - datetime.timedelta(days=example.days_ago)
        place = (account["account_id"], account["currency"])
        row_id = _add_row(connection, place, day, example.cents, example.description)
        if example.category is None:
            continue
        # `False`: Claude does not know the shop, so its suggestion waits.
        claude_suggestions.save_claude_suggestion(
            connection,
            str(row_id),
            example.category,
            example.note,
            False,
            example.clue,
            example.how,
            now=_noon(as_of),
        )
    return len(REVIEW_EXAMPLES)


# Purchases that arrive by CSV, are deleted, and come again by a sync two days later:
# `(days before as_of, positive cents, text)`. The second one is restored afterwards, so
# only its copy stays left out.
DELETED_EXAMPLES = [
    (5, 8420, "SAMPLE MARKET HALL"),
    (4, 1450, "SAMPLE TRAM TICKETS"),
]
DELETED_TRANSFER = "TRANSFER TO SAVINGS"


def add_deleted_examples(connection: sqlite3.Connection, as_of: datetime.date) -> None:
    """Delete a few rows, for the pictures of the page "Deleted".

    This is only for `tools/screenshots.py`: a deleted row counts nowhere, so the totals
    that tests expect of the sample would change.

    Args:
        connection: A database just filled by `add_redesign_layer`.
        as_of: The date everything recent is counted from.
    """
    card = connection.execute(
        "SELECT account_id FROM accounts WHERE name = 'K Card'"
    ).fetchone()["account_id"]
    csv_rows = [
        (as_of - datetime.timedelta(days=days), cents, text)
        for days, cents, text in DELETED_EXAMPLES
    ]
    deleted_at = _noon(as_of - datetime.timedelta(days=3))
    uploads.load_upload(
        connection, card, "invented-more.csv", _card_file(csv_rows), deleted_at
    )
    first, restored = (_newest_row(connection, text) for _, _, text in csv_rows)
    deleted.delete(connection, [first, restored], deleted_at)

    # The other service sends both again: each is left out as a copy.
    synced = [
        sync_rows.SyncedRow(
            transaction_id=f"invented-again-{number}",
            txn_date=day + datetime.timedelta(days=2),
            amount_cents=-cents,
            currency="USD",
            description=text,
            is_posted=True,
        )
        for number, (day, cents, text) in enumerate(csv_rows)
    ]
    came_again = _noon(as_of - datetime.timedelta(days=1))
    uploads.load_sync(connection, card, sync_rows.METHOD_SIMPLEFIN, synced, came_again)
    deleted.restore(connection, [restored], came_again)

    # A transfer goes with its other half. The counted row of the decided pair shows
    # the word "Deleted" on the Duplicates page.
    kept = connection.execute(
        "SELECT matched_transaction_id FROM possible_duplicates"
        " WHERE status = 'confirmed'"
    ).fetchone()[0]
    transfer = _newest_row(connection, DELETED_TRANSFER)
    deleted.delete(connection, [transfer], _noon(as_of))
    deleted.delete(connection, [kept], _noon(as_of))


def _newest_row(connection: sqlite3.Connection, text: str) -> int:
    """Give the newest row with this text."""
    return connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = ?"
        " ORDER BY txn_date DESC, transaction_id DESC LIMIT 1",
        (text,),
    ).fetchone()["transaction_id"]


def add_redesign_layer(
    connection: sqlite3.Connection, as_of: datetime.date
) -> RedesignSummary:
    """Add the extra invented rows to a database holding the basic sample.

    Args:
        connection: A database just filled by `create_sample_household`.
        as_of: The date everything recent is counted from.

    Returns:
        How much was added.

    Raises:
        ValueError: If `as_of` is before the basic sample ends, or the layer
            was already added (account names are unique).
    """
    if as_of < FIRST_RECENT_MONTH:
        raise ValueError(f"--as-of must be {FIRST_RECENT_MONTH} or later")

    accounts_before = _count(connection, "SELECT COUNT(*) FROM accounts")
    rows_before = _count(connection, "SELECT COUNT(*) FROM transactions")
    flights_before = _count(connection, "SELECT COUNT(*) FROM flights")

    # Rates first, so anything that converts currencies can find one.
    _add_rates(connection, as_of)
    accounts = _add_accounts(connection)
    _add_recent_months(connection, accounts, as_of)
    _add_review_rows(connection, accounts, as_of)
    _add_duplicates(connection, accounts["K Card"][0], as_of)
    _add_investments(connection, accounts, as_of)
    _add_flights_and_stay(connection, as_of)
    run_id = _add_sync_results(connection, accounts, as_of)
    _add_balances(connection, accounts, as_of, run_id)
    _add_past_values(connection, accounts, as_of)
    _set_long_term(connection, accounts)
    _divide_accounts(connection, accounts)
    _add_bank_permission(connection, accounts[CONSENT_LINKED_ACCOUNT][0], as_of)
    _add_extra_categories(connection)

    # The same follow-up steps an upload runs, over everything added.
    transfers.detect_transfers(connection, now=_noon(as_of))
    category_jobs.run_jobs(connection)

    return RedesignSummary(
        accounts=_count(connection, "SELECT COUNT(*) FROM accounts") - accounts_before,
        transactions=_count(connection, "SELECT COUNT(*) FROM transactions")
        - rows_before,
        review_rows=len(REVIEW_ROWS),
        claude_notes=_count(
            connection,
            "SELECT COUNT(*) FROM category_suggestions WHERE source = 'claude'",
        ),
        duplicate_pairs=_count(
            connection,
            "SELECT COUNT(*) FROM possible_duplicates WHERE status = 'waiting'",
        ),
        flights=_count(connection, "SELECT COUNT(*) FROM flights") - flights_before,
        balances=_count(connection, "SELECT COUNT(*) FROM balance_snapshots"),
        holdings=_count(connection, "SELECT COUNT(*) FROM holding_snapshots"),
        past_values=_count(connection, "SELECT COUNT(*) FROM past_values"),
    )
