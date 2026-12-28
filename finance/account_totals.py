"""What all cash accounts held at the end of each week, month or year.

How it fits the app: the "Account Totals" chart on Overview shows one bar per
period, made of one piece per account. This module works out those bars. It is pure
math: it reads no database and no clock. `finance/queries.py` reads the accounts,
their balance histories and the exchange rates, and hands them in.

Words for a beginner:

- A *bar* stands for one day: the last day of its week, month or year.
- A *piece* is one account's part of a bar, in US dollar cents.
- A balance is an *estimate* when it was worked out from a value typed by hand.
- A balance is *unproven* while the bank sync that saved it has not passed its sign
  check. Every total that includes it must say so (constitution, "MONEY").

These figures are balances, not spending or income: nothing here is stored, and no
spending or income total reads it.
"""

import datetime
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from finance import balance_history, fx
from finance.people import Household

# The sizes of a bar, smallest first: a range with too many steps up to the next.
WEEK = "week"
MONTH = "month"
YEAR = "year"
SIZES = (WEEK, MONTH, YEAR)

# More bars than this cannot be read.
MAX_BARS = 60

# A figure older than this, on the newest bar's day, is shown with its date.
OLD_FIGURE_DAYS = 7

# How many bars still get the tall and the medium look.
MOST_TALL_BARS = 14
MOST_MEDIUM_BARS = 30
TALL = "tall"
MEDIUM = "medium"
THIN = "thin"

# Why a piece has no amount.
NOT_YET = "not_yet"  # the account has no figure that early
NO_RATE = "no_rate"  # no exchange rate for the bar's day

# What a part of this chart that can be selected is called.
BALANCE_KIND = "balance"

# The `kind` of a `CashAccount` that holds money meant for later.
LONG_TERM_KIND = "long_term"

# Every balance is shown in this currency.
CHART_CURRENCY = "USD"


@dataclass(frozen=True)
class BarDays:
    """The day each bar stands for.

    Attributes:
        size: The size in use, `week`, `month` or `year`.
        wanted_size: The size that was asked for. It differs from `size` when the
            range had too many bars.
        days: The days, newest first.
    """

    size: str
    wanted_size: str
    days: tuple[datetime.date, ...]


@dataclass(frozen=True)
class CashAccount:
    """A checking, savings or brokerage account, as the chart knows it.

    Attributes:
        account_id: The account.
        name: The name it was given.
        owner: The id of the set of people it belongs to.
        kind: `checking`, `savings`, `brokerage` or `long_term`. Money meant for
            later is `long_term`, whatever the account's type.
    """

    account_id: int
    name: str
    owner: str
    kind: str


@dataclass(frozen=True)
class Piece:
    """One account in one bar.

    Attributes:
        account_id: The account.
        cents: Its balance in US dollar cents, or None when there is none to show.
        is_estimate: True when it was worked out from a typed value.
        is_proven: False when it must be marked "sign not proven".
        known_on: The day the figure is from, or None without a figure. It is the
            bar's day, or earlier when the account's figures end before it.
        why_missing: None, `NOT_YET` or `NO_RATE`. Set exactly when `cents` is None.
    """

    account_id: int
    cents: int | None
    is_estimate: bool = False
    is_proven: bool = True
    known_on: datetime.date | None = None
    why_missing: str | None = None


@dataclass(frozen=True)
class Bar:
    """One week, month or year.

    Attributes:
        day: The day it stands for.
        pieces: One per account, in the order the accounts were given.
        total_cents: The sum of the pieces that have an amount, or None when none
            has one (then there is nothing truthful to write).
    """

    day: datetime.date
    pieces: tuple[Piece, ...]
    total_cents: int | None


@dataclass(frozen=True)
class LateStart:
    """An account that is missing from a drawn bar and that no bar speaks for.

    That is an account whose figures begin after those of its owner's other
    accounts, or a shared account that begins after the oldest bar.

    Attributes:
        account_id: The account.
        first_day: The first day it has a figure.
    """

    account_id: int
    first_day: datetime.date


@dataclass(frozen=True)
class PersonPiece:
    """One person's money (or the shared money) in one bar.

    Attributes:
        person: The id of a person, or of a set of several.
        sure_cents: The part that is not an estimate.
        estimated_cents: The part that is, drawn hatched.
        is_proven: False when any piece in it is unproven.
        is_missing: True when none of the person's accounts has a figure yet.
        has_amount: False when there is no amount at all to show (not yet, or no
            exchange rate). The two amounts are then 0 and must not be written.
    """

    person: str
    sure_cents: int
    estimated_cents: int
    is_proven: bool
    is_missing: bool
    has_amount: bool


