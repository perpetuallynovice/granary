"""Who carried what: paid, costs and income of each person since a chosen day.

The day is a setting (Settings, "Who carried what"), so this visual has no date menu.
Without a day, or with one person only, Overview does not have it at all.
"""

import datetime
import sqlite3
from collections.abc import Mapping

from dash import html

from app.components import carried_view, estimate_window
from app.visuals import frame
from app.visuals.visual import (
    HALF_OR_FULL,
    DrawContext,
    Source,
    Visual,
    has_two_people,
)
from finance import carried, queries, settings

DOES_NOT_ADD_UP = "The figures do not add up, so none are shown."


def has_starting_day(connection: sqlite3.Connection) -> bool:
    """Say whether this shows: somebody to share with, and a day to count from."""
    return (
        has_two_people(connection)
        and settings.read_starting_day(connection) is not None
    )


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, str]
) -> carried.Carried | str | None:
    """Read the figures, or the sentence that stands in their place."""
    try:
        return queries.get_who_carried_what(
            source.connection,
            filters.currency,
            filters.refunds,
            datetime.date.today(),
            source.read_rows,
        )
    except carried.CarriedError:
        return DOES_NOT_ADD_UP


def draw(data: carried.Carried | str | None, context: DrawContext) -> html.Div | None:
    """Draw the figures. None (no day any more) gives the quiet sentence."""
    if data is None:
        return None
    if isinstance(data, str):
        return html.Div(frame.quiet_note(data))
    return carried_view.build(data, context.household)


VISUAL = Visual(
    key="who-carried-what",
    title="Who carried what",
    widths=HALF_OR_FULL,
    height=300,
    read=read,
    draw=draw,
    empty_text="Choose a starting day on Settings.",
    can_show=has_starting_day,
    has_dates=False,
    first_day=settings.read_starting_day,
    window=estimate_window.build_window,
)
