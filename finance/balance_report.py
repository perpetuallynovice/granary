"""A report of each account's month-end balances, to hold against bank statements.

Run it yourself in Terminal, from the project folder:

    .venv/bin/python -m finance.balance_report
    .venv/bin/python -m finance.balance_report --months 6
    .venv/bin/python -m finance.balance_report --counts-only

Why it exists: the balance history is worked out from saved
balances, typed values and the stored rows. Only real bank statements can show
that it is right, and Claude never reads real data. So this prints, for each
account:

* its month-end balances, newest first, with how each was found (the same
  figures as the table on the Accounts page);
* every saved balance that disagrees with the one worked back from the next
  saved balance, with both amounts and the difference. A line here usually
  means a missing upload, or a card row the bank counts a day later;
* how many rows had to be left out (a row or saved balance in another currency
  than its account's, or a brokerage money row with no amount);
* how many rows typed by hand (cash entries) were left out of an account that
  also has bank rows: that money never went through the bank, so it is not in
  the bank's balance either (a "Manual entries only" account keeps them).

With `--counts-only` it prints counts only: no account name, amount or date,
so the output can be shared.

The report only reads: it opens the database "read-only", which means SQLite
refuses any change, and a mistyped path cannot create a new file.
"""

import argparse
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from finance import balance_history, db, migrations, money, queries
from finance.real_database import REAL_DATABASE_PATH
from finance.sync import snapshots

MISMATCH_TITLE = "Saved balances that disagree"
LEFT_OUT_TITLE = "Rows or saved balances left out (another currency, or no amount)"
CASH_LEFT_OUT_TITLE = "Cash entries left out (this account has bank rows)"
NO_HISTORY_TITLE = "Accounts with no balance history (no saved or typed value)"


def _balance_line(balance: balance_history.DailyBalance) -> str:
    """Write one month-end balance.

    Args:
        balance: The balance.

    Returns:
        A line such as `    2025-06-30  12,345.67 USD  Estimate`, plus
        `  (sign not proven)` when it needs that mark.
    """
    amount = money.format_money(balance.balance_cents, balance.currency)
    how = balance_history.HOW_TEXT[balance.how]
    line = f"    {balance.day.isoformat()}  {amount}  {how}"
    mark = snapshots.balance_mark(balance.signs_proven)
    return f"{line}  ({mark})" if mark else line


def _mismatch_line(mismatch: balance_history.Mismatch) -> str:
    """Write one saved balance that disagrees.

    Args:
        mismatch: The disagreement.

    Returns:
        The day, the saved amount, the worked-back amount and the difference,
        plus `  (sign not proven)` when either saved balance compared is not
        proven: then none of the three amounts is a normal figure.
    """
    currency = mismatch.currency
    saved = money.format_money(mismatch.saved_cents, currency)
    worked_back = money.format_money(mismatch.worked_back_cents, currency)
    difference = money.format_money(mismatch.difference_cents, currency)
    line = (
        f"    {mismatch.day.isoformat()}  saved {saved}, worked back {worked_back},"
        f" difference {difference}"
    )
    mark = snapshots.balance_mark(mismatch.signs_proven)
    return f"{line}  ({mark})" if mark else line


def _newest(
    balances: list[balance_history.DailyBalance], months: int | None
) -> list[balance_history.DailyBalance]:
    """Keep only the newest `months` month-end balances.

    Args:
        balances: Month-end balances, newest first.
        months: How many to keep, or None for all.

    Returns:
        The kept balances, newest first.
    """
    if months is None:
        return balances
    return balances[:months]


def _account_lines(
    title: str,
    history: balance_history.AccountHistory,
    left_out: int,
    cash_left_out: int,
    months: int | None,
) -> list[str]:
    """Write one account's full section.

    Args:
        title: The account's name, type and currency.
        history: Its balance history.
        left_out: How many of its rows were left out.
        cash_left_out: How many cash entries were left out of it.
        months: How many month ends to print, or None for all.

    Returns:
        The lines, ending with a blank line.
    """
    balances = _newest(queries.month_end_balances(history), months)
    mismatches = balance_history.saved_mismatches(history)

    lines = [title, f"  Month-end balances, newest first: {len(balances)}"]
    lines += [_balance_line(balance) for balance in balances]
    lines.append(f"  {MISMATCH_TITLE}: {len(mismatches)}")
    lines += [_mismatch_line(mismatch) for mismatch in mismatches]
    lines.append(f"  {LEFT_OUT_TITLE}: {left_out}")
    if not history.is_brokerage:
        lines.append(f"  {CASH_LEFT_OUT_TITLE}: {cash_left_out}")
    lines.append("")
    return lines


