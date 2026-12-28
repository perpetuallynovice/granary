"""Join and order the streams of the Sankey "From income to spending".

A *Sankey* chart is streams as wide as their amounts, flowing from income on the left,
through the household, to spending on the right. This module decides WHICH streams
there are, in what order, and which small ones are joined into "Everything else".
It draws nothing and reads nothing: `queries.get_money_streams` adds the rows up and
hands the sums in, and `app/visuals/money_flow.py` draws the answer.

The one promise: **both sides add up to the same whole cents**, closed and open.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import TYPE_CHECKING

from finance.people import Household

# Only for the type hints: importing `queries` for real would go in a circle, because
# `queries` imports this module.
if TYPE_CHECKING:
    from finance.queries import ChartTarget

SIDE_IN = "in"
SIDE_OUT = "out"

KIND_INCOME = "income"
KIND_SPENDING = "spending"
KIND_REFUNDS = "refunds_above_spending"
KIND_FROM_SAVINGS = "from_savings"
KIND_KEPT = "kept"
KIND_EVERYTHING_ELSE = "everything_else"

REFUNDS_NAME = "Refunds above spending"
FROM_SAVINGS_NAME = "From savings"
KEPT_NAME = "Kept"
EVERYTHING_ELSE_NAME = "Everything else"

# The most streams a side shows before the smallest are joined. "Everything else"
# counts; Kept, From savings and Refunds above spending do not.
MAX_OUTGOING = 12
MAX_INCOMING = 6


@dataclasses.dataclass(frozen=True)
class Stream:
    """One stream of the chart.

    Attributes:
        side: `in` (left of the household) or `out` (right of it).
        kind: One of the `KIND_...` names.
        name: What to call it. A person's stream is named by the person's code; the
            screen writes the name.
        cents: Whole cents, above zero once the stream is in a `Streams`.
        person: For income, whose it is; else None.
        category_group: For spending, the group it belongs to; else None.
        target: What a click opens, or None for a stream that cannot be clicked.
        holds: The streams joined in this one ("Everything else"); else empty.
    """

    side: str
    kind: str
    name: str
    cents: int
    person: str | None = None
    category_group: str | None = None
    target: ChartTarget | None = None
    holds: tuple[Stream, ...] = ()


@dataclasses.dataclass(frozen=True)
class Streams:
    """Everything the Sankey shows.

    Attributes:
        currency: The currency of every amount.
        incoming: The left side as first shown (small ones joined).
        outgoing: The right side as first shown.
        all_incoming: The left side with "Everything else" opened.
        all_outgoing: The right side with "Everything else" opened.
        total_cents: What each of the four lists adds up to.
        is_only_income: True when nothing but income flows in, so the middle may say
            "Total income".
        rows_left_out: Rows with no exchange rate, in no stream.
    """

    currency: str
    incoming: tuple[Stream, ...]
    outgoing: tuple[Stream, ...]
    all_incoming: tuple[Stream, ...]
    all_outgoing: tuple[Stream, ...]
    total_cents: int
    is_only_income: bool
    rows_left_out: int


def _order_incoming(income: Sequence[Stream], household: Household) -> list[Stream]:
    """Put income in order: by person, each person's largest source first.

    The people come in their order, then what they share.
    """
    return sorted(
        income,
        key=lambda one: (household.place_of(one.person), -one.cents, one.name),
    )


def _order_outgoing(spending: Sequence[Stream]) -> list[Stream]:
    """Put spending in order: the largest group first, then within each group."""
    group_cents: dict[str | None, int] = {}
    for one in spending:
        group_cents[one.category_group] = (
            group_cents.get(one.category_group, 0) + one.cents
        )
    return sorted(
        spending,
        key=lambda one: (
            -group_cents[one.category_group],
            str(one.category_group),
            -one.cents,
            one.name,
        ),
    )


def _join_smallest(streams: list[Stream], most: int, side: str) -> list[Stream]:
    """Join the smallest streams into "Everything else" when there are too many.

    Args:
        streams: One side, already in order.
        most: The most streams to show, "Everything else" among them.
        side: The side they are on.

    Returns:
        The largest `most - 1` in their old order, then "Everything else" holding the
        rest; or all of them when they already fit.
    """
    if len(streams) <= most:
        return list(streams)
    by_size = sorted(streams, key=lambda one: (-one.cents, one.name))
    # `id` picks out the very objects, so two streams of equal name and size stay two.
    kept_ids = {id(one) for one in by_size[: most - 1]}
    kept = [one for one in streams if id(one) in kept_ids]
    rest = tuple(one for one in streams if id(one) not in kept_ids)
    joined = Stream(
        side,
        KIND_EVERYTHING_ELSE,
        EVERYTHING_ELSE_NAME,
        sum(one.cents for one in rest),
        holds=rest,
    )
    return [*kept, joined]


def _extra(side: str, kind: str, name: str, cents: int) -> list[Stream]:
    """Make one of the streams that nothing can be clicked on, if it has an amount."""
    return [Stream(side, kind, name, cents)] if cents > 0 else []


def make_streams(
    income: Sequence[Stream],
    spending: Sequence[Stream],
    rows_left_out: int,
    currency: str,
    household: Household,
) -> Streams:
    """Order and join the streams, and add what makes both sides equal.

    Args:
        income: One stream per person, or per person and source, with its total.
        spending: One stream per category or group. A total below zero means refunds
            were larger than purchases.
        rows_left_out: Rows that had no exchange rate.
        currency: The currency of the amounts.
        household: Gives the order of the people.

    Returns:
        The four lists, which all add up to `total_cents`.
    """
    shown_income = _order_incoming([one for one in income if one.cents > 0], household)
    shown_spending = _order_outgoing([one for one in spending if one.cents > 0])

    # A category refunded more than it was spent on puts money BACK into the
    # household, so it comes in on the left.
    refunds_cents = -sum(one.cents for one in spending if one.cents < 0)
    income_cents = sum(one.cents for one in shown_income)
    kept_cents = income_cents + refunds_cents - sum(one.cents for one in shown_spending)
    # What is left over is Kept; what is missing came out of savings.
    extra_in = _extra(SIDE_IN, KIND_REFUNDS, REFUNDS_NAME, refunds_cents) + _extra(
        SIDE_IN, KIND_FROM_SAVINGS, FROM_SAVINGS_NAME, -kept_cents
    )
    extra_out = _extra(SIDE_OUT, KIND_KEPT, KEPT_NAME, kept_cents)

    closed_in = _join_smallest(shown_income, MAX_INCOMING, SIDE_IN)
    closed_out = _join_smallest(shown_spending, MAX_OUTGOING, SIDE_OUT)
    return Streams(
        currency=currency,
        incoming=tuple(closed_in + extra_in),
        outgoing=tuple(closed_out + extra_out),
        all_incoming=tuple(shown_income + extra_in),
        all_outgoing=tuple(shown_spending + extra_out),
        total_cents=income_cents + sum(one.cents for one in extra_in),
        is_only_income=not extra_in,
        rows_left_out=rows_left_out,
    )
