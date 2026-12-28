"""Storing transfers between the household's own accounts, and undoing them.

A *transfer* is money moving from one of our accounts to another. It is not spending and
not income, so it must be kept out of both. `transfer_search.py` looks for two rows that
could be the two halves of one movement, and sorts what it finds (read that file first):

- a **clear** pair is stored at once, by `detect_transfers`;
- an **ambiguous** one waits on the Transfers page until the user picks one or says "not
  a pair". The app never guesses.

Only the bank half of a pair is ever affected: it becomes a `transfer` and leaves
spending and income.

A brokerage row can carry a mark that says what its money was (`brokerage_marks.py`).
Such a row always waits. Confirming the pair takes the mark away in the same database
transaction, so the money can never count as income and as a transfer.

Pairs are stored in `transfer_pairs` (`schema.sql`), keyed by row
ids that never change. That is why a rejected pair stays rejected after a CSV
is uploaded again, and why undoing a pair needs no delete: the view
(`views.sql`) only looks at pairs whose status is `confirmed`. The one delete is
in `duplicates.undo_choice`, which removes a pair the app made as part of a
"Not a duplicate" that is being taken back.
"""

import datetime
import sqlite3
from dataclasses import dataclass

import pandas as pd

from finance import db, deleted_guards, queries, records, refund_guards

# STATUS_CONFIRMED is defined in records.py, which other modules use to ask
# "is this row in a confirmed pair?" without importing this module.
from finance.records import STATUS_CONFIRMED
from finance.transfer_search import (
    ROW_KIND_BANK,
    ROW_KIND_BROKERAGE,
    CandidatePair,
    CrossCurrencyMatch,
    RowKey,
    current_candidates,
)

STATUS_REJECTED = "rejected"
MADE_BY_DETECTED = "detected"
MADE_BY_USER = "user"

NOT_A_CANDIDATE_MESSAGE = (
    "These two rows are no longer a possible transfer. Find transfers again."
)
NOT_A_CONFIRMED_PAIR_MESSAGE = "That transfer was already undone."

PAIR_COLUMNS = [
    "pair_id",
    "out_transaction_id",
    "out_activity_id",
    "out_txn_date",
    "out_account_name",
    "in_transaction_id",
    "in_activity_id",
    "in_txn_date",
    "in_account_name",
    "amount_cents",
    "currency",
    "out_amount_cents",
    "out_currency",
    "made_by",
]
CHOICE_COLUMNS = [
    "group_number",
    "out_transaction_id",
    "out_activity_id",
    "out_txn_date",
    "out_account_name",
    "in_transaction_id",
    "in_activity_id",
    "in_txn_date",
    "in_account_name",
    "amount_cents",
    "currency",
    "out_amount_cents",
    "out_currency",
    "rate_date",
    "gap_basis_points",
]
# The whole-number columns of both lists; `to_frame` skips any a list lacks.
# The four row-id columns are "nullable" (`Int64`, capital I): a pair has a
# bank row id on a side OR a brokerage row id, and the other one is empty.
_LIST_DTYPES = {
    "pair_id": "int64",
    "group_number": "int64",
    "out_transaction_id": "Int64",
    "in_transaction_id": "Int64",
    "out_activity_id": "Int64",
    "in_activity_id": "Int64",
    "amount_cents": "int64",
    "out_amount_cents": "int64",
    "gap_basis_points": "Int64",
}


class TransferError(ValueError):
    """A transfer action was refused; nothing was saved. The message is plain text."""


@dataclass(frozen=True)
class DetectionResult:
    """What one run of detection did.

    Attributes:
        pairs_added: How many clear pairs were stored this run.
        choices_waiting: How many separate choices wait for the user (candidates
            that share a row count as one choice; cross-currency candidates
            are included).
        rows_without_rate: How many money-out rows could not be checked for a
            cross-currency partner because a stored rate was missing. The
            default of 0 keeps `DetectionResult(2, 1)` valid.
    """

    pairs_added: int
    choices_waiting: int
    rows_without_rate: int = 0


