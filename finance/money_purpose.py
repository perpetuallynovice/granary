"""What the money in a brokerage account is for: current use, or savings.

How it fits the app: the user divides each account that is not long-term in one of two
ways, and the Investments page adds the parts up. This module is the math of that
division. It reads no database; `finance/account_splits.py` stores the choices.

The two ways:

- *Mark each holding*: every fund is marked as current use or as short-term savings. The
  parts then move as the holdings do.
- *One percentage*: a whole number from 0 to 100 is savings, the rest is current use,
  whatever the account holds.

Words used here:

- A *holding* is known by its symbol, or by its name when it has none. The same symbol
  twice in one account is one holding.
- *Cash not listed* is the balance minus all holdings: money the service counts in the
  balance but does not list. It can have a mark too.
- A holding worth $0.00 is in no part, and its mark ends for good. If it is worth
  something again later, it is a new holding and starts without a mark.

The parts always add up to the balance, to the cent.
"""

import datetime
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from finance.splits import allocate_proportionally

# How an account is divided. These words are stored (`schema.sql`).
METHOD_HOLDINGS = "holdings"
METHOD_PERCENTAGE = "percentage"

# What a holding is marked as. Stored too.
CURRENT_USE = "current_use"
SAVINGS = "savings"
PURPOSES = (CURRENT_USE, SAVINGS)

# What a holding is known by. Stored too.
KIND_SYMBOL = "symbol"
KIND_NAME = "name"
KIND_CASH = "cash"

# A holding's key: the kind, and the symbol or name.
HoldingKey = tuple[str, str]
CASH_KEY: HoldingKey = (KIND_CASH, "")

# The name of the money that is in no listed holding, on the page and in the window.
CASH_NOT_LISTED = "Cash not listed"
# The name of a holding that came with neither a symbol nor a name.
NAMELESS = "Unnamed holding"

WHOLE = 100


@dataclass(frozen=True)
class Holding:
    """One holding on one day, with the same symbol added together.

    Attributes:
        key: What it is known by.
        name: Its name for the screen (its symbol when the name is empty).
        symbol: Its symbol, or "".
        value_cents: What it was worth.
        shares_hundred_millionths: Shares times 100,000,000.
        cost_cents: What was paid for it, or None when that is not known.
    """

    key: HoldingKey
    name: str
    symbol: str
    value_cents: int
    shares_hundred_millionths: int = 0
    cost_cents: int | None = None

    @property
    def gain_cents(self) -> int | None:
        """The gain since it was bought; None without a cost or worth nothing."""
        if self.cost_cents is None or self.value_cents == 0:
            return None
        return self.value_cents - self.cost_cents


@dataclass(frozen=True)
class Mark:
    """A stored mark on a holding.

    Attributes:
        purpose: `CURRENT_USE` or `SAVINGS`.
        after_holding_id: The newest stored holding row when the mark was saved. Only
            rows after it can end the mark. Row numbers are compared, not times, so a
            changed clock cannot confuse them.
    """

    purpose: str
    after_holding_id: int = 0


@dataclass(frozen=True)
class Parts:
    """How one account's balance is divided. The five amounts add up to it.

    Attributes:
        current_use: Money that counts as available cash.
        savings: Short-term savings.
        long_term: Money meant for later: the whole account, or 0.
        not_marked: Holdings without a mark. Below zero when the holdings are worth
            more than the balance and nothing else can take the difference.
        not_divided: The whole account when it is not divided, or 0.
        signs_proven: False when the balance must carry the star.
        is_typed: True when the balance was typed, so it is drawn as an estimate.
        as_of: The day of the balance.
    """

    current_use: int = 0
    savings: int = 0
    long_term: int = 0
    not_marked: int = 0
    not_divided: int = 0
    signs_proven: bool = True
    is_typed: bool = False
    as_of: datetime.date | None = None

    @property
    def total(self) -> int:
        """The whole balance."""
        return (
            self.current_use
            + self.savings
            + self.long_term
            + self.not_marked
            + self.not_divided
        )


