"""Invented brokerage accounts for the tests of Investments: balances, funds and files.

Everything here is made up. A balance and its holdings are saved the way a sync does it
(`snapshots.insert_snapshot`), and a file is loaded the way the upload page does it.
"""

import datetime
import sqlite3
from collections.abc import Sequence

from conftest import schwab_brokerage_file

from finance import records, uploads
from finance.sync import snapshots

# (symbol, name, value in cents, cost in cents or None)
Fund = tuple[str, str, int, int | None]


def add_brokerage(
    connection: sqlite3.Connection,
    name: str = "K Brokerage",
    owner: str = "p1",
    currency: str = "USD",
    is_long_term: bool = False,
) -> int:
    """Add a brokerage account; give its number."""
    account_id = records.add_account(
        connection, name, "Schwab", owner, currency, "schwab_brokerage"
    )
    if is_long_term:
        records.set_account_settings(connection, account_id, owner, True, None)
    return account_id


def save_day(
    connection: sqlite3.Connection,
    account_id: int,
    day: str,
    balance_cents: int,
    funds: Sequence[Fund] | None = (),
    currency: str = "USD",
    proven: bool | None = None,
    hour: int = 12,
    fund_currency: str | None = None,
) -> None:
    """Save a balance and its holdings as a sync does.

    Args:
        connection: The test's connection.
        account_id: The account.
        day: The day as ISO text.
        balance_cents: The balance.
        funds: The holdings; None means that the sync read no list of holdings.
        currency: The currency of the balance, and usually of the holdings.
        proven: The stored sign flag; by default what a brokerage sync would store.
        hour: The hour it was fetched, to tell two syncs of one day apart.
        fund_currency: The currency of the holdings, when it is another one.
    """
    holdings = None
    if funds is not None:
        holdings = [
            snapshots.HoldingReading(
                symbol, name, 100_000_000, value, cost, fund_currency or currency
            )
            for symbol, name, value, cost in funds
        ]
    as_of = datetime.date.fromisoformat(day)
    snapshots.insert_snapshot(
        connection,
        account_id,
        None,
        "simplefin",
        snapshots.AccountSnapshot(currency, as_of, balance_cents, None, holdings),
        balance_cents >= 0 if proven is None else proven,
        datetime.datetime(
            as_of.year, as_of.month, as_of.day, hour, tzinfo=datetime.UTC
        ),
    )
    connection.commit()


def type_value(
    connection: sqlite3.Connection,
    account_id: int,
    day: str,
    cents: int,
    currency: str = "USD",
) -> None:
    """Store a value typed from an old screenshot."""
    connection.execute(
        "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
        " entered_at) VALUES (?, ?, ?, ?, '2026-12-01T09:00:00')",
        (account_id, day, cents, currency),
    )
    connection.commit()


def load_file(
    connection: sqlite3.Connection,
    account_id: int,
    rows: Sequence[tuple[str, str, str, str, str]],
    loaded: str = "2026-12-25",
    runs_through: str | None = None,
) -> int:
    """Load a Schwab file; give its number.

    Args:
        connection: The test's connection.
        account_id: The account.
        rows: `(ISO day, action, symbol, shares, amount)`, all as text.
        loaded: The day it is loaded.
        runs_through: The day it runs through, when that is not its usual day.
    """
    cells = []
    for day, action, symbol, shares, amount in rows:
        date_cell = datetime.date.fromisoformat(day).strftime("%m/%d/%Y")
        cells.append([date_cell, action, symbol, "INVENTED", shares, "", "", amount])
    loaded_at = datetime.datetime.fromisoformat(f"{loaded}T09:00:00")
    result = uploads.load_upload(
        connection, account_id, "invented.csv", schwab_brokerage_file(cells), loaded_at
    )
    if runs_through is not None:
        connection.execute(
            "UPDATE uploads SET runs_through = ? WHERE upload_id = ?",
            (runs_through, result.upload_id),
        )
        connection.commit()
    return result.upload_id