def _group_numbers(ambiguous: list[CandidatePair]) -> list[int]:
    """Number the ambiguous candidates so ones that share a row share a number.

    Args:
        ambiguous: Ambiguous candidates in a fixed order.

    Returns:
        One group number (starting at 1) per candidate, in the same order.
    """
    # Each group is the set of row keys it contains, such as
    # ("out", ("bank", 4)).
    groups: list[set[tuple[str, RowKey]]] = []
    for pair in ambiguous:
        keys = {("out", pair.out_key), ("in", pair.in_key)}

        # Merge every existing group that shares a row with this candidate.
        touching = [group for group in groups if group & keys]
        for group in touching:
            groups.remove(group)
            keys |= group
        groups.append(keys)

    # A group may have been merged after an earlier candidate joined it, so
    # look each candidate's group up at the end.
    numbers = []
    for pair in ambiguous:
        key = ("out", pair.out_key)
        for position, group in enumerate(groups, start=1):
            if key in group:
                numbers.append(position)
    return numbers


# --- Reading from and writing to the database ------------------------------------

_INSERT_PAIR_SQL = (
    "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
    " out_activity_id, in_activity_id, status, made_by, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_DROP_MARK_SQL = "DELETE FROM brokerage_marks WHERE activity_id = ?"
_DELETED_PAIR_SQL = (
    "SELECT 1 FROM transfer_pairs AS pair JOIN deleted_transactions AS gone"
    " ON gone.transaction_id IN (pair.out_transaction_id, pair.in_transaction_id)"
    " WHERE pair.pair_id = ?"
)
_PAIRABLE_ROW_DETAILS_SQL = (
    "SELECT transaction_id, txn_date, account_name, amount_cents, currency"
    " FROM v_effective_transactions WHERE split_id IS NULL"
)

_BROKERAGE_ROW_DETAILS_SQL = (
    "SELECT investment_activity.activity_id AS activity_id,"
    " investment_activity.activity_date AS txn_date,"
    " accounts.name AS account_name,"
    " investment_activity.amount_cents AS amount_cents,"
    " investment_activity.currency AS currency"
    " FROM investment_activity"
    " JOIN accounts ON accounts.account_id = investment_activity.account_id"
)


BROKEN_UP_MESSAGE = (
    "This transaction is broken up. Undo that on Transactions first, or say that it is"
    " not a pair."
)
_IS_BROKEN_UP_SQL = "SELECT 1 FROM transaction_splits WHERE parent_transaction_id = ?"
_HAND_CATEGORY_SQL = (
    "SELECT 1 FROM overrides WHERE transaction_id = ?"
    " AND category IS NOT NULL AND category <> 'transfer'"
)


def _store_pair(
    connection: sqlite3.Connection,
    pair: CandidatePair,
    status: str,
    made_by: str,
    now: datetime.datetime | None,
) -> None:
    """Insert one record into `transfer_pairs`.

    Args:
        connection: An open connection, inside a write transaction.
        pair: The two rows.
        status: `confirmed` or `rejected`.
        made_by: `detected` or `user`.
        now: The time to record, or None for the current time.
    """
    connection.execute(
        _INSERT_PAIR_SQL,
        (
            pair.out_transaction_id,
            pair.in_transaction_id,
            pair.out_activity_id,
            pair.in_activity_id,
            status,
            made_by,
            db.timestamp(now),
        ),
    )


def detect_transfers(
    connection: sqlite3.Connection,
    now: datetime.datetime | None = None,
) -> DetectionResult:
    """Find clear transfers and store them. Never changes an existing record.

    Args:
        connection: An open connection from `db.connect()`.
        now: The time to record on new pairs, or None for the current time.

    Returns:
        How many pairs were added, how many separate choices are waiting
        for the user (both kinds of candidate counted together), and how many
        rows could not be checked for lack of an exchange rate.
    """
    with db.write_transaction(connection):
        candidates = current_candidates(connection)
        # Only clear same-currency pairs are stored. A cross-currency
        # candidate is never in `clear`, so it can never be applied here.
        for pair in candidates.clear:
            _store_pair(connection, pair, STATUS_CONFIRMED, MADE_BY_DETECTED, now)

    waiting = len(set(_group_numbers(candidates.ambiguous)))
    return DetectionResult(
        pairs_added=len(candidates.clear),
        choices_waiting=waiting,
        rows_without_rate=candidates.rows_without_rate,
    )


def _require_candidate(connection: sqlite3.Connection, pair: CandidatePair) -> None:
    """Refuse unless the pair is a current candidate.

    Args:
        connection: An open connection from `db.connect()`.
        pair: The two rows.

    Raises:
        TransferError: If the pair is not a current candidate. A row that was linked
            to a refund meanwhile gets a message of its own.
    """
    for transaction_id in (pair.out_transaction_id, pair.in_transaction_id):
        if transaction_id is not None and refund_guards.is_linked(
            connection, transaction_id
        ):
            raise TransferError(
                refund_guards.refusal_for_link(
                    connection, transaction_id, refund_guards.TRANSFER_MESSAGE
                )
            )
    candidates = current_candidates(connection)
    if pair not in candidates.clear and pair not in candidates.ambiguous:
        raise TransferError(NOT_A_CANDIDATE_MESSAGE)


def _make_room_for_transfer(
    connection: sqlite3.Connection, transaction_id: int | None
) -> None:
    """Take a category chosen by hand off a bank row that becomes a transfer.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row, or None for a brokerage half.

    Raises:
        TransferError: If the row is broken up. Its pieces were typed by hand, so they
            are not thrown away here.
    """
    if transaction_id is None:
        return
    if connection.execute(_IS_BROKEN_UP_SQL, (transaction_id,)).fetchone():
        raise TransferError(BROKEN_UP_MESSAGE)
    if connection.execute(_HAND_CATEGORY_SQL, (transaction_id,)).fetchone():
        records.store_category(connection, transaction_id, None, None)
        records.drop_empty_override(connection, transaction_id)


def choose_pair(
    connection: sqlite3.Connection,
    pair: CandidatePair,
    now: datetime.datetime | None = None,
) -> DetectionResult:
    """Confirm one candidate by hand, then look again.

    A mark on a half goes away, and so does a category somebody chose for the bank half:
    money cannot be both a transfer and, say, a salary.

    Looking again matters: once this pair is taken, another candidate that
    shared one of its rows disappears, and a third may now be clear.

    Args:
        connection: An open connection from `db.connect()`.
        pair: The candidate to confirm (either half may be a brokerage row).
        now: The time to record, or None for the current time.

    Returns:
        The result of the detection run that follows.

    Raises:
        TransferError: If the pair is not a current candidate, or its bank half is
            broken up; nothing is stored.
    """
    _require_candidate(connection, pair)
    with db.write_transaction(connection):
        for transaction_id in (pair.out_transaction_id, pair.in_transaction_id):
            _make_room_for_transfer(connection, transaction_id)
        # Now it is known to be a transfer, whatever the mark said. The database refuses
        # a confirmed pair with a marked row, so the mark has to go first.
        for activity_id in (pair.out_activity_id, pair.in_activity_id):
            connection.execute(_DROP_MARK_SQL, (activity_id,))
        _store_pair(connection, pair, STATUS_CONFIRMED, MADE_BY_USER, now)
    return detect_transfers(connection, now=now)


def reject_candidate(
    connection: sqlite3.Connection,
    pair: CandidatePair,
    now: datetime.datetime | None = None,
) -> None:
    """Say a candidate is NOT a transfer, for good.

    Args:
        connection: An open connection from `db.connect()`.
        pair: The candidate to reject (either half may be a brokerage row).
        now: The time to record, or None for the current time.

    Raises:
        TransferError: If the pair is not a current candidate; nothing is stored.
    """
    _require_candidate(connection, pair)
    with db.write_transaction(connection):
        _store_pair(connection, pair, STATUS_REJECTED, MADE_BY_USER, now)


def reject_pair(connection: sqlite3.Connection, pair_id: int) -> None:
    """Undo a confirmed transfer ("Not a transfer"). The undo is remembered.

    Both rows go back to their normal category, and detection never proposes
    the pair again, even after the same files are uploaded again.

    Args:
        connection: An open connection from `db.connect()`.
        pair_id: The pair to undo.

    Raises:
        TransferError: If there is no confirmed pair with that id, or its rows are
            deleted (Restore needs the pair).
    """
    with db.write_transaction(connection):
        deleted = connection.execute(_DELETED_PAIR_SQL, (pair_id,)).fetchone()
        if deleted is not None:
            raise TransferError(deleted_guards.DELETED_MESSAGE)
        cursor = connection.execute(
            "UPDATE transfer_pairs SET status = ? WHERE pair_id = ? AND status = ?",
            (STATUS_REJECTED, pair_id, STATUS_CONFIRMED),
        )
        if cursor.rowcount == 0:
            raise TransferError(NOT_A_CONFIRMED_PAIR_MESSAGE)


# --- Lists for the Transfers page -------------------------------------------------


def _pair_line(pair: queries.ConfirmedPair) -> dict:
    """Describe one confirmed pair for the Transfers page.

    Args:
        pair: The pair, from `queries.read_confirmed_pairs`.

    Returns:
        A dict with the `PAIR_COLUMNS`. `amount_cents` and `currency` are the
        money-in half's; `out_amount_cents` and `out_currency` the money-out
        half's.
    """
    out_half = pair.out_half
    in_half = pair.in_half
    return {
        "pair_id": pair.pair_id,
        "out_transaction_id": out_half.transaction_id,
        "out_activity_id": out_half.activity_id,
        "out_txn_date": out_half.txn_date,
        "out_account_name": out_half.account_name,
        "in_transaction_id": in_half.transaction_id,
        "in_activity_id": in_half.activity_id,
        "in_txn_date": in_half.txn_date,
        "in_account_name": in_half.account_name,
        "amount_cents": in_half.amount_cents,
        "currency": in_half.currency,
        "out_amount_cents": out_half.amount_cents,
        "out_currency": out_half.currency,
        "made_by": pair.made_by,
    }


def list_pairs(
    connection: sqlite3.Connection, filters: queries.Filters
) -> pd.DataFrame:
    """List the confirmed pairs that have a half in the chosen dates.

    Args:
        connection: An open connection from `db.connect()`.
        filters: Only the dates are used.

    Returns:
        One row per pair with the `PAIR_COLUMNS`, ordered by the money-out
        half's date then `pair_id`. `amount_cents` is the money-in amount and
        `out_amount_cents` the (negative) money-out amount, each in its own
        currency. A brokerage half has no transaction id; its date is the
        activity date.
    """
    start = filters.start_date.isoformat()
    end = filters.end_date.isoformat()

    # A pair is shown whole when EITHER half is in range, so a pair is never
    # cut in two at the edge of the dates. ISO dates compare correctly as text.
    pairs = []
    for pair in queries.read_confirmed_pairs(connection).values():
        halves_in_range = [
            start <= half.txn_date <= end for half in (pair.out_half, pair.in_half)
        ]
        if any(halves_in_range):
            pairs.append(_pair_line(pair))
    pairs.sort(key=lambda line: (line["out_txn_date"], line["pair_id"]))

    return queries.to_frame(pairs, PAIR_COLUMNS, _LIST_DTYPES)


def _choice_line(
    pair: CandidatePair,
    number: int,
    details: dict[RowKey, sqlite3.Row],
    cross_currency: dict[CandidatePair, CrossCurrencyMatch],
) -> dict:
    """Describe one waiting choice for the Transfers page.

    Args:
        pair: The candidate.
        number: Its group number.
        details: Each row's date and account, by row key.
        cross_currency: The facts about the cross-currency candidates.

    Returns:
        A dict with the `CHOICE_COLUMNS`. `rate_date` and `gap_basis_points`
        are None for a same-currency candidate.
    """
    out_row = details[pair.out_key]
    in_row = details[pair.in_key]
    match = cross_currency.get(pair)
    return {
        "group_number": number,
        "out_transaction_id": pair.out_transaction_id,
        "out_activity_id": pair.out_activity_id,
        "out_txn_date": out_row["txn_date"],
        "out_account_name": out_row["account_name"],
        "in_transaction_id": pair.in_transaction_id,
        "in_activity_id": pair.in_activity_id,
        "in_txn_date": in_row["txn_date"],
        "in_account_name": in_row["account_name"],
        "amount_cents": in_row["amount_cents"],
        "currency": in_row["currency"],
        "out_amount_cents": out_row["amount_cents"],
        "out_currency": out_row["currency"],
        "rate_date": None if match is None else match.rate_date.isoformat(),
        "gap_basis_points": None if match is None else match.gap_basis_points,
    }


def _read_row_details(connection: sqlite3.Connection) -> dict[RowKey, sqlite3.Row]:
    """Look up the date and account of every bank and brokerage row, by key.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        `{row key: row}` with `txn_date`, `account_name`, `amount_cents` and
        `currency`.
    """
    details: dict[RowKey, sqlite3.Row] = {}
    for row in connection.execute(_PAIRABLE_ROW_DETAILS_SQL).fetchall():
        details[(ROW_KIND_BANK, row["transaction_id"])] = row
    for row in connection.execute(_BROKERAGE_ROW_DETAILS_SQL).fetchall():
        details[(ROW_KIND_BROKERAGE, row["activity_id"])] = row
    return details


@dataclass(frozen=True)
class WaitingChoices:
    """The choices waiting for the user, and how many rows could not be checked.

    Attributes:
        choices: One row per ambiguous candidate with the `CHOICE_COLUMNS`.
        rows_without_rate: Money-out rows that could not be checked for a
            cross-currency partner for lack of a stored rate.
    """

    choices: pd.DataFrame
    rows_without_rate: int


def get_waiting_choices(connection: sqlite3.Connection) -> WaitingChoices:
    """List the candidates waiting for the user's choice, in one pass.

    Worked out fresh each time and never stored. The dates on the screen are
    ignored: a waiting choice is shown whatever the filters say.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The waiting choices (candidates that share a row share a
        `group_number`) and the count of rows that had no rate.
    """
    candidates = current_candidates(connection)
    ambiguous = candidates.ambiguous

    # Usually nothing is waiting; skip the detail reads then.
    if not ambiguous:
        empty = queries.to_frame([], CHOICE_COLUMNS, _LIST_DTYPES)
        return WaitingChoices(empty, candidates.rows_without_rate)
    numbers = _group_numbers(ambiguous)
    details = _read_row_details(connection)

    choices = []
    for pair, number in zip(ambiguous, numbers, strict=True):
        choices.append(_choice_line(pair, number, details, candidates.cross_currency))
    # `sort` keeps equal items in their order, so each group lists its options
    # in the order the candidates were found.
    choices.sort(key=lambda line: line["group_number"])

    frame = queries.to_frame(choices, CHOICE_COLUMNS, _LIST_DTYPES)
    return WaitingChoices(frame, candidates.rows_without_rate)


def list_choices(connection: sqlite3.Connection) -> pd.DataFrame:
    """List the ambiguous candidates waiting for the user's choice.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One row per ambiguous candidate with the `CHOICE_COLUMNS`.
    """
    return get_waiting_choices(connection).choices
