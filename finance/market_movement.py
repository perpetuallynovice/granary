"""Telling money that was added from what the market did.

How it fits the app: the Investments page compares what a brokerage account was worth on
two days. Part of the change is money moved in or out; the rest is *market movement*:

    market movement = last value - first value - (money added - money taken out)

Dividends and fees are part of the movement and are named separately. What remains of it
is *prices*. Prices is never added up from rows, so the cash of a merger, which is
inside it, cannot be counted twice.

This module is pure math: it reads no database and no clock. `finance/queries.py` gives
it three things, all in one currency:

- *known values* (`balance_history.KnownValue`): balances saved by a sync, or typed;
- the account's activity rows from the Schwab files;
- the days those files cover (`finance/schwab_files.py`).

A *stretch* is the time between two neighboring known values. A stretch is *sorted* when
everything that happened in it is known. If not, it is left out of every figure and
shown as an amount of its own, with the reason. That way a deposit nobody knows about
can never look like a gain.

`balance_history.brokerage_stretches` splits stretches too, for Account Totals on
Overview. It knows nothing about missing files, and it stays as it is.
"""

import datetime
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from finance import investments, schwab_files
from finance.balance_history import HOW_TYPED, KnownValue
from finance.schwab_files import ONE_DAY, Days

# Why a stretch is not sorted, in the order the reasons are given.
NOT_IN_FILES = "not_in_files"
SHARES_MOVED = "shares_moved"
UNKNOWN_ACTION = "unknown_action"
ROW_WITHOUT_AMOUNT = "row_without_amount"
REASON_KINDS = (NOT_IN_FILES, SHARES_MOVED, UNKNOWN_ACTION, ROW_WITHOUT_AMOUNT)

# The groups whose amount is counted, so that a missing amount matters.
COUNTED_GROUPS = (
    investments.GROUP_MONEY,
    investments.GROUP_INCOME,
    investments.GROUP_FEE,
)


@dataclass(frozen=True)
class Activity:
    """One row of a Schwab file, as far as this module needs it.

    Attributes:
        day: Its date.
        action: The action's name.
        group: Its group, from `investments.action_group`.
        symbol: The symbol, or "".
        quantity: Shares in ten-thousandths, or None.
        amount_cents: The cash, or None when the row has none or its amount cannot be
            used (another currency than the account's).
    """

    day: datetime.date
    action: str
    group: str
    symbol: str
    quantity: int | None
    amount_cents: int | None


@dataclass(frozen=True)
class Reason:
    """Why something is not sorted.

    Attributes:
        kind: One of `REASON_KINDS`.
        days: For `NOT_IN_FILES`: the days that are in no file, as ranges.
        names: For `UNKNOWN_ACTION`: the names of the actions, sorted.
    """

    kind: str
    days: tuple[Days, ...] = ()
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class SortedStretch:
    """The time between two neighboring known values.

    Attributes:
        start: The earlier known value.
        end: The later one.
        reasons: Why it is not sorted. Empty means that it is; otherwise the five
            amounts are 0.
        added_cents: Money that came in.
        taken_out_cents: Money that went out, as a positive number.
        dividends_cents: Dividends and interest.
        fees_cents: Fees and taxes, usually below zero.
        movement_cents: The rest of the change: dividends, fees and prices together.
    """

    start: KnownValue
    end: KnownValue
    reasons: tuple[Reason, ...] = ()
    added_cents: int = 0
    taken_out_cents: int = 0
    dividends_cents: int = 0
    fees_cents: int = 0
    movement_cents: int = 0

    @property
    def is_sorted(self) -> bool:
        """Say whether everything that happened in it is known."""
        return not self.reasons


@dataclass(frozen=True)
class NotSorted:
    """Neighboring stretches that are not sorted, as one part.

    Attributes:
        start: The known value before it.
        end: The known value after it.
        cents: The change between the two.
        reasons: Every reason once.
    """

    start: KnownValue
    end: KnownValue
    cents: int
    reasons: tuple[Reason, ...]


