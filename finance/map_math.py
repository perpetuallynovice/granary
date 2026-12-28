"""Small pure calculations for the Map: days at a place, weekly averages, shares.

These functions take plain Python values (dates, whole cents, text) and give
plain values back. They never read the database and never import
`finance.queries`; `queries.py` imports this module instead. Keeping them
apart means they can be tested with a few lines of invented data.

Concepts for a beginner:
    * A "stay" is a period when a person was at a place. A stay with no end
      date is "open": the person is still there.
    * A Python `set` holds each value once, so adding the same date twice
      leaves one copy. We use that to count a day only once even when two
      stays (or two people) cover it.
    * Money is whole cents (integers). Nothing here uses floats.
"""

import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from finance.money import divide_rounding_half_away
from finance.people import Household
from finance.splits import split_evenly

# The person filter value that means "everybody together". It lives here
# (not in queries.py) so this module never has to import queries.
EVERYONE = "everyone"

# The two ways the Map can group places into bubbles.
LEVEL_CITY = "city"
LEVEL_COUNTRY = "country"

DAYS_PER_WEEK = 7


@dataclass(frozen=True)
class StayPeriod:
    """One stay, reduced to the three facts the day count needs.

    Attributes:
        person: The id of the set of people it is for.
        start_date: First day of the stay (counts).
        end_date: Last day of the stay (counts), or None for an open stay.
    """

    person: str
    start_date: datetime.date
    end_date: datetime.date | None = None


def _stay_belongs_to_person(
    stay_person: str, person: str, household: Household
) -> bool:
    """Say whether a stay counts when the Map is filtered to `person`.

    Args:
        stay_person: The id of the set of people the stay is for.
        person: The filter: `EVERYONE` or a person's id.
        household: Who is in which set.

    Returns:
        True when the stay counts. A stay of several people counts for each of them.
    """
    if person == EVERYONE:
        return True
    return person in household.members_of(stay_person)


def days_at_place(
    stays: Iterable[StayPeriod],
    start: datetime.date,
    end: datetime.date,
    person: str,
    today: datetime.date,
    household: Household,
) -> set[datetime.date]:
    """Collect the dates covered by a group of stays, inside a date range.

    First and last days both count. An open stay runs to `today` or to
    `end`, whichever is earlier, and gives nothing if it starts after today.
    The result is a set, so a date covered twice is counted once.

    Args:
        stays: The stays to add up (for one place, or a rolled-up group).
        start: First day of the selected range.
        end: Last day of the selected range.
        person: `EVERYONE` or a person's id.
        today: Today's date, passed in so tests can fix it.
        household: Who is in which set.

    Returns:
        The set of counted dates.
    """
    counted_dates: set[datetime.date] = set()
    for stay in stays:
        if not _stay_belongs_to_person(stay.person, person, household):
            continue

        # An open stay lasts until today, but never past the range's end.
        stay_end = stay.end_date if stay.end_date is not None else min(today, end)
        first_day = max(stay.start_date, start)
        last_day = min(stay_end, end)

        # Walk one day at a time so every date lands in the set.
        day = first_day
        while day <= last_day:
            counted_dates.add(day)
            day += datetime.timedelta(days=1)
    return counted_dates


def weekly_average_cents(spend_cents: int, days: int) -> int | None:
    """Turn a total spend into an average per week, in whole cents.

    Multiplying by 7 BEFORE dividing keeps the answer exact until the one
    rounding step. A half cent rounds away from zero, so a negative spend
    stays negative.

    Args:
        spend_cents: Total spend in cents.
        days: Days counted at the place.

    Returns:
        The weekly average in cents, or None when there are no days.
    """
    if days <= 0:
        return None
    return divide_rounding_half_away(spend_cents * DAYS_PER_WEEK, days)


def person_share_cents(
    whole_cost_cents: int | None, travelers: str, person: str, household: Household
) -> int | None:
    """Work out the part of a flight's cost to show for the chosen person.

    A flight of several people is split with `split_evenly`, so the shares add up
    exactly. Extra cents go by the people's ids, which never change. So changing the
    order on screen moves nobody's cent.

    Args:
        whole_cost_cents: The flight's whole cost, or None if unknown.
        travelers: The id of the set of people who flew.
        person: The filter: `EVERYONE` or a person's id.
        household: Who is in which set.

    Returns:
        The amount to show, or None to hide it (cost unknown, or the chosen
        person was not on the flight).
    """
    if whole_cost_cents is None:
        return None
    if person == EVERYONE:
        return whole_cost_cents
    members = household.members_in_fixed_order(travelers)
    if person not in members:
        return None

    # The first share is the first person's, and so on. One person has it all.
    shares = split_evenly(whole_cost_cents, len(members))
    return shares[members.index(person)]
