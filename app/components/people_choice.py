"""Choosing one or more people, for an account, a stay or a flight.

How it fits the app: with two people a drop-down menu holds every possible answer
("Ana", "Ben", both). From three people on that menu would grow too long, so there is a
tick box per person instead. Both stand under the id the page gives, and
`chosen_people` turns either answer into people. So a callback need not know which of
the two was shown.

Somebody who lives alone is not asked. The menu is still on the page, because a callback
can only read what is there, but it is out of sight and empty. Python fills in the only
person when it saves (`people.people_or_only_one`). So a page that was open while
somebody was added cannot save something for the wrong person.

A word a beginner needs: the menu's value is the id of a *set of people* (see
`finance/people.py`), and the boxes' value is a list with the ids of single people. A
set of some of them may not exist yet. It is stored together with the account, stay or
flight that is saved for it.
"""

import dataclasses
from collections.abc import Collection, Sequence

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import window_buttons
from finance.people import Household, can_compare_people, can_tick_people

# Bootstrap's class for "not shown at all".
HIDDEN_CLASS = "d-none"


def look_for(household: Household, look: str = "") -> str:
    """Give the CSS classes of the part of a form that asks who it was.

    Args:
        household: The people.
        look: The classes it has when there is somebody to choose from.

    Returns:
        The same classes, or the one that hides it for one person.
    """
    return look if can_compare_people(household) else HIDDEN_CLASS


def build(
    choice_id: str,
    household: Household,
    menu_options: list[dict],
    start_with: Collection[str],
    placeholder: str = "",
    is_in_a_row: bool = False,
) -> dbc.Select | dbc.Checklist:
    """Build the menu, or the tick boxes from three people on.

    Args:
        choice_id: The id under which callbacks find the answer.
        household: The people.
        menu_options: The menu's choices, because each form words them in its own way.
            Their values are ids of sets.
        start_with: The ids of the people who are chosen at the start; may be empty.
        placeholder: What the menu says while nothing is chosen.
        is_in_a_row: True puts the boxes beside each other.

    Returns:
        The control; for one person out of sight and with nothing chosen.
    """
    if not can_compare_people(household):
        return dbc.Select(id=choice_id, options=menu_options, className=HIDDEN_CLASS)
    if not can_tick_people(household):
        settings = {"placeholder": placeholder} if placeholder else {}
        if start_with:
            settings["value"] = household.set_of(start_with)
        return dbc.Select(id=choice_id, options=menu_options, **settings)
    return dbc.Checklist(
        id=choice_id,
        options=[
            {"label": person.name, "value": person.person_id}
            for person in household.people
        ],
        value=[one for one in household.person_ids if one in start_with],
        inline=is_in_a_row,
        className=theme.PEOPLE_BOXES_CLASS,
    )


def chosen_people(household: Household, value: str | Sequence[str] | None) -> list[str]:
    """Turn the answer of the menu or of the boxes into people.

    Args:
        household: The people.
        value: The id of a set from the menu, a list of people from the boxes, or None.

    Returns:
        The ids of single people; empty when nobody is chosen. An id that nobody has is
        passed on, so that saving it is refused.
    """
    if not value:
        return []
    if isinstance(value, str):
        return list(household.members.get(value, [value]))
    return list(value)


@dataclasses.dataclass(frozen=True)
class RowBoxes:
    """The tick boxes below a table, for the people of the selected row.

    Attributes:
        name: The first part of every id, such as "stay-people".
        title: What stands above the boxes.
    """

    name: str
    title: str

    @property
    def area_id(self) -> str:
        """The place on the page that holds the boxes, empty when no row is selected."""
        return f"{self.name}-area"

    @property
    def row_id(self) -> str:
        """The hidden box with the id of the stay or flight."""
        return f"{self.name}-row"

    @property
    def choice_id(self) -> str:
        """The boxes."""
        return f"{self.name}-choice"

    @property
    def save_id(self) -> str:
        """The button "Save people"."""
        return f"{self.name}-save"

    def area(self, household: Household) -> list[html.Div]:
        """Build the empty place, or nothing when people are chosen in the table."""
        if not can_tick_people(household):
            return []
        return [html.Div(id=self.area_id)]

    def build(
        self, household: Household, row_id: int, person_ids: Collection[str]
    ) -> list:
        """Build the boxes for one row.

        Args:
            household: The people.
            row_id: The id of the stay or flight. It travels in a hidden box, so Save
                always changes the row whose people are shown.
            person_ids: Who is stored for it.

        Returns:
            The title, the boxes and the button.
        """
        boxes = build(self.choice_id, household, [], person_ids, is_in_a_row=True)
        save = window_buttons.quiet_button("Save people", self.save_id)
        return [
            dbc.Input(id=self.row_id, type="hidden", value=str(row_id)),
            html.Div(self.title, className=f"{theme.CHOICE_TITLE_CLASS} mt-3"),
            html.Div([boxes, save], className=theme.PEOPLE_ROW_CLASS),
        ]
