"""What the money that came into or left a brokerage account was, as a person says it.

Wages can arrive in a brokerage account, and money can be wired from there to somebody.
The app sees a deposit or a wire, but not what it was. So a person puts a *mark* on it:

- **income**, with a category (money in);
- a **gift**, for one or more people (money in);
- **sent** to one person's account outside the app (money out).

How it fits the app: the page "Brokerage money" lists the rows and stores the marks.
`queries.py` adds marked deposits to the rows that every income figure is added up from,
and marked wires to the money people sent each other. The brokerage rows themselves are
never changed, and nothing on Investments asks here. So no investment figure and no
balance can change through a mark.

**Nothing may count twice.** Money often moves on: wages arrive in the brokerage account
and later go to checking. For each row the first rule that fits decides:

1. It is half of a confirmed transfer: it counts nowhere and cannot be marked. This
   holds also when its bank half was deleted, because the pair stays stored.
2. Another brokerage account has the opposite *journal* of the same day: the money only
   moved between two brokerage accounts. It counts nowhere.
3. It may be half of a transfer (`transfer_search.py` has a candidate): it rests until
   somebody decides on the Transfers page. Confirming takes the mark away.
4. It is marked: it counts by its kind.
5. It is not explained, and a page says so.

A bank deposit is **held back** from income in the same way while its other half may be
a marked wire, or any wire from an account with marked deposits. The same goes for an
account that such money moved on to (`brokerage_moves.py`), and for a deposit that
somebody gave a category or broke up: a category says what money is, but not that it was
never counted before.
"""

import dataclasses
import datetime
import sqlite3
from collections.abc import Collection, Iterable

from finance import brokerage_moves, categories, db, people, transfer_search

# The three kinds of a mark, as they are stored.
INCOME = "income"
GIFT = "gift"
SENT = "sent"
# What else a row can be.
TRANSFER = "transfer"
MOVED = "moved"
WAITING = "waiting"
UNEXPLAINED = "unexplained"

NOT_MONEY_MESSAGE = "Only money that came in or went out can be marked."
TRANSFER_MESSAGE = "This is half of a transfer, so it cannot be marked."
MOVED_MESSAGE = (
    "This money moved between two brokerage accounts, so it cannot be marked."
)
WAITING_MESSAGE = "This may be half of a transfer. Decide that on Transfers first."
MONEY_IN_MESSAGE = "Money that came in is income or a gift."
MONEY_OUT_MESSAGE = "Money that went out can only be sent to somebody."
NO_CATEGORY_MESSAGE = "Choose a category for this income."
NOBODY_MESSAGE = "Choose at least one person this gift is for."
NO_PERSON_MESSAGE = "Choose the person this was sent to."

# The account of the bank half of a transfer. The view leaves deleted rows out, so a
# deleted half has no name here.
_BANK_HALVES_SQL = (
    "SELECT COALESCE(pair.out_activity_id, pair.in_activity_id) AS activity_id,"
    " shown.account_name FROM transfer_pairs AS pair"
    " JOIN v_effective_transactions AS shown"
    " ON shown.transaction_id = COALESCE(pair.out_transaction_id,"
    "   pair.in_transaction_id)"
    " WHERE pair.status = 'confirmed'"
    " AND (pair.out_activity_id IS NOT NULL OR pair.in_activity_id IS NOT NULL)"
)
_STORE_SQL = (
    "INSERT INTO brokerage_marks"
    " (activity_id, kind, category, gift_for, sent_to, marked_at)"
    " VALUES (?, ?, ?, ?, ?, ?)"
)
_REMOVE_SQL = "DELETE FROM brokerage_marks WHERE activity_id = ?"


class MarkError(ValueError):
    """The mark was refused and nothing was stored. Its message is for the screen."""


@dataclasses.dataclass(frozen=True)
class Choice:
    """What somebody says about one row.

    Attributes:
        kind: `INCOME`, `GIFT` or `SENT`.
        category: Of income, the category.
        gift_for: Of a gift, the ids of the people it is for.
        sent_to: Of sent money, the id of the person who got it.

    With one person in the household nobody has to be named: it is that person.
    """

    kind: str
    category: str | None = None
    gift_for: Collection[str] = ()
    sent_to: str | None = None


@dataclasses.dataclass(frozen=True)
class MoneyRow:
    """Money that came into a brokerage account, or left it.

    Attributes:
        activity_id: The brokerage row.
        day: Its date.
        account_id: The brokerage account.
        account_name: Its name.
        account_type: Its type, as stored.
        owner: Its owner: the id of a set of people.
        action: What the bank calls it, such as "Funds Received".
        description: The bank's text.
        cents: Whole cents; below zero is money out.
        currency: Three capital letters.
        kind: Its mark, also while it rests; None without one.
        category: Of income, the category.
        gift_for: Of a gift, the set of people it is for.
        sent_to: Of sent money, the person who got it.
        state: What it counts as now: the kind of its mark, or `TRANSFER`, `MOVED`,
            `WAITING` or `UNEXPLAINED`.
        other_account: Of a transfer, the bank account of the other half; None when that
            row is deleted.
    """

    activity_id: int
    day: datetime.date
    account_id: int
    account_name: str
    account_type: str | None
    owner: str
    action: str
    description: str
    cents: int
    currency: str
    kind: str | None
    category: str | None
    gift_for: str | None
    sent_to: str | None
    state: str
    other_account: str | None = None


