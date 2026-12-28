"""The figures of the four investment visuals, as plain values.

How it fits the app: `finance/queries.py` reads the database and hands its rows to this
module, which arranges them the way the Investments page shows them. It is pure math: no
database, no clock. Every amount is in US dollar cents, converted at its own day.

One shape per visual:

- `MoneyPurpose`: What the money is for.
- `ValuesOverTime`: Value over time.
- `AddedOrGrown`: Added or grown.
- `HoldingsOn`, `Dividends`, `AddedByYear`: the views of Holdings and dividends.

Each names the accounts that had to be left out, so that a missing exchange rate or a
missing balance is said on the page and never guessed.
"""

import datetime
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from finance import investments, market_movement, money_purpose, schwab_files
from finance.account_totals import CashAccount
from finance.market_movement import AccountChange, Activity
from finance.money_purpose import Holding, Parts
from finance.schwab_files import Days
from finance.splits import allocate_proportionally

# More months than this are shown as years.
MOST_MONTHS = 60
MONTHS_IN_A_YEAR = 12


# --- What the money is for --------------------


@dataclass(frozen=True)
class AccountPurpose:
    """One account and how its newest balance is divided.

    Attributes:
        account: The account.
        parts: Its parts, in US dollars.
        method: How it is divided, or None for "Not divided yet".
        savings_percent: The percentage in use, or None.
        can_be_divided: Whether "Change" is offered.
        as_of: The day to write beside the account, or None when its balance is recent.
        unmarked: The names of the holdings without a mark, `CASH_NOT_LISTED` among
            them. Empty unless marks are used.
    """

    account: CashAccount
    parts: Parts
    method: str | None
    savings_percent: int | None
    can_be_divided: bool
    as_of: datetime.date | None
    unmarked: tuple[str, ...] = ()


@dataclass(frozen=True)
class MoneyPurpose:
    """What the money of all brokerage accounts is for.

    Attributes:
        accounts: The accounts with a value, by owner.
        color_accounts: Every cash account with a balance. Shades are chosen from this
            list, so an account has the same color as on Overview.
        without_value: Names of accounts without any known value.
        without_rate: Names of accounts left out because an exchange rate is missing.
    """

    accounts: tuple[AccountPurpose, ...]
    color_accounts: tuple[CashAccount, ...] = ()
    without_value: tuple[str, ...] = ()
    without_rate: tuple[str, ...] = ()

    @property
    def total_cents(self) -> int:
        """The value of all accounts together."""
        return sum(one.parts.total for one in self.accounts)


def convert_parts(parts: Parts, convert: Callable[[int], int]) -> Parts:
    """Turn the parts of a foreign account into US dollars.

    The total is converted once and shared over the parts, so that they still add up to
    it exactly.

    Args:
        parts: The parts in the account's currency.
        convert: Converts an amount at the balance's own day.

    Returns:
        The parts in US dollars.
    """
    names = ("current_use", "savings", "long_term", "not_marked", "not_divided")
    amounts = [getattr(parts, name) for name in names]
    total = convert(parts.total)
    if sum(amounts) > 0 and min(amounts) >= 0:
        shares = allocate_proportionally(total, amounts)
    else:
        # A part below zero cannot be a weight. Convert each part by itself, and let
        # "not marked", the one that can be below zero, take the odd cents.
        shares = [convert(amount) for amount in amounts]
        position = names.index("not_divided" if parts.not_divided else "not_marked")
        shares[position] += total - sum(shares)
    return Parts(
        **dict(zip(names, shares, strict=True)),
        signs_proven=parts.signs_proven,
        is_typed=parts.is_typed,
        as_of=parts.as_of,
    )


# --- Value over time --------------------


@dataclass(frozen=True)
class ValuePoint:
    """A known value of one account.

    Attributes:
        day: Its day.
        cents: The value in US dollars.
        is_typed: True when it was typed from a past screenshot.
        signs_proven: False when it must carry the star.
    """

    day: datetime.date
    cents: int
    is_typed: bool
    signs_proven: bool


@dataclass(frozen=True)
class AccountValues:
    """The known values of one account in some dates.

    Attributes:
        account: The account.
        points: Its values, oldest first. Never empty.
        first_saved_day: The first day a sync saved a balance, whatever the dates; None
            when there is none.
    """

    account: CashAccount
    points: tuple[ValuePoint, ...]
    first_saved_day: datetime.date | None


@dataclass(frozen=True)
class ValuesOverTime:
    """What Value over time shows.

    Attributes:
        accounts: The accounts with a value in the dates, by owner.
        color_accounts: As in `MoneyPurpose`.
        without_rate: As in `MoneyPurpose`.
    """

    accounts: tuple[AccountValues, ...]
    color_accounts: tuple[CashAccount, ...] = ()
    without_rate: tuple[str, ...] = ()


# --- Added or grown --------------------


@dataclass(frozen=True)
class AccountGrowth:
    """What happened to one account in some dates.

    Attributes:
        account: The account.
        change: The figures, or None with fewer than two known values in the dates.
        known_up_to: The day its Schwab files run through, or None.
        has_files: Whether any Schwab file was loaded.
        is_foreign: True for an account in another currency: its movement then holds
            the changes of the exchange rate too.
    """

    account: CashAccount
    change: AccountChange | None
    known_up_to: datetime.date | None
    has_files: bool
    is_foreign: bool