def _counts_line(
    number: int,
    type_label: str,
    history: balance_history.AccountHistory,
    left_out: int,
    cash_left_out: int,
    months: int | None,
) -> str:
    """Write one account's counts, with nothing that could identify it.

    Args:
        number: The account's place in the report ("account 1").
        type_label: Its type, such as "Checking".
        history: Its balance history.
        left_out: How many of its rows were left out.
        cash_left_out: How many cash entries were left out of it.
        months: How many month ends to count, or None for all.

    Returns:
        One line of counts.
    """
    balances = _newest(queries.month_end_balances(history), months)
    kinds = Counter(balance.how for balance in balances)
    kind_counts = ", ".join(
        f"{balance_history.HOW_TEXT[how].lower()} {kinds[how]}"
        for how in balance_history.HOW_TEXT
    )
    unproven = sum(1 for balance in balances if not balance.signs_proven)
    mismatches = len(balance_history.saved_mismatches(history))
    return (
        f"account {number} ({type_label}): {len(balances)} month-end balances"
        f" ({kind_counts}); sign not proven {unproven};"
        f" saved balances that disagree {mismatches}; rows left out {left_out};"
        f" cash entries left out {cash_left_out}"
    )


def _read(
    connection: sqlite3.Connection,
) -> tuple[list[dict], queries.HistoryReading]:
    """Read the accounts and their histories.

    Args:
        connection: A read-only connection.

    Returns:
        The accounts (as dicts, in the order of their ids) and the histories.
    """
    accounts = queries.list_accounts(connection).sort_values("account_id")
    return accounts.to_dict("records"), queries.read_balance_history(connection)


def report_lines(
    database_path: Path, months: int | None = None, counts_only: bool = False
) -> list[str]:
    """Write the whole report.

    Args:
        database_path: The database file to read.
        months: How many month ends to print per account, or None for all.
        counts_only: True to print counts only (no names, amounts or dates).

    Returns:
        The lines to print.

    Raises:
        migrations.OldDatabaseError: If an older version of the app made the file.
        sqlite3.Error: If the file is missing or cannot be read.
    """
    connection = db.connect_for_report(database_path)
    try:
        accounts, reading = _read(connection)
    finally:
        connection.close()

    lines = []
    without_history = 0
    for number, account in enumerate(accounts, start=1):
        history = reading.histories.get(account["account_id"])
        if history is None:
            without_history += 1
            continue
        left_out = reading.left_out.get(account["account_id"], 0)
        cash_left_out = reading.cash_left_out.get(account["account_id"], 0)
        type_label = account["account_type_label"]
        if counts_only:
            lines.append(
                _counts_line(
                    number, type_label, history, left_out, cash_left_out, months
                )
            )
            continue
        title = f"{account['name']} ({type_label}, {account['currency']})"
        lines += _account_lines(title, history, left_out, cash_left_out, months)

    lines.append(f"{NO_HISTORY_TITLE}: {without_history}")
    return lines


def main(argv: list[str] | None = None) -> int:
    """Print the report.

    Args:
        argv: The arguments (without the program name); None uses the real ones.

    Returns:
        0 on success, 1 when the database could not be read.
    """
    parser = argparse.ArgumentParser(
        description="Print each account's month-end balances. Changes nothing."
    )
    parser.add_argument("--database", type=Path, default=REAL_DATABASE_PATH)
    parser.add_argument(
        "--months", type=int, default=None, help="newest month ends to print"
    )
    parser.add_argument(
        "--counts-only", action="store_true", help="print counts only, for sharing"
    )
    arguments = parser.parse_args(argv)
    if arguments.months is not None and arguments.months < 1:
        parser.error("--months must be 1 or more")

    try:
        lines = report_lines(
            arguments.database, arguments.months, arguments.counts_only
        )
    except (sqlite3.Error, migrations.OldDatabaseError) as error:
        print(f"Could not read the database: {error}", file=sys.stderr)
        return 1

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