def holding_key(symbol: str, name: str) -> HoldingKey:
    """Say what a holding is known by: its symbol, or its name when it has none."""
    if symbol.strip():
        return KIND_SYMBOL, symbol.strip()
    return KIND_NAME, name.strip() or NAMELESS


def _joined_cost(costs: Sequence[int | None]) -> int | None:
    """Add up what was paid. A missing or zero cost makes the sum unknown."""
    if not all(costs):
        return None
    return sum(costs)


def join_holdings(holdings: Iterable[Holding]) -> list[Holding]:
    """Make one holding of those with the same key.

    Args:
        holdings: The holdings of one account on one day, as a service listed them.

    Returns:
        One per key, in the order they first appear, with values and shares added.
    """
    same: dict[HoldingKey, list[Holding]] = {}
    for holding in holdings:
        same.setdefault(holding.key, []).append(holding)
    return [
        Holding(
            key=key,
            name=group[0].name,
            symbol=group[0].symbol,
            value_cents=sum(one.value_cents for one in group),
            shares_hundred_millionths=sum(
                one.shares_hundred_millionths for one in group
            ),
            cost_cents=_joined_cost([one.cost_cents for one in group]),
        )
        for key, group in same.items()
    ]


def worth_something(holdings: Iterable[Holding]) -> list[Holding]:
    """Leave out the holdings worth $0.00. Only these can be marked or counted."""
    return [holding for holding in holdings if holding.value_cents != 0]


def cash_not_listed(balance_cents: int, holdings: Iterable[Holding]) -> int:
    """Give the part of a balance that is in no listed holding (can be below zero)."""
    return balance_cents - sum(holding.value_cents for holding in holdings)


def divide_by_percent(balance_cents: int, savings_percent: int) -> tuple[int, int]:
    """Divide a balance by one percentage.

    Args:
        balance_cents: The balance, zero or more.
        savings_percent: 0 to 100.

    Returns:
        Savings and current use, whole cents that add up to the balance.
    """
    weights = [savings_percent, WHOLE - savings_percent]
    savings, current_use = allocate_proportionally(balance_cents, weights)
    return savings, current_use


def divide_by_marks(
    balance_cents: int,
    holdings: Iterable[Holding],
    marks: Mapping[HoldingKey, str],
) -> Parts:
    """Divide a balance by the marks on its holdings.

    Args:
        balance_cents: The balance.
        holdings: The holdings of the same moment, joined by key.
        marks: What each holding is marked as; only marks that still count. A key that
            is not in it has no mark.

    Returns:
        The parts. They add up to the balance.
    """
    holdings = list(holdings)
    sums = {CURRENT_USE: 0, SAVINGS: 0, None: 0}
    for holding in holdings:
        sums[marks.get(holding.key)] += holding.value_cents

    cash = cash_not_listed(balance_cents, holdings)
    # Holdings worth more than the balance: the difference lowers "not marked", so that
    # it never makes a marked part look smaller than its holdings.
    sums[marks.get(CASH_KEY) if cash > 0 else None] += cash
    return Parts(
        current_use=sums[CURRENT_USE], savings=sums[SAVINGS], not_marked=sums[None]
    )


def ended_marks(
    marks: Mapping[HoldingKey, Mark], zero_rows: Iterable[tuple[HoldingKey, int]]
) -> set[HoldingKey]:
    """Find the marks that no longer count, because the holding was worth $0.00.

    A holding that was sold is no longer listed at all, so its mark stays. "Cash not
    listed" is not a holding, so its mark never ends.

    Args:
        marks: The stored marks.
        zero_rows: For each time a sync listed a holding at $0.00: its key and the
            number of the stored row.

    Returns:
        The keys of the marks that ended.
    """
    return {
        key
        for key, holding_id in zero_rows
        if key in marks and key != CASH_KEY and holding_id > marks[key].after_holding_id
    }