@dataclass(frozen=True)
class AddedOrGrown:
    """What Added or grown shows. The accounts are never added together."""

    accounts: tuple[AccountGrowth, ...]
    color_accounts: tuple[CashAccount, ...] = ()
    without_rate: tuple[str, ...] = ()


# --- Holdings --------------------


@dataclass(frozen=True)
class AccountHoldings:
    """What one account held on the last saved day within some dates.

    Attributes:
        account: The account.
        day: That day.
        holdings: The holdings, the largest first; those worth $0.00 stand last.
        signs_proven: False when the values must carry the star.
    """

    account: CashAccount
    day: datetime.date
    holdings: tuple[Holding, ...]
    signs_proven: bool


@dataclass(frozen=True)
class HoldingsOn:
    """What the view Holdings shows.

    Attributes:
        accounts: The accounts with saved holdings in the dates, by owner.
        first_day: The first day holdings were ever saved, or None.
        color_accounts: As in `MoneyPurpose`.
        without_rate: As in `MoneyPurpose`.
        other_currency: The names of the accounts left out because a holding is in
            another currency than the account.
    """

    accounts: tuple[AccountHoldings, ...]
    first_day: datetime.date | None
    color_accounts: tuple[CashAccount, ...] = ()
    without_rate: tuple[str, ...] = ()
    other_currency: tuple[str, ...] = ()


# --- Dividends and Added by year --------------------


@dataclass(frozen=True)
class FileActivity:
    """One account's rows, with the days its Schwab files cover.

    Attributes:
        account: The account.
        rows: Its rows in US dollars. A row without a usable amount has None.
        known_days: The days its files cover, from `schwab_files.known_days`.
        has_files: Whether any file was loaded. A file can cover no complete day.
    """

    account: CashAccount
    rows: tuple[Activity, ...]
    known_days: tuple[Days, ...]
    has_files: bool


@dataclass(frozen=True)
class Covered:
    """The part of some dates that an account's files reach.

    Attributes:
        account: The account.
        first: The first covered day in the dates.
        last: The last one.
        known_up_to: The day its files run through, whatever the dates.
        missing: The days in between that are in none of its files.
    """

    account: CashAccount
    first: datetime.date
    last: datetime.date
    known_up_to: datetime.date
    missing: tuple[Days, ...]


@dataclass(frozen=True)
class AccountDividends:
    """One account's dividends and interest, one amount per period."""

    covered: Covered
    cents: tuple[int, ...]


@dataclass(frozen=True)
class Dividends:
    """What the view Dividends shows.

    Attributes:
        periods: The first day of each month (or year), oldest first.
        by_year: True when a period is a year, because there were too many months.
        accounts: The accounts with a file in the dates, by owner.
        color_accounts: As in `MoneyPurpose`.
        without_rate: As in `MoneyPurpose`.
    """

    periods: tuple[datetime.date, ...]
    by_year: bool
    accounts: tuple[AccountDividends, ...]
    color_accounts: tuple[CashAccount, ...] = ()
    without_rate: tuple[str, ...] = ()


@dataclass(frozen=True)
class AccountFlows:
    """One account's money added and taken out, one amount of each per year."""

    covered: Covered
    added: tuple[int, ...]
    taken_out: tuple[int, ...]


@dataclass(frozen=True)
class PartYear:
    """A year that is only partly in the dates.

    Attributes:
        first: Its first day that counts, when that is not January 1; else None.
        last: Its last day that counts, when that is not December 31; else None.
    """

    first: datetime.date | None
    last: datetime.date | None


@dataclass(frozen=True)
class AddedByYear:
    """What the view Added by year shows.

    Attributes:
        years: The years, oldest first.
        part_years: Year -> which part of it counts, for the years not wholly in it.
        accounts: The accounts with a file in the dates, by owner.
        color_accounts: As in `MoneyPurpose`.
        without_rate: As in `MoneyPurpose`.
    """

    years: tuple[int, ...]
    accounts: tuple[AccountFlows, ...]
    part_years: dict[int, PartYear] = field(default_factory=dict)
    color_accounts: tuple[CashAccount, ...] = ()
    without_rate: tuple[str, ...] = ()


def covered_part(
    activity: FileActivity, start: datetime.date, end: datetime.date
) -> Covered | None:
    """Say which part of some dates an account's files reach.

    Args:
        activity: The account's rows and known days.
        start: The first day of the dates.
        end: The last day.

    Returns:
        That part, or None when no file reaches into the dates.
    """
    known = activity.known_days
    if not known:
        return None
    first, last = max(start, known[0][0]), min(end, known[-1][1])
    if first > last:
        return None
    missing = tuple(schwab_files.missing_days(known, first, last))
    return Covered(activity.account, first, last, known[-1][1], missing)