@dataclasses.dataclass(frozen=True)
class Marks:
    """Everything the figures need to know about marks, read at one moment.

    Attributes:
        counting: The marked rows that count now.
        resting: The marked rows that wait for a decision on the Transfers page.
        held_back: Bank rows with money in that do not count as income while they may be
            the other half of a wire from a brokerage account.
        halves_of_marked: Those of them whose other half may be a marked row. Such a
            pair waits for one decision, not for two.
    """

    counting: tuple[MoneyRow, ...] = ()
    resting: tuple[MoneyRow, ...] = ()
    held_back: frozenset[int] = frozenset()
    halves_of_marked: frozenset[int] = frozenset()

    def __bool__(self) -> bool:
        """Say whether there is any mark that can change a figure."""
        return bool(self.counting or self.resting or self.held_back)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _state_of(row: sqlite3.Row, moved: set[int], waiting: Collection[int]) -> str:
    """Decide what a row counts as; the rules are at the top of this file."""
    if row["is_paired"]:
        return TRANSFER
    if row["activity_id"] in moved:
        return MOVED
    if row["activity_id"] in waiting:
        return WAITING
    return row["kind"] or UNEXPLAINED


def _read_rows(
    connection: sqlite3.Connection,
    waiting: Collection[int],
    since: datetime.date = datetime.date.min,
    until: datetime.date = datetime.date.max,
) -> list[MoneyRow]:
    """Read the money rows of some days, oldest first.

    Args:
        connection: An open connection from `db.connect()`.
        waiting: The numbers of the rows that may be half of a transfer.
        since: The first day.
        until: The last day.

    Returns:
        The rows, without the name of the other account of a transfer.
    """
    rows = brokerage_moves.read_money_rows(connection, since, until)
    moved = brokerage_moves.find_moves(rows)
    return [
        MoneyRow(
            activity_id=row["activity_id"],
            day=datetime.date.fromisoformat(row["activity_date"]),
            account_id=row["account_id"],
            account_name=row["account_name"],
            account_type=row["account_type"],
            owner=row["owner"],
            action=row["action"].strip(),
            description=row["description"],
            cents=row["amount_cents"],
            currency=row["currency"],
            kind=row["kind"],
            category=row["category"],
            gift_for=row["gift_for"],
            sent_to=row["sent_to"],
            state=_state_of(row, moved, waiting),
        )
        for row in rows
    ]


def _candidates(connection: sqlite3.Connection) -> list[transfer_search.CandidatePair]:
    """List every pair of rows that could be a transfer now."""
    found = transfer_search.current_candidates(connection)
    return [*found.clear, *found.ambiguous]


def _waiting_ids(pairs: Iterable[transfer_search.CandidatePair]) -> set[int]:
    """Give the brokerage rows among some candidates."""
    return {
        number
        for pair in pairs
        for number in (pair.out_activity_id, pair.in_activity_id)
        if number is not None
    }


def list_money_rows(
    connection: sqlite3.Connection, since: datetime.date | None = None
) -> list[MoneyRow]:
    """List every deposit and wire of the brokerage accounts, newest first.

    Args:
        connection: An open connection from `db.connect()`.
        since: Leave out what is older, or None for everything.

    Returns:
        The rows, each with what it counts as now.
    """
    waiting = _waiting_ids(_candidates(connection))
    rows = _read_rows(connection, waiting, since or datetime.date.min)
    names = {row["activity_id"]: row[1] for row in connection.execute(_BANK_HALVES_SQL)}
    named = [
        dataclasses.replace(row, other_account=names.get(row.activity_id))
        for row in rows
    ]
    return named[::-1]


def count_unexplained(
    connection: sqlite3.Connection,
    since: datetime.date = datetime.date.min,
    until: datetime.date = datetime.date.max,
) -> tuple[int, int]:
    """Count the deposits and wires of which nobody has said what they were.

    One that may be half of a transfer is among them, unless it has a mark.

    Args:
        connection: An open connection from `db.connect()`.
        since: The first day.
        until: The last day.

    Returns:
        How many deposits, and how many wires (money that left).
    """
    rows = _read_rows(connection, (), since, until)
    open_rows = [row for row in rows if row.state == UNEXPLAINED]
    deposits = sum(1 for row in open_rows if row.cents > 0)
    return deposits, len(open_rows) - deposits


