"""Working out what an account held on any past day.

Only some days have a balance we KNOW: a balance a bank sync saved, or a value
the user typed from an old screenshot or statement. This module fills in the days
around them. It is pure math: it reads no database, clock or network. The
inputs come from `finance/queries.py` ("Balance history" section), so every
case here can be tested with a few invented numbers.

Two ways of filling in, one per kind of account:

* **Checking, savings and credit cards** ("bank accounts"). A bank balance only
  changes through transactions, so a day's balance is the nearest known value
  ON or AFTER that day, minus every transaction after the day up to the known
  value's day. Example: 1,000.00 saved on 31 March, with -200.00 on 20 March and
  +50.00 on 25 March. On 24 March the account held 1,000.00 - 50.00 = 950.00; on
  19 March it held 950.00 + 200.00 = 1,150.00. After the newest known value it
  works forward instead: the last known value plus the transactions since.
* **Brokerage.** The value also moves with the market, which no transaction
  shows. Between two known values A (day a) and B (day b), the change is split
  in two: the money moved in or out (deposits and withdrawals) and the rest,
  "market movement" (prices, dividends, fees). A day d in between is A, plus the
  money moved after a up to d, plus the market movement spread evenly over the
  days. Before the first or after the last known value there is no value at
  all, because the market cannot be guessed.

Concepts a beginner needs:

* A *known value* (`KnownValue`) is a fixed point the rest is worked out from.
* An *anchor* is the known value a particular day was worked out from.
* Each worked-out day says HOW it was found (`how`), and whether its sign is
  proven (`signs_proven`). A balance whose account has not passed its sign
  check yet must be shown with "sign not proven" (constitution, MONEY), and
  so must every day worked out from it.
* `typed` and `estimated` values are *estimates*: the Overview chart
  draws them hatched.

Every amount is whole cents (`int`). The only division, the even spread of
market movement, uses `money.divide_rounding_half_away`, and on the last day
of a stretch it divides exactly, so the days always end on the later value.
"""

import datetime
from dataclasses import dataclass

from finance import money

# How a daily value was found.
HOW_SAVED = "saved"  # a bank sync saved this balance on this day
HOW_WORKED_OUT = "worked_out"  # a bank day worked out from a saved balance
HOW_TYPED = "typed"  # the user typed it for this day
HOW_ESTIMATED = "estimated"  # worked out from a typed value, or a brokerage day

# The kinds the Overview chart draws hatched, as estimates.
ESTIMATE_KINDS = (HOW_TYPED, HOW_ESTIMATED)

# The words a screen or report shows for each kind.
HOW_TEXT = {
    HOW_SAVED: "Saved by a sync",
    HOW_WORKED_OUT: "Worked out from a saved balance",
    HOW_TYPED: "Typed by you (estimate)",
    HOW_ESTIMATED: "Estimate",
}


@dataclass(frozen=True)
class KnownValue:
    """A balance known for one day: a fixed point.

    Attributes:
        day: The day it was true (at the end of that day).
        balance_cents: The balance; money owed is negative.
        currency: The account's currency.
        how: `HOW_SAVED` (from a sync) or `HOW_TYPED` (typed by the user).
        signs_proven: False for a saved balance whose account had not passed
            its sign check. Typed values are always proven.
    """

    day: datetime.date
    balance_cents: int
    currency: str
    how: str
    signs_proven: bool


@dataclass(frozen=True)
class DailyBalance:
    """One account's balance at the end of one day. Never stored.

    Attributes:
        account_id: The account.
        day: The day.
        balance_cents: The balance; money owed is negative.
        currency: The account's currency.
        how: One of the four `HOW_*` kinds.
        signs_proven: False means it must be shown with "sign not proven".
    """

    account_id: int
    day: datetime.date
    balance_cents: int
    currency: str
    how: str
    signs_proven: bool

    @property
    def is_estimate(self) -> bool:
        """Say whether this value is an estimate (Overview draws those hatched)."""
        return self.how in ESTIMATE_KINDS


