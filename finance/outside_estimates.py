"""Typed estimates of what somebody spent from an account that is not in the app.

Money can go to an account the app knows nothing about, such as an old bank without any
statements. Then the app sees that Ben got 3,000.00, but not what he paid from it. An
*estimate* fills that gap by hand: a person, the name of the account, its days, one
amount, and whom it was for.

How it fits the app: an estimate counts only in "Who carried what". It has no months, so
no other figure can use it, and every figure that holds one says so with its amount.
`queries.get_who_carried_what` asks here for the part that counts, and for two warnings:

- money was sent to somebody's outside account, and no estimate says what came of it;
- an account turned up later with rows in the days of an estimate, so both may count the
  same spending.

Nothing here changes a transaction, and removing an estimate leaves nothing behind.
"""

import dataclasses
import datetime
import sqlite3
from collections.abc import Collection

from finance import db, fx, people
from finance.money import divide_rounding_half_away
from finance.records import CURRENCY_PATTERN

NO_PERSON_MESSAGE = "Choose the person who paid."
NO_ACCOUNT_MESSAGE = "Type a name for the account."
NO_DAYS_MESSAGE = "Type the first and the last day."
DAYS_TURNED_MESSAGE = "The first day is after the last day."
FUTURE_MESSAGE = "The last day cannot be in the future."
AMOUNT_MESSAGE = "The amount has to be above zero."
CURRENCY_MESSAGE = "Type the currency with three letters, such as USD."
NOBODY_MESSAGE = "Choose at least one person it was for."
OVERLAP_MESSAGE = "There is an estimate for this account with some of the same days."
GONE_MESSAGE = "This estimate is no longer there."

_LIST_SQL = (
    "SELECT estimate_id, person_id, account_name, first_day, last_day, amount_cents,"
    " currency, for_people, last_transaction_id"
    " FROM outside_estimates ORDER BY first_day, estimate_id"
)
_INSERT_SQL = (
    "INSERT INTO outside_estimates (person_id, account_name, first_day, last_day,"
    " amount_cents, currency, for_people, typed_at, last_transaction_id)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?,"
    # The numbers of transactions only ever rise, also after one is deleted.
    " (SELECT COALESCE(MAX(transaction_id), 0) FROM v_effective_transactions))"
)
# `last_transaction_id` stays: an account that turned up since the first typing is still
# one that turned up later.
_UPDATE_SQL = (
    "UPDATE outside_estimates SET person_id = ?, account_name = ?, first_day = ?,"
    " last_day = ?, amount_cents = ?, currency = ?, for_people = ?, typed_at = ?"
    " WHERE estimate_id = ?"
)
_DELETE_SQL = "DELETE FROM outside_estimates WHERE estimate_id = ?"
# Every account that has transactions in some days, all of them newer than a number.
_ACCOUNTS_IN_DAYS_SQL = (
    "SELECT accounts.name, accounts.owner FROM v_effective_transactions AS shown"
    " JOIN accounts ON accounts.account_id = shown.account_id"
    " WHERE shown.txn_date BETWEEN ? AND ?"
    " GROUP BY shown.account_id"
    " HAVING MIN(shown.transaction_id) > ?"
    " ORDER BY accounts.name"
)


class EstimateError(ValueError):
    """The estimate was refused and nothing was stored. The message is for people."""


@dataclasses.dataclass(frozen=True)
class Typed:
    """What somebody typed into the window, already read as values.

    Attributes:
        person_id: Who paid.
        account_name: What they call the account.
        first_day: The first day it stands for, or None for an empty box.
        last_day: The last one, likewise.
        amount_cents: One amount for all these days, in whole cents.
        currency: Three capital letters.
        for_people: The ids of the people it was for.
    """

    person_id: str | None
    account_name: str
    first_day: datetime.date | None
    last_day: datetime.date | None
    amount_cents: int
    currency: str
    for_people: Collection[str]


@dataclasses.dataclass(frozen=True)
class Estimate:
    """One stored estimate.

    Attributes:
        estimate_id: Its number.
        person_id: Who paid.
        account_name: What they call the account.
        first_day: The first day it stands for.
        last_day: The last one.
        amount_cents: The whole amount.
        currency: Its currency.
        for_people: The set of people it was for.
        last_transaction_id: The newest transaction when it was typed first.
    """

    estimate_id: int
    person_id: str
    account_name: str
    first_day: datetime.date
    last_day: datetime.date
    amount_cents: int
    currency: str
    for_people: str
    last_transaction_id: int


@dataclasses.dataclass(frozen=True)
class CountedEstimate:
    """The part of an estimate that lies in the days somebody asks about.

    Attributes:
        estimate: The whole estimate.
        cents: The part, in the currency that was asked for; None without a rate.
    """

    estimate: Estimate
    cents: int | None


@dataclasses.dataclass(frozen=True)
class Overlap:
    """An account that turned up later and has rows in the days of an estimate.

    Attributes:
        estimate: The estimate.
        account_name: The account of the app.
    """

    estimate: Estimate
    account_name: str


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _as_estimate(row: sqlite3.Row) -> Estimate:
    """Turn a stored row into an `Estimate`."""
    values = dict(row)
    for name in ("first_day", "last_day"):
        values[name] = datetime.date.fromisoformat(values[name])
    return Estimate(**values)


def list_estimates(connection: sqlite3.Connection) -> list[Estimate]:
    """List every estimate, the earliest first."""
    return [_as_estimate(row) for row in connection.execute(_LIST_SQL)]


