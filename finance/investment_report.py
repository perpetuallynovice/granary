"""A report of the Investments page's figures, to hold against Schwab's own pages.

Run it yourself in Terminal, from the project folder:

    .venv/bin/python -m finance.investment_report
    .venv/bin/python -m finance.investment_report --counts-only

Why it exists: only Schwab's own pages can show that the figures are right, and Claude
never reads real data. So this prints, for each brokerage account, all in US dollars:

* what its newest balance is for (current use, savings, and so on);
* its known values, newest first;
* what was added, taken out, and how much it grew between the first and the last known
  value, and every stretch that could not be sorted, with the reason;
* its files: how far they reach, and which days are missing;
* how many holdings came without a cost, so that "Since bought" stays empty.

With `--counts-only` it prints counts only: no name, amount or date, so the output can
be shared.

The report uses the same readers as the page, and it only reads: it opens the database
"read-only", which means SQLite refuses any change, and a mistyped path cannot create a
new file.
"""

import argparse
import datetime
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from finance import date_choices, db, migrations, queries, schwab_files
from finance.investment_figures import (
    AccountGrowth,
    AccountHoldings,
    AccountPurpose,
    AccountValues,
    Covered,
)
from finance.market_movement import NotSorted
from finance.money import format_money_sign
from finance.real_database import REAL_DATABASE_PATH
from finance.sync import links

NO_ACCOUNTS = "No brokerage account."
NOT_PROVEN = "  (sign not proven)"
NO_RATE = "left out, an exchange rate is missing"
OTHER_CURRENCY = "left out, a holding is in another currency"
PART_WORDS = (
    ("current_use", "Current use"),
    ("savings", "Short-term savings"),
    ("long_term", "Long-term"),
    ("not_divided", "Not divided yet"),
    ("not_marked", "Not marked yet"),
)


@dataclass(frozen=True)
class AccountFigures:
    """Everything the report says about one account.

    Attributes:
        name: Its name.
        purpose: What its money is for, or None without a value.
        values: Its known values, or None without any.
        growth: What happened between the first and the last, or None.
        covered: What its files cover, or None without a file.
        holdings: The newest saved holdings, or None without any.
        has_files: Whether any Schwab file was loaded.
        left_out: Why figures of this account are missing: the name of the field above
            (such as "purpose") -> the reason. Without an entry nothing was left out.
    """

    name: str
    purpose: AccountPurpose | None
    values: AccountValues | None
    growth: AccountGrowth | None
    covered: Covered | None
    holdings: AccountHoldings | None
    has_files: bool
    left_out: Mapping[str, str]


def _dollars(cents: int, is_proven: bool = True) -> str:
    """Write an amount, and say so when its sign is not proven."""
    text = format_money_sign(cents, queries.DEFAULT_REPORTING_CURRENCY)
    return text if is_proven else text + NOT_PROVEN


# --- The full report --------------------


def _purpose_lines(purpose: AccountPurpose | None, left_out: str | None) -> list[str]:
    """Write what the newest balance is for. Parts of 0 are left out."""
    if purpose is None:
        return [f"  What the money is for: {left_out or 'no value yet'}"]
    parts = purpose.parts
    lines = [f"  What the money is for: {_dollars(parts.total, parts.signs_proven)}"]
    for field, words in PART_WORDS:
        cents = getattr(parts, field)
        if cents:
            lines.append(f"    {words}: {_dollars(cents, parts.signs_proven)}")
    return lines


def _value_lines(values: AccountValues | None, left_out: str | None) -> list[str]:
    """Write the known values, newest first."""
    if left_out:
        return [f"  Known values: {left_out}"]
    points = values.points if values else ()
    lines = [f"  Known values, newest first: {len(points)}"]
    for point in reversed(points):
        how = "typed" if point.is_typed else "saved"
        amount = _dollars(point.cents, point.signs_proven)
        lines.append(f"    {point.day.isoformat()}  {amount}  {how}")
    return lines