@dataclass(frozen=True)
class AccountChange:
    """What happened to one account between two known values.

    First + added - taken out + movement + everything not sorted = last, always.

    Attributes:
        first: The first known value in the dates.
        last: The last one.
        sorted_up_to: The value at the end of the last sorted stretch, or None when no
            stretch is sorted.
        added_cents: Money that came in.
        taken_out_cents: Money that went out, as a positive number.
        dividends_cents: Dividends and interest.
        fees_cents: Fees and taxes, usually below zero.
        movement_cents: Market movement: dividends, fees and prices together.
        not_sorted: The parts that are not in these figures, oldest first.
    """

    first: KnownValue
    last: KnownValue
    sorted_up_to: KnownValue | None
    added_cents: int
    taken_out_cents: int
    dividends_cents: int
    fees_cents: int
    movement_cents: int
    not_sorted: tuple[NotSorted, ...]

    @property
    def prices_cents(self) -> int:
        """What prices did: the movement without dividends and fees."""
        return self.movement_cents - self.dividends_cents - self.fees_cents

    @property
    def signs_proven(self) -> bool:
        """Say whether every value these figures rest on has a proven sign.

        A value between two sorted stretches cancels out, so it does not matter.
        """
        used = [self.first, self.last]
        for part in self.not_sorted:
            used += [part.start, part.end]
        return all(value.signs_proven for value in used)


# --- Is a stretch sorted? --------------------


def _days_in_no_file(
    start: KnownValue, end: KnownValue, known_days: Sequence[Days]
) -> list[Days]:
    """Find the days of a stretch that are in none of the account's files.

    A value is the one at the end of its day, so the start's own day does not count.
    """
    first_day = start.day + ONE_DAY
    # A typed 0 says that the account was empty. Then nothing can have happened before
    # its first file, unless there was money in it again before that file starts.
    was_empty = start.how == HOW_TYPED and start.balance_cents == 0
    if was_empty and known_days and known_days[0][0] <= end.day:
        first_day = max(first_day, known_days[0][0])
    return schwab_files.missing_days(known_days, first_day, end.day)


def _did_shares_move(rows: Iterable[Activity]) -> bool:
    """Say whether shares were moved in or out and did not return on the same day."""
    moved: dict[tuple[datetime.date, str], int] = defaultdict(int)
    for row in rows:
        if row.group == investments.GROUP_SHARE_MOVEMENT:
            moved[(row.day, row.symbol)] += row.quantity or 0
    return any(moved.values())


def _reasons(
    start: KnownValue,
    end: KnownValue,
    rows: Sequence[Activity],
    known_days: Sequence[Days],
) -> tuple[Reason, ...]:
    """List why a stretch is not sorted; empty when it is."""
    found = []
    missing = _days_in_no_file(start, end, known_days)
    if missing:
        found.append(Reason(NOT_IN_FILES, days=tuple(missing)))
    if _did_shares_move(rows):
        found.append(Reason(SHARES_MOVED))
    others = [row for row in rows if row.group == investments.GROUP_OTHER]
    unknown = {row.action.strip() for row in others}
    if unknown:
        found.append(Reason(UNKNOWN_ACTION, names=tuple(sorted(unknown))))
    if any(row.group in COUNTED_GROUPS and row.amount_cents is None for row in rows):
        found.append(Reason(ROW_WITHOUT_AMOUNT))
    return tuple(found)


def _sum_of(rows: Iterable[Activity], group: str) -> int:
    """Add up the amounts of one group."""
    return sum(row.amount_cents or 0 for row in rows if row.group == group)


def _sort_stretch(
    start: KnownValue,
    end: KnownValue,
    rows: Sequence[Activity],
    known_days: Sequence[Days],
) -> SortedStretch:
    """Decide whether one stretch is sorted, and add it up if so."""
    reasons = _reasons(start, end, rows, known_days)
    if reasons:
        return SortedStretch(start, end, reasons)

    money = [r.amount_cents for r in rows if r.group == investments.GROUP_MONEY]
    added = sum(cents for cents in money if cents > 0)
    taken_out = -sum(cents for cents in money if cents < 0)
    change = end.balance_cents - start.balance_cents
    return SortedStretch(
        start=start,
        end=end,
        added_cents=added,
        taken_out_cents=taken_out,
        dividends_cents=_sum_of(rows, investments.GROUP_INCOME),
        fees_cents=_sum_of(rows, investments.GROUP_FEE),
        movement_cents=change - added + taken_out,
    )


