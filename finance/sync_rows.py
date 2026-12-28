"""Rows handed over by a bank sync, and how each reply is checked.

A *bank sync* fetches new transactions straight from a bank-data service
(SimpleFIN Bridge, Enable Banking, or Schwab's API) instead of from a CSV file
the user downloaded. The reader of each service (`finance/sync/`) hands this
module a list of `SyncedRow`. This module
checks the whole list and turns it into the same `ParsedBankRow` a CSV parser
produces, so everything after the check (identity, storing, duplicates) is
shared with files.

Concepts used here:

- An upload's *method* says how its rows arrived: `csv`, or one of three
  services. The four words are stored in `uploads.method`, and the database
  keeps the column to exactly these four.
- A sync reply is checked *whole*, like a CSV file: one bad row refuses all of
  it and nothing is stored. A reply of the wrong shape is refused, never
  guessed at.
- Error messages name the service and a row's position only. They never hold a
  description or a service ID, because those can be private bank data.
"""

import datetime
from dataclasses import dataclass

from finance.parsers.common import ParsedBankRow, UploadError

# The four ways rows can arrive. `csv` is a file the user uploads; the other three
# are bank-data services.
METHOD_CSV = "csv"
METHOD_SIMPLEFIN = "simplefin"
METHOD_ENABLE_BANKING = "enable_banking"
METHOD_SCHWAB_API = "schwab_api"

# This tuple must equal the list in the CHECK in `schema.sql` (a test checks).
UPLOAD_METHODS = (
    METHOD_CSV,
    METHOD_SIMPLEFIN,
    METHOD_ENABLE_BANKING,
    METHOD_SCHWAB_API,
)

# The methods that are syncs (everything except a file).
SYNC_METHODS = (METHOD_SIMPLEFIN, METHOD_ENABLE_BANKING, METHOD_SCHWAB_API)

# How each method is named on screen and in messages.
METHOD_LABELS = {
    METHOD_CSV: "CSV",
    METHOD_SIMPLEFIN: "SimpleFIN",
    METHOD_ENABLE_BANKING: "Enable Banking",
    METHOD_SCHWAB_API: "Schwab API",
}


@dataclass(frozen=True)
class SyncedRow:
    """One transaction as a bank-data reader hands it over.

    Attributes:
        transaction_id: The service's own ID for the row (text, not empty,
            unique within one reply).
        txn_date: The transaction date (a `datetime.date`).
        amount_cents: Signed whole cents; money out is negative.
        currency: The three-letter currency code; it must be the account's.
        description: The bank's text for the row (not empty).
        is_posted: False for a row the bank has not finished (pending).
        bank_category: The bank's own category text, or empty.
        booked_on: The day the bank filed the row under, when that can differ
            from `txn_date` (a card purchase booked days later), else None.
    """

    transaction_id: str
    txn_date: datetime.date
    amount_cents: int
    currency: str
    description: str
    is_posted: bool
    bank_category: str = ""
    booked_on: datetime.date | None = None


def _id_problem(row: SyncedRow) -> str | None:
    """Say what is wrong with the row's service ID, or None if it is fine."""
    if not isinstance(row.transaction_id, str) or not row.transaction_id.strip():
        return "has no transaction ID"
    return None


def _date_problem(row: SyncedRow) -> str | None:
    """Say what is wrong with the row's date, or None if it is fine."""
    # A `datetime` is a kind of `date`, but it carries a time of day, so it is
    # not the plain calendar date a sync must hand over.
    is_plain_date = isinstance(row.txn_date, datetime.date) and not isinstance(
        row.txn_date, datetime.datetime
    )
    if not is_plain_date:
        return "has a date that is not a calendar date"
    return None


def _amount_problem(row: SyncedRow) -> str | None:
    """Say what is wrong with the row's amount, or None if it is fine."""
    # `bool` counts as an `int` in Python (True is 1), so it is refused first;
    # money is never a float, either.
    if isinstance(row.amount_cents, bool) or not isinstance(row.amount_cents, int):
        return "has an amount that is not a whole number of cents"
    return None


def _currency_problem(row: SyncedRow, account_currency: str) -> str | None:
    """Say what is wrong with the row's currency, or None if it is fine."""
    if row.currency != account_currency:
        return "is not in the account's currency"
    return None


def _description_problem(row: SyncedRow) -> str | None:
    """Say what is wrong with the row's text, or None if it is fine."""
    if not isinstance(row.description, str) or not row.description.strip():
        return "has no description"
    return None


def _problem_with_row(row: SyncedRow, account_currency: str) -> str | None:
    """Return the first thing wrong with one row, or None if it is fine.

    Args:
        row: The row to check.
        account_currency: The currency the account is kept in.

    Returns:
        A short phrase such as "has no transaction ID", or None.
    """
    for problem in (
        _id_problem(row),
        _date_problem(row),
        _amount_problem(row),
        _currency_problem(row, account_currency),
        _description_problem(row),
    ):
        if problem is not None:
            return problem
    return None


def _refuse(method: str, position: int, problem: str) -> UploadError:
    """Build the refusal for one row (naming the service and position only).

    Args:
        method: The sync's method (a key of `METHOD_LABELS`).
        position: The row's 1-based position in the reply.
        problem: What is wrong, from one of the `_*_problem` checks.

    Returns:
        The error to raise.
    """
    return UploadError(
        f"{METHOD_LABELS[method]} sync refused: row {position} {problem}"
    )


def to_parsed_rows(
    method: str, rows: list[SyncedRow], account_currency: str
) -> list[ParsedBankRow]:
    """Check a whole sync reply and turn each row into a `ParsedBankRow`.

    The service's ID goes in `bank_reference`, which `dedup.py` already uses as
    a row's identity (as for easybank's reference numbers), so storing the
    same reply twice adds nothing.

    Args:
        method: The sync's method; one of `SYNC_METHODS`.
        rows: Every row of the reply (pending ones included).
        account_currency: The account's currency; every row must match it.

    Returns:
        One `ParsedBankRow` per input row, in the same order, with
        `row_number` set to the 1-based position in the reply.

    Raises:
        UploadError: If the method is not a sync service, or any row is
            wrong, or a service ID appears twice. Nothing is stored then.
    """
    if method not in SYNC_METHODS:
        raise UploadError("sync refused: this is not a bank sync method")

    parsed_rows = []
    seen_ids: set[str] = set()
    for position, row in enumerate(rows, start=1):
        problem = _problem_with_row(row, account_currency)
        if problem is None and row.transaction_id in seen_ids:
            problem = "repeats a transaction ID used earlier in the reply"
        if problem is not None:
            raise _refuse(method, position, problem)

        seen_ids.add(row.transaction_id)
        parsed_rows.append(
            ParsedBankRow(
                row_number=position,
                txn_date=row.txn_date,
                amount_cents=row.amount_cents,
                description=row.description,
                is_posted=row.is_posted,
                bank_reference=row.transaction_id,
                bank_category=(row.bank_category or "").strip(),
                booked_on=row.booked_on,
            )
        )
    return parsed_rows