def _not_sorted_line(part: NotSorted) -> str:
    """Write a stretch that could not be sorted, with the kinds of its reasons."""
    kinds = [
        " ".join([reason.kind.replace("_", " "), *reason.names]).strip()
        for reason in part.reasons
    ]
    is_proven = part.start.signs_proven and part.end.signs_proven
    return (
        f"    Not sorted, {part.start.day.isoformat()} to {part.end.day.isoformat()}:"
        f" {_dollars(part.cents, is_proven)} ({', '.join(kinds)})"
    )


def _growth_lines(growth: AccountGrowth | None, left_out: str | None) -> list[str]:
    """Write what lies between the first and the last known value."""
    if left_out:
        return [f"  Added or grown: {left_out}"]
    if growth is None or growth.change is None:
        return ["  Added or grown: needs two known values"]
    change = growth.change
    first, last = change.first, change.last
    return [
        f"  Added or grown, {first.day.isoformat()} to {last.day.isoformat()}:",
        f"    Money added: {_dollars(change.added_cents)}",
        f"    Money taken out: {_dollars(change.taken_out_cents)}",
        f"    Market movement: {_dollars(change.movement_cents, change.signs_proven)}",
        f"      Dividends: {_dollars(change.dividends_cents)}",
        f"      Fees: {_dollars(change.fees_cents)}",
        f"      Prices: {_dollars(change.prices_cents, change.signs_proven)}",
        *[_not_sorted_line(part) for part in change.not_sorted],
    ]


def _file_lines(figures: AccountFigures) -> list[str]:
    """Write how far the files reach and which days they lack."""
    covered = figures.covered
    if not figures.has_files:
        return ["  Schwab files: none"]
    if covered is None:
        reason = figures.left_out.get("covered", queries.NO_COMPLETE_DAY_TEXT)
        return [f"  Schwab files: {reason}"]
    first, last = covered.first.isoformat(), covered.known_up_to.isoformat()
    lines = [f"  Schwab files: {first} to {last}"]
    for start, end in covered.missing:
        lines.append(f"    In no file: {start.isoformat()} to {end.isoformat()}")
    return lines


def _without_cost(holdings: AccountHoldings | None) -> tuple[int, int]:
    """Count the newest holdings, and those of them that came without a cost."""
    held = holdings.holdings if holdings else ()
    return len(held), sum(1 for one in held if one.cost_cents is None)


def _holding_line(holdings: AccountHoldings | None, left_out: str | None) -> str:
    """Write how many holdings there are, and how many of them lack a cost."""
    if left_out:
        return f"  Holdings: {left_out}"
    held, without_cost = _without_cost(holdings)
    return f"  Holdings: {held}, without a cost: {without_cost}"


def _account_lines(figures: AccountFigures) -> list[str]:
    """Write one account's full section, ending with an empty line."""
    left_out = figures.left_out
    return [
        figures.name,
        *_purpose_lines(figures.purpose, left_out.get("purpose")),
        *_value_lines(figures.values, left_out.get("values")),
        *_growth_lines(figures.growth, left_out.get("growth")),
        *_file_lines(figures),
        _holding_line(figures.holdings, left_out.get("holdings")),
        "",
    ]


# --- Counts only --------------------


def _counts_line(number: int, figures: AccountFigures) -> str:
    """Write one account's counts, with nothing that could identify it."""
    points = figures.values.points if figures.values else ()
    typed = sum(1 for point in points if point.is_typed)
    unproven = sum(1 for point in points if not point.signs_proven)
    change = figures.growth.change if figures.growth else None
    not_sorted = len(change.not_sorted) if change else 0
    missing = len(figures.covered.missing) if figures.covered else 0
    unmarked = len(figures.purpose.unmarked) if figures.purpose else 0
    held, without_cost = _without_cost(figures.holdings)
    return (
        f"account {number}: known values {len(points)} (typed {typed}, sign not proven"
        f" {unproven}); stretches not sorted {not_sorted}; stretches in no file"
        f" {missing}; holdings {held}, without a cost {without_cost},"
        f" not marked {unmarked}"
    )


# --- Reading --------------------


def _find[Item](items: Sequence[Item], account_id: int) -> Item | None:
    """Find an account's item in what a reader gave."""
    for item in items:
        if item.account.account_id == account_id:
            return item
    return None