def sort_stretches(
    known_values: Sequence[KnownValue],
    activity: Iterable[Activity],
    known_days: Sequence[Days],
) -> list[SortedStretch]:
    """Look at everything between neighboring known values.

    Args:
        known_values: One per day, oldest first, all in one currency.
        activity: The account's rows, in any order, in the same currency.
        known_days: The days its files cover, from `schwab_files.known_days`.

    Returns:
        One stretch per pair of neighbors, oldest first. A row counts in the stretch
        that starts before its day and ends on or after it.
    """
    rows = sorted(activity, key=lambda row: row.day)
    stretches = []
    # Values and rows are both in order of days, so one walk through them is enough.
    position = 0
    for start, end in zip(known_values, known_values[1:], strict=False):
        while position < len(rows) and rows[position].day <= start.day:
            position += 1
        inside = []
        while position < len(rows) and rows[position].day <= end.day:
            inside.append(rows[position])
            position += 1
        stretches.append(_sort_stretch(start, end, inside, known_days))
    return stretches


# --- Adding up --------------------


def _join_days(ranges: Iterable[Days]) -> tuple[Days, ...]:
    """Join ranges of days that touch, so that ten missing days are one range."""
    joined: list[Days] = []
    for first, last in sorted(ranges):
        if joined and first <= joined[-1][1] + ONE_DAY:
            joined[-1] = (joined[-1][0], max(joined[-1][1], last))
        else:
            joined.append((first, last))
    return tuple(joined)


def _join_reasons(stretches: Sequence[SortedStretch]) -> tuple[Reason, ...]:
    """Give every reason of some stretches once, with all its days and names."""
    every = [reason for stretch in stretches for reason in stretch.reasons]
    joined = []
    for kind in REASON_KINDS:
        same = [reason for reason in every if reason.kind == kind]
        if same:
            days = _join_days(day for reason in same for day in reason.days)
            names = sorted({name for reason in same for name in reason.names})
            joined.append(Reason(kind, days, tuple(names)))
    return tuple(joined)


def _not_sorted_parts(stretches: Sequence[SortedStretch]) -> tuple[NotSorted, ...]:
    """Join neighboring stretches that are not sorted into parts."""
    groups: list[list[SortedStretch]] = []
    was_sorted = True
    for stretch in stretches:
        if not stretch.is_sorted:
            if was_sorted:
                groups.append([])
            groups[-1].append(stretch)
        was_sorted = stretch.is_sorted

    parts = []
    for group in groups:
        start, end = group[0].start, group[-1].end
        cents = end.balance_cents - start.balance_cents
        parts.append(NotSorted(start, end, cents, _join_reasons(group)))
    return tuple(parts)


def account_change(
    stretches: Sequence[SortedStretch], start: datetime.date, end: datetime.date
) -> AccountChange | None:
    """Add up what happened between the first and last known value in some dates.

    Args:
        stretches: From `sort_stretches`.
        start: The first day of the dates.
        end: The last day.

    Returns:
        The figures, or None when the dates hold fewer than two known values.
    """
    inside = [one for one in stretches if start <= one.start.day and one.end.day <= end]
    if not inside:
        return None
    done = [one for one in inside if one.is_sorted]
    return AccountChange(
        first=inside[0].start,
        last=inside[-1].end,
        sorted_up_to=done[-1].end if done else None,
        added_cents=sum(one.added_cents for one in done),
        taken_out_cents=sum(one.taken_out_cents for one in done),
        dividends_cents=sum(one.dividends_cents for one in done),
        fees_cents=sum(one.fees_cents for one in done),
        movement_cents=sum(one.movement_cents for one in done),
        not_sorted=_not_sorted_parts(inside),
    )
