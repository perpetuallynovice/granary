"""Two invented Schwab brokerage CSV files, for trying the Investments page.

EVERYTHING here is invented (constitution, PRIVACY): made-up symbols that all
end in `1` so they cannot be mistaken for real tickers, and made-up amounts.
The files copy the real export's layout: the same header, `$` amounts with
commas and minus signs, and `MM/DD/YYYY as of MM/DD/YYYY` dates. Like Schwab,
each file lists its newest row first.

The rows are fixed data (no randomness, no "today"), and the figures they
produce were worked out by hand. `tests/test_sample_brokerage.py` and
`tests/test_investment_readers.py` hold them.

Run it from the repository root:

    python -m finance.sample_brokerage data/invented-brokerage

Then upload each file to a brokerage account (format "Schwab brokerage").
"""

import argparse
import csv
import datetime
import io
import sys
from dataclasses import dataclass
from pathlib import Path

from finance.parsers.schwab import (
    ACTION_COLUMN,
    AMOUNT_COLUMN,
    DATE_COLUMN,
    DESCRIPTION_COLUMN,
    FEES_COLUMN,
    PRICE_COLUMN,
    QUANTITY_COLUMN,
    SYMBOL_COLUMN,
)

# The header, in the order Schwab writes it.
BROKERAGE_HEADER = [
    DATE_COLUMN,
    ACTION_COLUMN,
    SYMBOL_COLUMN,
    DESCRIPTION_COLUMN,
    QUANTITY_COLUMN,
    PRICE_COLUMN,
    FEES_COLUMN,
    AMOUNT_COLUMN,
]

INDIVIDUAL_FILE_NAME = "invented_schwab_individual.csv"
ROTH_FILE_NAME = "invented_schwab_roth.csv"


@dataclass(frozen=True)
class BrokerageRow:
    """One invented row, with every cell written as the file writes it.

    Attributes:
        activity_date: The date the activity was recorded.
        as_of_date: The "as of" date, or None.
        action: The action name, such as "Buy".
        symbol: The symbol, or "" for none.
        description: A made-up description.
        quantity: Shares as file text ("10", "-3.21"), or "" for none.
        price: Price as file text ("$100.00"), or "" for none.
        fees: Fees as file text ("$0.06"), or "" for none.
        amount: Cash as file text ("-$1,000.00"), or "" for none.
    """

    activity_date: datetime.date
    as_of_date: datetime.date | None
    action: str
    symbol: str
    description: str
    quantity: str
    price: str
    fees: str
    amount: str

    def date_cell(self) -> str:
        """Write the Date cell, with the "as of" part when there is one.

        Returns:
            `MM/DD/YYYY`, or `MM/DD/YYYY as of MM/DD/YYYY`.
        """
        text = self.activity_date.strftime("%m/%d/%Y")
        if self.as_of_date is None:
            return text
        return f"{text} as of {self.as_of_date.strftime('%m/%d/%Y')}"

    def cells(self) -> list[str]:
        """Give the eight cells in header order.

        Returns:
            One text per column.
        """
        return [
            self.date_cell(),
            self.action,
            self.symbol,
            self.description,
            self.quantity,
            self.price,
            self.fees,
            self.amount,
        ]


def _row(
    day: str,
    action: str,
    symbol: str = "",
    quantity: str = "",
    price: str = "",
    fees: str = "",
    amount: str = "",
    as_of: str | None = None,
) -> BrokerageRow:
    """Build one invented row from ISO date text.

    Args:
        day: The activity date as `YYYY-MM-DD`.
        action: The action name.
        symbol: The symbol, if any.
        quantity: Shares as file text, if any.
        price: Price as file text, if any.
        fees: Fees as file text, if any.
        amount: Cash as file text, if any.
        as_of: The "as of" date as `YYYY-MM-DD`, if any.

    Returns:
        The row, with a made-up description.
    """
    as_of_date = None if as_of is None else datetime.date.fromisoformat(as_of)
    description = f"INVENTED {symbol}" if symbol else f"INVENTED {action.upper()}"
    return BrokerageRow(
        activity_date=datetime.date.fromisoformat(day),
        as_of_date=as_of_date,
        action=action,
        symbol=symbol,
        description=description,
        quantity=quantity,
        price=price,
        fees=fees,
        amount=amount,
    )


