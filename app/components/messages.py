"""Small message boxes (alerts) and wording helpers shared by the pages.

Key idea for a beginner: a Dash *callback* returns components to show. A
page shows the result of an action (saved, refused, nothing selected) as a
coloured box. The colour names come from `app/theme.py`, so this file never
names a real colour.
"""

import datetime
from collections.abc import Sequence

import dash
import dash_bootstrap_components as dbc
from dash import html

from app import theme


def count_text(count: int, singular: str, plural: str) -> str:
    """Write a count with the right noun.

    Args:
        count: The number.
        singular: The noun for exactly one.
        plural: The noun for any other number.

    Returns:
        For example `1 row` or `5 rows`.
    """
    noun = singular if count == 1 else plural
    return f"{count} {noun}"


def date_text(day: datetime.date, today: datetime.date) -> str:
    """Write a date as `Dec 13`, adding the year when it is not this year."""
    text = f"{day:%b} {day.day}"
    return text if day.year == today.year else f"{text}, {day.year}"


def success_alert(text: str) -> dbc.Alert:
    """Make a dismissable success message.

    Args:
        text: What happened. It must not contain bank descriptions or amounts.

    Returns:
        The alert component.
    """
    return dbc.Alert(text, color=theme.SUCCESS_COLOR, dismissable=True)


def warning_alert(text: str) -> dbc.Alert:
    """Make a dismissable warning message.

    Args:
        text: What to tell the user.

    Returns:
        The alert component.
    """
    return dbc.Alert(text, color=theme.WARNING_COLOR, dismissable=True)


def error_alert(text: str) -> dbc.Alert:
    """Make a dismissable error message.

    Args:
        text: What went wrong, in plain English.

    Returns:
        The alert component.
    """
    return dbc.Alert(text, color=theme.ERROR_COLOR, dismissable=True)


def problem_list_alert(problems: list[str]) -> dbc.Alert | None:
    """Make one error message that lists several problems.

    Args:
        problems: Plain-English problems, none containing bank descriptions.

    Returns:
        The alert, or None when there are no problems (so it shows nothing).
    """
    if not problems:
        return None
    items = [html.Li(problem) for problem in problems]
    return dbc.Alert(html.Ul(items, className="mb-0"), color=theme.ERROR_COLOR)


def saving_window(button_ids: Sequence[str]) -> list[tuple]:
    """Switch a window's buttons off while a callback saves (for `running=`).

    Dash sets the first value when the callback starts and the second when its answer
    is there, so a double click saves (and reports) once.

    Args:
        button_ids: The IDs of the buttons that save.

    Returns:
        What `running` takes.
    """
    return [(dash.Output(one, "disabled"), True, False) for one in button_ids]