@dataclass(frozen=True)
class Stretch:
    """What happened in a brokerage account between two known values.

    `money_moved_cents + market_movement_cents` is always exactly
    `end.balance_cents - start.balance_cents`.

    Attributes:
        start: The earlier known value.
        end: The later known value.
        money_moved_cents: Deposits minus withdrawals after `start.day` up to
            and including `end.day`.
        market_movement_cents: The rest of the change (can be negative).
    """

    start: KnownValue
    end: KnownValue
    money_moved_cents: int
    market_movement_cents: int


@dataclass(frozen=True)
class AccountHistory:
    """Everything needed to answer "what did this account hold on day X?".

    Build one with `make_history`, which works out `first_day` and `last_day`.

    Attributes:
        account_id: The account.
        currency: The account's currency.
        is_brokerage: True for a brokerage account (no account type).
        known: The known values, one per day, oldest first.
        changes: Day -> cents. For a bank account, the sum of that day's
            transactions. For a brokerage account, the money moved in or out
            that day. A day with no entry had none.
        first_day: The first day with a value.
        last_day: The last day with a value.
    """

    account_id: int
    currency: str
    is_brokerage: bool
    known: list[KnownValue]
    changes: dict[datetime.date, int]
    first_day: datetime.date
    last_day: datetime.date


@dataclass(frozen=True)
class Mismatch:
    """A saved balance that disagrees with the one worked back from the next.

    Usually a missing upload, or a card row the bank counts a day later.

    Attributes:
        day: The day of the saved balance.
        currency: The account's currency.
        saved_cents: What the sync saved.
        worked_back_cents: The next saved balance minus the rows in between.
        difference_cents: `saved_cents - worked_back_cents`.
        signs_proven: False when either saved balance compared is not proven:
            then every amount on the line must carry "sign not proven".
    """

    day: datetime.date
    currency: str
    saved_cents: int
    worked_back_cents: int
    difference_cents: int
    signs_proven: bool


# --- Known values ----------------------------------------------------------------


def pick_known_values(
    saved: list[KnownValue], typed: list[KnownValue]
) -> list[KnownValue]:
    """Keep one known value per day: a saved balance beats a typed one.

    Args:
        saved: Saved balances, in the order they were fetched. When two fall
            on one day, the one given LAST wins (the later fetch).
        typed: Typed values (at most one per day; the database makes sure).

    Returns:
        One value per day, oldest day first.
    """
    by_day: dict[datetime.date, KnownValue] = {}

    # Typed values first, so a saved balance for the same day replaces them.
    for value in typed:
        by_day[value.day] = value
    for value in saved:
        by_day[value.day] = value

    return [by_day[day] for day in sorted(by_day)]


def make_history(
    account_id: int,
    currency: str,
    is_brokerage: bool,
    known: list[KnownValue],
    changes: dict[datetime.date, int],
) -> AccountHistory | None:
    """Put an account's known values and changes together, with its range.

    The range: a bank account runs from its oldest row or its
    earliest known value, whichever is earlier, to its newest row or newest
    known value, whichever is later. A brokerage account runs only from its
    first to its last known value.

    Args:
        account_id: The account.
        currency: The account's currency.
        is_brokerage: True for a brokerage account.
        known: From `pick_known_values` (oldest first).
        changes: Day -> cents, as described in `AccountHistory`.

    Returns:
        The history, or None when there is no known value (no history at all).
    """
    if not known:
        return None

    first_day = known[0].day
    last_day = known[-1].day
    if not is_brokerage and changes:
        first_day = min(first_day, min(changes))
        last_day = max(last_day, max(changes))

    return AccountHistory(
        account_id=account_id,
        currency=currency,
        is_brokerage=is_brokerage,
        known=known,
        changes=changes,
        first_day=first_day,
        last_day=last_day,
    )


def _sum_changes(
    changes: dict[datetime.date, int], after: datetime.date, up_to: datetime.date
) -> int:
    """Add up the changes on the days after `after`, up to and including `up_to`.

    Args:
        changes: Day -> cents.
        after: The day just before the first day counted.
        up_to: The last day counted.

    Returns:
        The sum in cents (0 when there are none).
    """
    total = 0
    for day, cents in changes.items():
        if after < day <= up_to:
            total += cents
    return total


