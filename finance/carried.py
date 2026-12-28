"""Who carried what: what each person paid, whose cost it was, and their income.

How it fits the app: `queries.get_who_carried_what` reads the rows since the starting
day and adds them up for each *set of people* (one person, or several together). This
file has no database. It turns those sums into figures for each person, and checks them.

The three figures of a person:

- **Paid**: the spending that they paid, plus money they sent to somebody else in the
  household, minus money they received from one.
- **Their costs**: their equal part of every cost that is for them.
- **Income**: what the People page calls income.
- **Gifts**: their equal part of every gift for them, which the People page keeps apart
  as well. The figure is shown only when there is a gift.

What several people paid, share or earn together counts in equal parts.

Why costs are added up first and divided once: 100.01 for two people is 50.01 and 50.00.
Dividing each cost by itself would give the odd cent to the same person every time,
about 5.00 in a year of a thousand costs. Added up first, the parts of one set of people
differ by one cent at most.

A typed *estimate* of what somebody spent from an account outside the app
(`outside_estimates.py`) is added to their Paid and to the costs of whom it was for. How
much of a figure is such an estimate is always known, so that the view can say it.

All the money that was spent was paid by somebody, and was a cost for somebody. So Paid
and Their costs, each added up over everybody, both have to equal the spending and
the estimates. If they do not, something is wrong, and `add_up` refuses to give figures.
"""

import datetime
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from finance.people import Household
from finance.splits import split_evenly


class CarriedError(ValueError):
    """The figures do not add up. The message names no amount and no person."""


@dataclass(frozen=True)
class EstimatePart:
    """The part of one typed estimate that counts.

    Attributes:
        person: Who paid it.
        for_people: The set of people it was for.
        cents: Whole cents, zero or more.
    """

    person: str
    for_people: str
    cents: int


@dataclass(frozen=True)
class Sums:
    """What was added up from the rows. All amounts are whole cents of one currency.

    Attributes:
        spending_cents: All spending together.
        cost_by_set: Whom the spending was for: set of people -> cents.
        everybody_by_set: The part of that which was for everybody: who everybody was at
            the time -> cents.
        paid_by_set: Who paid it: set of people -> cents.
        moved: Person -> what they sent to others minus what they received from them.
            Over everybody it is 0.
        income_by_set: Whose income: set of people -> cents.
        gifts: Person -> their part of the gifts.
        estimates: What was typed about accounts outside the app.
    """

    spending_cents: int
    cost_by_set: Mapping[str, int]
    everybody_by_set: Mapping[str, int]
    paid_by_set: Mapping[str, int]
    moved: Mapping[str, int]
    income_by_set: Mapping[str, int]
    gifts: Mapping[str, int] = field(default_factory=dict)
    estimates: Sequence[EstimatePart] = ()


@dataclass(frozen=True)
class PersonLine:
    """The figures of one person, in whole cents.

    Attributes:
        person: The person's id.
        paid_cents: What they paid.
        costs_cents: Their part of the costs.
        income_cents: Their income.
        gift_cents: Their part of the gifts.
        paid_estimate_cents: How much of `paid_cents` is an estimate.
        costs_estimate_cents: How much of `costs_cents` is one.
    """

    person: str
    paid_cents: int
    costs_cents: int
    income_cents: int
    gift_cents: int = 0
    paid_estimate_cents: int = 0
    costs_estimate_cents: int = 0


@dataclass(frozen=True)
class CostLine:
    """Costs that were for the same people.

    Attributes:
        set_id: The people.
        is_everybody: True when they were everybody at the time. The same two people can
            also have been chosen later, when somebody else lived there too.
        cents: What it comes to.
        estimate_cents: How much of it is an estimate.
    """

    set_id: str
    is_everybody: bool
    cents: int
    estimate_cents: int = 0


@dataclass(frozen=True)
class WireWarning:
    """Money sent to somebody's account outside the app, with nothing entered from it.

    Attributes:
        sender: Who sent it.
        receiver: Who got it. Their Paid is lower by this amount.
        cents: How much, over all such wires between the two.
    """

    sender: str
    receiver: str
    cents: int


@dataclass(frozen=True)
class FilesEnd:
    """A brokerage account with marked deposits whose files end early.

    How early is `queries.FILES_END_EARLY_DAYS`.

    Attributes:
        account_name: The account.
        last_day: The last day its files cover.
    """

    account_name: str
    last_day: datetime.date


