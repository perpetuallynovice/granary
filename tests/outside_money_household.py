"""An invented household with money that reached or left it outside the bank accounts.

A person can say what a brokerage deposit or wire was, that some
income was a gift, and what was spent from an account the app does not know. This file
builds a household in which all of that can happen:

- p1 and p2 each have a checking account, a card and a brokerage account;
- p1 has a second brokerage account, and there is one that belongs to both;
- wages, gifts and wires go through the brokerage accounts, some of them as halves of
  transfers, one as a move between two brokerage accounts;
- the files of the brokerage accounts end before the newest bank rows.

`collect` writes down every figure of the app. `outside_money_before.json` holds what
the code answered about this household before anything could be marked. While nobody
marks anything, the answers must stay the same.
"""

import datetime
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import everything_before
import whole_answers
from conftest import add_brokerage_row, store_rates
from household import LETTERS
from investment_stand_in import add_brokerage, save_day

from finance import (
    cost_for,
    deleted,
    queries,
    records,
    refund_choice,
    settings,
    transfers,
)

FIRST = datetime.date(2026, 1, 1)
TODAY = whole_answers.AS_OF
NOW = datetime.datetime(2026, 12, 26, 12, 0)
# What the marks add to an answer, and how it looks while there is nothing to say.
ADDED: dict[str, object] = {
    "gift_cents": 0,
    "paid_estimate_cents": 0,
    "costs_estimate_cents": 0,
    "estimate_cents": 0,
    "warnings": [],
    "outside": {
        "warnings": [],
        "has_wire": False,
        "waiting": 0,
        "files_end": [],
        "overlaps": [],
    },
}
GOLDEN_FILE = Path(__file__).parent / "outside_money_before.json"


@dataclass(frozen=True)
class Rows:
    """The numbers of the rows a test marks, and of the accounts.

    Attributes:
        wages: A deposit of 2,000.00 in p1's brokerage account, without another half.
        gift: A deposit of 5,000.01 in p2's brokerage account.
        joint_gift: One of 300.01 in the brokerage account of both.
        wire: 3,000.00 that left p1's brokerage account for an unknown place.
        joint_wire: 70.00 that left the account of both.
        dividend: A dividend, which is no money from outside.
        paired_deposit: A deposit whose other half is a row of p1's checking account.
        deleted_deposit: The same, but that bank row is deleted.
        journal_in: One side of a move between p1's two brokerage accounts.
        journal_out: Its other side.
        aunt: 1,000.00 of income in p1's checking account.
        accounts: Account name -> its number.
    """

    wages: int
    gift: int
    joint_gift: int
    wire: int
    joint_wire: int
    dividend: int
    paired_deposit: int
    deleted_deposit: int
    journal_in: int
    journal_out: int
    aunt: int
    accounts: dict[str, int]


def _add_accounts(connection: sqlite3.Connection) -> dict[str, int]:
    """Add checking and a card for each person, and four brokerage accounts."""
    found = {}
    for person in ("p1", "p2"):
        for kind, words in (("checking", "Checking"), ("credit_card", "Card")):
            name = f"{LETTERS[person]} {words}"
            found[name] = records.add_account(
                connection, name, "Test Bank", person, "USD", account_type=kind
            )
    for name, owner in (
        ("K Broker", "p1"),
        ("K Broker 2", "p1"),
        ("L Broker", "p2"),
        ("Joint Broker", "p1+p2"),
    ):
        found[name] = add_brokerage(connection, name, owner)
    return found


def bank_row(
    connection: sqlite3.Connection,
    account_id: int,
    day: str,
    cents: int,
    category: str | None = None,
    currency: str = "USD",
    text: str = "ROW",
) -> int:
    """Add one bank row, with a category chosen by hand if one is given."""
    when = datetime.date.fromisoformat(day)
    row = records.add_transaction(connection, account_id, when, cents, currency, text)
    if category is not None:
        records.set_override(connection, row, category=category)
    return row


def _add_bank_rows(connection: sqlite3.Connection, accounts: dict[str, int]) -> int:
    """Add ordinary spending and income; give the number of the aunt's money."""
    for name, day, cents, category in (
        ("K Card", "2026-01-10", -10_001, "food"),
        ("L Card", "2026-02-11", -20_003, "food"),
        ("K Card", "2026-05-12", -3_333, "travel"),
        ("L Checking", "2026-02-28", 200_000, "salary"),
        ("L Checking", "2026-12-20", -4_444, "food"),
    ):
        bank_row(connection, accounts[name], day, cents, category)
    for_p2 = bank_row(connection, accounts["K Card"], "2026-06-01", -5_001, "food")
    cost_for.set_for(connection, (for_p2, None), ["p2"])
    bank_row(connection, accounts["K Card"], "2026-06-02", -900, "food", "EUR")
    return bank_row(
        connection, accounts["K Checking"], "2026-03-03", 100_000, "salary", text="AUNT"
    )