def read_marks(connection: sqlite3.Connection) -> Marks:
    """Read which marks count now, and what waits for a decision.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The marks. Without any mark this is empty at once, without searching.
    """
    if not brokerage_moves.has_marks(connection):
        return Marks()
    pairs = _candidates(connection)
    rows = _read_rows(connection, _waiting_ids(pairs))
    marked = [row for row in rows if row.kind is not None]
    marked_ids = {row.activity_id for row in marked}
    # Money in these accounts was already counted once.
    counted_accounts = brokerage_moves.counted_accounts(
        brokerage_moves.read_money_rows(connection)
    )
    from_there = marked_ids | {
        row.activity_id for row in rows if row.account_id in counted_accounts
    }
    to_bank = [pair for pair in pairs if pair.in_transaction_id is not None]
    return Marks(
        counting=tuple(row for row in marked if row.state == row.kind),
        resting=tuple(row for row in marked if row.state == WAITING),
        held_back=frozenset(
            pair.in_transaction_id
            for pair in to_bank
            if pair.out_activity_id in from_there
        ),
        halves_of_marked=frozenset(
            pair.in_transaction_id
            for pair in to_bank
            if pair.out_activity_id in marked_ids
        ),
    )


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------


def _find_row(connection: sqlite3.Connection, activity_id: int) -> MoneyRow:
    """Find one money row as it is now, or refuse."""
    for row in list_money_rows(connection):
        if row.activity_id == activity_id:
            return row
    raise MarkError(NOT_MONEY_MESSAGE)


def _refuse_state(row: MoneyRow) -> None:
    """Refuse a mark on a row that is, or may be, no money from outside."""
    refusals = {
        TRANSFER: TRANSFER_MESSAGE,
        MOVED: MOVED_MESSAGE,
        WAITING: WAITING_MESSAGE,
    }
    if row.state in refusals:
        raise MarkError(refusals[row.state])


def _checked_category(connection: sqlite3.Connection, name: str | None) -> str:
    """Check the category of income: it is in the list, and not a built-in name."""
    if not name:
        raise MarkError(NO_CATEGORY_MESSAGE)
    try:
        categories.require_listed(connection, name)
    except categories.CategoryError as error:
        raise MarkError(str(error)) from error
    return name


def _checked_detail(
    connection: sqlite3.Connection, row: MoneyRow, choice: Choice
) -> tuple[str | None, str | None, str | None]:
    """Check a choice against its row.

    Args:
        connection: A connection with an open transaction, because a set of people that
            is not there yet is made here.
        row: The row to mark.
        choice: What somebody says it was.

    Returns:
        The category, the set of people and the person to store; two of them are None.

    Raises:
        MarkError: If the kind does not fit the direction, or its detail is missing.
        PeopleError: (a `ValueError`) If somebody is not in the household.
    """
    if row.cents > 0 and choice.kind not in (INCOME, GIFT):
        raise MarkError(MONEY_IN_MESSAGE)
    if row.cents < 0 and choice.kind != SENT:
        raise MarkError(MONEY_OUT_MESSAGE)
    if choice.kind == INCOME:
        return _checked_category(connection, choice.category), None, None
    household = people.read_household(connection)
    if choice.kind == GIFT:
        gift_for = people.people_or_only_one(household, choice.gift_for)
        if not gift_for:
            raise MarkError(NOBODY_MESSAGE)
        return None, people.ensure_set(connection, gift_for), None
    named = [choice.sent_to] if choice.sent_to else []
    # Exactly one person, because money goes to one account of one person.
    for person_id in people.people_or_only_one(household, named):
        if household.is_person(person_id):
            return None, None, person_id
    raise MarkError(NO_PERSON_MESSAGE)


def mark(
    connection: sqlite3.Connection,
    activity_id: int,
    choice: Choice,
    now: datetime.datetime | None = None,
) -> None:
    """Say what one deposit or wire was. An earlier mark is replaced.

    Args:
        connection: An open connection from `db.connect()`.
        activity_id: The brokerage row.
        choice: What it was.
        now: The time to record, or None for the current time.

    Raises:
        MarkError: If the row cannot be marked, or the choice does not fit it.
        PeopleError: (a `ValueError`) If somebody is not in the household. Nothing is
            stored then either.
    """
    with db.write_transaction(connection):
        row = _find_row(connection, activity_id)
        _refuse_state(row)
        detail = _checked_detail(connection, row, choice)
        connection.execute(_REMOVE_SQL, (activity_id,))
        connection.execute(
            _STORE_SQL, (activity_id, choice.kind, *detail, db.timestamp(now))
        )


def remove_mark(connection: sqlite3.Connection, activity_id: int) -> None:
    """Take a mark away. The row is "not explained" again.

    Args:
        connection: An open connection from `db.connect()`.
        activity_id: The brokerage row; without a mark nothing happens.
    """
    with db.write_transaction(connection):
        connection.execute(_REMOVE_SQL, (activity_id,))