def _reasons(
    name: str,
    names_without_rate: Mapping[str, Sequence[str]],
    names_with_other_currency: Sequence[str],
) -> dict[str, str]:
    """Say which figures of one account were left out, and why.

    Args:
        name: The account's name.
        names_without_rate: Field of `AccountFigures` -> the accounts that its reader
            left out because an exchange rate is missing.
        names_with_other_currency: The accounts whose holdings cannot be shown.

    Returns:
        The field -> the reason, for `AccountFigures.left_out`.
    """
    reasons = {
        field: NO_RATE for field, names in names_without_rate.items() if name in names
    }
    if name in names_with_other_currency:
        reasons["holdings"] = OTHER_CURRENCY
    return reasons


def _read(
    connection: sqlite3.Connection, today: datetime.date
) -> tuple[list[AccountFigures], set[str]]:
    """Read every brokerage account with the page's own readers.

    Args:
        connection: A read-only connection.
        today: Today's date.

    Returns:
        The accounts' figures, and the names of those that lack an exchange rate.
    """
    days = (date_choices.FIRST_DAY_OF_EVERYTHING, today)
    purpose = queries.get_money_purpose(connection, today)
    values = queries.get_values_over_time(connection, *days)
    growth = queries.get_added_or_grown(connection, *days)
    holdings = queries.get_holdings_on(connection, *days)
    dividends = queries.get_dividends(connection, *days)
    files = [one.covered for one in dividends.accounts]
    # Each reader leaves out only the accounts whose rates it needs itself.
    names_without_rate = {
        "purpose": purpose.without_rate,
        "values": values.without_rate,
        "growth": growth.without_rate,
        "covered": dividends.without_rate,
        "holdings": holdings.without_rate,
    }

    accounts = queries.list_accounts(connection).sort_values("account_id")
    figures = []
    for account in accounts.to_dict("records"):
        # Only the format of its files says that an account is a brokerage account.
        if not links.is_brokerage_format(account["export_format"]):
            continue
        account_id = account["account_id"]
        figures.append(
            AccountFigures(
                name=account["name"],
                purpose=_find(purpose.accounts, account_id),
                values=_find(values.accounts, account_id),
                growth=_find(growth.accounts, account_id),
                covered=_find(files, account_id),
                holdings=_find(holdings.accounts, account_id),
                has_files=bool(schwab_files.list_files(connection, account_id)),
                left_out=_reasons(
                    account["name"], names_without_rate, holdings.other_currency
                ),
            )
        )
    return figures, set().union(*names_without_rate.values())


def report_lines(
    database_path: Path, today: datetime.date, counts_only: bool = False
) -> list[str]:
    """Write the whole report.

    Args:
        database_path: The database file to read.
        today: Today's date.
        counts_only: True to print counts only (no names, amounts or dates).

    Returns:
        The lines to print.

    Raises:
        migrations.OldDatabaseError: If an older version of the app made the file.
        sqlite3.Error: If the file is missing or cannot be read.
    """
    connection = db.connect_for_report(database_path)
    try:
        accounts, without_rate = _read(connection, today)
    finally:
        connection.close()

    if not accounts:
        return [NO_ACCOUNTS]
    lines = []
    for number, figures in enumerate(accounts, start=1):
        if counts_only:
            lines.append(_counts_line(number, figures))
        else:
            lines += _account_lines(figures)
    lines.append(f"Accounts left out, no exchange rate: {len(without_rate)}")
    return lines


def main(argv: list[str] | None = None) -> int:
    """Print the report.

    Args:
        argv: The arguments (without the program name); None uses the real ones.

    Returns:
        0 on success, 1 when the database could not be read.
    """
    parser = argparse.ArgumentParser(
        description="Print the figures of the Investments page. Changes nothing."
    )
    parser.add_argument("--database", type=Path, default=REAL_DATABASE_PATH)
    parser.add_argument(
        "--counts-only", action="store_true", help="print counts only, for sharing"
    )
    arguments = parser.parse_args(argv)
    try:
        lines = report_lines(
            arguments.database, datetime.date.today(), arguments.counts_only
        )
    except (sqlite3.Error, migrations.OldDatabaseError) as error:
        print(f"Could not read the database: {error}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