def _value_on_its_day(history: AccountHistory, value: KnownValue) -> DailyBalance:
    """Give a known value as the daily balance of its own day.

    Args:
        history: The account's history.
        value: The known value.

    Returns:
        The balance, marked `saved` or `typed`.
    """
    return DailyBalance(
        account_id=history.account_id,
        day=value.day,
        balance_cents=value.balance_cents,
        currency=history.currency,
        how=value.how,
        signs_proven=value.signs_proven,
    )


# --- Bank accounts (checking, savings, credit cards) -----------------------------


def _worked_out_how(anchor: KnownValue) -> str:
    """Say how a day worked out from this anchor was found.

    Args:
        anchor: The known value the day was worked out from.

    Returns:
        `worked_out` for a saved balance, `estimated` for a typed value.
    """
    if anchor.how == HOW_SAVED:
        return HOW_WORKED_OUT
    return HOW_ESTIMATED


def _first_known_on_or_after(
    history: AccountHistory, day: datetime.date
) -> KnownValue | None:
    """Find the nearest known value on or after a day.

    Args:
        history: The account's history.
        day: The day.

    Returns:
        That known value, or None when the day is after the last one.
    """
    for value in history.known:
        if value.day >= day:
            return value
    return None


def bank_balance_on(history: AccountHistory, day: datetime.date) -> DailyBalance | None:
    """Work out a bank account's balance at the end of one day.

    The nearest known value on or after the day is the anchor: the day's
    balance is the anchor minus the transactions after the day up to the
    anchor's day. After the last known value, it is the last known value plus
    the transactions since.

    Args:
        history: A bank account's history.
        day: The day.

    Returns:
        The balance, or None for a day outside the account's range.
    """
    if day < history.first_day or day > history.last_day:
        return None

    anchor = _first_known_on_or_after(history, day)

    # On a known day, the known value itself.
    if anchor is not None and anchor.day == day:
        return _value_on_its_day(history, anchor)

    # Before a known value: take back the rows in between.
    if anchor is not None:
        balance = anchor.balance_cents - _sum_changes(history.changes, day, anchor.day)
    # After the last known value: add the rows since.
    else:
        anchor = history.known[-1]
        balance = anchor.balance_cents + _sum_changes(history.changes, anchor.day, day)

    return DailyBalance(
        account_id=history.account_id,
        day=day,
        balance_cents=balance,
        currency=history.currency,
        how=_worked_out_how(anchor),
        signs_proven=anchor.signs_proven,
    )


def month_ends(
    first_day: datetime.date, last_day: datetime.date
) -> list[datetime.date]:
    """List the last day of each month from `first_day` to `last_day`.

    The last month may not be over yet: for it, `last_day` itself is listed.
    Example: 2025-01-15 to 2025-03-10 gives 2025-01-31, 2025-02-28 and
    2025-03-10.

    Args:
        first_day: The first day of the range.
        last_day: The last day of the range.

    Returns:
        The days, oldest first; empty when `last_day` is before `first_day`.
    """
    days = []
    month_start = first_day.replace(day=1)
    while month_start <= last_day:
        # Day 1 plus 31 days is always in the next month.
        next_month = (month_start + datetime.timedelta(days=31)).replace(day=1)
        month_end = next_month - datetime.timedelta(days=1)
        days.append(min(month_end, last_day))
        month_start = next_month
    return days


# --- Brokerage accounts ----------------------------------------------------------


def brokerage_stretches(history: AccountHistory) -> list[Stretch]:
    """Split the change between each two neighbouring known values.

    Args:
        history: A brokerage account's history.

    Returns:
        One stretch per pair of neighbouring known values, oldest first.
    """
    stretches = []
    for start, end in zip(history.known, history.known[1:], strict=False):
        moved = _sum_changes(history.changes, start.day, end.day)
        change = end.balance_cents - start.balance_cents
        stretches.append(Stretch(start, end, moved, change - moved))
    return stretches