def build(connection: sqlite3.Connection) -> Rows:
    """Fill an empty database with the household.

    Args:
        connection: A new database.

    Returns:
        The numbers of what was made.
    """
    accounts = _add_accounts(connection)
    aunt = _add_bank_rows(connection, accounts)
    store_rates(
        connection, {("2026-06-02", "USD"): 1_100_000, ("2026-12-25", "USD"): 1_200_000}
    )

    def broker_row(name: str, day: str, action: str, cents: int, **more: object) -> int:
        """Add one row of a brokerage account."""
        return add_brokerage_row(connection, accounts[name], day, action, cents, **more)

    wages = broker_row("K Broker", "2026-02-02", "Funds Received", 200_000)
    gift = broker_row("L Broker", "2026-03-10", "MoneyLink Deposit", 500_001)
    joint_gift = broker_row("Joint Broker", "2026-04-01", "Funds Received", 30_001)
    wire = broker_row("K Broker", "2026-04-15", "Wire Sent", -300_000)
    joint_wire = broker_row("Joint Broker", "2026-04-16", "Wire Sent", -7_000)
    dividend = broker_row("K Broker", "2026-04-20", "Cash Dividend", 1_234, symbol="A")
    journal_out = broker_row("K Broker", "2026-05-01", "Journal", -40_000)
    journal_in = broker_row("K Broker 2", "2026-05-01", "Journal", 40_000)

    # Two transfers from checking to the brokerage account. The bank half of the second
    # one is deleted afterwards.
    bank_row(connection, accounts["K Checking"], "2026-05-20", -55_500)
    paired = broker_row("K Broker", "2026-05-21", "Funds Received", 55_500)
    gone = bank_row(connection, accounts["L Checking"], "2026-05-22", -66_600)
    deleted_deposit = broker_row("L Broker", "2026-05-23", "Funds Received", 66_600)
    transfers.detect_transfers(connection, NOW)
    deleted.delete(connection, [gone], NOW)

    for number, name in enumerate(("K Broker", "K Broker 2", "L Broker")):
        save_day(connection, accounts[name], "2026-12-24", 1_000_001 + number)
    settings.set_starting_day(connection, FIRST, TODAY)
    return Rows(
        wages=wages,
        gift=gift,
        joint_gift=joint_gift,
        wire=wire,
        joint_wire=joint_wire,
        dividend=dividend,
        paired_deposit=paired,
        deleted_deposit=deleted_deposit,
        journal_in=journal_in,
        journal_out=journal_out,
        aunt=aunt,
        accounts=accounts,
    )


def collect(connection: sqlite3.Connection) -> dict[str, str]:
    """Write down every figure of the app, over all dates and in dollars.

    Args:
        connection: The household's database.

    Returns:
        What it is -> the answer as text.
    """
    found = everything_before.main_figures(connection)
    others = whole_answers._narrowed_figures(
        connection, everything_before.ALL_DATES, ("p1", "p2")
    )
    for refunds in refund_choice.REFUND_CHOICES:
        others[f"carried, {refunds}"] = queries.get_who_carried_what(
            connection, "USD", refunds, TODAY
        )
    return found | {name: whole_answers.as_text(one) for name, one in others.items()}


def as_before(found: dict[str, str]) -> dict[str, str]:
    """Take out what the marks added while it is empty, and shorten long answers.

    Args:
        found: From `collect`.

    Returns:
        The same in the form of the golden file.
    """
    return {
        name: whole_answers.shortened(
            whole_answers.as_text(_without_new(json.loads(one)))
        )
        for name, one in found.items()
    }


def _without_new(value: object) -> object:
    """Leave out the fields and columns of `ADDED`, but only when nothing is in them."""
    if isinstance(value, list):
        return [_without_new(one) for one in value if one not in list(ADDED)]
    if not isinstance(value, dict):
        return value
    return {
        key: _without_new(one)
        for key, one in value.items()
        if key not in ADDED or one != ADDED[key]
    }


def investments_and_balances(connection: sqlite3.Connection) -> dict[str, str]:
    """Write down only the figures of Investments, and every balance.

    No mark may ever change one of these.
    """
    return {
        name: whole_answers.as_text(value)
        for name, value in whole_answers._balances(connection).items()
    }


def read_golden() -> dict[str, str]:
    """Read what the code answered before anything could be marked."""
    return json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
