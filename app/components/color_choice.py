"""One row of round colors to choose from, used for people and for category groups.

How it fits the app: a person's color is chosen on Settings and a group's on Categories.
Both show the same thing: a dot, the color's name in words, and who has it now.

A word a beginner needs: *radio buttons* are a group of choices of which one is on. The
browser already knows how to use them with the keyboard (Tab to the group, arrow keys to
change), and a screen reader reads their labels. So the row is made of real radio
buttons, and `fern.css` only hides their little circles and draws the dots instead.
"""

import dataclasses
from collections.abc import Sequence

import dash_bootstrap_components as dbc
from dash import html

from app import theme


@dataclasses.dataclass(frozen=True)
class ColorOption:
    """One color to choose.

    Attributes:
        value: What a callback gets when it is chosen.
        name: Its name in words.
        color: The color itself, from `app/theme.py`.
        used_by: Who has it now, or any other short word under the name.
    """

    value: str | int
    name: str
    color: str
    used_by: str = ""


def _label(option: ColorOption) -> list:
    """Build what stands at one choice: the dot, the name, and who has it."""
    parts = [
        html.Span(
            className=theme.COLOR_DOT_CLASS, style={"backgroundColor": option.color}
        ),
        html.Span(option.name),
    ]
    if option.used_by:
        parts.append(html.Span(option.used_by, className=theme.COLOR_USER_CLASS))
    return parts


def build(
    choice_id: str,
    title: str,
    options: Sequence[ColorOption],
    chosen: str | int | None,
) -> html.Div:
    """Build the row of colors.

    Args:
        choice_id: The id under which callbacks find the chosen value.
        title: The words above the row. A screen reader says them too.
        options: The colors, in the order to show them.
        chosen: The value that is on at the start, or None for none.

    Returns:
        The title and the row.
    """
    row = dbc.RadioItems(
        id=choice_id,
        # One name makes them one group: Tab then goes to the chosen color.
        name=choice_id,
        options=[{"label": _label(one), "value": one.value} for one in options],
        value=chosen,
        inputClassName="btn-check",
        labelClassName=theme.COLOR_LABEL_CLASS,
    )
    return html.Div(
        [
            html.Div(title, className=theme.CHOICE_TITLE_CLASS),
            html.Div(
                row,
                className=theme.COLOR_CHOICE_CLASS,
                role="group",
                **{"aria-label": title},
            ),
        ]
    )