def _stretch_value(
    stretch: Stretch, changes: dict[datetime.date, int], day: datetime.date
) -> int:
    """Work out one day inside a stretch.

    value = start + money moved up to the day + market x (days gone / days)

    Example: 10,000.00 on 1 March, 13,000.00 on 31 March, 2,000.00
    received on 11 March. Market movement is 13,000 - 10,000 - 2,000 =
    1,000.00, so 11 March is 10,000.00 + 2,000.00 + 1,000.00 x 10/30 =
    12,333.33.

    Args:
        stretch: The stretch the day lies in.
        changes: Day -> money moved that day.
        day: A day after `stretch.start.day`, up to `stretch.end.day`.

    Returns:
        The value in cents. On the end day the spread divides exactly, so it
        equals the end value to the cent.
    """
    start_day = stretch.start.day
    days_gone = (day - start_day).days
    days_in_stretch = (stretch.end.day - start_day).days
    moved_so_far = _sum_changes(changes, start_day, day)
    market_so_far = money.divide_rounding_half_away(
        stretch.market_movement_cents * days_gone, days_in_stretch
    )
    return stretch.start.balance_cents + moved_so_far + market_so_far


def brokerage_balance_on(
    history: AccountHistory, day: datetime.date
) -> DailyBalance | None:
    """Work out a brokerage account's value at the end of one day.

    Args:
        history: A brokerage account's history.
        day: The day.

    Returns:
        The known value on a known day; an estimate between two known values;
        None before the first or after the last.
    """
    if day < history.first_day or day > history.last_day:
        return None

    for stretch in brokerage_stretches(history):
        if day == stretch.start.day:
            return _value_on_its_day(history, stretch.start)
        if stretch.start.day < day < stretch.end.day:
            # An estimate is only proven when both of its ends are.
            proven = stretch.start.signs_proven and stretch.end.signs_proven
            return DailyBalance(
                account_id=history.account_id,
                day=day,
                balance_cents=_stretch_value(stretch, history.changes, day),
                currency=history.currency,
                how=HOW_ESTIMATED,
                signs_proven=proven,
            )

    # Only the last known day is left (a day inside the range that no stretch
    # starts on or lies inside).
    return _value_on_its_day(history, history.known[-1])


def balance_on(history: AccountHistory, day: datetime.date) -> DailyBalance | None:
    """Work out any account's balance on one day, the right way for its kind.

    Args:
        history: The account's history.
        day: The day.

    Returns:
        The balance, or None when the account has no value that day.
    """
    if history.is_brokerage:
        return brokerage_balance_on(history, day)
    return bank_balance_on(history, day)


# --- Checking saved balances (for the user's report) ---------------------------------


def saved_mismatches(history: AccountHistory) -> list[Mismatch]:
    """List the saved balances that disagree with the one worked back.

    Each saved balance is compared with the NEXT saved balance minus the rows
    in between. They should agree to the cent. A difference usually means a
    missing upload, or a row dated differently from the bank (card rows are
    dated by purchase, the bank counts them when they post).

    Args:
        history: An account's history.

    Returns:
        The disagreements, oldest first. Always empty for a brokerage account,
        whose value also moves with the market.
    """
    if history.is_brokerage:
        return []

    saved = [value for value in history.known if value.how == HOW_SAVED]
    mismatches = []
    for earlier, later in zip(saved, saved[1:], strict=False):
        rows_between = _sum_changes(history.changes, earlier.day, later.day)
        worked_back = later.balance_cents - rows_between
        if worked_back != earlier.balance_cents:
            mismatches.append(
                Mismatch(
                    day=earlier.day,
                    currency=history.currency,
                    saved_cents=earlier.balance_cents,
                    worked_back_cents=worked_back,
                    difference_cents=earlier.balance_cents - worked_back,
                    signs_proven=earlier.signs_proven and later.signs_proven,
                )
            )
    return mismatches