@dataclass(frozen=True)
class Outside:
    """What the view has to say about money outside the bank accounts.

    Attributes:
        warnings: See `WireWarning`.
        has_wire: Whether any money was sent to an account outside the app.
        waiting: How many amounts may be half of a transfer and count nowhere until
            somebody decides.
        files_end: See `FilesEnd`.
        overlaps: Pairs of names: the account of an estimate, and an account of the
            app that may count the same spending.
    """

    warnings: tuple[WireWarning, ...] = ()
    has_wire: bool = False
    waiting: int = 0
    files_end: tuple[FilesEnd, ...] = ()
    overlaps: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Carried:
    """Everything that the view shows.

    Attributes:
        first_day: The starting day.
        currency: The currency of all amounts.
        lines: One line for each person, in their order.
        costs: Whom the costs were for, without those of 0. Everybody comes first, then
            the others in their order.
        everybody_now: The set that means "everybody" today.
        has_joint_costs: Whether several people paid something together.
        costs_left_out: Costs without an exchange rate.
        others_left_out: Income and money sent without one.
        deposits: Money that came into a brokerage account and is not explained.
        wires: Money that left one and is not explained.
        outside: Everything else about money outside the bank accounts.
    """

    first_day: datetime.date
    currency: str
    lines: tuple[PersonLine, ...]
    costs: tuple[CostLine, ...]
    everybody_now: str
    has_joint_costs: bool
    costs_left_out: int
    others_left_out: int
    deposits: int
    wires: int
    outside: Outside = Outside()

    @property
    def has_gifts(self) -> bool:
        """Say whether anybody got a gift."""
        return any(line.gift_cents for line in self.lines)


def shares(cents_by_set: Mapping[str, int], household: Household) -> dict[str, int]:
    """Divide what sets of people have together into parts for each person.

    Args:
        cents_by_set: Set of people -> whole cents, which may be below zero.
        household: The people, and who is in each set.

    Returns:
        Every person -> their cents. Together exactly what was given.
    """
    found = dict.fromkeys(household.person_ids, 0)
    for set_id, cents in cents_by_set.items():
        # In the order that never changes, so an odd cent never moves to somebody else.
        members = household.members_in_fixed_order(set_id)
        parts = split_evenly(cents, len(members))
        for person, part in zip(members, parts, strict=True):
            found[person] += part
    return found


def _with(sums: Mapping[str, int], more: Mapping[str, int]) -> dict[str, int]:
    """Add two sets of sums together, key by key."""
    return {key: sums.get(key, 0) + more.get(key, 0) for key in [*sums, *more]}


def _estimates_by(estimates: Sequence[EstimatePart], attribute: str) -> dict[str, int]:
    """Add estimates up by who paid them, or by whom they were for."""
    found: dict[str, int] = {}
    for one in estimates:
        key = getattr(one, attribute)
        found[key] = found.get(key, 0) + one.cents
    return found


def add_up(sums: Sums, household: Household) -> tuple[PersonLine, ...]:
    """Work out the figures of every person.

    Args:
        sums: What was added up from the rows.
        household: The people.

    Returns:
        One line for each person, in their order.

    Raises:
        CarriedError: If Paid or Their costs do not add up to the spending.
    """
    estimated = _estimates_by(sums.estimates, "person")
    paid = shares(sums.paid_by_set, household)
    for more in (sums.moved, estimated):
        for person, cents in more.items():
            paid[person] += cents

    # What an estimate adds to somebody's costs is the difference it makes. So the
    # costs of the same people are still divided once, estimate and all.
    estimated_costs = _estimates_by(sums.estimates, "for_people")
    costs = shares(_with(sums.cost_by_set, estimated_costs), household)
    without_estimates = shares(sums.cost_by_set, household)

    all_cents = sums.spending_cents + sum(estimated.values())
    if not sum(paid.values()) == sum(costs.values()) == all_cents:
        raise CarriedError("Paid and costs do not add up to the spending.")

    income = shares(sums.income_by_set, household)
    return tuple(
        PersonLine(
            person,
            paid[person],
            costs[person],
            income[person],
            gift_cents=sums.gifts.get(person, 0),
            paid_estimate_cents=estimated.get(person, 0),
            costs_estimate_cents=costs[person] - without_estimates[person],
        )
        for person in household.person_ids
    )


def in_order(
    sums: Sums, household: Household, everybody_now: str = ""
) -> tuple[CostLine, ...]:
    """Put whom the costs were for in the order in which it is said.

    Args:
        sums: What was added up from the rows.
        household: The people, for their order.
        everybody_now: The set that means "everybody" today. An estimate for these
            people is one for everybody.

    Returns:
        Everybody first, then the rest; those whose costs add up to 0 are left out.
    """
    others = {
        set_id: cents - sums.everybody_by_set.get(set_id, 0)
        for set_id, cents in sums.cost_by_set.items()
    }
    estimated = _estimates_by(sums.estimates, "for_people")
    estimated_everybody = {
        set_id: cents for set_id, cents in estimated.items() if set_id == everybody_now
    }
    estimated_others = {
        set_id: cents for set_id, cents in estimated.items() if set_id != everybody_now
    }
    for_everybody = [
        CostLine(set_id, True, cents, estimated_everybody.get(set_id, 0))
        for set_id, cents in _with(sums.everybody_by_set, estimated_everybody).items()
    ]
    chosen = [
        CostLine(set_id, False, cents, estimated_others.get(set_id, 0))
        for set_id, cents in _with(others, estimated_others).items()
    ]
    found = [
        line for line in [*for_everybody, *chosen] if line.cents or line.estimate_cents
    ]
    return tuple(
        sorted(
            found,
            key=lambda one: (not one.is_everybody, household.place_of(one.set_id)),
        )
    )