@dataclass(frozen=True)
class AccountTotals:
    """Everything the chart shows.

    Attributes:
        accounts: The accounts in the bars, in the order they stand.
        all_accounts: Every cash account with a history, long-term ones too. Their
            shades are chosen from this list, so no shade changes with a switch.
        without_balance: Names of accounts that have no known balance at all.
        late_starts: Accounts to name once under the chart.
        first_days: Account id -> the first day it has a figure.
        days: The bar days that were asked for.
        bars: The bars, newest first.
    """

    accounts: tuple[CashAccount, ...]
    all_accounts: tuple[CashAccount, ...]
    without_balance: tuple[str, ...]
    late_starts: tuple[LateStart, ...]
    first_days: Mapping[int, datetime.date]
    days: BarDays
    bars: tuple[Bar, ...]


@dataclass(frozen=True)
class BalancePart:
    """What a selected part of the chart stands for: an account, or a person.

    Unlike a `queries.ChartTarget` it opens no list of transactions, because a
    balance is not made of the rows of one period.

    Attributes:
        person: The account's owner, or the person selected. Selecting a person
            thereby also matches that person's accounts.
        account_id: The account, or None when a person was selected.
    """

    person: str
    account_id: int | None = None

    def as_point(self) -> dict[str, object]:
        """Write the part as the small dict the page keeps on an element."""
        point: dict[str, object] = {"kind": BALANCE_KIND, "person": self.person}
        if self.account_id is not None:
            point["account_id"] = self.account_id
        return point

    def note(self) -> str:
        """Write the part as the text of a `data-part` attribute."""
        return json.dumps(self.as_point())

    @classmethod
    def from_point(cls, data: object, household: Household) -> BalancePart | None:
        """Read what the browser sent back. It is checked strictly.

        Args:
            data: Anything at all.
            household: The people; a person it does not know is refused.

        Returns:
            The part, or None when `data` is not exactly what `as_point` writes.
        """
        if not isinstance(data, dict) or data.get("kind") != BALANCE_KIND:
            return None
        if set(data) - {"kind", "person", "account_id"}:
            return None
        person = data.get("person")
        if not household.knows(person):
            return None
        account_id = data.get("account_id")
        if "account_id" not in data:
            return cls(person)
        # `True` counts as a whole number in Python, so it is refused by name.
        is_number = isinstance(account_id, int) and not isinstance(account_id, bool)
        if not is_number or account_id < 1:
            return None
        return cls(person, account_id)


# --- The days --------------------------------------------------------------------


def _period_end(day: datetime.date, size: str) -> datetime.date:
    """Give the last day of the week, month or year a day lies in."""
    if size == WEEK:
        # `weekday()` is 0 on Monday and 6 on Sunday.
        return day + datetime.timedelta(days=6 - day.weekday())
    if size == MONTH:
        # Day 28 plus 4 days is always in the next month.
        next_month = day.replace(day=28) + datetime.timedelta(days=4)
        return next_month.replace(day=1) - datetime.timedelta(days=1)
    return datetime.date(day.year, 12, 31)


def _days_of_size(
    start: datetime.date, last: datetime.date, size: str
) -> list[datetime.date]:
    """List one day per period from `start` to `last`, oldest first.

    Each day is the period's last day, except that the newest period may be cut
    short by `last`.
    """
    days = []
    day = start
    while day <= last:
        end = _period_end(day, size)
        days.append(min(end, last))
        day = end + datetime.timedelta(days=1)
    return days


def bar_days(
    start: datetime.date, end: datetime.date, size: str, today: datetime.date
) -> BarDays:
    """Give the day each bar of a range stands for.

    Args:
        start: The first day of the range.
        end: The last day of the range.
        size: The size asked for: `week`, `month` or `year`.
        today: Today's date. Nothing is drawn for the future.

    Returns:
        The days, newest first, with the next size up when there would be more than
        `MAX_BARS`. No days when the range lies wholly in the future.
    """
    last = min(end, today)
    for used in SIZES[SIZES.index(size) :]:
        days = _days_of_size(start, last, used)
        if len(days) <= MAX_BARS:
            break
    # Even years can be too many for a range of centuries: keep the newest.
    newest_first = tuple(reversed(days[-MAX_BARS:]))
    return BarDays(size=used, wanted_size=size, days=newest_first)


def bar_size_class(count: int) -> str:
    """Say how thick the bars are for this many of them: tall, medium or thin."""
    if count <= MOST_TALL_BARS:
        return TALL
    if count <= MOST_MEDIUM_BARS:
        return MEDIUM
    return THIN


