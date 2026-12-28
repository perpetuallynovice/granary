"""The part a person selected: what the label says, and which transactions it opens.

How it fits the app: selecting happens in the browser (`app/assets/visuals.js`), so it
is instant. The browser tells Python only which part it was and in which place. Python
then writes the label at the bottom of the window and the address behind "See
transactions". The address always uses the dates, person and refund choice of the chart
that was clicked, so the list adds up to exactly the figure that was clicked.

A *part* is a `ChartTarget` ("spending in the group Food", for example), which opens a
list of transactions, or a `BalancePart` (an account or a person on Account Totals),
which opens nothing: a balance is not made of the rows of one period.
"""

import dataclasses
import datetime

from app.components import drill_down
from app.visuals.visual import PlaceSettings, Visual
from finance import queries
from finance.account_totals import BalancePart
from finance.people import Household, can_compare_people
from finance.queries import TARGET_INCOME, ChartTarget


@dataclasses.dataclass(frozen=True)
class Selection:
    """What is selected.

    Attributes:
        place: The key of the place where it was clicked.
        part: What was clicked there.
    """

    place: str
    part: ChartTarget | BalancePart

    @classmethod
    def from_store(cls, data: object, household: Household) -> Selection | None:
        """Read what the browser sent.

        Args:
            data: What the browser sent; it may be anything.
            household: The people; a part of somebody it does not know is refused.

        Returns:
            The selection, or None for anything that is not one.
        """
        if not isinstance(data, dict) or not isinstance(data.get("place"), str):
            return None
        point = data.get("part")
        part = drill_down.known_target(point, household)
        part = part or BalancePart.from_point(point, household)
        return None if part is None else cls(data["place"], part)


def _place_words(part: ChartTarget, place_name: str | None) -> str:
    """Name a city, or a country with "(country)" behind it."""
    if place_name is None:
        return drill_down.PLACE_GONE_TEXT
    if part.level == queries.LEVEL_COUNTRY:
        return place_name + drill_down.COUNTRY_SUFFIX
    return place_name


def words(
    part: ChartTarget | BalancePart, household: Household, name: str | None = None
) -> str | None:
    """Name a part for the label.

    Args:
        part: The selected part.
        household: The people, for their names.
        name: For a bubble of the Map, the place's name now; for an account, the
            account's name now. None when there is no such thing any more.

    Returns:
        For example `Food`, `Spending, March 2026`, `Ana, Salary, March 2026` or
        `K Brokerage`. None for an account that is gone: there is nothing to say.
    """
    if isinstance(part, BalancePart):
        return household.name_of(part.person) if part.account_id is None else name
    place_name = name
    if part.place_id is not None:
        return _place_words(part, place_name)
    pieces = []
    # Somebody who lives alone is not named: every part is theirs.
    names_people = can_compare_people(household)
    if part.counted_person is not None and names_people:
        pieces.append(f"Paid by {household.name_of(part.counted_person)}")
    elif part.category or part.category_group:
        pieces.append(drill_down.shown_category(part.category or part.category_group))
    elif part.source or (part.person and names_people):
        if part.person and names_people:
            pieces.append(household.name_of(part.person))
        pieces += [drill_down.shown_category(part.source)] if part.source else []
    else:
        pieces.append("Income" if part.kind == TARGET_INCOME else "Spending")
    if part.month is not None:
        pieces.append(drill_down.month_text(part.month))
    return ", ".join(pieces)


def address(
    part: ChartTarget | BalancePart,
    visual: Visual,
    settings: PlaceSettings,
    refunds: str,
    today: datetime.date,
) -> str | None:
    """Write the address of the transactions behind a part.

    Args:
        part: The selected part.
        visual: The visual it belongs to.
        settings: The settings of its place now.
        refunds: The page's refund choice.
        today: Today's date.

    Returns:
        The address of the narrowed Transactions page, or None for a balance.
    """
    if isinstance(part, BalancePart):
        return None
    return drill_down.rows_address(part, settings.filters(visual, today, refunds))