# Oldest first here so it reads like a story; the files are written newest
# first, like Schwab. The 16 rows of the Individual account:
INDIVIDUAL_ROWS = [
    _row("2025-01-10", "Funds Received", amount="$6,000.00"),
    _row("2025-01-15", "Buy", "AAA1", "10", "$100.00", amount="-$1,000.00"),
    _row("2025-03-03", "Buy", "AAA1", "5", "$120.00", amount="-$600.00"),
    _row("2025-03-31", "Cash Dividend", "AAA1", amount="$12.34"),
    _row("2025-06-30", "Reinvest Dividend", "MMF1", amount="$3.21"),
    _row("2025-06-30", "Reinvest Shares", "MMF1", "3.21", "$1.00", amount="-$3.21"),
    _row("2025-07-01", "Journal", "MMF1", "3.21"),
    _row("2025-07-01", "Journal", "MMF1", "-3.21"),
    _row("2026-02-02", "Sell", "AAA1", "12", "$125.005", "$0.06", "$1,500.00"),
    _row("2026-03-31", "Cash Dividend", "AAA1", amount="$4.56"),
    _row("2026-05-15", "Wire Sent", amount="-$2,000.00"),
    _row("2026-05-15", "Service Fee", amount="-$25.00"),
    _row("2026-06-01", "Buy", "BBB1", "2.5", "$40.124", amount="-$100.31"),
    _row("2026-07-10", "Journal", amount="$500.00"),
    _row("2026-08-01", "Stock Split", "ZZZ1", "5"),
    _row("2026-09-01", "Sell", "CCC1", "4", "$50.00", amount="$200.00"),
]

# The 5 rows of the Roth IRA account.
ROTH_ROWS = [
    _row("2025-04-01", "Journal", amount="$3,000.00"),
    _row("2025-06-10", "Journal", amount="$2,500.00"),
    _row("2025-06-12", "Buy", "DDD1", "3", "$33.3333", amount="-$100.00"),
    _row("2026-01-05", "Sell", "DDD1", "1", "$40.00", amount="$40.00"),
    _row("2026-07-16", "Bank Interest", amount="$0.87", as_of="2026-07-15"),
]

_FILES = [
    (INDIVIDUAL_FILE_NAME, INDIVIDUAL_ROWS),
    (ROTH_FILE_NAME, ROTH_ROWS),
]


def file_text(rows: list[BrokerageRow]) -> str:
    """Write rows as CSV text, newest row first, with the real header.

    Tests use this to load the same rows without writing a file.

    Args:
        rows: The rows, oldest first.

    Returns:
        The whole file as text.
    """
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(BROKERAGE_HEADER)
    for row in reversed(rows):
        writer.writerow(row.cells())
    return buffer.getvalue()


def _write_one_file(path: Path, rows: list[BrokerageRow]) -> None:
    """Write one invented file, newest row first.

    Args:
        path: Where to write it. It must not exist yet.
        rows: The rows, oldest first.
    """
    # Mode "x" means "create, and fail if the file already exists", so an
    # earlier file (perhaps with real edits) is never overwritten.
    with path.open("x", newline="", encoding="utf-8") as handle:
        handle.write(file_text(rows))


def write_invented_files(folder: Path) -> list[Path]:
    """Write both invented brokerage files into a folder.

    The folder is created if needed. Both file names are fixed constants, so
    a file name can never point outside the folder.

    Args:
        folder: The folder to write into.

    Returns:
        The two paths written.

    Raises:
        FileExistsError: If either file is already there (nothing is
            overwritten).
    """
    folder = Path(folder)

    # Check both names first so a refusal leaves no half-written pair.
    paths = [folder / name for name, _rows in _FILES]
    for path in paths:
        if path.exists():
            raise FileExistsError(f"{path} already exists; not overwriting it")

    folder.mkdir(parents=True, exist_ok=True)
    for path, (_name, rows) in zip(paths, _FILES, strict=True):
        _write_one_file(path, rows)
    return paths


def main(argv: list[str] | None = None) -> int:
    """Run the command line: write the two files into the folder given.

    Args:
        argv: The arguments (without the program name); None uses the real
            command line.

    Returns:
        0 on success, 1 if a file already exists.
    """
    parser = argparse.ArgumentParser(
        description="Write two invented Schwab brokerage CSV files."
    )
    parser.add_argument("folder", help="folder to write into, e.g. data/invented")
    arguments = parser.parse_args(argv)

    try:
        paths = write_invented_files(Path(arguments.folder))
    except FileExistsError as error:
        print(error, file=sys.stderr)
        return 1

    for path in paths:
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