# --- The bars --------------------------------------------------------------------


def _piece(
    account_id: int,
    history: balance_history.AccountHistory,
    day: datetime.date,
    rate_book: fx.RateBook,
) -> Piece:
    """Work out one account's piece of the bar for one day."""
    if day < history.first_day:
        return Piece(account_id, None, why_missing=NOT_YET)

    # After the last day with data, the last known balance still stands: leaving the
    # account out would look as if the money were gone.
    known_on = min(day, history.last_day)
    balance = balance_history.balance_on(history, known_on)

    # Converted at the BAR's day, like every other piece of the same bar.
    cents = fx.convert_with_book(
        balance.balance_cents, balance.currency, day, CHART_CURRENCY, rate_book
    )
    if cents is None:
        return Piece(account_id, None, why_missing=NO_RATE)
    return Piece(
        account_id,
        cents,
        is_estimate=balance.is_estimate,
        is_proven=balance.signs_proven,
        known_on=known_on,
    )


def make_bars(
    accounts: Sequence[CashAccount],
    histories: Mapping[int, balance_history.AccountHistory],
    days: Sequence[datetime.date],
    rate_book: fx.RateBook,
) -> list[Bar]:
    """Make one bar for each day, with one piece for each account.

    Each account is converted to whole cents first and the cents are then added, so
    the pieces always add up to the total exactly.

    Args:
        accounts: The accounts to show, each with a history.
        histories: Account id -> its balance history.
        days: The bar days.
        rate_book: The stored exchange rates.

    Returns:
        The bars, in the order of `days`. A day on which no account has a figure yet
        has no bar.
    """
    bars = []
    for day in days:
        pieces = tuple(
            _piece(one.account_id, histories[one.account_id], day, rate_book)
            for one in accounts
        )
        if all(piece.why_missing == NOT_YET for piece in pieces):
            continue
        amounts = [piece.cents for piece in pieces if piece.cents is not None]
        total = sum(amounts) if amounts else None
        bars.append(Bar(day, pieces, total))
    return bars


def late_starts(
    bars: Sequence[Bar],
    accounts: Sequence[CashAccount],
    histories: Mapping[int, balance_history.AccountHistory],
    household: Household,
) -> list[LateStart]:
    """List the accounts that are missing and that no bar speaks for.

    When ALL of a person's accounts are missing from a bar, the bar itself says "No
    data for ... yet", so those are not listed here. Shared accounts are no person
    ("No data for Ana and Ben" would read as false), so every late one is listed.

    Args:
        bars: The bars that are drawn.
        accounts: The accounts in them, in the order of the pieces.
        histories: Account id -> its balance history.
        household: Says which owners are one single person.

    Returns:
        One entry per such account, in the order of the accounts.
    """
    owners = {one.account_id: one.owner for one in accounts}
    late: set[int] = set()
    for bar in bars:
        started = {
            owners[piece.account_id]
            for piece in bar.pieces
            if piece.why_missing != NOT_YET
        }
        started.update(
            owner for owner in owners.values() if not household.is_person(owner)
        )
        late.update(
            piece.account_id
            for piece in bar.pieces
            if piece.why_missing == NOT_YET and owners[piece.account_id] in started
        )
    return [
        LateStart(one.account_id, histories[one.account_id].first_day)
        for one in accounts
        if one.account_id in late
    ]


def people_of(
    bar: Bar, accounts: Sequence[CashAccount], household: Household
) -> list[PersonPiece]:
    """Add up a bar's pieces for each person, and for the shared accounts.

    Shared money is never divided between people.

    Args:
        bar: One bar.
        accounts: The accounts in it, in the order of the pieces.
        household: Gives the order of the people.

    Returns:
        In the order of the people, then shared. Anyone without a cash account is
        left out.
    """
    found = []
    owners = {account.owner for account in accounts}
    for person in sorted(owners, key=household.place_of):
        pieces = [
            piece
            for piece, account in zip(bar.pieces, accounts, strict=True)
            if account.owner == person
        ]
        with_amount = [piece for piece in pieces if piece.cents is not None]
        found.append(
            PersonPiece(
                person=person,
                sure_cents=sum(
                    [one.cents for one in with_amount if not one.is_estimate]
                ),
                estimated_cents=sum(
                    [one.cents for one in with_amount if one.is_estimate]
                ),
                is_proven=all(one.is_proven for one in with_amount),
                is_missing=all(one.why_missing == NOT_YET for one in pieces),
                has_amount=bool(with_amount),
            )
        )
    return found