def _rows_in(
    activity: FileActivity, covered: Covered, group: str
) -> list[tuple[datetime.date, int]]:
    """Give the day and the cents of one group's rows in the covered days."""
    return [
        (row.day, row.amount_cents)
        for row in activity.rows
        if row.group == group
        and row.amount_cents is not None
        and covered.first <= row.day <= covered.last
    ]


def _covered_accounts(
    activities: Sequence[FileActivity], start: datetime.date, end: datetime.date
) -> list[tuple[FileActivity, Covered]]:
    """Pair each account that has a file in the dates with its covered part."""
    pairs = [(one, covered_part(one, start, end)) for one in activities]
    return [(one, covered) for one, covered in pairs if covered is not None]


def _months_between(first: datetime.date, last: datetime.date) -> list[datetime.date]:
    """List the first day of each month from one day's month to another's."""
    # Counting months from year 0 makes a new year no special case.
    start = first.year * MONTHS_IN_A_YEAR + first.month - 1
    end = last.year * MONTHS_IN_A_YEAR + last.month - 1
    months = []
    for number in range(start, end + 1):
        year, month_from_zero = divmod(number, MONTHS_IN_A_YEAR)
        months.append(datetime.date(year, month_from_zero + 1, 1))
    return months


def dividends_of(
    activities: Sequence[FileActivity], start: datetime.date, end: datetime.date
) -> Dividends:
    """Add up dividends and interest per month, or per year over a long time.

    Args:
        activities: Each account's rows and known days.
        start: The first day of the dates.
        end: The last day.

    Returns:
        The amounts. Periods run from the first to the last covered day of all
        accounts; nothing is drawn where no file reaches.
    """
    pairs = _covered_accounts(activities, start, end)
    if not pairs:
        return Dividends((), False, ())
    first = min(covered.first for _one, covered in pairs)
    last = max(covered.last for _one, covered in pairs)
    periods = _months_between(first, last)
    by_year = len(periods) > MOST_MONTHS
    if by_year:
        periods = [
            datetime.date(year, 1, 1) for year in range(first.year, last.year + 1)
        ]

    accounts = []
    for activity, covered in pairs:
        cents = dict.fromkeys(periods, 0)
        for day, amount in _rows_in(activity, covered, investments.GROUP_INCOME):
            cents[day.replace(month=1, day=1) if by_year else day.replace(day=1)] += (
                amount
            )
        accounts.append(AccountDividends(covered, tuple(cents.values())))
    return Dividends(tuple(periods), by_year, tuple(accounts))


def _part_years(first: datetime.date, last: datetime.date) -> dict[int, PartYear]:
    """Find the years that are only partly between two days."""
    parts = {}
    for year in {first.year, last.year}:
        begin, end = datetime.date(year, 1, 1), datetime.date(year, 12, 31)
        late_start = first if first > begin else None
        early_end = last if last < end else None
        if late_start or early_end:
            parts[year] = PartYear(late_start, early_end)
    return parts


def added_by_year_of(
    activities: Sequence[FileActivity], start: datetime.date, end: datetime.date
) -> AddedByYear:
    """Add up the money added and taken out per year, for each account by itself.

    Args:
        activities: Each account's rows and known days.
        start: The first day of the dates.
        end: The last day.

    Returns:
        The amounts, and which years are only partly in them.
    """
    pairs = _covered_accounts(activities, start, end)
    if not pairs:
        return AddedByYear((), ())
    first = min(covered.first for _one, covered in pairs)
    last = max(covered.last for _one, covered in pairs)
    years = tuple(range(first.year, last.year + 1))

    accounts = []
    for activity, covered in pairs:
        added, taken_out = dict.fromkeys(years, 0), dict.fromkeys(years, 0)
        for day, amount in _rows_in(activity, covered, investments.GROUP_MONEY):
            if amount > 0:
                added[day.year] += amount
            else:
                taken_out[day.year] -= amount
        accounts.append(
            AccountFlows(covered, tuple(added.values()), tuple(taken_out.values()))
        )
    return AddedByYear(years, tuple(accounts), _part_years(first, last))


def growth_of(
    activity: FileActivity,
    known_values: Sequence[market_movement.KnownValue],
    start: datetime.date,
    end: datetime.date,
    is_foreign: bool,
) -> AccountGrowth:
    """Work out what was added to one account and what it grew by.

    Args:
        activity: Its rows and known days.
        known_values: Its known values in US dollars, oldest first.
        start: The first day of the dates.
        end: The last day.
        is_foreign: Whether the account is in another currency.

    Returns:
        The figures of that account.
    """
    stretches = market_movement.sort_stretches(
        known_values, activity.rows, activity.known_days
    )
    known = activity.known_days
    return AccountGrowth(
        account=activity.account,
        change=market_movement.account_change(stretches, start, end),
        known_up_to=known[-1][1] if known else None,
        has_files=activity.has_files,
        is_foreign=is_foreign,
    )


def sort_holdings(holdings: Sequence[Holding]) -> tuple[Holding, ...]:
    """Put the largest holding first and the ones worth $0.00 last."""
    joined = money_purpose.join_holdings(holdings)
    return tuple(
        sorted(joined, key=lambda one: (one.value_cents == 0, -one.value_cents))
    )