def counted_part(
    estimate: Estimate, first_day: datetime.date, today: datetime.date
) -> int:
    """Work out how much of an estimate counts since a day.

    Nobody knows on which days the money was spent, so every day counts the same. An
    estimate of 100 days that began 40 days too early counts with 60 hundredths.

    Args:
        estimate: The estimate.
        first_day: The first day that counts.
        today: The last one.

    Returns:
        Whole cents in the estimate's own currency; 0 when none of its days counts.
    """
    first = max(estimate.first_day, first_day)
    last = min(estimate.last_day, today)
    counted_days = (last - first).days + 1
    if counted_days <= 0:
        return 0
    all_days = (estimate.last_day - estimate.first_day).days + 1
    return divide_rounding_half_away(estimate.amount_cents * counted_days, all_days)


def read_counted(
    connection: sqlite3.Connection,
    first_day: datetime.date,
    today: datetime.date,
    currency: str,
) -> list[CountedEstimate]:
    """Read the part of every estimate that counts, in one currency.

    Args:
        connection: An open connection from `db.connect()`.
        first_day: The first day that counts.
        today: The last one.
        currency: The currency to convert into, at the rate of the last counted day.

    Returns:
        One entry for each estimate with a day that counts.
    """
    found = []
    for estimate in list_estimates(connection):
        last_counted_day = min(estimate.last_day, today)
        if last_counted_day < max(estimate.first_day, first_day):
            continue
        cents = fx.convert_on_date(
            connection,
            counted_part(estimate, first_day, today),
            estimate.currency,
            last_counted_day,
            currency,
        )
        found.append(CountedEstimate(estimate, cents))
    return found


def reaches(estimates: list[Estimate], person_id: str, day: datetime.date) -> bool:
    """Say whether an estimate of somebody ends on a day or later.

    Args:
        estimates: From `list_estimates`.
        person_id: Who got the money.
        day: The day of the wire.

    Returns:
        True when they have entered what they spent, as far as anybody can tell.
    """
    return any(one.person_id == person_id and one.last_day >= day for one in estimates)


def find_overlaps(connection: sqlite3.Connection) -> list[Overlap]:
    """Find accounts that may count the same spending as an estimate.

    Only an account whose rows of those days are all newer than the estimate is named.
    Without that, every card that the person uses anyway would give a warning.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One entry for each pair of an estimate and an account.
    """
    household = people.read_household(connection)
    found = []
    for estimate in list_estimates(connection):
        days = (estimate.first_day.isoformat(), estimate.last_day.isoformat())
        rows = connection.execute(
            _ACCOUNTS_IN_DAYS_SQL, (*days, estimate.last_transaction_id)
        )
        found += [
            Overlap(estimate, row["name"])
            for row in rows
            if estimate.person_id in household.members_of(row["owner"])
        ]
    return found


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------


def _problem(typed: Typed, today: datetime.date) -> str | None:
    """Say what is wrong with the typed values, or None when nothing is."""
    if not typed.account_name.strip():
        return NO_ACCOUNT_MESSAGE
    if typed.first_day is None or typed.last_day is None:
        return NO_DAYS_MESSAGE
    if typed.first_day > typed.last_day:
        return DAYS_TURNED_MESSAGE
    if typed.last_day > today:
        return FUTURE_MESSAGE
    if typed.amount_cents <= 0:
        return AMOUNT_MESSAGE
    if CURRENCY_PATTERN.fullmatch(typed.currency) is None:
        return CURRENCY_MESSAGE
    return None if typed.for_people else NOBODY_MESSAGE


def _has_same_days(
    connection: sqlite3.Connection, typed: Typed, estimate_id: int | None
) -> bool:
    """Say whether another estimate covers some of these days of the same account."""
    name = typed.account_name.strip().casefold()
    return any(
        one.estimate_id != estimate_id
        and one.person_id == typed.person_id
        and one.account_name.casefold() == name
        and one.first_day <= typed.last_day
        and typed.first_day <= one.last_day
        for one in list_estimates(connection)
    )


def save(
    connection: sqlite3.Connection,
    typed: Typed,
    today: datetime.date,
    estimate_id: int | None = None,
    now: datetime.datetime | None = None,
) -> int:
    """Store an estimate, new or changed.

    Args:
        connection: An open connection from `db.connect()`.
        typed: What was typed.
        today: Today's date; an estimate is about the past.
        estimate_id: The estimate to change, or None for a new one.
        now: The time to record, or None for the current time.

    Returns:
        The estimate's number.

    Raises:
        EstimateError: If something is missing or wrong. Nothing is stored then.
        PeopleError: (a `ValueError`) If somebody is not in the household.
    """
    problem = _problem(typed, today)
    if problem is not None:
        raise EstimateError(problem)
    with db.write_transaction(connection):
        if not people.read_household(connection).is_person(typed.person_id):
            raise EstimateError(NO_PERSON_MESSAGE)
        if _has_same_days(connection, typed, estimate_id):
            raise EstimateError(OVERLAP_MESSAGE)
        values = (
            typed.person_id,
            typed.account_name.strip(),
            typed.first_day.isoformat(),
            typed.last_day.isoformat(),
            typed.amount_cents,
            typed.currency,
            people.ensure_set(connection, typed.for_people),
            db.timestamp(now),
        )
        if estimate_id is None:
            return connection.execute(_INSERT_SQL, values).lastrowid
        changed = connection.execute(_UPDATE_SQL, (*values, estimate_id))
        if changed.rowcount == 0:
            raise EstimateError(GONE_MESSAGE)
        return estimate_id


def remove(connection: sqlite3.Connection, estimate_id: int) -> None:
    """Remove an estimate. All figures are as before it was typed.

    Args:
        connection: An open connection from `db.connect()`.
        estimate_id: Its number; one that is gone already changes nothing.
    """
    with db.write_transaction(connection):
        connection.execute(_DELETE_SQL, (estimate_id,))
